#!/usr/bin/env python3
"""
Hermes Buyer Dashboard Server — Robust Edition

Serves the buyer dashboard at http://127.0.0.1:8095.
Every purchase workflow is executed by buyer_agent_bridge.py inside the
NemoClaw buyer sandbox. To avoid the unreliable stdout capture of
non-interactive WSL processes, we pass the request/response via files:

1. Dashboard writes request JSON to a temp file on the Windows host.
2. We copy the file into the sandbox container and run the bridge.
3. The bridge writes the response JSON to a file in the sandbox.
4. We copy the response file back to the host and return it to the browser.

Endpoints:
  GET  /             -> dashboard HTML
  GET  /dashboard    -> dashboard HTML
  POST /api/chat     -> {query: "..."} -> execute bridge inside sandbox
  GET  /api/orders   -> aggregated recent orders from all merchants
  GET  /api/merchants-> merchant registry list
  GET  /api/status   -> dashboard health + merchant status
"""

import json
import hmac
import hashlib
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import time
import logging
import urllib.request
import urllib.error
from http.server import HTTPServer, BaseHTTPRequestHandler
from socketserver import ThreadingMixIn

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] buyer_dashboard: %(message)s",
    stream=sys.stderr,
)
log = logging.getLogger("buyer_dashboard")
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

# --- Load .env from project root ---
BASE_DIR = Path(__file__).resolve().parent.parent.parent.parent.parent
_env = BASE_DIR / ".env"
if _env.exists():
    for _line in _env.read_text().splitlines():
        _line = _line.strip()
        if _line and "=" in _line and not _line.startswith("#"):
            _k, _, _v = _line.partition("=")
            os.environ.setdefault(_k.strip(), _v.strip())

PORT = int(os.environ.get("BUYER_DASHBOARD_PORT", "8095"))
REGISTRY_HOST = os.environ.get("REGISTRY_HOST", "127.0.0.1")
REGISTRY_PORT = os.environ.get("REGISTRY_PORT", "8090")
REGISTRY_BASE = f"http://{REGISTRY_HOST}:{REGISTRY_PORT}"

BOB_URL = "http://127.0.0.1:8081"
ALICE_URL = "http://127.0.0.1:8082"

SANDBOX_NAME = "nous-hackathon-hermes"
MERCHANT_SANDBOX_NAME = "nous-hackathon-merchant"
MERCHANT_SANDBOX_IP = "172.18.0.3"

# Trust layer: per-merchant HMAC key cache. The buyer pulls the registry
# from the merchant dashboard (host loopback) and pins keys by key_id.
# The merchant signs every offer it returns via /api/chat; if any
# signature fails to verify, the buyer refuses to render the response.
_REGISTRY_KEYS = {}           # merchant_id -> {key_id, secret}
_REGISTRY_KEYS_TS = 0.0
_REGISTRY_TTL = 300.0
MERCHANT_DASHBOARD_URL = "http://127.0.0.1:8096"
TMP_DIR = BASE_DIR / ".tmp"
TMP_DIR.mkdir(parents=True, exist_ok=True)
ASSETS_DIR = Path(__file__).resolve().parent / "assets"

# Persistent chat history DB (sqlite3). The in-memory SESSIONS dict remains
# the hot cache; this DB is the durable backing store.
DB_PATH = TMP_DIR / "buyer_chat.db"

ORDER_HISTORY = []
ORDER_HISTORY_MAX = 200
IDEMPOTENCY_TTL_SECONDS = 300

# --- Session store (in-memory, per-server) ---
# Each session: {id, title, messages: [{role, content}], created_at, updated_at, order_ids: []}
SESSIONS: dict = {}
SESSIONS_MAX = 50  # keep last 50 sessions
_idempotency_cache: dict = {}  # key -> (expires_at, response_dict)


def _record_order(result):
    """Append a successful order to ORDER_HISTORY, keeping it bounded."""
    ORDER_HISTORY.append(result)
    while len(ORDER_HISTORY) > ORDER_HISTORY_MAX:
        ORDER_HISTORY.pop(0)



# --- SQLite-backed chat history -----------------------------------------

def _db():
    """Return a sqlite3 connection to the chat history DB (per-process cache)."""
    conn = getattr(_db, "_conn", None)
    if conn is None:
        conn = sqlite3.connect(str(DB_PATH), check_same_thread=False, timeout=10.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.row_factory = sqlite3.Row
        _db._conn = conn
    return conn


def _init_db():
    """Create chat_sessions + chat_messages tables if they don't exist."""
    try:
        c = _db()
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS chat_sessions (
              id TEXT PRIMARY KEY,
              actor TEXT,
              title TEXT,
              created_at REAL,
              updated_at REAL,
              metadata TEXT
            );
            CREATE TABLE IF NOT EXISTS chat_messages (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              session_id TEXT NOT NULL,
              role TEXT NOT NULL,
              content TEXT,
              tool_name TEXT,
              tool_args TEXT,
              order_id TEXT,
              created_at REAL,
              FOREIGN KEY (session_id) REFERENCES chat_sessions(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_chat_messages_session ON chat_messages(session_id, created_at);
            """
        )
        c.commit()
    except Exception as e:
        log.warning("_init_db failed: %s", e)


def _hydrate_from_db():
    """Load all sessions + messages from SQLite into the in-memory SESSIONS dict.
    Called once at module import so a server restart preserves chat history.
    """
    try:
        c = _db()
        rows = c.execute(
            "SELECT id, actor, title, created_at, updated_at, metadata FROM chat_sessions ORDER BY updated_at DESC LIMIT 200"
        ).fetchall()
        for r in rows:
            sid = r["id"]
            meta = {}
            if r["metadata"]:
                try:
                    meta = json.loads(r["metadata"])
                except Exception:
                    meta = {}
            SESSIONS[sid] = {
                "id": sid,
                "title": r["title"] or "New Session",
                "messages": [],
                "created_at": r["created_at"] or time.time(),
                "updated_at": r["updated_at"] or time.time(),
                "order_ids": meta.get("order_ids", []),
                "metadata": meta,
            }
            mrows = c.execute(
                "SELECT role, content, tool_name, tool_args, order_id, created_at FROM chat_messages WHERE session_id = ? ORDER BY created_at ASC, id ASC",
                (sid,),
            ).fetchall()
            for mr in mrows:
                SESSIONS[sid]["messages"].append({
                    "role": mr["role"],
                    "content": mr["content"] or "",
                    "tool_name": mr["tool_name"] or "",
                    "tool_args": mr["tool_args"] or "",
                    "order_id": mr["order_id"] or "",
                    "created_at": mr["created_at"] or 0,
                })
        log.info("hydrated %d sessions from %s", len(rows), DB_PATH)
    except Exception as e:
        log.warning("_hydrate_from_db failed: %s", e)


def _db_insert_session(sid, actor, title, created_at, updated_at, metadata=None):
    """Insert/replace a session row. metadata is dict (serialised here)."""
    try:
        c = _db()
        c.execute(
            "INSERT OR REPLACE INTO chat_sessions(id, actor, title, created_at, updated_at, metadata) VALUES (?, ?, ?, ?, ?, ?)",
            (sid, actor, title, created_at, updated_at, json.dumps(metadata or {})),
        )
        c.commit()
    except Exception as e:
        log.warning("_db_insert_session(%s) failed: %s", sid, e)


def _db_insert_message(sid, role, content, tool_name=None, tool_args=None, order_id=None, created_at=None):
    try:
        c = _db()
        c.execute(
            "INSERT INTO chat_messages(session_id, role, content, tool_name, tool_args, order_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (sid, role, content or "", tool_name or "", tool_args or "", order_id or "", created_at or time.time()),
        )
        c.execute("UPDATE chat_sessions SET updated_at = ? WHERE id = ?", (time.time(), sid))
        c.commit()
    except Exception as e:
        log.warning("_db_insert_message(%s) failed: %s", sid, e)


def _db_bump_session(sid):
    try:
        c = _db()
        c.execute("UPDATE chat_sessions SET updated_at = ? WHERE id = ?", (time.time(), sid))
        c.commit()
    except Exception as e:
        log.warning("_db_bump_session(%s) failed: %s", sid, e)


def _db_update_session_metadata(sid, *, title=None, metadata_patch=None):
    """Update title and/or merge metadata JSON for a session."""
    try:
        c = _db()
        row = c.execute("SELECT title, metadata FROM chat_sessions WHERE id = ?", (sid,)).fetchone()
        if not row:
            return False
        new_title = title if title is not None else row["title"]
        try:
            meta = json.loads(row["metadata"]) if row["metadata"] else {}
        except Exception:
            meta = {}
        if isinstance(metadata_patch, dict):
            meta.update(metadata_patch)
        c.execute(
            "UPDATE chat_sessions SET title = ?, metadata = ?, updated_at = ? WHERE id = ?",
            (new_title, json.dumps(meta), time.time(), sid),
        )
        c.commit()
        return True
    except Exception as e:
        log.warning("_db_update_session_metadata(%s) failed: %s", sid, e)
        return False


def _db_delete_session(sid):
    try:
        c = _db()
        c.execute("DELETE FROM chat_messages WHERE session_id = ?", (sid,))
        c.execute("DELETE FROM chat_sessions WHERE id = ?", (sid,))
        c.commit()
        return True
    except Exception as e:
        log.warning("_db_delete_session(%s) failed: %s", sid, e)
        return False


def _db_list_sessions(limit=50, q=None):
    """Return session rows ordered by updated_at DESC, optionally filtered by q."""
    try:
        c = _db()
        if q:
            like = "%" + q + "%"
            rows = c.execute(
                """SELECT id, actor, title, created_at, updated_at, metadata FROM chat_sessions
                   WHERE title LIKE ?
                      OR id IN (SELECT session_id FROM chat_messages WHERE content LIKE ?)
                   ORDER BY updated_at DESC LIMIT ?""",
                (like, like, limit),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT id, actor, title, created_at, updated_at, metadata FROM chat_sessions ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]
    except Exception as e:
        log.warning("_db_list_sessions failed: %s", e)
        return []


def _db_get_session(sid):
    """Return (session_meta_dict, [messages]) from DB, or (None, None) if missing."""
    try:
        c = _db()
        s = c.execute(
            "SELECT id, actor, title, created_at, updated_at, metadata FROM chat_sessions WHERE id = ?",
            (sid,),
        ).fetchone()
        if not s:
            return None, None
        mrows = c.execute(
            "SELECT role, content, tool_name, tool_args, order_id, created_at FROM chat_messages WHERE session_id = ? ORDER BY created_at ASC, id ASC",
            (sid,),
        ).fetchall()
        try:
            meta = json.loads(s["metadata"]) if s["metadata"] else {}
        except Exception:
            meta = {}
        sess = {
            "id": s["id"],
            "title": s["title"] or "New Session",
            "created_at": s["created_at"],
            "updated_at": s["updated_at"],
            "order_ids": meta.get("order_ids", []),
            "metadata": meta,
        }
        msgs = [{
            "role": mr["role"],
            "content": mr["content"] or "",
            "tool_name": mr["tool_name"] or "",
            "tool_args": mr["tool_args"] or "",
            "order_id": mr["order_id"] or "",
            "created_at": mr["created_at"] or 0,
        } for mr in mrows]
        return sess, msgs
    except Exception as e:
        log.warning("_db_get_session(%s) failed: %s", sid, e)
        return None, None


def _export_session_markdown(sess, msgs):
    title = sess.get("title") or "Session"
    lines = ["# " + title, ""]
    md_meta = sess.get("metadata") or {}
    lines.append("| Field | Value |")
    lines.append("| --- | --- |")
    lines.append("| Session ID | `" + str(sess.get("id", "")) + "` |")
    lines.append("| Created | " + str(_fmt_ts(sess.get("created_at"))) + " |")
    lines.append("| Updated | " + str(_fmt_ts(sess.get("updated_at"))) + " |")
    if md_meta.get("status"):
        lines.append("| Status | " + str(md_meta.get("status")) + " |")
    if md_meta.get("tags"):
        lines.append("| Tags | " + ", ".join(md_meta.get("tags") or []) + " |")
    if sess.get("order_ids"):
        lines.append("| Orders | " + ", ".join(sess.get("order_ids") or []) + " |")
    lines.append("")
    lines.append("---")
    lines.append("")
    role_label = {"user": "User", "assistant": "Hermes", "system": "System"}
    for m in msgs:
        who = role_label.get(m.get("role"), m.get("role", ""))
        ts = _fmt_ts(m.get("created_at"))
        lines.append("**" + who + "**  (" + str(ts) + ")")
        lines.append("")
        body = (m.get("content") or "").rstrip()
        lines.append(body if body else "_(empty)_")
        lines.append("")
    return "\n".join(lines)


# Initialize the DB at import time so the schema exists before any request.
_init_db()
_hydrate_from_db()


def _create_session(title="New Session"):
    """Create a new chat session and return its id."""
    sid = uuid4().hex[:12]
    now_ts = time.time()
    SESSIONS[sid] = {
        "id": sid,
        "title": title,
        "messages": [],
        "created_at": now_ts,
        "updated_at": now_ts,
        "order_ids": [],
        "metadata": {},
    }
    # Evict oldest if over limit
    while len(SESSIONS) > SESSIONS_MAX:
        oldest = min(SESSIONS, key=lambda k: SESSIONS[k]["updated_at"])
        SESSIONS.pop(oldest, None)
    # Persist to DB
    _db_insert_session(sid, actor="buyer", title=title, created_at=now_ts, updated_at=now_ts, metadata={})
    return sid


def _get_session(sid):
    s = SESSIONS.get(sid)
    if s:
        return s
    # Fallback: load from DB so restarted servers still resolve session IDs.
    sess, msgs = _db_get_session(sid)
    if not sess:
        return None
    sess["messages"] = msgs or []
    SESSIONS[sid] = sess
    return sess


def _list_sessions():
    """Return sessions sorted by most-recently-updated, as lightweight dicts.
    Reads from SQLite for durability across restarts; in-memory dict acts as cache.
    """
    rows = _db_list_sessions(limit=50, q=None)
    if not rows:
        # Fallback to in-memory if DB is empty (e.g. very first run, before any insert)
        out = []
        for sid, s in sorted(SESSIONS.items(), key=lambda x: x[1]["updated_at"], reverse=True):
            out.append({
                "id": sid,
                "title": s["title"],
                "created_at": s["created_at"],
                "updated_at": s["updated_at"],
                "message_count": len(s["messages"]),
                "order_ids": s.get("order_ids", []),
                "metadata": s.get("metadata", {}),
            })
        return out
    out = []
    for r in rows:
        meta = {}
        try:
            meta = json.loads(r.get("metadata") or "{}")
        except Exception:
            meta = {}
        # Count messages
        try:
            c = _db()
            count = c.execute("SELECT COUNT(*) AS n FROM chat_messages WHERE session_id = ?", (r["id"],)).fetchone()
            msg_count = count["n"] if count else 0
        except Exception:
            msg_count = 0
        out.append({
            "id": r["id"],
            "actor": r.get("actor"),
            "title": r.get("title") or "New Session",
            "created_at": r.get("created_at"),
            "updated_at": r.get("updated_at"),
            "message_count": msg_count,
            "order_ids": meta.get("order_ids", []),
            "metadata": meta,
        })
    return out


def _add_message_to_session(sid, role, content, *, tool_name=None, tool_args=None, order_id=None):
    """Append a message to the session and update its timestamp.
    Dual-writes to the SQLite cache for durability; failures are logged not raised.
    """
    s = SESSIONS.get(sid)
    if not s:
        # Late-binding: if the session was loaded only from DB, hydrate it now.
        s = _get_session(sid)
    now_ts = time.time()
    if s:
        s["messages"].append({
            "role": role,
            "content": content,
            "tool_name": tool_name or "",
            "tool_args": tool_args or "",
            "order_id": order_id or "",
            "created_at": now_ts,
        })
        s["updated_at"] = now_ts
        # Auto-title from first user message
        if s["title"] == "New Session" and role == "user":
            s["title"] = content[:60] + ("..." if len(content) > 60 else "")
            # Mirror auto-title into DB
            _db_update_session_metadata(sid, title=s["title"])
    # Always persist the message
    _db_insert_message(sid, role, content, tool_name=tool_name, tool_args=tool_args, order_id=order_id, created_at=now_ts)


def _add_order_to_session(sid, order_id):
    """Link an order to its session (in-memory + DB metadata.order_ids)."""
    s = SESSIONS.get(sid) or _get_session(sid)
    if not s:
        return
    if order_id and order_id not in s["order_ids"]:
        s["order_ids"].append(order_id)
    # Mirror into DB metadata.order_ids
    _db_update_session_metadata(sid, metadata_patch={"order_ids": s.get("order_ids", [])})


def _extract_conversation_history(sid):
    """Extract the conversation history for the LLM from a session.
    Returns a list of {role, content} dicts (user + assistant only, no system/tool).
    """
    s = SESSIONS.get(sid)
    if not s:
        return []
    return [{"role": m["role"], "content": m["content"]} for m in s["messages"] if m["role"] in ("user", "assistant")]


def _idempotency_lookup(key):
    """Return cached response for `key` if still valid, else None.
    Drops expired entries opportunistically.
    """
    if not key:
        return None
    now = time.time()
    entry = _idempotency_cache.get(key)
    if not entry:
        return None
    expires_at, response = entry
    if expires_at < now:
        _idempotency_cache.pop(key, None)
        return None
    return response


def _idempotency_store(key, response):
    if not key:
        return
    _idempotency_cache[key] = (time.time() + IDEMPOTENCY_TTL_SECONDS, response)
    # Soft cap the cache: 1000 entries max
    if len(_idempotency_cache) > 1000:
        now = time.time()
        stale = [k for k, (exp, _) in _idempotency_cache.items() if exp < now]
        for k in stale:
            _idempotency_cache.pop(k, None)


def _find_container(name: str) -> str:
    """Return the first container ID whose name starts with openshell-{name}, or ''."""
    try:
        result = subprocess.run(
            ["wsl.exe", "-d", "Ubuntu", "--", "bash", "-c",
             f"docker ps -q --filter 'name=openshell-{name}'"],
            capture_output=True, text=True, timeout=15
        )
        return result.stdout.strip().splitlines()[0] if result.stdout.strip() else ""
    except Exception as e:
        log.warning("_find_container(%r) failed: %s", name, e)
        return ""


def _run_in_buyer_sandbox(cmd: str, timeout=30):
    """Run a shell command inside the buyer sandbox; return raw stdout string.

    Used to read the audit markdown files written by get_audit.py.
    """
    container_id = _find_container(SANDBOX_NAME)
    if not container_id:
        return {"error": "buyer_sandbox_container_not_found"}
    req_id = uuid4().hex[:8]
    sandbox_out = f"/tmp/buyer_out_{req_id}.txt"
    host_out = TMP_DIR / f"buyer_out_{req_id}.txt"
    full_cmd = (
        f'docker exec {shlex.quote(container_id)} bash -c '
        f'"{cmd} > {sandbox_out} 2>/dev/null"'
    )
    try:
        subprocess.run(
            ["wsl.exe", "-d", "Ubuntu", "--", "bash", "-c", full_cmd],
            capture_output=True, text=True, timeout=timeout
        )
        subprocess.run(
            ["wsl.exe", "-d", "Ubuntu", "--", "bash", "-c",
             f"docker cp {shlex.quote(container_id)}:{shlex.quote(sandbox_out)} /mnt/f/HermesVision/NousHackathon/.tmp/buyer_out_{shlex.quote(req_id)}.txt"],
            capture_output=True, text=True, timeout=15
        )
        raw = host_out.read_text(encoding="utf-8", errors="ignore") if host_out.exists() else ""
        try:
            host_out.unlink(missing_ok=True)
        except Exception:
            pass
        return raw
    except Exception as e:
        return {"error": str(e)}


def _run_in_merchant_sandbox(cmd: str, timeout=30):
    """Run a shell command inside the merchant sandbox and return parsed JSON.

    Uses a file-based bridge because nested ``bash -c`` over ``wsl.exe`` loses
    stdout capture in this environment. We write the command output to a temp
    file inside the merchant sandbox, then ``docker cp`` it back to the host.
    """
    container_id = _find_container(MERCHANT_SANDBOX_NAME)
    if not container_id:
        return {"error": "merchant_sandbox_container_not_found"}
    req_id = uuid4().hex[:8]
    sandbox_out = f"/tmp/merchant_out_{req_id}.txt"
    sandbox_err = f"/tmp/merchant_err_{req_id}.txt"
    host_out = TMP_DIR / f"merchant_out_{req_id}.txt"
    host_err = TMP_DIR / f"merchant_err_{req_id}.txt"
    full_cmd = (
        f'docker exec {shlex.quote(container_id)} bash -c '
        f'"{cmd} > {sandbox_out} 2> {sandbox_err}"'
    )
    try:
        r = subprocess.run(
            ["wsl.exe", "-d", "Ubuntu", "--", "bash", "-c", full_cmd],
            capture_output=True, text=True, timeout=timeout
        )
        subprocess.run(
            ["wsl.exe", "-d", "Ubuntu", "--", "bash", "-c",
             f"docker cp {shlex.quote(container_id)}:{shlex.quote(sandbox_out)} /mnt/f/HermesVision/NousHackathon/.tmp/merchant_out_{shlex.quote(req_id)}.txt"],
            capture_output=True, text=True, timeout=15
        )
        subprocess.run(
            ["wsl.exe", "-d", "Ubuntu", "--", "bash", "-c",
             f"docker cp {shlex.quote(container_id)}:{shlex.quote(sandbox_err)} /mnt/f/HermesVision/NousHackathon/.tmp/merchant_err_{shlex.quote(req_id)}.txt"],
            capture_output=True, text=True, timeout=15
        )
        raw = host_out.read_text(encoding="utf-8", errors="ignore") if host_out.exists() else ""
        stderr = host_err.read_text(encoding="utf-8", errors="ignore") if host_err.exists() else ""
        for p in (host_out, host_err):
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
        if not raw.strip():
            return {"error": f"empty_output stderr={stderr[:200]} wsl_err={r.stderr[:200]}"}
        try:
            return json.loads(raw)
        except Exception as e:
            return {"error": f"json_parse_failed: {e}", "raw": raw[:500], "stderr": stderr[:200]}
    except Exception as e:
        return {"error": str(e)}


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _load_catalog_from_registry():
    """Fetch full catalog from the merchant registry. Returns list of products."""
    try:
        req = urllib.request.Request(f"http://127.0.0.1:8090/merchants", method="GET")
        with urllib.request.urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read())
        merchants = payload.get("merchants", [])
        out = []
        for m in merchants:
            mid = m.get("id")
            name = m.get("name")
            # acp_url in registry points to sandbox-internal IP; from Windows host use loopback.
            acp_url = m.get("acp_url", "").replace("172.18.0.3", "127.0.0.1")
            try:
                with urllib.request.urlopen(f"{acp_url}/acp/feed/products", timeout=10) as r:
                    feed = json.loads(r.read())
                for p in feed.get("products", []):
                    for v in p.get("variants", []):
                        out.append({
                            "product_id": p.get("id"),
                            "variant_id": v.get("id"),
                            "title": p.get("title"),
                            "variant_title": v.get("title"),
                            "category": p.get("category"),
                            "merchant_id": mid,
                            "merchant_name": name,
                            "price": v.get("price", {}).get("amount", 0),
                            "available": v.get("availability", {}).get("available", True),
                        })
            except Exception as e:
                log.warning("catalog fetch for %s failed: %s", mid, e)
        return out
    except Exception as e:
        log.warning("_load_catalog_from_registry failed: %s", e)
        return []


def _run_scenario(name, sid):
    """Ask the LLM to plan a cart for a demo scenario. Returns a validated cart."""
    scenarios = {
        "housewarming": {
            "prompt": "You are planning a housewarming party for 6 people. Budget: RM150. Pick a diverse cart of real products from the catalog including snacks, drinks, household items, and something fun. Return ONLY a JSON array with objects like {\"product_id\", \"variant_id\", \"quantity\", \"name\"}. Do not include markdown or explanation.",
            "budget_cents": 15000,
        },
        "pantry": {
            "prompt": "You are restocking a pantry for 2 people for one week. Budget: RM80. Pick staples like rice, eggs, bread, milk, and vegetables from the catalog. Return ONLY a JSON array with objects like {\"product_id\", \"variant_id\", \"quantity\", \"name\"}. Do not include markdown or explanation.",
            "budget_cents": 8000,
        },
    }
    cfg = scenarios.get(name)
    if not cfg:
        return {"success": False, "error": "unknown_scenario"}

    catalog = _load_catalog_from_registry()
    if not catalog:
        return {"success": False, "error": "catalog_unavailable"}

    # Build a compact catalog prompt for the LLM
    lines = ["Available products:"]
    for i in catalog[:150]:
        lines.append(f"- {i['product_id']} / {i['variant_id']} : {i['title']} ({i['variant_title']}) [{i['category']}] RM{i['price']/100:.2f} available={i['available']}")
    lines.append(
        f"\n{cfg['prompt']}\n"
        f"Pick exactly one item for each of these categories: snacks, beverages, household, personal-care, bakery, fresh-produce, frozen-foods, pantry-dry-goods. "
        f"Return ONLY a JSON array of objects with keys product_id, variant_id, name. Do not include quantities, prices, or explanation. "
        f"The host will handle quantities and budget."
    )
    full_prompt = "\n".join(lines)

    # Call LLM directly via Nous API
    import ssl
    ctx = ssl._create_unverified_context()
    body = {
        "model": "nvidia/nemotron-3-super-120b-a12b",
        "messages": [
            {"role": "system", "content": "You are a helpful shopping assistant. Provide concise final answers with no reasoning chain."},
            {"role": "user", "content": full_prompt},
        ],
        "max_tokens": 1200,
        "temperature": 0.3,
        "reasoning": {"enabled": False},
    }

    key_file = TMP_DIR / "nous_api_key.txt"
    if key_file.exists():
        key = key_file.read_text().strip()
    if not key:
        return {"success": False, "error": "no_api_key"}
    req = urllib.request.Request(
        "https://inference-api.nousresearch.com/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=240, context=ctx) as r:
            data = json.loads(r.read())
        content = data.get("choices", [{}])[0].get("message", {}).get("content", "") or ""
    except Exception as e:
        return {"success": False, "error": "llm_failed", "detail": str(e)}

    if not content:
        return {"success": False, "error": "llm_empty_response"}

    # Parse JSON array from the LLM response
    cart = None
    try:
        # Try to find a JSON array in the response
        m = re.search(r'\[.*\]', content, re.DOTALL)
        if m:
            cart = json.loads(m.group(0))
    except Exception as e:
        return {"success": False, "error": "cart_parse_failed", "detail": str(e), "raw": content[:500]}

    if not isinstance(cart, list) or not cart:
        return {"success": False, "error": "cart_empty", "raw": content[:500]}

    # Validate cart items against catalog and build quantities to fit budget
    validated = []
    total = 0
    catalog_by_vid = {i["variant_id"]: i for i in catalog}
    for item in cart:
        vid = item.get("variant_id") or item.get("product_id")
        prod = catalog_by_vid.get(vid)
        if not prod:
            prod = next((i for i in catalog if i["product_id"] == item.get("product_id")), None)
        if not prod or not prod["available"]:
            return {"success": False, "error": "invalid_product", "detail": f"{item.get('name')} ({vid})"}
        validated.append({
            "product_id": prod["product_id"],
            "variant_id": prod["variant_id"],
            "name": f"{prod['title']} — {prod['variant_title']}",
            "unit_cents": prod["price"],
            "merchant_id": prod["merchant_id"],
        })

    # Greedy quantity assignment: start with qty=1 for each, then fill budget
    budget = cfg["budget_cents"]
    for p in validated:
        p["quantity"] = 1
        p["total_cents"] = p["unit_cents"]
        total += p["unit_cents"]

    if total > budget:
        # Drop cheapest items first until under budget
        while total > budget and len(validated) > 1:
            drop = min(validated, key=lambda x: x["unit_cents"])
            total -= drop["total_cents"]
            validated.remove(drop)

    # Add extra quantity to higher-priced items if budget remains
    for p in validated:
        while total + p["unit_cents"] <= budget:
            p["quantity"] += 1
            p["total_cents"] += p["unit_cents"]
            total += p["unit_cents"]

    if total > budget:
        return {"success": False, "error": "over_budget", "detail": f"RM{total/100:.2f} > RM{budget/100:.2f}"}

    _add_message_to_session(sid, "assistant", f"Scenario '{name}' cart ready: {len(validated)} items, total RM{total/100:.2f}")
    return {"success": True, "cart": validated, "total_cents": total, "message": f"I picked {len(validated)} items totaling RM{total/100:.2f}. Click Pay Now to complete the order."}


def _parse_intent(query, sid):
    """Parse natural language shopping intent into a structured cart.
    
    User says "I want apples, raw chicken, beef, and a lightbulb" → 
    LLM matches against catalog, defaults quantities to 1, returns cart array.
    """
    catalog = _load_catalog_from_registry()
    if not catalog:
        return {"success": False, "error": "catalog_unavailable"}

    # Build compact catalog prompt for LLM
    lines = ["Available products:"]
    for i in catalog[:200]:  # limit to first 200 to keep prompt manageable
        lines.append(f"- {i['product_id']} / {i['variant_id']} : {i['title']} ({i['variant_title']}) [{i['category']}] RM{i['price']/100:.2f} available={i['available']}")
    
    intent_prompt = (
        f"\n\nUser request: \"{query}\"\n\n"
        "Extract the products the user wants to buy. "
        "Match each product to the catalog above. "
        "If the user does not specify a quantity, assume quantity=1. "
        "Return ONLY a JSON array of objects with keys: product_id, variant_id, name, quantity. "
        "Do not include prices, totals, or explanation. "
        "Example: [{\"product_id\":\"prod_123\",\"variant_id\":\"var_456\",\"name\":\"Apple - Red\",\"quantity\":2}]"
    )
    full_prompt = "\n".join(lines) + intent_prompt

    # Call LLM directly via Nous API
    import ssl
    ctx = ssl._create_unverified_context()
    body = {
        "model": "nvidia/nemotron-3-super-120b-a12b",
        "messages": [
            {"role": "system", "content": "You are a helpful shopping assistant. Extract product intent from user requests."},
            {"role": "user", "content": full_prompt},
        ],
        "max_tokens": 1200,
        "temperature": 0.2,
        "reasoning": {"enabled": False},
    }

    key_file = TMP_DIR / "nous_api_key.txt"
    key = ""
    if key_file.exists():
        key = key_file.read_text().strip()
    if not key:
        return {"success": False, "error": "no_api_key"}
    
    req = urllib.request.Request(
        "https://inference-api.nousresearch.com/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=240, context=ctx) as r:
            data = json.loads(r.read())
        content = data.get("choices", [{}])[0].get("message", {}).get("content", "") or ""
    except Exception as e:
        return {"success": False, "error": "llm_failed", "detail": str(e)}

    if not content:
        return {"success": False, "error": "llm_empty_response"}

    # Parse JSON array from LLM response
    cart = None
    raw_llm = ""
    try:
        m = re.search(r'\[.*\]', content, re.DOTALL)
        if m:
            raw_llm = m.group(0)
            cart = json.loads(raw_llm)
    except Exception as e:
        return {"success": False, "error": "cart_parse_failed", "detail": str(e), "raw": content[:500]}

    if not isinstance(cart, list) or not cart:
        return {"success": False, "error": "cart_empty", "detail": f"The model did not return a valid product list. Raw response snippet: {content[:200]}", "raw": content[:500]}

    # Validate cart items against catalog and enrich with pricing
    validated = []
    unmatched = []
    total = 0
    catalog_by_vid = {i["variant_id"]: i for i in catalog}
    catalog_by_pid = {i["product_id"]: i for i in catalog}
    
    for item in cart:
        vid = item.get("variant_id") or ""
        pid = item.get("product_id") or ""
        name = item.get("name") or ""
        
        # Try variant_id first, fall back to product_id
        prod = catalog_by_vid.get(vid) or catalog_by_pid.get(pid)
        if not prod or not prod["available"]:
            unmatched.append(name or pid or vid or "unknown item")
            continue
        
        qty = item.get("quantity", 1) or 1
        unit_cents = prod["price"]
        line_cents = unit_cents * qty
        total += line_cents
        
        validated.append({
            "product_id": prod["product_id"],
            "variant_id": prod["variant_id"],
            "name": f"{prod['title']} — {prod['variant_title']}",
            "unit_cents": unit_cents,
            "quantity": qty,
            "total_cents": line_cents,
            "merchant_id": prod["merchant_id"],
        })

    if not validated:
        return {"success": False, "error": "no_valid_products", "detail": f"Could not match: {', '.join(unmatched[:5])}. Please check the catalog."}

    item_count = len(validated)
    msg = f"I found {item_count} item{item_count != 1 and 's' or ''} totaling RM{total/100:.2f}. You can adjust quantities below before checking out."
    _add_message_to_session(sid, "assistant", f"Intent parsed: {len(validated)} items, total RM{total/100:.2f}")
    
    return {"success": True, "cart": validated, "total_cents": total, "message": msg}


def _confirm_cart(cart, sid):
    """Purchase the cart via a single ACP checkout session.

    One Stripe PaymentIntent, one parent order, N child orders (one per warehouse).
    No LLM bridge round-trip for payment — the bridge is only used during the
    shopping/planning phase. This drops confirm time from ~85-130s to ~2-5s.
    """
    try:
        line_items = []
        for item in cart:
            line_items.append({
                "id": item.get("product_id"),
                "variant_id": item.get("variant_id"),
                "quantity": item.get("quantity", 1),
            })
        payload = {
            "auto_pay": True,
            "currency": "MYR",
            "line_items": line_items,
        }
        req = urllib.request.Request(
            f"{BOB_URL}/acp/checkout_sessions",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            session = json.loads(resp.read())
        if "error" in session:
            return {"success": False, "error": session["error"], "detail": session}
        parent_id = session.get("order_id", "")
        child_orders = session.get("child_orders", [])
        child_ids = [c["order_id"] for c in child_orders if c.get("order_id")]
        warehouses = session.get("warehouses", [])
        order_ids = ([parent_id] if parent_id else []) + child_ids
        for oid in order_ids:
            if oid:
                _add_order_to_session(sid, oid)
        total = session.get("total_amount", sum(i.get("total_cents", 0) for i in cart))
        shipments = []
        for child in child_orders:
            items = []
            for li in child.get("line_items", []):
                qty = li.get("quantity", 1)
                line_total = li.get("totals", [{}])[-1].get("amount", 0) if li.get("totals") else 0
                unit_price = line_total / qty if qty > 0 else 0
                items.append({
                    "name": li.get("description") or li.get("name") or "",
                    "quantity": qty,
                    "unit_price_cents": unit_price,
                    "line_total_cents": line_total
                })
            shipments.append({
                "warehouse": child.get("warehouse", "default"),
                "order_id": child.get("order_id", ""),
                "total_cents": child.get("total_amount", 0),
                "items": items
            })
        _add_message_to_session(
            sid,
            "assistant",
            f"Order confirmed ({parent_id}): RM{total / 100:.2f} from Nous Market.",
            order_id=parent_id,
        )
        return {
            "success": True,
            "parent_order_id": parent_id,
            "child_order_ids": child_ids,
            "order_count": 1 + len(child_ids),
            "total_cents": total,
            "item_count": sum(i["quantity"] for i in cart),
            "merchant_name": "Nous Market",
            "shipments": shipments,
        }
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode()
        except Exception:
            pass
        return {"success": False, "error": "acp_http_error", "detail": f"HTTP {e.code}: {body[:500]}"}
    except Exception as e:
        log.exception("_confirm_cart failed: %s", e)
        return {"success": False, "error": "confirm_cart_exception", "detail": str(e)}


def _run_json(url, timeout=10):
    import urllib.request
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return json.loads(resp.read())
    except Exception as e:
        return {"error": str(e)}


def _load_registry_keys(force=False):
    """Fetch the merchant dashboard's /api/registry/keys (host loopback) and
    return {merchant_id: {key_id, secret}}. Cached for _REGISTRY_TTL seconds."""
    global _REGISTRY_KEYS, _REGISTRY_KEYS_TS
    if not force and (time.time() - _REGISTRY_KEYS_TS) < _REGISTRY_TTL and _REGISTRY_KEYS:
        return _REGISTRY_KEYS
    try:
        req = urllib.request.Request(MERCHANT_DASHBOARD_URL + "/api/registry/keys", method="GET")
        with urllib.request.urlopen(req, timeout=5) as resp:
            payload = json.loads(resp.read())
        mapping = {}
        for m in payload.get("merchants", []):
            mapping[m["id"]] = {"key_id": m.get("key_id"), "secret": m.get("hmac_secret")}
        _REGISTRY_KEYS = mapping
        _REGISTRY_KEYS_TS = time.time()
        return mapping
    except Exception:
        return _REGISTRY_KEYS  # fall back to stale cache if merchant down


def _verify_offer_signatures(bridge_result):
    """Verify every HMAC signature the merchant attached to a bridge result.
    Returns None on success (all sigs valid or no sigs present) or a
    short error string on the first failure."""
    sigs = bridge_result.get("signatures") or []
    if not sigs:
        return None  # no signed payloads — not a fail
    keys = _load_registry_keys()
    for sig in sigs:
        tool = sig.get("tool")
        payload = sig.get("payload")
        signature = sig.get("signature")
        key_id = sig.get("key_id")
        if not (tool and payload is not None and signature and key_id):
            return f"malformed signature on {tool or 'unknown'}"
        # Find the secret by key_id
        secret = None
        for mid, info in keys.items():
            if info.get("key_id") == key_id:
                secret = info.get("secret")
                break
        if not secret:
            return f"unknown key_id {key_id[:8]} on {tool}"
        try:
            expected = hmac.new(
                secret.encode("utf-8"),
                json.dumps(payload, sort_keys=True, default=str).encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()
        except Exception as e:
            return f"hashing failed on {tool}: {e}"
        if not hmac.compare_digest(expected, signature):
            return f"signature mismatch on {tool} (key_id {key_id[:8]})"
    return None


def _sign_bridge_result(result, merchant_id=""):
    """Attach HMAC signatures to the bridge result so /api/chat can verify
    them. Mirrors the merchant dashboard's attach_offer_signatures but
    runs inside the buyer process (no round-trip needed)."""
    sigs = result.setdefault("signatures", [])
    keys = _load_registry_keys()
    if not keys:
        return  # can't sign without keys
    # Pick the right key: prefer merchant_id, else first available.
    if merchant_id and merchant_id in keys:
        chosen = keys[merchant_id]
    else:
        # fall back to any known merchant
        first_id = next(iter(keys), None)
        if not first_id:
            return
        chosen = keys[first_id]
        merchant_id = first_id
    secret = chosen.get("secret")
    key_id = chosen.get("key_id")
    if not (secret and key_id):
        return
    # Sign every tool result in the trace that produced an offer.
    tools_to_sign = ("search_products", "get_audit", "buy")
    trace = result.get("trace") or {}
    tc_list = trace.get("tool_calls") if isinstance(trace, dict) else None
    if not isinstance(tc_list, list):
        return
    for tc in tc_list:
        if not isinstance(tc, dict):
            continue
        tool = (tc.get("tool") or tc.get("name") or "").lower()
        if tool not in tools_to_sign:
            continue
        summary = tc.get("result_summary")
        if not isinstance(summary, dict):
            continue
        try:
            payload_json = json.dumps(summary, sort_keys=True, default=str)
        except Exception:
            continue
        sig = hmac.new(secret.encode("utf-8"), payload_json.encode("utf-8"), hashlib.sha256).hexdigest()
        sigs.append({
            "tool": tool,
            "payload": summary,
            "signature": sig,
            "alg": "hmac-sha256",
            "key_id": key_id,
            "merchant_id": merchant_id,
        })



def _refresh_nous_token():
    """Refresh the Nous OAuth token using the refresh_token from auth.json."""
    import urllib.request, ssl
    auth_path = Path.home() / "AppData" / "Local" / "hermes" / "auth.json"
    if not auth_path.exists():
        return
    try:
        auth = json.loads(auth_path.read_text(encoding="utf-8"))
        nous = auth.get("providers", {}).get("nous", {})
        refresh_token = nous.get("refresh_token", "")
        if not refresh_token:
            return
        data = json.dumps({
            "refresh_token": refresh_token,
            "client_id": nous.get("client_id", "hermes-cli"),
            "grant_type": "refresh_token",
        }).encode()
        ctx = ssl.create_default_context()
        req = urllib.request.Request(
            f"{nous.get('portal_base_url', 'https://portal.nousresearch.com')}/api/oauth/token",
            data=data,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        resp = urllib.request.urlopen(req, timeout=15, context=ctx)
        result = json.loads(resp.read())
        new_token = result.get("access_token", "")
        if new_token:
            token_path = TMP_DIR / "nous_token.txt"
            token_path.write_text(new_token, encoding="utf-8")
            # Update refresh_token if a new one was provided
            if result.get("refresh_token"):
                nous["refresh_token"] = result["refresh_token"]
                nous["access_token"] = new_token
                auth_path.write_text(json.dumps(auth, indent=2), encoding="utf-8")
            log.info("Refreshed Nous OAuth token")
    except Exception as e:
        log.warning("Token refresh failed: %s", e)


def execute_bridge(query: str, budget_cents=None, merchant_id="", quantity=1, mode="consumer", confirmed=False, conversation_history=None, cart=None):
    """Invoke the buyer agent bridge directly on the host.

    The bridge connects to the Nous Research inference API (using an OAuth
    token from /tmp/nous_token.txt or the .tmp/ dir) and the merchant ACP
    servers at 127.0.0.1:8081/8082/8090 (forwarded from the merchant sandbox).
    """
    request = {"query": query, "merchant_id": merchant_id, "quantity": quantity, "mode": mode, "confirmed": confirmed}
    if budget_cents:
        request["budget_myr_cents"] = budget_cents
    if conversation_history:
        request["conversation_history"] = conversation_history
    if cart:
        request["cart"] = cart

    req_id = uuid4().hex[:12]
    req_host_path = TMP_DIR / f"buyer_request_{req_id}.json"
    resp_host_path = TMP_DIR / f"buyer_response_{req_id}.json"
    err_host_path = TMP_DIR / f"buyer_error_{req_id}.txt"

    req_host_path.write_text(json.dumps(request), encoding="utf-8")

    # Set up environment for the bridge
    bridge_env = os.environ.copy()
    bridge_env["REGISTRY_HOST"] = "127.0.0.1"
    bridge_env["ACP_HOST"] = "127.0.0.1"
    bridge_env["REGISTRY_PORT"] = "8090"
    bridge_env["NEMOCLAW_MODEL"] = "nvidia/nemotron-3-super-120b-a12b"
    bridge_env["NEMOCLAW_INFERENCE_BASE_URL"] = "https://inference-api.nousresearch.com/v1"

    # Prefer a static Nous API key if one exists; otherwise fall back to the
    # legacy OAuth token file (which may be expired/revoked).
    api_key_file = TMP_DIR / "nous_api_key.txt"
    host_token = TMP_DIR / "nous_token.txt"
    if api_key_file.exists():
        key = api_key_file.read_text().strip()
        if key:
            bridge_env["NEMOCLAW_PROVIDER_KEY"] = key
            bridge_env["NEMOCLAW_TOKEN_FILE"] = str(api_key_file)
    elif host_token.exists():
        bridge_env["NEMOCLAW_TOKEN_FILE"] = str(host_token)
        bridge_env["NEMOCLAW_PROVIDER_KEY"] = host_token.read_text().strip()

    # Only attempt OAuth refresh when no API key is available.
    if not api_key_file.exists():
        try:
            import time as _time
            token_age = _time.time() - host_token.stat().st_mtime if host_token.exists() else 999
            if token_age > 600:  # 10 minutes
                _refresh_nous_token()
                if host_token.exists():
                    bridge_env["NEMOCLAW_TOKEN_FILE"] = str(host_token)
                    bridge_env["NEMOCLAW_PROVIDER_KEY"] = host_token.read_text().strip()
        except Exception:
            pass

    bridge_script = BASE_DIR / "src" / "hermes-skills" / "shopper" / "scripts" / "buyer_agent_bridge.py"
    bridge_env["REGISTRY_HOST"] = "172.18.0.3"
    bridge_env["ACP_HOST"] = "172.18.0.3"
    bridge_env["REGISTRY_PORT"] = "8090"
    # Inside the buyer sandbox, the token file is mounted at /tmp/nous_token.txt.
    bridge_env["NEMOCLAW_TOKEN_FILE"] = "/tmp/nous_token.txt"

    # Run the bridge inside the buyer sandbox where the NemoClaw LLM proxy is
    # available. The host Python cannot reach inference.local, so running the
    # bridge here is the only reliable path.
    container_id = _find_container(SANDBOX_NAME)
    if not container_id:
        return {"success": False, "error": "buyer_sandbox_container_not_found", "detail": "Required to run the LLM bridge"}

    req_sandbox_path = f"/tmp/buyer_request_{req_id}.json"
    resp_sandbox_path = f"/tmp/buyer_response_{req_id}.json"
    err_sandbox_path = f"/tmp/buyer_error_{req_id}.txt"

    try:
        # 1. Copy request into sandbox
        subprocess.run(["docker", "cp", str(req_host_path), f"{container_id}:{req_sandbox_path}"], capture_output=True, check=True, timeout=15)

        # 2. Build env export string
        env_exports = " ".join(f'{k}="{v}"' for k, v in bridge_env.items() if k.startswith(("NEMOCLAW", "REGISTRY", "ACP")) and v)

        # 3. Run bridge inside sandbox
        bridge_cmd = f"cd /sandbox/project && {env_exports} python3 src/hermes-skills/shopper/scripts/buyer_agent_bridge.py {req_sandbox_path} > {resp_sandbox_path} 2> {err_sandbox_path}"
        r = subprocess.run(["docker", "exec", container_id, "bash", "-c", bridge_cmd], capture_output=True, text=True, timeout=150)

        # 4. Copy response back to host
        subprocess.run(["docker", "cp", f"{container_id}:{resp_sandbox_path}", str(resp_host_path)], capture_output=True, timeout=15)
        subprocess.run(["docker", "cp", f"{container_id}:{err_sandbox_path}", str(err_host_path)], capture_output=True, timeout=15)

        raw = resp_host_path.read_text(encoding="utf-8", errors="ignore") if resp_host_path.exists() else ""
        err = err_host_path.read_text(encoding="utf-8", errors="ignore") if err_host_path.exists() else ""

        if not raw:
            return {
                "success": False,
                "error": "bridge_response_invalid_json",
                "detail": "Empty response from bridge",
                "raw": raw[:500],
                "stderr": err[:500],
            }
        try:
            result = json.loads(raw)
            if isinstance(result, dict) and result.get("session_id"):
                _append_to_session(result["session_id"], "assistant", result.get("message", ""), query)
                if result.get("order_id"):
                    _link_order_to_session(result["session_id"], result["order_id"])
            if isinstance(result, dict):
                _sign_bridge_result(result, merchant_id=merchant_id)
            return result
        except Exception as e:
            return {
                "success": False,
                "error": "bridge_response_invalid_json",
                "detail": str(e),
                "raw": raw[:500],
                "stderr": err[:500],
            }
    except subprocess.TimeoutExpired:
        return {"success": False, "error": "bridge_timeout", "detail": "Bridge took >150s"}
    except subprocess.CalledProcessError as e:
        return {"success": False, "error": "bridge_copy_failed", "detail": str(e)}
    except Exception as e:
        return {"success": False, "error": "bridge_run_failed", "detail": str(e)}


def fetch_all_orders():
    orders = []
    for port, name in [(8081, "bobs-pc-parts")]:
        try:
            data = _run_in_merchant_sandbox(f"curl -s --max-time 5 http://{MERCHANT_SANDBOX_IP}:{port}/api/orders")
            if "orders" in data:
                for o in data["orders"]:
                    o["merchant_id"] = data.get("merchant", {}).get("id", name)
                    o["merchant_name"] = data.get("merchant", {}).get("name", name)
                    orders.append(o)
        except Exception as e:
            log.warning("fetch_all_orders: port %s (%s) failed: %s", port, name, e)
    orders.sort(key=lambda x: x.get("created_at", 0), reverse=True)
    return orders


def _fmt_ts(ts):
    if not ts:
        return "—"
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))
    except Exception:
        return str(ts)


def _fmt_price(cents):
    try:
        return f"RM{cents/100:.2f}"
    except Exception:
        return "—"


class BuyerDashboardHandler(BaseHTTPRequestHandler):
    def _send_json(self, code, obj):
        body = json.dumps(obj, indent=2, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, code, html):
        body = html.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _send_text(self, code, text):
        body = text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS, PATCH, DELETE")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path in ("/", "/dashboard"):
            self._serve_dashboard()
            return
        if path.startswith("/assets/"):
            asset_name = path[len("/assets/"):]
            # Resolve-based containment test: ensure requested path stays
            # inside the assets directory even if the URL contains traversal
            # sequences that the substring check would miss (URL-encoded,
            # back-slashes, NUL bytes, etc.).
            requested = (ASSETS_DIR / asset_name).resolve()
            if not requested.is_relative_to(ASSETS_DIR):
                self._send_json(404, {"error": "not_found"})
                return
            if requested.exists() and requested.is_file():
                import mimetypes
                ctype, _ = mimetypes.guess_type(str(requested))
                body = requested.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", ctype or "application/octet-stream")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "public, max-age=3600")
                self.end_headers()
                self.wfile.write(body)
            else:
                self._send_json(404, {"error": "asset_not_found", "path": path})
            return
        if path == "/api/status":
            self._send_json(200, {
                "status": "ok",
                "time": _now(),
                "sandbox": SANDBOX_NAME,
                "merchants": self._merchant_health(),
            })
            return
        if path == "/api/merchants":
            self._send_json(200, _run_in_merchant_sandbox(f"curl -s --max-time 5 http://{MERCHANT_SANDBOX_IP}:8090/merchants"))
            return
        if path == "/api/orders":
            self._send_json(200, {"orders": fetch_all_orders()})
            return
        if path == "/api/sessions":
            # Optional search filter: GET /api/sessions?q=<text>
            try:
                q = parse_qs(parsed.query or "").get("q", [""])[0].strip()
            except Exception:
                q = ""
            if q:
                rows = _db_list_sessions(limit=50, q=q)
                sessions_out = []
                for r in rows:
                    meta = {}
                    try:
                        meta = json.loads(r.get("metadata") or "{}")
                    except Exception:
                        meta = {}
                    try:
                        c = _db()
                        cnt = c.execute("SELECT COUNT(*) AS n FROM chat_messages WHERE session_id = ?", (r["id"],)).fetchone()
                        msg_count = cnt["n"] if cnt else 0
                    except Exception:
                        msg_count = 0
                    sessions_out.append({
                        "id": r["id"],
                        "actor": r.get("actor"),
                        "title": r.get("title") or "New Session",
                        "created_at": r.get("created_at"),
                        "updated_at": r.get("updated_at"),
                        "message_count": msg_count,
                        "order_ids": meta.get("order_ids", []),
                        "metadata": meta,
                    })
                self._send_json(200, {"sessions": sessions_out})
            else:
                self._send_json(200, {"sessions": _list_sessions()})
            return
        if path.startswith("/api/sessions/"):
            # /api/sessions/<sid>          -> session JSON
            # /api/sessions/<sid>/export   -> markdown or json transcript
            parts = path.split("/")
            sid = parts[3] if len(parts) >= 4 else ""
            if not sid:
                self._send_json(400, {"error": "missing_session_id"})
                return
            # /api/sessions/<sid>/export
            if len(parts) >= 5 and parts[4] == "export":
                sess, msgs = _db_get_session(sid)
                if not sess:
                    self._send_json(404, {"error": "session_not_found", "id": sid})
                    return
                # Merge in-memory messages if cache has more (defensive).
                cached = _get_session(sid)
                if cached and len(cached.get("messages", [])) > len(msgs):
                    msgs = cached["messages"]
                fmt = "json"
                try:
                    fmt = (parse_qs(parsed.query or "").get("format", ["json"])[0] or "json").lower()
                except Exception:
                    fmt = "json"
                if fmt == "md":
                    md = _export_session_markdown(sess, msgs)
                    body = md.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/markdown; charset=utf-8")
                    self.send_header("Content-Disposition", "attachment; filename=\"session_" + sid + ".md\"")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self._send_json(200, {"session": sess, "messages": msgs})
                return
            # /api/sessions/<sid>
            sess, msgs = _db_get_session(sid)
            if not sess:
                self._send_json(404, {"error": "session_not_found", "id": sid})
                return
            # Prefer in-memory cache for messages if present (richer data).
            cached = _get_session(sid)
            if cached and cached.get("messages"):
                sess["messages"] = cached["messages"]
            else:
                sess["messages"] = msgs
            self._send_json(200, sess)
            return
        if path.startswith("/api/order/"):
            # /api/order/<id>            -> full order JSON
            # /api/order/<id>/audit      -> audit markdown for that order
            parts = path.split("/")
            order_id = parts[3] if len(parts) >= 4 else ""
            if not order_id:
                self._send_json(400, {"error": "missing_order_id"})
                return
            if len(parts) >= 5 and parts[4] == "audit":
                self._serve_audit(order_id)
                return
            # Full order
            for o in fetch_all_orders():
                if o.get("id") == order_id:
                    self._send_json(200, {"order": o})
                    return
            self._send_json(404, {"error": "order_not_found", "order_id": order_id})
            return
        if path.startswith("/api/audit/"):
            parts = path.split("/")
            if len(parts) >= 5:
                order_id = parts[3]
                for entry in reversed(ORDER_HISTORY):
                    if entry.get("order_id") == order_id:
                        self._send_text(200, entry.get("audit_preview", "No audit preview available."))
                        return
            self._send_text(404, "Audit not found.")
            return

        self._send_json(404, {"error": "not_found", "path": path})

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/chat":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body)
            except Exception:
                self._send_json(400, {"error": "invalid_json"})
                return

            query = data.get("query", "").strip()
            if not query:
                self._send_json(400, {"error": "missing_query"})
                return

            settings = data.get("settings") or {}
            daily_cap_rm = settings.get("dailyCapRM", 0) or 0
            budget_cents = int(daily_cap_rm * 100) if daily_cap_rm > 0 else None
            merchant_id = settings.get("preferredSeller", "") or ""
            if merchant_id == "any":
                merchant_id = ""
            quantity = data.get("quantity", 1) or 1

            # Session management: create or resume
            sid = data.get("session_id", "")
            if not sid or not _get_session(sid):
                sid = _create_session()
            conv_history = _extract_conversation_history(sid)
            _add_message_to_session(sid, "user", query)

            # First call: always quote-only (no purchase). The dashboard
            # shows the offer and asks the user to click Confirm.
            result = execute_bridge(query, budget_cents=budget_cents, merchant_id=merchant_id, quantity=quantity, confirmed=False, conversation_history=conv_history)
            if result.get("success"):
                _add_message_to_session(sid, "assistant", result.get("message", ""))
            result["session_id"] = sid

            # Trust layer: verify HMAC signatures the merchant attached to its offers.
            # If any signature fails, reject the response entirely.
            sig_error = _verify_offer_signatures(result)
            if sig_error:
                result["signature_error"] = sig_error
                result["success"] = False
                # Keep session/message but the UI will surface the error and refuse to render offers.
            self._send_json(200, result)
            return

        if path == "/api/confirm":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body)
            except Exception:
                self._send_json(400, {"error": "invalid_json"})
                return

            query = data.get("query", "").strip()
            if not query:
                self._send_json(400, {"error": "missing_query"})
                return

            settings = data.get("settings") or {}
            daily_cap_rm = settings.get("dailyCapRM", 0) or 0
            budget_cents = int(daily_cap_rm * 100) if daily_cap_rm > 0 else None
            merchant_id = settings.get("preferredSeller", "") or ""
            if merchant_id == "any":
                merchant_id = ""
            quantity = data.get("quantity", 1) or 1

            # Idempotency: if the caller sent an Idempotency-Key header (or
            # 'idempotency_key' in the body) and we've already processed it
            # within the last IDEMPOTENCY_TTL_SECONDS, return the cached
            # response without re-charging.
            idem_key = self.headers.get("Idempotency-Key", "").strip() \
                       or str(data.get("idempotency_key", "")).strip()
            cached = _idempotency_lookup(idem_key)
            if cached is not None:
                log.info("/api/confirm idempotent replay key=%s", idem_key[:8])
                self._send_json(200, cached)
                return

            # Session management for confirm flow
            sid = data.get("session_id", "")
            if not sid or not _get_session(sid):
                sid = _create_session()
            conv_history = _extract_conversation_history(sid)
            _add_message_to_session(sid, "user", query + " [confirmed]")

            # Confirmed call: actually charge the card.
            result = execute_bridge(query, budget_cents=budget_cents, merchant_id=merchant_id, quantity=quantity, confirmed=True, conversation_history=conv_history)
            if result.get("success"):
                _record_order(result)
                _add_message_to_session(sid, "assistant", result.get("message", ""))
                # Link order to session
                order_id = None
                for tc in result.get("trace", {}).get("tool_calls", []):
                    summary = tc.get("result_summary", {})
                    if isinstance(summary, dict) and summary.get("order_id"):
                        order_id = summary["order_id"]
                        break
                if not order_id:
                    order_id = result.get("order_id")
                if order_id:
                    _add_order_to_session(sid, order_id)
            result["session_id"] = sid
            if idem_key:
                _idempotency_store(idem_key, result)
            self._send_json(200, result)
            return

        if path == "/api/cancel_order":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body)
            except Exception:
                self._send_json(400, {"error": "invalid_json"})
                return
            order_id = data.get("order_id", "").strip()
            if not order_id:
                self._send_json(400, {"error": "missing_order_id"})
                return
            # Try cancelling at both merchants (order belongs to one of them)
            result = None
            for port in [8081, 8082]:
                r = _run_in_merchant_sandbox(
                    f"curl -s -X POST --max-time 10 http://{MERCHANT_SANDBOX_IP}:{port}/acp/orders/{order_id}/cancel"
                )
                try:
                    parsed = json.loads(r) if isinstance(r, str) else r
                except Exception:
                    parsed = {"raw": r}
                if isinstance(parsed, dict) and "order_id" in parsed:
                    result = parsed
                    break
                if isinstance(parsed, dict) and parsed.get("error") == "cannot_cancel":
                    result = parsed
                    break
            if result:
                self._send_json(200, result)
            else:
                self._send_json(404, {"error": "order_not_found", "detail": "Order not found at any merchant"})
            return

        if path == "/api/scenario":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body)
            except Exception:
                self._send_json(400, {"error": "invalid_json"})
                return
            sid = data.get("session_id", "")
            if not sid or not _get_session(sid):
                sid = _create_session()
            result = _run_scenario(data.get("scenario", ""), sid)
            result["session_id"] = sid
            self._send_json(200, result)
            return

        if path == "/api/intent":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body)
            except Exception:
                self._send_json(400, {"error": "invalid_json"})
                return
            query = data.get("query", "").strip()
            if not query:
                self._send_json(400, {"error": "missing_query"})
                return
            sid = data.get("session_id", "")
            if not sid or not _get_session(sid):
                sid = _create_session()
            _add_message_to_session(sid, "user", query)
            result = _parse_intent(query, sid)
            result["session_id"] = sid
            self._send_json(200, result)
            return

        if path == "/api/confirm_cart":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body)
            except Exception:
                self._send_json(400, {"error": "invalid_json"})
                return
            sid = data.get("session_id", "")
            if not sid or not _get_session(sid):
                sid = _create_session()
            cart = data.get("cart", [])
            if not cart or not isinstance(cart, list):
                self._send_json(400, {"error": "missing_cart", "success": False})
                return
            result = _confirm_cart(cart, sid)
            result["session_id"] = sid
            self._send_json(200, result)
            return

        self._send_json(404, {"error": "not_found", "path": path})

    def do_PATCH(self):
        """PATCH /api/sessions/<sid> — update session title / status / tags."""
        parsed = urlparse(self.path)
        path = parsed.path
        if not path.startswith("/api/sessions/"):
            self._send_json(404, {"error": "not_found", "path": path})
            return
        parts = path.split("/")
        sid = parts[3] if len(parts) >= 4 else ""
        if not sid:
            self._send_json(400, {"error": "missing_session_id"})
            return
        length = int(self.headers.get("Content-Length", 0))
        try:
            body = self.rfile.read(length).decode("utf-8") if length else "{}"
            data = json.loads(body) if body else {}
        except Exception:
            self._send_json(400, {"error": "invalid_json"})
            return

        title = data.get("title")
        if title is not None and not isinstance(title, str):
            title = str(title)
        status = data.get("status")
        if status is not None and status not in ("open", "resolved", "escalated", ""):
            self._send_json(400, {"error": "invalid_status", "got": status})
            return
        tags = data.get("tags")
        if tags is not None and not isinstance(tags, list):
            self._send_json(400, {"error": "invalid_tags"})
            return

        sess, _msgs = _db_get_session(sid)
        if not sess:
            self._send_json(404, {"error": "session_not_found", "id": sid})
            return

        metadata_patch = {}
        if status is not None:
            metadata_patch["status"] = status
        if tags is not None:
            # Keep only string tags
            metadata_patch["tags"] = [str(t) for t in tags if isinstance(t, (str, int, float))]

        ok = _db_update_session_metadata(
            sid,
            title=title,
            metadata_patch=metadata_patch if metadata_patch else None,
        )
        if not ok:
            self._send_json(500, {"error": "db_update_failed"})
            return
        # Mirror in-memory cache
        cached = SESSIONS.get(sid)
        if cached:
            if title is not None:
                cached["title"] = title
            md = cached.get("metadata") or {}
            md.update(metadata_patch)
            cached["metadata"] = md
            cached["updated_at"] = time.time()
        sess["metadata"] = {**(sess.get("metadata") or {}), **metadata_patch}
        if title is not None:
            sess["title"] = title
        self._send_json(200, {"ok": True, "session": sess})

    def do_DELETE(self):
        """DELETE /api/sessions/<sid> — hard delete session + its messages."""
        parsed = urlparse(self.path)
        path = parsed.path
        if not path.startswith("/api/sessions/"):
            self._send_json(404, {"error": "not_found", "path": path})
            return
        sid = path.split("/")[3] if len(path.split("/")) >= 4 else ""
        if not sid:
            self._send_json(400, {"error": "missing_session_id"})
            return
        ok = _db_delete_session(sid)
        SESSIONS.pop(sid, None)
        if not ok:
            # The DB row may have already been gone — still return success if not in cache
            self._send_json(200, {"ok": True, "id": sid, "note": "db_row_absent"})
            return
        self._send_json(200, {"ok": True, "id": sid})

    def _merchant_health(self):
        return {
            "registry": _run_in_merchant_sandbox(f"curl -s --max-time 5 http://{MERCHANT_SANDBOX_IP}:8090/health"),
            "bob": _run_in_merchant_sandbox(f"curl -s --max-time 5 http://{MERCHANT_SANDBOX_IP}:8081/health"),
            "alice": _run_in_merchant_sandbox(f"curl -s --max-time 5 http://{MERCHANT_SANDBOX_IP}:8082/health"),
        }

    def _serve_audit(self, order_id):
        """Locate the audit markdown for the given order in the buyer sandbox
        and return it as JSON {"audit": "..."}. Audit filenames are `audit_<ts>.md`
        (no order id in the filename) so we list /tmp/audit_*.md, read each
        file, and match by the order id appearing in the body.
        """
        # First, in-memory short-circuit for orders placed this session.
        for entry in reversed(ORDER_HISTORY):
            if entry.get("order_id") == order_id and entry.get("audit_preview"):
                self._send_json(200, {"audit": entry["audit_preview"]})
                return

        listing = _run_in_buyer_sandbox("ls -1 /tmp/audit_*.md 2>/dev/null | head -50")
        if not listing or (isinstance(listing, dict) and listing.get("error")):
            self._send_json(404, {"error": "no_audits_found", "detail": listing})
            return
        files = [ln.strip() for ln in listing.splitlines() if ln.strip().endswith(".md")]
        for fp in reversed(files):  # newest first
            content = _run_in_buyer_sandbox(f"cat {fp}")
            if isinstance(content, dict) and content.get("error"):
                continue
            if isinstance(content, str) and order_id in content:
                self._send_json(200, {"audit": content})
                return
        self._send_json(404, {"error": "audit_not_found_for_order", "order_id": order_id})

    def _serve_dashboard(self):
        html = self._dashboard_html()
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        self.end_headers()
        self.wfile.write(body)

    def _dashboard_html(self):
        # Template uses client-side fetch for live data; no placeholders to fill here.
        return DASHBOARD_TEMPLATE

    def log_message(self, format, *args):
        print(f"[buyer-dashboard] {args[0]}")


class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


DASHBOARD_TEMPLATE = r'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>NemoClaw ACP Exchange — Buyer Portal</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Anton&family=Playfair+Display:ital,wght@0,400;0,500;0,600;0,700;1,400;1,500;1,600;1,700&family=Inter:wght@300;400;500;600;700&family=IBM+Plex+Mono:wght@400;500&display=swap" rel="stylesheet">
<style>
:root {
  --bg-deep: #08111F;
  --bg-surface: #0D1B2E;
  --bg-card: #10233A;
  --bg-card-sub: #0B1728;
  --border: #243D63;
  --border-soft: #1A2C4A;
  --text: #EAF1FF;
  --text-dim: #9FB0C8;
  --text-muted: #6F829D;
  --green: #76B900;
  --green-soft: #9FD356;
  --red: #E85A5A;
  --serif: 'Playfair Display', 'Times New Roman', serif;
  --sans: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', system-ui, sans-serif;
  --mono: 'IBM Plex Mono', 'JetBrains Mono', monospace;
  --display: 'Anton', 'Inter', sans-serif;
}
* { box-sizing: border-box; margin: 0; padding: 0; }
html, body { height: 100vh; overflow: hidden; }
body::before {
  content: '';
  position: fixed;
  inset: 0;
  z-index: -1;
  pointer-events: none;
  background:
    radial-gradient(ellipse at 18% 22%, rgba(118, 185, 0, 0.14) 0%, transparent 40%),
    radial-gradient(ellipse at 82% 78%, rgba(64, 128, 128, 0.16) 0%, transparent 40%),
    radial-gradient(ellipse at 50% 40%, rgba(118, 185, 0, 0.06) 0%, transparent 50%),
    linear-gradient(180deg, rgba(8,17,31,0) 0%, rgba(8,17,31,0.5) 100%);
  opacity: 0.7;
}
body { font-family: var(--sans); background: var(--bg-deep); color: var(--text); font-size: 14px; font-weight: 400; -webkit-font-smoothing: antialiased; }

/* Dark Veil background - very subtle, low opacity */

@keyframes veilShift {
  0% { filter: hue-rotate(0deg); transform: scale(1); }
  100% { filter: hue-rotate(15deg); transform: scale(1.05); }
}

/* Shiny text animation for brand highlights */


/* === Layout === */
.layout { display: grid; grid-template-columns: 260px 1fr; height: 100vh; }

/* === Left Sidebar === */
.sidebar-left { background: rgba(10, 20, 34, 0.55); border-right: 1px solid var(--border-soft); display: flex; flex-direction: column; overflow-y: auto; }
.sb-brand { padding: 24px 20px 20px; text-align: center; border-bottom: 1px solid var(--border-soft); }
.sb-logo-img { width: 88px; height: 88px; margin: 0 auto 14px; display: block; border-radius: 3px; object-fit: cover; }
.sb-title { font-family: var(--serif); font-size: 19px; font-weight: 600; letter-spacing: 3.5px; color: var(--text); }
.sb-title .green { color: var(--green); }
.sb-subtitle { font-size: 9px; letter-spacing: 3.5px; color: var(--text-muted); margin-top: 5px; font-weight: 500; }

.sb-section { padding: 18px 0 4px 20px; font-size: 9px; text-transform: uppercase; letter-spacing: 2px; color: var(--text-muted); font-weight: 600; }
.sb-nav-item { padding: 9px 20px; font-size: 13px; color: var(--text-dim); cursor: pointer; display: flex; align-items: center; gap: 12px; border-left: 2px solid transparent; transition: color 0.15s; }
.sb-nav-item:hover { color: var(--text); }
.sb-nav-item.active { color: var(--green); border-left-color: var(--green); }
.sb-recent-sessions { padding: 0 12px 12px; }
.sb-session-item { display: flex; align-items: center; gap: 10px; padding: 8px 10px; border-radius: 3px; cursor: pointer; color: var(--text-dim); font-size: 12px; transition: background .12s; }
.sb-session-item:hover { background: rgba(118,185,0,0.08); color: var(--text); }
.sb-session-item svg { width: 16px; height: 16px; flex-shrink: 0; }
.sb-session-title { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.sb-nav-item svg { width: 16px; height: 16px; opacity: 0.6; flex-shrink: 0; }
.sb-nav-item.active svg { opacity: 1; color: var(--green); }

.sb-env { margin-top: auto; padding: 18px 20px; border-top: 1px solid var(--border-soft); font-size: 11px; color: var(--text-muted); }
.env-row { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }
.env-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--green); box-shadow: 0 0 6px rgba(118,185,0,0.4); }
.sb-session-title { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.sb-session-item.active { background: rgba(118, 185, 0, 0.14); color: var(--green); border-left: 2px solid var(--green); }
.sb-recent-activity { padding: 0 12px 12px; }
.sb-activity-item { display: flex; align-items: center; gap: 10px; padding: 8px 10px; border-radius: 2px; cursor: pointer; color: var(--text-dim); font-size: 12px; transition: background .12s; }
.sb-activity-item:hover { background: rgba(118,185,0,0.08); color: var(--text); }
.sb-activity-item.new { position: relative; }
.sb-activity-item.new::before { content: ''; position: absolute; left: 2px; top: 50%; transform: translateY(-50%); width: 6px; height: 6px; border-radius: 50%; background: var(--green); box-shadow: 0 0 6px rgba(118,185,0,0.5); }
.sb-activity-item svg { width: 16px; height: 16px; flex-shrink: 0; }
.sb-activity-title { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.sb-activity-meta { font-size: 10px; color: var(--text-muted); }
.sb-activity-empty { padding: 8px 10px; font-size: 12px; color: var(--text-muted); }
.sb-version { margin-top: 10px; font-size: 10px; color: var(--text-muted); opacity: 0.7; line-height: 1.5; }

/* === Center === */
.center { display: flex; flex-direction: column; overflow: hidden; background: transparent; }
.center-header { padding: 24px 40px 8px; display: flex; justify-content: space-between; align-items: flex-start; }
.center-title { font-family: var(--serif); font-size: 34px; font-weight: 500; letter-spacing: 0.2px; line-height: 1.2; }
.center-title .green { color: var(--green); font-style: normal; }
.center-title em { font-family: 'Times New Roman', Times, serif; font-style: normal; color: var(--text); font-weight: 700; letter-spacing: 0.5px; }
.center-sub { font-size: 13px; color: var(--text-dim); margin-top: 10px; line-height: 1.5; max-width: 560px; }
.center-top-right { display: flex; align-items: center; gap: 8px; }
.btn-icon { width: 36px; height: 36px; background: transparent; border: 1px solid var(--border); color: var(--text-dim); border-radius: 3px; display: flex; align-items: center; justify-content: center; cursor: pointer; }
.btn-icon:hover { color: var(--text); border-color: var(--text-dim); }
.btn-buyer-toggle { display: flex; align-items: center; gap: 8px; background: transparent; border: 1px solid var(--border); color: var(--text); padding: 0 12px 0 6px; height: 36px; border-radius: 3px; font-size: 12px; font-weight: 500; cursor: pointer; }
.btn-buyer-toggle:hover { border-color: var(--text-dim); }
.buyer-badge { width: 24px; height: 24px; border-radius: 50%; background: var(--green); color: var(--bg-deep); display: flex; align-items: center; justify-content: center; font-weight: 700; font-size: 12px; }

/* === Cart review panel === */
.cart-panel { background: rgba(11, 21, 35, 0.82); border: 1px solid rgba(118, 185, 0, 0.28); border-radius: 3px; padding: 18px; margin: 16px auto; max-width: 520px; box-shadow: 0 8px 32px rgba(0, 0, 0, 0.35); backdrop-filter: blur(6px); }
.cart-header { display: flex; align-items: flex-end; justify-content: space-between; margin-bottom: 16px; }
.cart-title { font-size: 15px; font-weight: 600; color: var(--text); display: flex; align-items: center; gap: 8px; }
.cart-title::before { content: ''; display: inline-block; width: 8px; height: 8px; border-radius: 50%; background: var(--green); box-shadow: 0 0 8px rgba(118, 185, 0, 0.5); }
.cart-hint { font-size: 11px; color: var(--text-muted); }
.cart-item { display: flex; align-items: center; gap: 12px; padding: 12px 0; border-bottom: 1px solid rgba(255, 255, 255, 0.06); }
.cart-item:last-child { border-bottom: none; }
.cart-item-info { flex: 1; min-width: 0; }
.cart-item-name { font-size: 14px; font-weight: 500; color: var(--text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.cart-item-meta { font-size: 12px; color: var(--text-muted); margin-top: 3px; }
.cart-qty-controls { display: flex; align-items: center; gap: 6px; background: rgba(255, 255, 255, 0.04); border-radius: 20px; padding: 3px; }
.cart-qty-btn { width: 26px; height: 26px; border-radius: 50%; border: 1px solid transparent; background: rgba(255, 255, 255, 0.08); color: var(--text); font-size: 16px; line-height: 1; cursor: pointer; display: flex; align-items: center; justify-content: center; transition: all .12s; }
.cart-qty-btn:hover { border-color: var(--green); color: var(--green); background: rgba(118, 185, 0, 0.12); }
.cart-qty-value { min-width: 24px; text-align: center; font-size: 13px; font-weight: 600; }
.cart-item-line { font-size: 14px; font-weight: 600; color: var(--green-soft); min-width: 70px; text-align: right; }
.cart-total { display: flex; justify-content: space-between; margin-top: 16px; padding-top: 16px; border-top: 1px solid rgba(118, 185, 0, 0.2); font-size: 16px; font-weight: 700; }
.cart-total span:first-child { color: var(--text); }
.cart-total span:last-child { color: var(--green); font-size: 18px; }
.cart-actions { margin-top: 18px; display: flex; gap: 10px; }
.cart-checkout-btn { flex: 1; background: linear-gradient(90deg, #76b900 0%, #9adb00 100%); color: var(--bg-deep); border: none; border-radius: 3px; padding: 12px 16px; font-size: 14px; font-weight: 700; cursor: pointer; display: flex; align-items: center; justify-content: center; gap: 8px; transition: all .15s; box-shadow: 0 4px 16px rgba(118, 185, 0, 0.3); }
.cart-checkout-btn:hover { transform: translateY(-1px); box-shadow: 0 6px 20px rgba(118, 185, 0, 0.4); }
.cart-cancel-btn { background: transparent; border: 1px solid var(--border); color: var(--text-dim); border-radius: 3px; padding: 12px 16px; font-size: 13px; font-weight: 600; cursor: pointer; transition: all .12s; }
.cart-cancel-btn:hover { border-color: var(--text-dim); color: var(--text); }

/* === Confirmation success card === */
.confirm-card { background: rgba(118,185,0,0.06); border: 1px solid rgba(118,185,0,0.25); border-radius: 3px; padding: 18px; margin-bottom: 4px; box-shadow: 0 8px 32px rgba(0, 0, 0, 0.25); }
.confirm-header { display: flex; align-items: center; gap: 10px; margin-bottom: 14px; }
.confirm-icon { width: 28px; height: 28px; border-radius: 50%; background: var(--green); color: var(--bg-deep); display: flex; align-items: center; justify-content: center; font-size: 16px; font-weight: 700; flex-shrink: 0; }
.confirm-info { flex: 1; min-width: 0; }
.confirm-title { font-size: 14px; font-weight: 600; color: var(--text); }
.confirm-subtitle { font-size: 11px; color: var(--text-muted); font-family: var(--mono); margin-top: 2px; }
.confirm-total { font-size: 18px; font-weight: 700; color: var(--green-soft); }
.confirm-order-id { font-size: 10px; font-family: var(--mono); color: var(--text-muted); margin-bottom: 12px; }
.confirm-items { border-top: 1px solid var(--border-soft); padding-top: 12px; }
.confirm-item { display: flex; justify-content: space-between; font-size: 12px; padding: 4px 0; }
.confirm-item-total { color: var(--text-muted); font-family: var(--mono); min-width: 60px; text-align: right; }

.chat-input { display: flex; gap: 10px; padding: 16px 22px; border-top: 1px solid var(--border-soft); background: var(--bg-surface); border-radius: 0 0 3px 3px; }
.chat-input input { flex: 1; background: var(--bg-deep); border: 1px solid var(--border); border-radius: 3px; padding: 12px 16px; color: var(--text); font-size: 14px; font-family: var(--sans); outline: none; }
.chat-input input:focus { border-color: var(--text-dim); }
.chat-input input::placeholder { color: var(--text-muted); }
.chat-input button { background: var(--green); border: none; width: 44px; height: 44px; border-radius: 3px; cursor: pointer; display: flex; align-items: center; justify-content: center; color: var(--bg-deep); flex-shrink: 0; }

/* === Conversation (the hero) === */
.conversation { margin: 16px 40px 16px; background: rgba(13, 23, 38, 0.65); border: 1px solid var(--border-soft); border-radius: 3px; display: flex; flex-direction: column; height: calc(100vh - 110px); box-shadow: 0 0 80px rgba(0, 0, 0, 0.4); }
.conversation-header { padding: 14px 22px; border-bottom: 1px solid var(--border-soft); display: flex; justify-content: space-between; align-items: center; }
.conversation-header-left { display: flex; align-items: center; gap: 10px; }
.conversation-header-right { display: flex; align-items: center; gap: 14px; }
.conversation-header-title { font-size: 13px; font-weight: 500; color: var(--text); }
.conversation-status { display: flex; align-items: center; gap: 6px; font-size: 11px; color: var(--text-dim); }
.conversation-status .dot { width: 7px; height: 7px; border-radius: 50%; background: var(--green); box-shadow: 0 0 6px rgba(118,185,0,0.4); }
.btn-expand-chat { background: transparent; border: 1px solid var(--border); color: var(--text-dim); width: 30px; height: 30px; border-radius: 3px; cursor: pointer; display: inline-flex; align-items: center; justify-content: center; transition: all .15s ease; }
.btn-expand-chat:hover { color: var(--green-soft); border-color: var(--green-soft); background: rgba(118,185,0,0.06); }
.btn-expand-chat.active { color: var(--green); border-color: var(--green); background: rgba(118,185,0,0.10); }
.btn-expand-chat svg { display: block; }

#chat { flex: 1; overflow-y: auto; padding: 22px; min-height: 200px; display: flex; flex-direction: column; }
#chat .welcome-message { flex: 1; display: flex; align-items: center; justify-content: center; margin-bottom: 0; }
#chat .welcome-message .msg-bubble { max-width: 560px; }
.msg { display: flex; gap: 12px; margin-bottom: 18px; align-items: flex-start; }
.msg-user { flex-direction: row-reverse; }
.msg-avatar { width: 32px; height: 32px; border-radius: 50%; background: var(--bg-card-sub); border: 1px solid var(--border); display: flex; align-items: center; justify-content: center; flex-shrink: 0; color: var(--text-dim); }
.msg-avatar svg { width: 16px; height: 16px; }
.msg-bubble { max-width: 75%; }
.msg-user .msg-bubble { background: var(--bg-card-sub); border: 1px solid var(--border); border-radius: 3px 6px 1px 6px; padding: 12px 16px; }
.msg-agent .msg-bubble { background: transparent; padding: 0; }
.msg-meta { font-size: 11px; color: var(--text-muted); margin-bottom: 6px; display: flex; align-items: center; gap: 8px; }
.msg-meta .name { color: var(--text); font-weight: 500; }
.msg-meta .time { color: var(--text-muted); }
.msg-meta .checks { color: var(--text-muted); }
.msg-content { font-size: 13.5px; color: var(--text); line-height: 1.6; }
.msg-content b { color: var(--text); font-weight: 600; }
.msg-content code { background: var(--bg-deep); padding: 2px 6px; border-radius: 3px; font-family: var(--mono); font-size: 12px; color: var(--green-soft); border: 1px solid var(--border); }
.msg-content ul { list-style: none; margin: 8px 0 8px 0; padding: 0; }
.msg-content li { display: flex; justify-content: space-between; padding: 6px 0; border-bottom: 1px solid var(--border-soft); font-size: 13px; }
.msg-content li:last-child { border-bottom: none; }
.msg-content li b { color: var(--text); font-weight: 500; }
.msg-content li span:last-child { color: var(--text); font-family: var(--mono); font-size: 12px; }
.msg-content .confidence { background: var(--bg-deep); color: var(--green-soft); padding: 1px 8px; border-radius: 3px; font-family: var(--mono); font-size: 11px; }
.msg-reactions { display: flex; gap: 4px; margin-top: 10px; opacity: 0.5; }
.msg-reactions button { background: transparent; border: 1px solid var(--border); color: var(--text-dim); padding: 3px 6px; border-radius: 3px; cursor: pointer; }
.msg-reactions button:hover { color: var(--text); border-color: var(--text-dim); }

.confirm-actions { margin-top: 12px; }
.btn-view-order { background: var(--bg-deep); border: 1px solid var(--border); color: var(--text); padding: 8px 14px; border-radius: 3px; cursor: pointer; font-size: 12px; font-weight: 500; transition: all .12s; }
.btn-view-order:hover { border-color: var(--green); color: var(--green); }

.order-detail-items { margin: 16px 0; }
.order-items-table { width: 100%; border-collapse: collapse; font-size: 12px; }
.order-items-table th { text-align: left; padding: 8px 10px; background: var(--bg-card); color: var(--text-dim); font-weight: 600; text-transform: uppercase; font-size: 10px; letter-spacing: 0.5px; }
.order-items-table td { padding: 8px 10px; border-bottom: 1px solid var(--border-soft); color: var(--text); }
.order-items-table tr:last-child td { border-bottom: none; }

/* === Markdown rendering (md()) inside chat messages === */
.msg-content .md { color: var(--text); }
.msg-content .md p { margin: 0 0 10px 0; }
.msg-content .md p:last-child { margin-bottom: 0; }
.msg-content .md strong { color: var(--text); font-weight: 600; }
.msg-content .md em { color: var(--text-dim); font-style: italic; }
.msg-content .md a { color: var(--green-soft); text-decoration: none; border-bottom: 1px dotted var(--green-soft); }
.msg-content .md a:hover { color: var(--green-bright); border-bottom-color: var(--green-bright); }
.msg-content .md h1, .msg-content .md h2, .msg-content .md h3, .msg-content .md h4 { color: var(--text); font-weight: 600; margin: 14px 0 8px 0; line-height: 1.3; }
.msg-content .md h1 { font-size: 18px; letter-spacing: 0.3px; }
.msg-content .md h2 { font-size: 16px; letter-spacing: 0.3px; }
.msg-content .md h3 { font-size: 14px; color: var(--text-dim); text-transform: uppercase; letter-spacing: 1px; }
.msg-content .md h4 { font-size: 13px; color: var(--text-dim); }
.msg-content .md h1:first-child, .msg-content .md h2:first-child, .msg-content .md h3:first-child, .msg-content .md h4:first-child { margin-top: 0; }
.msg-content .md ul, .msg-content .md ol { margin: 6px 0 10px 0; padding-left: 22px; }
.msg-content .md ul { list-style: disc; }
.msg-content .md ol { list-style: decimal; }
.msg-content .md li { display: list-item; padding: 2px 0; border-bottom: none; font-size: 13.5px; line-height: 1.5; }
.msg-content .md li::marker { color: var(--green-soft); }
.msg-content .md blockquote { margin: 8px 0; padding: 8px 14px; border-left: 3px solid var(--green-soft); background: rgba(118,185,0,0.06); color: var(--text-dim); font-style: italic; border-radius: 0 4px 4px 0; }
.msg-content .md hr { border: none; border-top: 1px solid var(--border-soft); margin: 14px 0; }
.msg-content .md pre { background: var(--bg-deep); border: 1px solid var(--border-soft); border-radius: 3px; padding: 12px 14px; margin: 8px 0; overflow-x: auto; }
.msg-content .md pre code { background: none; padding: 0; border: none; color: var(--text-dim); font-size: 12px; }
.msg-content .md table { border-collapse: collapse; margin: 8px 0; width: 100%; font-size: 12.5px; background: var(--bg-deep); border: 1px solid var(--border-soft); border-radius: 3px; overflow: hidden; }
.msg-content .md tbody tr { cursor: pointer; transition: background 0.15s ease; }
.msg-content .md tbody tr:hover { background: rgba(118,185,0,0.08); }
.msg-content .md th, .msg-content .md td { padding: 8px 12px; text-align: left; border-bottom: 1px solid var(--border-soft); }
.msg-content .md th { background: var(--bg-card); color: var(--text-dim); font-weight: 600; text-transform: uppercase; font-size: 10px; letter-spacing: 1px; }
.msg-content .md td { color: var(--text); }
.msg-content .md tr:last-child td { border-bottom: none; }
.msg-content .md code { background: var(--bg-deep); padding: 1px 6px; border-radius: 3px; font-family: var(--mono); font-size: 12px; color: var(--green-soft); border: 1px solid var(--border-soft); }


.chat-input input::placeholder { color: var(--text-muted); }
.chat-input button { background: var(--green); border: none; width: 44px; height: 44px; border-radius: 3px; cursor: pointer; display: flex; align-items: center; justify-content: center; color: var(--bg-deep); flex-shrink: 0; }
.chat-input button:hover { background: var(--green-soft); }
.chat-input button:disabled { background: var(--border); cursor: not-allowed; }
.chat-input button svg { width: 16px; height: 16px; }

.spinner { display: inline-block; width: 12px; height: 12px; border: 2px solid var(--border); border-top-color: var(--green); border-radius: 50%; animation: spin 0.8s linear infinite; margin-left: 6px; vertical-align: middle; }
@keyframes spin { to { transform: rotate(360deg); } }

/* === Lower cards (Intent + Best Offer) === */
.lower-cards { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; padding: 16px 40px 0; }
.card { background: var(--bg-card); border: 1px solid var(--border-soft); border-radius: 3px; padding: 18px 20px; position: relative; }
.card-best { border-color: rgba(118,185,0,0.25); box-shadow: 0 0 0 1px rgba(118,185,0,0.05); }
.card-header { display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 14px; gap: 12px; }
.card-header-left { display: flex; align-items: center; gap: 10px; min-width: 0; }
.card-icon { width: 30px; height: 30px; border-radius: 3px; background: var(--bg-deep); border: 1px solid var(--border); display: flex; align-items: center; justify-content: center; color: var(--text-dim); flex-shrink: 0; }
.card-icon-accent { background: rgba(118,185,0,0.10); border-color: rgba(118,185,0,0.30); color: var(--green-soft); }
.card-title { font-size: 11px; text-transform: uppercase; letter-spacing: 1.5px; color: var(--text-muted); font-weight: 600; line-height: 1.2; }
.card-sub { font-size: 11px; color: var(--text-muted); margin-top: 3px; line-height: 1.3; max-width: 260px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.card-best .card-sub { color: var(--text-dim); }
.card-badge { font-size: 9px; text-transform: uppercase; letter-spacing: 1px; color: var(--green-soft); font-weight: 600; display: flex; align-items: center; gap: 4px; flex-shrink: 0; }
.card-badge .check { width: 12px; height: 12px; border-radius: 50%; background: var(--green-soft); color: var(--bg-deep); display: inline-flex; align-items: center; justify-content: center; font-size: 8px; }

.kv { display: flex; flex-direction: column; }
.kv-row { display: flex; align-items: center; padding: 8px 0; border-bottom: 1px solid var(--border-soft); gap: 10px; }
.kv-row:last-child { border-bottom: none; }
.kv-key { font-size: 11px; text-transform: uppercase; letter-spacing: 0.5px; color: var(--text-muted); font-weight: 500; flex: 0 0 auto; min-width: 78px; }
.kv-val { font-size: 13px; color: var(--text); font-family: var(--mono); font-weight: 500; flex: 1; text-align: right; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.kv-val.green { color: var(--green-soft); }
.kv-val .pill { background: var(--green-soft); color: var(--bg-deep); padding: 2px 8px; border-radius: 3px; font-family: var(--sans); font-size: 10px; font-weight: 700; letter-spacing: 0.5px; }

/* Icon variant */
.kv-icons .kv-row { padding: 9px 0; }
.kv-icon { display: inline-flex; align-items: center; justify-content: center; width: 22px; height: 22px; border-radius: 3px; background: var(--bg-deep); border: 1px solid var(--border-soft); color: var(--text-dim); flex-shrink: 0; }
.kv-row.has-value .kv-icon { color: var(--green-soft); border-color: rgba(118,185,0,0.20); background: rgba(118,185,0,0.06); }
.kv-row.has-value .kv-key { color: var(--text-dim); }
.kv-empty { color: var(--text-muted); font-style: italic; opacity: 0.6; }

.offer-actions { display: flex; flex-direction: column; gap: 8px; margin-top: 14px; }
.btn-accept { background: var(--green); color: var(--bg-deep); border: none; padding: 10px 16px; border-radius: 3px; font-weight: 600; font-size: 13px; cursor: pointer; font-family: var(--sans); }
.btn-accept:hover { background: var(--green-soft); }
.btn-secondary { background: transparent; color: var(--text-dim); border: 1px solid var(--border); padding: 9px 16px; border-radius: 3px; font-size: 12px; cursor: pointer; font-family: var(--sans); }
.btn-secondary:hover { color: var(--text); border-color: var(--text-dim); }

.best-offer-layout { display: grid; grid-template-columns: 1fr 124px; gap: 16px; align-items: stretch; }
.offer-meta-actions { display: flex; flex-direction: column; gap: 6px; justify-content: center; }
.offer-meta-actions .btn-accept { padding: 11px 12px; font-size: 12px; }
.offer-meta-actions .btn-secondary { padding: 9px 12px; font-size: 11px; }

/* === Route status (quiet stepper) === */
.route { margin: 16px 40px 0; background: var(--bg-card-sub); border: 1px solid var(--border-soft); border-radius: 3px; padding: 18px 22px; }
.route-header { font-size: 11px; text-transform: uppercase; letter-spacing: 1.5px; color: var(--text-muted); font-weight: 600; margin-bottom: 16px; }
.route-steps { display: flex; justify-content: space-between; align-items: center; position: relative; padding: 0 20px; }
.route-line { position: absolute; top: 9px; left: 50px; right: 50px; height: 1px; background: var(--border); z-index: 0; }
.route-line-active { position: absolute; top: 9px; left: 50px; height: 1px; background: var(--green); z-index: 1; width: 0%; transition: width 0.4s ease; }
.route-step { display: flex; flex-direction: column; align-items: center; z-index: 2; position: relative; }
.route-dot { width: 18px; height: 18px; border-radius: 50%; background: var(--bg-deep); border: 1px solid var(--border); display: flex; align-items: center; justify-content: center; color: var(--text-muted); margin-bottom: 6px; }
.route-dot.active { background: var(--green); border-color: var(--green); color: var(--bg-deep); }
.route-dot.current { background: var(--bg-deep); border-color: var(--green); }
.route-dot.current::after { content: ''; width: 6px; height: 6px; border-radius: 50%; background: var(--green); }
.route-step-label { font-size: 10px; color: var(--text-muted); text-transform: uppercase; letter-spacing: 0.5px; font-weight: 500; }
.route-step-label.active { color: var(--text); }
.route-step-time { font-size: 9px; color: var(--text-muted); font-family: var(--mono); margin-top: 2px; }

/* === Order Book (P2) === */
.orderbook { margin: 16px 40px 0; }
.orderbook-header { display: flex; align-items: baseline; justify-content: space-between; margin-bottom: 10px; padding: 0 4px; }
.orderbook-title { font-size: 11px; text-transform: uppercase; letter-spacing: 1.5px; color: var(--text-muted); font-weight: 600; }
.orderbook-count { font-size: 10px; color: var(--text-muted); font-family: var(--mono); }
.orderbook-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); gap: 10px; }
.orderbook-empty { font-size: 11px; color: var(--text-muted); padding: 18px 4px; font-style: italic; }
.order-card { background: var(--bg-card); border: 1px solid var(--border-soft); border-radius: 3px; padding: 12px 14px; cursor: pointer; transition: border-color .15s ease, transform .15s ease; }
.order-card:hover { border-color: var(--green-soft); transform: translateY(-1px); }
.order-card-row1 { display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px; }
.order-card-id { font-family: var(--mono); font-size: 10px; color: var(--text-muted); }
.order-card-status { font-size: 9px; padding: 2px 6px; border-radius: 3px; text-transform: uppercase; letter-spacing: 0.5px; font-weight: 600; }
.order-card-status.confirmed { background: rgba(118,185,0,0.12); color: var(--green-soft); }
.order-card-status.pending { background: rgba(159,176,200,0.12); color: var(--text-dim); }
.order-card-status.failed { background: rgba(220,80,80,0.12); color: #FF8A8A; }
.order-card-product { font-size: 13px; color: var(--text); font-weight: 500; margin-bottom: 4px; line-height: 1.3; }
.order-card-meta { display: flex; justify-content: space-between; font-size: 10px; color: var(--text-muted); font-family: var(--mono); }
.order-card-total { color: var(--green-soft); font-weight: 600; }

/* === Order Details Modal (P4) === */
.modal-backdrop { position: fixed; inset: 0; background: rgba(8, 17, 31, 0.7); display: none; align-items: center; justify-content: center; z-index: 1000; padding: 24px; }
.modal-backdrop.open { display: flex; }
.modal { background: var(--bg-surface); border: 1px solid var(--border); border-radius: 3px; width: min(720px, 100%); max-height: 90vh; display: flex; flex-direction: column; box-shadow: 0 30px 80px rgba(0,0,0,0.5); }
.modal-header { display: flex; align-items: center; justify-content: space-between; padding: 16px 22px; border-bottom: 1px solid var(--border-soft); }
.modal-title { font-size: 14px; color: var(--text); font-weight: 600; }
.modal-title code { font-family: var(--mono); font-size: 12px; color: var(--text-dim); font-weight: 500; margin-left: 8px; }
.modal-close { background: none; border: 1px solid var(--border); color: var(--text-dim); width: 28px; height: 28px; border-radius: 3px; cursor: pointer; font-size: 16px; line-height: 1; }
.modal-close:hover { color: var(--text); border-color: var(--text-dim); }
.modal-body { padding: 18px 22px; overflow-y: auto; }
.modal-section { margin-bottom: 18px; }
.modal-section-title { font-size: 10px; text-transform: uppercase; letter-spacing: 1.5px; color: var(--text-muted); font-weight: 600; margin-bottom: 8px; }
.modal-kv { display: grid; grid-template-columns: 140px 1fr; row-gap: 6px; column-gap: 12px; font-size: 12px; }
.modal-kv .k { color: var(--text-muted); }
.modal-kv .v { color: var(--text); font-family: var(--mono); word-break: break-all; }
.modal-kv .v.green { color: var(--green-soft); font-weight: 600; }
.modal-items-table { width: 100%; border-collapse: collapse; font-size: 12px; margin-top: 8px; }
.modal-items-table th { text-align: left; padding: 8px 10px; background: var(--bg-card); color: var(--text-dim); font-weight: 600; text-transform: uppercase; font-size: 10px; letter-spacing: 0.5px; }
.modal-items-table td { padding: 8px 10px; border-bottom: 1px solid var(--border-soft); color: var(--text); }
.modal-items-table tr:last-child td { border-bottom: none; }
.modal-audit { background: var(--bg-deep); border: 1px solid var(--border-soft); border-radius: 3px; padding: 14px; font-family: var(--mono); font-size: 11px; color: var(--text-dim); white-space: pre-wrap; max-height: 320px; overflow-y: auto; line-height: 1.5; }
.modal-audit.empty { color: var(--text-muted); font-style: italic; }

/* === Center body scroll wrapper === */
.center-body { flex: 1; overflow-y: auto; padding-bottom: 24px; }

/* === Expanded chat mode: conversation takes all available space, panels hidden === */
.center.expanded { flex: 1; }
.center.expanded .conversation { max-height: none; flex: 1 1 auto; margin-bottom: 24px; overflow: hidden; display: flex; flex-direction: column; }
.center.expanded .conversation #chat { overflow-y: auto; flex: 1; min-height: 0; }
.center.expanded .center-body { display: none; }

/* === Pay review panel === */
.pay-review { background: var(--bg-deep); border: 1px solid var(--border); border-radius: 3px; padding: 16px 18px; margin: 8px 0; }
.pay-review-title { font-size: 13px; font-weight: 600; color: var(--text); margin-bottom: 12px; }
.pay-review-row { display: flex; justify-content: space-between; padding: 6px 0; font-size: 12px; border-bottom: 1px solid var(--border-soft); }
.pay-review-row span:first-child { color: var(--text-muted); }
.pay-review-row span:last-child { color: var(--text); font-weight: 500; }
.pay-review-total { font-size: 14px; font-weight: 600; border-bottom: none; padding-top: 10px; margin-top: 4px; border-top: 1px solid var(--border); }
.pay-review-total span:last-child { color: var(--green-soft); }
.pay-review-status { font-size: 11px; color: var(--text-muted); margin: 10px 0 14px; }
.btn-pay-now { background: var(--green); color: #08111F; border: none; padding: 10px 24px; border-radius: 3px; cursor: pointer; font-weight: 700; font-size: 13px; margin-right: 8px; transition: opacity .15s; }
.btn-pay-now:hover { opacity: 0.9; }
.btn-cancel-review { background: none; border: 1px solid var(--border); color: var(--text-dim); padding: 10px 16px; border-radius: 3px; cursor: pointer; font-size: 12px; }
.btn-cancel-review:hover { color: var(--text); }

/* === Order success card (after payment) === */
.order-success-card { background: var(--bg-deep); border: 1px solid rgba(118,185,0,0.30); border-radius: 3px; padding: 16px 18px; margin: 8px 0; }
.order-success-title { font-size: 14px; font-weight: 600; color: var(--green-soft); margin-bottom: 12px; }
.order-success-row { display: flex; justify-content: space-between; padding: 6px 0; font-size: 12px; border-bottom: 1px solid var(--border-soft); }
.order-success-row span:first-child { color: var(--text-muted); }
.order-success-row span:last-child { color: var(--text); font-weight: 500; }
.order-success-row .mono { font-family: var(--mono); font-size: 11px; color: var(--green-soft); }
.order-success-row .green { color: var(--green-soft); font-weight: 600; }
.order-success-actions { display: flex; gap: 10px; margin-top: 14px; }
.btn-view-order { background: rgba(118,185,0,0.12); color: var(--green-soft); border: 1px solid rgba(118,185,0,0.30); padding: 9px 16px; border-radius: 3px; cursor: pointer; font-size: 12px; font-weight: 600; }
.btn-view-order:hover { background: rgba(118,185,0,0.18); }

/* === Tool call trace === */
.tool-trace { margin: 8px 0; border: 1px solid var(--border-soft); border-radius: 3px; overflow: hidden; }
.tool-trace-header { background: var(--bg-deep); padding: 8px 12px; font-size: 11px; color: var(--text-muted); cursor: pointer; display: flex; align-items: center; gap: 6px; user-select: none; }
.tool-trace-header:hover { color: var(--text); }
.tool-trace-header .arrow { transition: transform .15s; }
.tool-trace.open .tool-trace-header .arrow { transform: rotate(90deg); }
.tool-trace-body { display: none; padding: 10px 14px; font-size: 11px; }
.tool-trace.open .tool-trace-body { display: block; }
.tool-trace-step { display: flex; align-items: flex-start; gap: 8px; padding: 4px 0; }
.tool-trace-step-num { width: 18px; height: 18px; border-radius: 50%; background: rgba(118,185,0,0.15); color: var(--green-soft); font-size: 10px; font-weight: 600; display: flex; align-items: center; justify-content: center; flex-shrink: 0; margin-top: 1px; }
.tool-trace-step-content { color: var(--text); }
.tool-trace-step-content strong { color: var(--green-soft); }
.tool-trace-step-detail { color: var(--text-muted); font-size: 10px; margin-top: 1px; }

/* === Policy badge === */
.policy-badge { display: inline-flex; align-items: center; gap: 4px; font-size: 10px; padding: 3px 8px; border-radius: 10px; font-weight: 500; margin-top: 4px; }
.policy-badge.allowed { background: rgba(118,185,0,0.12); color: var(--green-soft); border: 1px solid rgba(118,185,0,0.2); }
.policy-badge.denied { background: rgba(255,80,80,0.12); color: #ff6b6b; border: 1px solid rgba(255,80,80,0.2); }

/* === Orders page === */
.orders-page { padding: 24px 40px; }
.orders-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 20px; }
.orders-header h2 { font-size: 18px; font-weight: 600; color: var(--text); margin: 0; }
.orders-toolbar { display: flex; gap: 10px; margin-bottom: 16px; flex-wrap: wrap; }
.orders-search { flex: 1; min-width: 200px; background: var(--bg-deep); border: 1px solid var(--border); color: var(--text); padding: 8px 14px; border-radius: 3px; font-size: 12px; }
.orders-search::placeholder { color: var(--text-muted); }
.orders-filter { background: var(--bg-deep); border: 1px solid var(--border); color: var(--text); padding: 8px 14px; border-radius: 3px; font-size: 12px; cursor: pointer; }
.orders-table { width: 100%; border-collapse: collapse; }
.orders-table th { text-align: left; font-size: 10px; text-transform: uppercase; letter-spacing: 1px; color: var(--text-muted); font-weight: 600; padding: 10px 14px; border-bottom: 1px solid var(--border); }
.orders-table td { padding: 12px 14px; font-size: 12px; color: var(--text); border-bottom: 1px solid var(--border-soft); }
.orders-table tr { cursor: pointer; transition: background .12s; }
.orders-table tbody tr:hover { background: rgba(118,185,0,0.05); }
.orders-table .order-id { font-family: 'IBM Plex Mono', monospace; font-size: 11px; color: var(--green-soft); }
.orders-table .order-status { font-size: 10px; padding: 2px 8px; border-radius: 10px; font-weight: 500; }
.orders-table .order-status.confirmed { background: rgba(118,185,0,0.12); color: var(--green-soft); }
.orders-table .order-status.pending { background: rgba(255,200,0,0.12); color: #ffc800; }
.orders-table .order-status.cancelled { background: rgba(255,80,80,0.12); color: #ff6b6b; }
.orders-empty { text-align: center; padding: 60px 20px; color: var(--text-muted); font-size: 13px; }

/* === Order details page === */
.order-detail-page { padding: 24px 40px; }
.order-detail-back { display: inline-flex; align-items: center; gap: 6px; color: var(--text-muted); font-size: 12px; cursor: pointer; margin-bottom: 16px; }
.order-detail-back:hover { color: var(--text); }
.order-detail-title { font-size: 18px; font-weight: 600; color: var(--text); margin-bottom: 4px; }
.order-detail-id { font-family: 'IBM Plex Mono', monospace; font-size: 12px; color: var(--green-soft); margin-bottom: 20px; }
.order-detail-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; margin-bottom: 20px; }
.order-detail-section { background: var(--bg-card); border: 1px solid var(--border-soft); border-radius: 3px; padding: 16px 18px; }
.order-detail-section-title { font-size: 10px; text-transform: uppercase; letter-spacing: 1.5px; color: var(--text-muted); font-weight: 600; margin-bottom: 12px; }
.order-detail-kv { display: grid; grid-template-columns: 120px 1fr; gap: 6px 12px; font-size: 12px; }
.order-detail-kv .k { color: var(--text-muted); }
.order-detail-kv .v { color: var(--text); font-weight: 500; }
.order-detail-card { background: var(--bg-card); border: 1px solid var(--border-soft); border-radius: 3px; padding: 16px 18px; margin-top: 8px; }
.order-detail-card-title { font-size: 12px; text-transform: uppercase; letter-spacing: 1px; color: var(--text-muted); font-weight: 600; margin-bottom: 10px; }
.order-detail-audit { background: var(--bg-card); border: 1px solid var(--border-soft); border-radius: 3px; padding: 16px 18px; margin-top: 8px; }
.order-detail-audit pre { white-space: pre-wrap; word-wrap: break-word; font-size: 11px; line-height: 1.6; color: var(--text); font-family: 'IBM Plex Mono', monospace; }
.order-detail-actions { display: flex; gap: 10px; margin-top: 16px; }

/* === Sessions view (History) === */
.sessions-view { padding: 24px 40px; }
.sessions-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 20px; }
.sessions-header h2 { font-size: 18px; font-weight: 600; color: var(--text); margin: 0; }
.sessions-list { display: flex; flex-direction: column; gap: 8px; }
.session-card { background: var(--bg-card); border: 1px solid var(--border-soft); border-radius: 3px; padding: 14px 18px; cursor: pointer; transition: border-color .15s ease; display: flex; align-items: center; gap: 14px; }
.session-card:hover { border-color: var(--green-soft); }
.session-card-avatar { width: 36px; height: 36px; border-radius: 50%; background: var(--bg-deep); border: 1px solid var(--border); display: flex; align-items: center; justify-content: center; flex-shrink: 0; color: var(--text-dim); }
.session-card-avatar svg { width: 16px; height: 16px; }
.session-card-body { flex: 1; min-width: 0; }
.session-card-title { font-size: 13px; font-weight: 500; color: var(--text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.session-card-meta { font-size: 11px; color: var(--text-muted); margin-top: 2px; }
.session-card-badge { font-size: 10px; padding: 2px 8px; border-radius: 10px; background: rgba(118,185,0,0.12); color: var(--green-soft); border: 1px solid rgba(118,185,0,0.2); flex-shrink: 0; }
.session-card-empty { text-align: center; padding: 60px 20px; color: var(--text-muted); font-size: 13px; }

/* === Minimized chat mode: conversation hidden, a floating bar appears === */
.center.minimized .conversation { display: none; }
.center.minimized .center-body { flex: 1; }
.chat-mini { display: flex; align-items: center; gap: 12px; margin: 24px 40px 16px; background: var(--bg-card); border: 1px solid var(--border-soft); border-radius: 3px; padding: 10px 14px; box-shadow: 0 4px 14px rgba(0,0,0,0.18); transition: border-color .15s ease; }
.chat-mini:hover { border-color: var(--green-soft); }
.chat-mini[hidden] { display: none; }
.chat-mini-avatar { width: 32px; height: 32px; border-radius: 50%; background: var(--bg-deep); border: 1px solid var(--border); display: flex; align-items: center; justify-content: center; flex-shrink: 0; color: var(--text-dim); }
.chat-mini-avatar svg { width: 16px; height: 16px; }
.chat-mini-body { flex: 1; min-width: 0; }
.chat-mini-title { font-size: 12px; font-weight: 600; color: var(--text); margin-bottom: 2px; }
.chat-mini-snippet { font-size: 11px; color: var(--text-muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.chat-mini-restore, .chat-mini-expand { background: transparent; border: 1px solid var(--border); color: var(--text-dim); padding: 6px 10px; border-radius: 3px; cursor: pointer; display: inline-flex; align-items: center; gap: 6px; font-size: 11px; font-family: var(--sans); transition: all .15s ease; flex-shrink: 0; }
.chat-mini-restore span { font-weight: 500; }
.chat-mini-restore:hover, .chat-mini-expand:hover { color: var(--green-soft); border-color: var(--green-soft); background: rgba(118,185,0,0.06); }
.chat-mini-expand { padding: 6px; }

/* === Right Sidebar === */
.rs-section { padding: 24px 24px; border-bottom: 1px solid var(--border-soft); }
.rs-section:last-child { border-bottom: none; }
.rs-title { font-size: 10px; text-transform: uppercase; letter-spacing: 1.5px; color: var(--text-muted); font-weight: 600; margin-bottom: 12px; }
.kpi-row { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 8px; }
.kpi { padding: 12px 8px; background: var(--bg-card-sub); border: 1px solid var(--border-soft); border-radius: 3px; text-align: center; }
.kpi-val { font-family: var(--mono); font-size: 18px; font-weight: 500; color: var(--text); }
.kpi-lbl { font-size: 9px; text-transform: uppercase; letter-spacing: 0.5px; color: var(--text-muted); margin-top: 4px; font-weight: 500; }

.setting { display: flex; align-items: center; justify-content: space-between; padding: 10px 0; border-bottom: 1px solid var(--border-soft); cursor: pointer; }
.setting:last-child { border-bottom: none; }
.setting-label { font-size: 12.5px; color: var(--text); font-weight: 400; }
.setting-sub { font-size: 10.5px; color: var(--text-muted); margin-top: 2px; }
.setting-arrow { color: var(--text-muted); font-size: 14px; }
.toggle { width: 30px; height: 16px; background: var(--border); border-radius: 9px; position: relative; cursor: pointer; }
.toggle::after { content: ''; position: absolute; width: 12px; height: 12px; background: var(--text-dim); border-radius: 50%; top: 2px; left: 2px; transition: all 0.2s; }
.toggle.on { background: var(--green); }
.toggle.on::after { left: 16px; background: var(--bg-deep); }

.act-row { display: flex; gap: 10px; padding: 8px 0; border-bottom: 1px solid var(--border-soft); }
.act-row:last-child { border-bottom: none; }
.act-icon { width: 20px; height: 20px; border-radius: 50%; background: var(--bg-card-sub); border: 1px solid var(--border-soft); display: flex; align-items: center; justify-content: center; color: var(--text-muted); flex-shrink: 0; }
.act-icon svg { width: 10px; height: 10px; }
.act-icon.done { color: var(--green-soft); border-color: var(--green); }
.act-content { flex: 1; min-width: 0; }
.act-title { font-size: 11.5px; color: var(--text); }
.act-time { font-size: 10px; color: var(--text-muted); font-family: var(--mono); margin-top: 1px; }

::-webkit-scrollbar { width: 6px; }
::-webkit-scrollbar-track { background: transparent; }
::-webkit-scrollbar-thumb { background: var(--border); border-radius: 3px; }
::-webkit-scrollbar-thumb:hover { background: var(--text-muted); }

/* === Toast notifications (P5) === */
.toast-container { position: fixed; top: 24px; right: 24px; z-index: 2000; display: flex; flex-direction: column; gap: 10px; max-width: 360px; pointer-events: none; }
.toast { background: var(--bg-surface); border: 1px solid var(--border); border-radius: 3px; padding: 12px 16px; color: var(--text); font-size: 13px; line-height: 1.5; box-shadow: 0 10px 30px rgba(0,0,0,0.45); display: flex; align-items: flex-start; gap: 10px; opacity: 0; transform: translateX(20px); transition: opacity 0.25s ease, transform 0.25s ease; pointer-events: auto; max-width: 100%; }
.toast.show { opacity: 1; transform: translateX(0); }
.toast-icon { flex-shrink: 0; width: 20px; height: 20px; border-radius: 50%; display: flex; align-items: center; justify-content: center; font-size: 12px; font-weight: 700; margin-top: 1px; }
.toast-msg { flex: 1; min-width: 0; word-break: break-word; }
.toast-close { background: none; border: none; color: var(--text-muted); cursor: pointer; font-size: 16px; line-height: 1; padding: 0 0 0 6px; flex-shrink: 0; }
.toast-close:hover { color: var(--text); }
.toast-error  { border-left: 3px solid var(--red); }
.toast-error  .toast-icon { background: var(--red); color: var(--bg-deep); }
.toast-success { border-left: 3px solid var(--green); }
.toast-success .toast-icon { background: var(--green); color: var(--bg-deep); }
.toast-info   { border-left: 3px solid #4A9EFF; }
.toast-info   .toast-icon { background: #4A9EFF; color: var(--bg-deep); }
.toast-warning { border-left: 3px solid #E8B042; }
.toast-warning .toast-icon { background: #E8B042; color: var(--bg-deep); }

/* === Skeleton placeholders (P5) === */
.skeleton-box { background: var(--bg-card-sub); border: 1px solid var(--border-soft); border-radius: 3px; padding: 14px 16px; margin: 0 0 10px 0; }
.skeleton-line { height: 10px; border-radius: 3px; background: linear-gradient(90deg, var(--border-soft) 0%, var(--border) 50%, var(--border-soft) 100%); background-size: 200% 100%; animation: skeleton-shimmer 1.4s ease-in-out infinite; margin: 8px 0; }
.skeleton-line.short  { width: 50%; }
.skeleton-line.medium { width: 75%; }
.skeleton-line.long   { width: 95%; }
.skeleton-line:first-child { margin-top: 0; }
.skeleton-line:last-child { margin-bottom: 0; }
@keyframes skeleton-shimmer { 0% { background-position: 200% 0; } 100% { background-position: -200% 0; } }

/* === Settings modal field styles (P6) === */
.settings-field { display: flex; align-items: center; justify-content: space-between; padding: 14px 0; border-bottom: 1px solid var(--border-soft); gap: 16px; }
.settings-field:last-of-type { border-bottom: none; }
.settings-field-label { flex: 1; min-width: 0; }
.settings-field-title { font-size: 13px; color: var(--text); font-weight: 500; }
.settings-field-sub { font-size: 11px; color: var(--text-muted); margin-top: 3px; line-height: 1.4; }
.settings-field-control { flex-shrink: 0; display: flex; align-items: center; gap: 6px; }
.settings-input { background: var(--bg-deep); border: 1px solid var(--border); border-radius: 3px; padding: 8px 12px; color: var(--text); font-size: 13px; font-family: var(--mono); outline: none; width: 110px; }
.settings-input:focus { border-color: var(--text-dim); }
.settings-select { background: var(--bg-deep); border: 1px solid var(--border); border-radius: 3px; padding: 8px 12px; color: var(--text); font-size: 13px; outline: none; cursor: pointer; min-width: 180px; font-family: var(--sans); }
.settings-select:focus { border-color: var(--text-dim); }
.settings-input-suffix { font-size: 11px; color: var(--text-muted); }
.settings-toggle { width: 36px; height: 20px; background: var(--border); border-radius: 11px; position: relative; cursor: pointer; flex-shrink: 0; border: none; padding: 0; }
.settings-toggle::after { content: ''; position: absolute; width: 14px; height: 14px; background: var(--text-dim); border-radius: 50%; top: 3px; left: 3px; transition: all 0.2s; }
.settings-toggle.on { background: var(--green); }
.settings-toggle.on::after { left: 19px; background: var(--bg-deep); }
.settings-save-row { display: flex; justify-content: flex-end; gap: 10px; margin-top: 20px; padding-top: 16px; border-top: 1px solid var(--border-soft); }
.btn-settings-save { background: var(--green); color: var(--bg-deep); border: none; padding: 9px 18px; border-radius: 3px; font-weight: 600; font-size: 12.5px; cursor: pointer; font-family: var(--sans); }
.btn-settings-save:hover { background: var(--green-soft); }
.settings-clickable { cursor: pointer; transition: background 0.15s ease; }
.settings-clickable:hover { background: rgba(118,185,0,0.04); }

/* === Modal polish (P7): ensure backdrop and modal accept focus styles === */
.modal-backdrop.open .modal:focus { outline: none; }

@media (max-width: 1100px) {
  /* P7 responsive: collapse right sidebar into a thin column on narrow viewports */
  .layout { grid-template-columns: 220px 1fr 0; }
  }
</style>
</head>
<body>

<svg width="0" height="0" style="position:absolute" aria-hidden="true">
  <defs>
    <symbol id="i-overview" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="7" height="7"/><rect x="14" y="3" width="7" height="7"/><rect x="3" y="14" width="7" height="7"/><rect x="14" y="14" width="7" height="7"/></symbol>
    <symbol id="i-buy" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="9" cy="21" r="1"/><circle cx="20" cy="21" r="1"/><path d="M1 1h4l2.68 13.39a2 2 0 002 1.61h9.72a2 2 0 002-1.61L23 6H6"/></symbol>
    <symbol id="i-deals" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="8" cy="8" r="4"/><circle cx="16" cy="16" r="4"/><path d="M10 6l4 12"/></symbol>
    <symbol id="i-sellers" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 21h18M5 21V7l8-4 8 4v14M9 9h2M9 13h2M9 17h2M13 9h2M13 13h2M13 17h2"/></symbol>
    <symbol id="i-history" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><path d="M12 6v6l4 2"/></symbol>
    <symbol id="i-logs" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 00-2 2v16a2 2 0 002 2h12a2 2 0 002-2V8z"/><path d="M14 2v6h6M8 13h8M8 17h6"/></symbol>
    <symbol id="i-settings" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 00.33 1.82l.06.06a2 2 0 01-2.83 2.83l-.06-.06a1.65 1.65 0 00-1.82-.33 1.65 1.65 0 00-1 1.51V21a2 2 0 01-4 0v-.09A1.65 1.65 0 009 19.4a1.65 1.65 0 00-1.82.33l-.06.06a2 2 0 01-2.83-2.83l.06-.06a1.65 1.65 0 00.33-1.82 1.65 1.65 0 00-1.51-1H3a2 2 0 010-4h.09A1.65 1.65 0 004.6 9a1.65 1.65 0 00-.33-1.82l-.06-.06a2 2 0 012.83-2.83l.06.06a1.65 1.65 0 001.82.33H9a1.65 1.65 0 001-1.51V3a2 2 0 014 0v.09a1.65 1.65 0 001 1.51 1.65 1.65 0 001.82-.33l.06-.06a2 2 0 012.83 2.83l-.06.06a1.65 1.65 0 00-.33 1.82V9a1.65 1.65 0 001.51 1H21a2 2 0 010 4h-.09a1.65 1.65 0 00-1.51 1z"/></symbol>
    <symbol id="i-binoculars" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 8h6v6H4zM14 8h6v6h-6z"/><circle cx="7" cy="11" r="2"/><circle cx="17" cy="11" r="2"/><path d="M7 14v4M17 14v4M12 5v3M10 8h4"/></symbol>
    <symbol id="i-check" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3"><path d="M20 6L9 17l-5-5"/></symbol>
    <symbol id="i-send" viewBox="0 0 24 24" fill="currentColor"><path d="M2.01 21L23 12 2.01 3 2 10l15 2-15 2z"/></symbol>
    <symbol id="i-bell" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M18 8A6 6 0 006 8c0 7-3 9-3 9h18s-3-2-3-9M13.73 21a2 2 0 01-3.46 0"/></symbol>
    <symbol id="i-thumbs" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 9V5a3 3 0 00-3-3l-4 9v11h11.28a2 2 0 002-1.7l1.38-9a2 2 0 00-2-2.3zM7 22H4a2 2 0 01-2-2v-7a2 2 0 012-2h3"/></symbol>
    <symbol id="i-copy" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"/><path d="M5 15H4a2 2 0 01-2-2V4a2 2 0 012-2h9a2 2 0 012 2v1"/></symbol>
  </defs>
</svg>

<div class="layout">
  <!-- LEFT SIDEBAR -->
  <div class="sidebar-left">
    <div class="sb-brand">
      <img src="/assets/logo.png" alt="NemoClaw" class="sb-logo-img">
      <div class="sb-title"><span class="green">NEMO</span>HERMES</div>
      <div class="sb-subtitle">ACP EXCHANGE</div>
    </div>

    <div class="sb-section">Recent Sessions</div>
    <div id="recentSessionsList" class="sb-recent-sessions">
      <div class="sb-session-empty">No recent sessions</div>
    </div>
    <div class="sb-nav-item active" data-action="new" tabindex="0" role="button"><svg><use href="#i-buy"/></svg> New Chat</div>

    <div class="sb-section">Activity</div>
    <div id="recentActivityList" class="sb-recent-activity">
      <div class="sb-activity-empty">No orders yet</div>
    </div>

    <div class="sb-section">History</div>
    <div class="sb-nav-item" data-action="history" tabindex="0" role="button"><svg><use href="#i-history"/></svg> All Sessions</div>
    <div class="sb-nav-item" data-action="orders" tabindex="0" role="button"><svg><use href="#i-overview"/></svg> Orders</div>

    <div class="sb-env">
      <div class="env-row"><span class="env-dot"></span> Production</div>
      <div class="env-row"><span class="env-dot"></span> Online · ACP v2026-04-17</div>
      <div class="sb-version">© 2025 NemoClaw Network<br>v2.4.1</div>
    </div>
  </div>

  <!-- CENTER -->
  <div class="center">
    <div class="center-header">
      <div>
        <div class="center-title" id="pageTitle">Buy with <span class="green">Nemo</span><em>Hermes</em></div>
        <div class="center-sub">Tell me what you need — I'll build a cart for you.</div>
      </div>
    </div>

    <div class="conversation">
      <div class="conversation-header">
        <div class="conversation-header-left">
          <div class="msg-avatar" style="width:28px;height:28px"><svg><use href="#i-binoculars"/></svg></div>
          <span class="conversation-header-title">NemoHermes</span>
        </div>
        <div class="conversation-header-right">
          <div class="conversation-status"><span class="dot"></span> Live</div>
        </div>
      </div>

      <div id="chat" role="log" aria-live="polite" aria-atomic="false" aria-label="Conversation with NemoHermes">
        <div class="msg welcome-message" id="welcomeAgent">
          <div class="msg-avatar"><svg><use href="#i-binoculars"/></svg></div>
          <div class="msg-bubble">
            <div class="msg-meta"><span class="name">NemoHermes</span><span class="time" id="welcomeTime"></span></div>
            <div class="msg-content">
              <p>Hi, I'm <strong>NemoHermes</strong>. Tell me what you need and I'll build a cart for you.</p>
            </div>
          </div>
        </div>
      </div>

      <div class="chat-input">
        <input type="text" id="chatInput" placeholder="Type your request..." aria-label="Your request">
        <button id="sendBtn" aria-label="Send"><svg aria-hidden="true"><use href="#i-send"/></svg></button>
      </div>
    </div>



    <div class="center-body" style="display:none">
      <!-- panels removed -->
    </div>
  </div>


</div>

<!-- === P5: Toast notifications container (top-right) === -->
<div id="toastContainer" class="toast-container" role="region" aria-live="polite" aria-label="Notifications"></div>

<!-- === P4: Order details modal (moved before <script> so event listeners attach on parse) === -->
<div class="modal-backdrop" id="orderModal" role="dialog" aria-modal="true" aria-labelledby="orderModalTitle">
  <div class="modal" tabindex="-1">
    <div class="modal-header">
      <div class="modal-title" id="orderModalTitle">Order Details <code id="modalOrderId"></code></div>
      <button class="modal-close" id="modalCloseBtn" aria-label="Close order details" onclick="hideOrderDetails()">×</button>
    </div>
    <div class="modal-body" id="modalBody">
      <div class="modal-section">
        <div class="modal-section-title">Summary</div>
        <div class="modal-kv" id="modalSummary"></div>
      </div>
      <div class="modal-section">
        <div class="modal-section-title">Payment</div>
        <div class="modal-kv" id="modalPayment"></div>
      </div>
      <div class="modal-section">
        <div class="modal-section-title">Audit Report</div>
        <div class="modal-audit empty" id="modalAudit">Loading…</div>
      </div>
      <div class="modal-section" id="modalCancelSection" style="display:none">
        <div class="modal-section-title">Cancel Order</div>
        <p style="font-size:12px;color:var(--text-muted);margin-bottom:10px">This order is pending merchant confirmation. You can cancel it before the merchant processes it.</p>
        <button id="modalCancelBtn" style="background:rgba(255,80,80,0.12);color:#ff6b6b;border:1px solid rgba(255,80,80,0.3);padding:8px 16px;border-radius:6px;cursor:pointer;font-weight:600;font-size:12px;">Cancel this order</button>
      </div>
      <div class="modal-section" id="modalAutoChargedSection" style="display:none">
        <div class="modal-section-title">Payment Status</div>
        <p style="font-size:12px;color:var(--text-muted)"><span style="color:var(--green-soft)">⚡ Instant Payment</span> — This order was auto-charged via Stripe. The merchant has already received payment. For refunds or issues, ask NemoHermes in the chat.</p>
      </div>
    </div>
  </div>
</div>

<!-- === P6: Settings modal === -->
<div class="modal-backdrop" id="settingsModal" role="dialog" aria-modal="true" aria-labelledby="settingsModalTitle">
  <div class="modal" tabindex="-1">
    <div class="modal-header">
      <div class="modal-title" id="settingsModalTitle">Quick Settings</div>
      <button class="modal-close" id="settingsCloseBtn" aria-label="Close settings">×</button>
    </div>
    <div class="modal-body">
      <div class="settings-field">
        <div class="settings-field-label">
          <div class="settings-field-title">Auto-Negotiate</div>
          <div class="settings-field-sub">Let Hermes counter-offer for a better price before accepting</div>
        </div>
        <div class="settings-field-control">
          <button id="settingsAutoNegotiateToggle" class="settings-toggle" type="button" role="switch" aria-checked="false" aria-label="Toggle Auto-Negotiate"></button>
        </div>
      </div>
      <div class="settings-field">
        <div class="settings-field-label">
          <div class="settings-field-title">Daily Spending Cap</div>
          <div class="settings-field-sub">Guardrail in RM per day. Set 0 for no limit.</div>
        </div>
        <div class="settings-field-control">
          <input type="number" id="settingsDailyCap" class="settings-input" min="0" step="1" value="0" aria-label="Daily spending cap in RM">
          <span class="settings-input-suffix">RM/day</span>
        </div>
      </div>
      <div class="settings-field">
        <div class="settings-field-label">
          <div class="settings-field-title">Preferred Seller</div>
          <div class="settings-field-sub">Restrict quotes to one trusted merchant</div>
        </div>
        <div class="settings-field-control">
          <select id="settingsPreferredSeller" class="settings-select" aria-label="Preferred seller">
            <option value="any">Any</option>
            <option value="bob">Nous Market</option>
          </select>
        </div>
      </div>
      <div class="settings-save-row">
        <button class="btn-secondary" id="settingsCancelBtn" type="button">Cancel</button>
        <button class="btn-settings-save" id="settingsSaveBtn" type="button">Save Settings</button>
      </div>
    </div>
  </div>
</div>

<script>
const chat = document.getElementById('chat');
const chatInput = document.getElementById('chatInput');
const sendBtn = document.getElementById('sendBtn');
const acceptBtn = document.getElementById('acceptBtn');
const negotiateBtn = document.getElementById('negotiateBtn');
const alternativesBtn = document.getElementById('alternativesBtn');
let isRunning = false;
let isAutoNegotiateFollowup = false;
let lastQuery = '';
let lastOffer = null;       // {merchant, product, unit_cents, qty, total_cents, order_id?, raw}
let lastOfferCard = null;   // {merchant, product, unit_cents, qty, total_cents} kept across the confirm round-trip
let currentSessionId = '';  // Active chat session — sent with /api/chat and /api/confirm
let pendingCart = null;     // cart from a demo scenario, awaiting confirmation

function escapeHtml(s) { return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }
function formatTime() { return new Date().toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'}); }

// Proper Markdown renderer. Handles: headings, bold/italic, inline + block code,
// unordered + ordered lists, GFM tables, blockquotes, horizontal rules, links,
// paragraphs. Both literal "\n" escape sequences and real newlines are accepted.
function md(s) {
  if (s == null) return '';
  let src = String(s);
  src = src.replace(/\\n/g, '\n').replace(/\\t/g, '\t').replace(/\\r/g, '');
  const esc = t => t.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  function inline(t) {
    t = esc(t);
    t = t.replace(/`([^`\n]+)`/g, '<code>$1</code>');
    t = t.replace(/\*\*([^*\n]+?)\*\*/g, '<strong>$1</strong>');
    t = t.replace(/(^|[^*])\*([^*\n]+?)\*(?!\*)/g, '$1<em>$2</em>');
    t = t.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
    return t;
  }
  const lines = src.split('\n');
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();
    if (trimmed === '') { i++; continue; }
    // Fenced code block
    if (/^```/.test(trimmed)) {
      const buf = [];
      i++;
      while (i < lines.length && !/^```/.test(lines[i].trim())) { buf.push(lines[i]); i++; }
      i++;
      out.push(`<pre><code>${esc(buf.join('\n'))}</code></pre>`);
      continue;
    }
    // Horizontal rule
    if (/^(-{3,}|\*{3,}|_{3,})\s*$/.test(trimmed)) { out.push('<hr>'); i++; continue; }
    // Heading
    const hm = line.match(/^(#{1,6})\s+(.+?)\s*#*$/);
    if (hm) { out.push(`<h${hm[1].length}>${inline(hm[2])}</h${hm[1].length}>`); i++; continue; }
    // Blockquote
    if (/^>\s?/.test(trimmed)) {
      const q = [];
      while (i < lines.length && /^>\s?/.test(lines[i].trim())) {
        q.push(lines[i].replace(/^>\s?/, ''));
        i++;
      }
      out.push(`<blockquote>${inline(q.join(' '))}</blockquote>`);
      continue;
    }
    // GFM table: header row | separator row | data rows
    if (line.includes('|') && i + 1 < lines.length) {
      const sep = lines[i + 1].trim();
      if (/^\|?[\s\-:|]+\|?$/.test(sep) && sep.includes('-')) {
        const splitRow = (row) => {
          let r = row.trim();
          if (r.startsWith('|')) r = r.slice(1);
          if (r.endsWith('|')) r = r.slice(0, -1);
          return r.split('|').map(c => c.trim());
        };
        const headers = splitRow(line);
        i += 2;
        const rows = [];
        while (i < lines.length && lines[i].includes('|') && lines[i].trim() !== '') {
          rows.push(splitRow(lines[i]));
          i++;
        }
        let t = '<table><thead><tr>';
        for (const c of headers) t += `<th>${inline(c)}</th>`;
        t += '</tr></thead><tbody>';
        for (const r of rows) {
          t += '<tr>';
          for (const c of r) t += `<td>${inline(c)}</td>`;
          t += '</tr>';
        }
        t += '</tbody></table>';
        out.push(t);
        continue;
      }
    }
    // Unordered list
    if (/^[-*+]\s+/.test(trimmed)) {
      const items = [];
      while (i < lines.length && /^[-*+]\s+/.test(lines[i].trim())) {
        items.push(lines[i].replace(/^[-*+]\s+/, ''));
        i++;
      }
      out.push('<ul>' + items.map(x => `<li>${inline(x)}</li>`).join('') + '</ul>');
      continue;
    }
    // Ordered list
    if (/^\d+\.\s+/.test(trimmed)) {
      const items = [];
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        items.push(lines[i].replace(/^\d+\.\s+/, ''));
        i++;
      }
      out.push('<ol>' + items.map(x => `<li>${inline(x)}</li>`).join('') + '</ol>');
      continue;
    }
    // Paragraph
    const para = [line];
    i++;
    while (i < lines.length && lines[i].trim() !== ''
           && !/^#{1,6}\s+/.test(lines[i])
           && !/^[-*+]\s+/.test(lines[i].trim())
           && !/^\d+\.\s+/.test(lines[i].trim())
           && !/^>\s?/.test(lines[i].trim())
           && !/^(-{3,}|\*{3,}|_{3,})\s*$/.test(lines[i].trim())
           && !/^```/.test(lines[i].trim())) {
      para.push(lines[i]);
      i++;
    }
    out.push(`<p>${inline(para.join(' '))}</p>`);
  }
  return '<div class="md">' + out.join('') + '</div>';
}

function updateMiniSnippet(text) {
  const el = document.getElementById('chatMiniSnippet');
  if (!el) return;
  const cleaned = String(text || '').replace(/\s+/g, ' ').trim();
  el.textContent = cleaned || 'Type a request to start a conversation.';
  el.title = cleaned; // full text on hover
}
function addUserMessage(text) {
  const div = document.createElement('div'); div.className = 'msg msg-user';
  div.innerHTML = `<div class="msg-bubble"><div class="msg-content"><p>${escapeHtml(text)}</p></div></div><div class="msg-avatar" style="width:32px;height:32px;background:var(--green);color:#08111F;font-weight:700;display:flex;align-items:center;justify-content:center;border-radius:50%;font-size:12px;">U</div>`;
  chat.appendChild(div); chat.scrollTop = chat.scrollHeight;
  return div;
}

async function runDemoScenario(name) {
  if (isRunning) return;
  const scenarios = {
    housewarming: "I'm hosting a small housewarming party for 6 people. I need a mix of snacks, drinks, a few household items, and something fun. Budget is RM150.",
    pantry: "Weekly pantry restock for 2 people. Need staples like rice, eggs, bread, milk, and a few vegetables. Budget is RM80.",
  };
  const prompt = scenarios[name];
  if (!prompt) return;
  chatInput.value = prompt;
  addUserMessage(prompt);
  resetRoute();
  setStep(1);
  addActivity('Scenario started', formatTime());
  isRunning = true;
  sendBtn.disabled = true;
  const spinner = addSpinner();
  try {
    const r = await fetch('/api/intent', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ scenario: name, session_id: currentSessionId })
    });
    const d = await r.json();
    if (spinner.parentNode) chat.removeChild(spinner);
    if (d.session_id) currentSessionId = d.session_id;
    if (!d.success) {
      showToast(d.error || 'Scenario failed', 'error');
      addHermesMessage(`<b>Scenario failed:</b> ${escapeHtml(d.error || 'unknown')}`);
      return;
    }
    if (d.cart && d.cart.length > 0) {
      pendingCart = d.cart;
      renderCart(d.cart, d.total_cents, d.message);
      addActivity('Cart ready', formatTime());
      setStep(3);
    } else {
      addHermesMessage(md(d.message || 'No cart returned.'));
    }
  } catch (err) {
    if (spinner.parentNode) chat.removeChild(spinner);
    addHermesMessage(`<b>Error:</b> ${escapeHtml(err.message || String(err))}`);
  } finally {
    isRunning = false;
    sendBtn.disabled = false;
    chatInput.focus();
  }
}

function renderCart(cart, totalCents, message, opts = {}) {
  const bestOfferEl = document.getElementById('bestOfferPanel');
  if (bestOfferEl) bestOfferEl.style.display = 'none';
  pendingCart = cart;
  if (!opts.skipSave) saveSessionState();

  let rows = cart.map((i, idx) => `
    <div class="cart-item" data-idx="${idx}">
      <div class="cart-item-info">
        <div class="cart-item-name">${escapeHtml(i.name)}</div>
        <div class="cart-item-meta">RM${(i.unit_cents/100).toFixed(2)} each</div>
      </div>
      <div class="cart-qty-controls">
        <button class="cart-qty-btn" onclick="updateCartQty(${idx}, -1)">−</button>
        <span class="cart-qty-value">${i.quantity}</span>
        <button class="cart-qty-btn" onclick="updateCartQty(${idx}, 1)">+</button>
      </div>
      <div class="cart-item-line">RM${(i.total_cents/100).toFixed(2)}</div>
    </div>`).join('');

  const cartHtml = `
    <div class="cart-card" id="cart-panel">
      <div class="cart-header">
        <div class="cart-title">Your Cart</div>
        <div class="cart-hint">Adjust quantities before checkout</div>
      </div>
      ${rows}
      <div class="cart-total"><span>Total</span><span>RM${(totalCents/100).toFixed(2)}</span></div>
      <div class="cart-actions">
        <button class="cart-checkout-btn" onclick="confirmCart()">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M22 11.08V12a10 10 0 11-5.93-9.14"/><path d="M22 4L12 14.01l-3-3"/></svg>
          Checkout
        </button>
        <button class="cart-cancel-btn" onclick="clearCart()">Cancel</button>
      </div>
    </div>`;

  const messageHtml = message
    ? `<div class="msg-content">${md(message)}</div>${cartHtml}`
    : cartHtml;

  const existing = document.getElementById('cart-message');
  if (existing) {
    const bubble = existing.querySelector('.msg-bubble');
    if (bubble) bubble.innerHTML = messageHtml;
  } else {
    const msg = document.createElement('div');
    msg.id = 'cart-message';
    msg.className = 'msg msg-agent';
    msg.innerHTML = `<div class="msg-avatar"><svg><use href="#i-binoculars"/></svg></div><div class="msg-bubble">${messageHtml}</div>`;
    chat.appendChild(msg);
  }
  chat.scrollTop = chat.scrollHeight;
}

function clearCart() {
  pendingCart = null;
  const el = document.getElementById('cart-message');
  if (el) el.remove();
  saveSessionState();
}) {
  const bestOfferEl = document.getElementById('bestOfferPanel');
  if (bestOfferEl) bestOfferEl.style.display = 'none';
  pendingCart = cart;
  if (!opts.skipSave) saveSessionState();
  let rows = cart.map((i, idx) => `
    <div class="cart-item" data-idx="${idx}">
      <div class="cart-item-info">
        <div class="cart-item-name">${escapeHtml(i.name)}</div>
        <div class="cart-item-meta">RM${(i.unit_cents/100).toFixed(2)} each</div>
      </div>
      <div class="cart-qty-controls">
        <button class="cart-qty-btn" onclick="updateCartQty(${idx}, -1)">−</button>
        <span class="cart-qty-value">${i.quantity}</span>
        <button class="cart-qty-btn" onclick="updateCartQty(${idx}, 1)">+</button>
      </div>
      <div class="cart-item-line">RM${(i.total_cents/100).toFixed(2)}</div>
    </div>`).join('');
  const html = `
    <div class="cart-card" id="cart-panel">
      <div class="cart-header">
        <div class="cart-title">Your Cart</div>
        <div class="cart-hint">Adjust quantities before checkout</div>
      </div>
      ${rows}
      <div class="cart-total"><span>Total</span><span>RM${(totalCents/100).toFixed(2)}</span></div>
      <div class="cart-actions">
        <button class="cart-checkout-btn" onclick="confirmCart()">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M22 11.08V12a10 10 0 11-5.93-9.14"/><path d="M22 4L12 14.01l-3-3"/></svg>
          Checkout
        </button>
        <button class="cart-cancel-btn" onclick="this.closest('.cart-card').remove()">Cancel</button>
      </div>
    </div>`;
  const existing = document.getElementById('cart-panel');
  if (existing) {
    existing.outerHTML = html;
  } else {
    const msg = document.createElement('div');
    msg.className = 'msg msg-agent';
    if (message) {
      msg.innerHTML = `<div class="msg-avatar"><svg><use href="#i-binoculars"/></svg></div><div class="msg-bubble"><div class="msg-meta"><span class="name">NemoHermes</span><span class="time">${formatTime()}</span></div><div class="msg-content">${md(message)}</div></div>`;
    }
    const cartWrap = document.createElement('div');
    cartWrap.className = 'cart-card-wrap';
    cartWrap.innerHTML = html;
    msg.appendChild(cartWrap);
    chat.appendChild(msg); chat.scrollTop = chat.scrollHeight;
  }
}

function updateCartQty(idx, delta) {
  if (!pendingCart || !pendingCart[idx]) return;
  const item = pendingCart[idx];
  const qty = Math.max(1, (item.quantity || 1) + delta);
  item.quantity = qty;
  item.total_cents = (item.unit_cents || 0) * qty;
  const total = pendingCart.reduce((sum, it) => sum + (it.total_cents || 0), 0);
  renderCart(pendingCart, total, null, { skipSave: true });
  saveSessionState();
}

async function confirmCart() {
  if (isRunning || !pendingCart || pendingCart.length === 0) return;
  isRunning = true;
  sendBtn.disabled = true;
  const spinner = addSpinner();
  try {
    const r = await fetch('/api/confirm_cart', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ cart: pendingCart, session_id: currentSessionId })
    });
    const d = await r.json();
    if (spinner.parentNode) chat.removeChild(spinner);
    if (d.session_id) currentSessionId = d.session_id;
    if (!d.success) {
      showToast(d.error || 'Payment failed', 'error');
      addHermesMessage(`<b>Payment failed:</b> ${escapeHtml(d.error || 'unknown')}`);
      return;
    }
    
    addHermesMessage('<b>Processing checkout...</b> Connecting to Stripe and confirming with merchant.');
    // Render the confirmation card — consumer sees one order from one store.
    // Warehouses and child orders are merchant-internal; we just flatten all items.
    const shipments = d.shipments || [];
    const allItems = shipments.flatMap(s => s.items || []);
    const itemCount = allItems.reduce((sum, i) => sum + (i.quantity || 1), 0);
    
    const itemsHTML = allItems.map(item =>
      `<div class="confirm-item">
        <span>${escapeHtml(item.name)} × ${item.quantity}</span>
        <span class="confirm-item-total">RM${(item.line_total_cents / 100).toFixed(2)}</span>
      </div>`
    ).join('');
    
    const confirmHTML = `
      <div class="confirm-card">
        <div class="confirm-header">
          <div class="confirm-icon">✓</div>
          <div class="confirm-info">
            <div class="confirm-title">Order Confirmed</div>
            <div class="confirm-subtitle">${itemCount} item${itemCount !== 1 ? 's' : ''} from Nous Market</div>
          </div>
          <div class="confirm-total">RM${(d.total_cents / 100).toFixed(2)}</div>
        </div>
        <div class="confirm-order-id">Order ${escapeHtml(d.parent_order_id)}</div>
        ${allItems.length > 0 ? `<div class="confirm-items">${itemsHTML}</div>` : ''}
        <div class="confirm-actions"><button class="btn-view-order" onclick="addOrderDetailsMessage('${escapeHtml(d.parent_order_id)}')">View order details →</button></div>
      </div>`;
    addHermesMessage(confirmHTML);
    addActivity(`Confirmed order ${d.parent_order_id}`, formatTime());
    pendingCart = null;
    // Persist completed order so it survives a session resume.
    const orderMeta = {
      lastOrder: {
        id: d.parent_order_id,
        total_cents: d.total_cents,
        items: allItems
      }
    };
    try {
      await fetch('/api/sessions/' + currentSessionId, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ metadata_patch: orderMeta })
      });
    } catch (e) {}
    refreshOrderBook();
    
  } catch (err) {
    if (spinner.parentNode) chat.removeChild(spinner);
    showToast('Payment request failed', 'error');
  } finally {
    isRunning = false;
    sendBtn.disabled = false;
  }
}

function addHermesMessage(html) {
  const div = document.createElement('div'); div.className = 'msg';
  div.innerHTML = `<div class="msg-avatar"><svg><use href="#i-binoculars"/></svg></div><div class="msg-bubble"><div class="msg-meta"><span class="name">NemoHermes</span><span class="time">${formatTime()}</span></div><div class="msg-content">${html}</div></div>`;
  chat.appendChild(div); chat.scrollTop = chat.scrollHeight;
  // Pull the visible text out of the rendered HTML for the mini-bar snippet.
  const tmp = document.createElement('div');
  tmp.innerHTML = html;
  updateMiniSnippet('NemoHermes: ' + (tmp.textContent || '').replace(/\s+/g, ' ').trim());
  return div;
}

function addToolTrace(toolCalls) {
  if (!toolCalls || toolCalls.length === 0) return;
  const toolLabels = {
    'search_products': 'Searched catalogs',
    'list_merchant_catalog': 'Browsed catalog',
    'check_policy': 'Checked budget policy',
    'buy': 'Purchased product',
    'get_audit': 'Generated audit report',
    'discover_merchants': 'Discovered merchants',
  };
  let stepsHtml = '';
  toolCalls.forEach((tc, i) => {
    const label = toolLabels[tc.tool] || tc.tool;
    const summary = tc.result_summary || {};
    let detail = '';
    if (tc.tool === 'search_products') {
      if (summary.merchants) detail = summary.merchants.join(', ');
      else if (summary.best_offer) detail = 'Found: ' + summary.best_offer;
    } else if (tc.tool === 'check_policy') {
      detail = summary.allowed ? '✓ Approved — ' + (summary.reason || '') : '✗ Denied — ' + (summary.reason || '');
    } else if (tc.tool === 'buy') {
      detail = 'Order: ' + (summary.order_id || '—') + ' · ' + (summary.status || '');
    } else if (tc.tool === 'get_audit') {
      detail = 'Audit report saved';
    } else if (tc.tool === 'list_merchant_catalog') {
      if (summary.merchants) detail = summary.merchants.join(', ');
    }
    stepsHtml += `<div class="tool-trace-step">
      <div class="tool-trace-step-num">${i + 1}</div>
      <div class="tool-trace-step-content"><strong>${escapeHtml(label)}</strong>${detail ? '<div class="tool-trace-step-detail">' + escapeHtml(detail) + '</div>' : ''}</div>
    </div>`;
  });
  const traceHtml = `<div class="tool-trace" onclick="this.classList.toggle('open')">
    <div class="tool-trace-header"><span class="arrow">▶</span> How Hermes worked (${toolCalls.length} step${toolCalls.length > 1 ? 's' : ''})</div>
    <div class="tool-trace-body">${stepsHtml}</div>
  </div>`;
  // Append to the last Hermes message
  const lastMsg = chat.querySelector('.msg:last-child .msg-content');
  if (lastMsg) lastMsg.insertAdjacentHTML('beforeend', traceHtml);
}

function addPolicyBadge(toolCalls) {
  const policyCall = toolCalls.find(tc => tc.tool === 'check_policy');
  if (!policyCall) return;
  const summary = policyCall.result_summary || {};
  const allowed = summary.allowed;
  const reason = summary.reason || '';
  const badge = `<div class="policy-badge ${allowed ? 'allowed' : 'denied'}">${allowed ? '✓' : '✗'} Policy: ${escapeHtml(reason)}</div>`;
  // Append to the Best Offer card source area
  const bestSrc = document.getElementById('bestSource');
  if (bestSrc) bestSrc.insertAdjacentHTML('afterend', badge);
}
function addThinkingMessage(text) {
  const id = 'think-' + Math.random().toString(36).slice(2, 8);
  const div = document.createElement('div');
  div.className = 'msg thinking-msg';
  div.id = id;
  div.innerHTML = `<div class="msg-avatar"><svg><use href="#i-binoculars"/></svg></div><div class="msg-bubble"><div class="msg-meta"><span class="name">NemoHermes</span><span class="time">${formatTime()}</span></div><div class="msg-content thinking-content"><span class="thinking-dot"></span><span class="thinking-text">${escapeHtml(text)}</span></div></div>`;
  chat.appendChild(div); chat.scrollTop = chat.scrollHeight;
  return id;
}

function updateThinking(id, text) {
  const el = document.getElementById(id);
  if (!el) return;
  const t = el.querySelector('.thinking-text');
  if (t) t.textContent = text;
}

function removeThinking(id) {
  const el = document.getElementById(id);
  if (el && el.parentNode) el.parentNode.removeChild(el);
}

function addSpinner() {
  return addHermesMessage(
    '<div class="skeleton-box" aria-hidden="true">' +
      '<div class="skeleton-line long"></div>' +
      '<div class="skeleton-line medium"></div>' +
      '<div class="skeleton-line short"></div>' +
      '<div class="skeleton-line long"></div>' +
    '</div>' +
    '<div style="margin-top:6px;color:var(--text-dim);font-size:12px">Thinking... <span class="spinner"></span></div>'
  );
}

function setStep(n) {
  for (let i = 1; i <= 4; i++) {
    const dot = document.getElementById('step' + i);
    const label = document.getElementById('label' + i);
    if (!dot) continue;
    dot.classList.remove('active', 'current');
    if (label) label.classList.remove('active');
    if (i < n) {
      dot.classList.add('active');
      dot.innerHTML = '<svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3"><path d="M20 6L9 17l-5-5"/></svg>';
      if (label) label.classList.add('active');
    } else if (i === n) {
      dot.classList.add('current');
      dot.innerHTML = '<svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><path d="M20 6L9 17l-5-5"/></svg>';
      if (label) label.classList.add('active');
    } else {
      dot.innerHTML = '';
    }
  }
  const line = document.getElementById('routeLine');
  if (line) line.style.width = (Math.min(n-1, 3) / 3 * 100) + '%';
  const now = formatTime();
  for (let i = 1; i <= Math.min(n, 4); i++) {
    const t = document.getElementById('time' + i);
    if (t && !t.textContent) t.textContent = now;
  }
}
function resetRoute() {
  for (let i = 1; i <= 4; i++) {
    const dot = document.getElementById('step' + i);
    const label = document.getElementById('label' + i);
    const t = document.getElementById('time' + i);
    if (dot) { dot.classList.remove('active', 'current'); dot.innerHTML = ''; }
    if (label) label.classList.remove('active');
    if (t) t.textContent = '';
  }
  const line = document.getElementById('routeLine');
  if (line) line.style.width = '0%';
}

function addActivity(title, time) {
  const feed = document.getElementById('activityFeed');
  if (!feed) return;
  const div = document.createElement('div'); div.className = 'act-row';
  div.innerHTML = `<div class="act-icon done"><svg><use href="#i-check"/></svg></div><div class="act-content"><div class="act-title">${escapeHtml(title)}</div><div class="act-time">${escapeHtml(time || formatTime())}</div></div>`;
  feed.insertBefore(div, feed.firstChild);
  while (feed.children.length > 8) feed.removeChild(feed.lastChild);
}

async function refreshRecentSessions() {
  const container = document.getElementById('recentSessionsList');
  if (!container) return;
  try {
    const r = await fetch('/api/sessions');
    const d = await r.json();
    const sessions = (d.sessions || []).slice(0, 5);
    if (sessions.length === 0) {
      container.innerHTML = '<div class="sb-session-empty">No recent sessions</div>';
      return;
    }
    container.innerHTML = sessions.map(s => {
      const active = s.id === currentSessionId ? ' active' : '';
      return `<div class="sb-session-item${active}" onclick="loadSession('${s.id}')">
        <svg><use href="#i-logs"/></svg>
        <div class="sb-session-title">${escapeHtml(s.title || 'New Session')}</div>
      </div>`;
    }).join('');
  } catch (e) {
    container.innerHTML = '<div class="sb-session-empty">No recent sessions</div>';
  }
}

let seenOrderIds = new Set();
let activityOrders = [];
async function refreshRecentActivity() {
  const container = document.getElementById('recentActivityList');
  if (!container) return;
  try {
    const r = await fetch('/api/orders');
    const d = await r.json();
    const orders = (d.orders || []).slice(0, 5);
    if (orders.length === 0) {
      container.innerHTML = '<div class="sb-activity-empty">No orders yet</div>';
      return;
    }
    activityOrders = orders;
    container.innerHTML = orders.map(o => {
      const item = (o.line_items && o.line_items[0]) || {};
      const title = item.name || (o.merchant_name || 'Order');
      const total = o.total_amount != null ? 'RM' + (o.total_amount/100).toFixed(2) : '';
      const isNew = !seenOrderIds.has(o.id);
      return `<div class="sb-activity-item${isNew ? ' new' : ''}" onclick="showOrderDetails('${o.id}')">
        <svg><use href="#i-check"/></svg>
        <div>
          <div class="sb-activity-title">${escapeHtml(title)} ${escapeHtml(total)}</div>
          <div class="sb-activity-meta">${escapeHtml(o.id)} · ${escapeHtml(o.status || 'pending')}</div>
        </div>
      </div>`;
    }).join('');
  } catch (e) {
    container.innerHTML = '<div class="sb-activity-empty">No orders yet</div>';
  }
}

function markActivitySeen() {
  activityOrders.forEach(o => seenOrderIds.add(o.id));
  refreshRecentActivity();
}
async function refreshKpis() {
  try {
    const r = await fetch('/api/status');
    const d = await r.json();
    if (!d.merchants) return;
    const online = Object.values(d.merchants).filter(m => m.status === 'ok').length;
    setCardText('kpi-acps', online || 2);
  } catch (e) {}
}
let _lastOrderCount = -1;
let _seededOrderIds = new Set();
async function refreshPurchaseKpis() {
  try {
    const r = await fetch('/api/orders');
    const d = await r.json();
    const orders = d.orders || [];
    setCardText('kpi-purchases', orders.length);
    setCardText('kpi-offers', orders.length);

    // P1: surface real order events in the Recent Activity feed.
    // First load: seed with the most recent order so the feed isn't empty.
    if (_lastOrderCount === -1 && orders.length > 0) {
      const latest = orders[0];
      const item = (latest.line_items && latest.line_items[0]) || {};
      const title = item.name || (latest.merchant_name || 'Order') + ' order';
      addActivity(`Order ${latest.id} — ${title} (RM${(latest.total_amount/100).toFixed(2)})`, formatOrderTime(latest.created_at));
      _seededOrderIds.add(latest.id);
    }
    // Subsequent refreshes: detect new orders (newest first) and prepend them.
    if (_lastOrderCount >= 0 && orders.length > _lastOrderCount) {
      for (const o of orders) {
        if (_seededOrderIds.has(o.id)) continue;
        const item = (o.line_items && o.line_items[0]) || {};
        const title = item.name || (o.merchant_name || 'Order') + ' order';
        addActivity(`Order ${o.id} — ${title} (RM${(o.total_amount/100).toFixed(2)})`, formatOrderTime(o.created_at));
        _seededOrderIds.add(o.id);
      }
    }
    _lastOrderCount = orders.length;
  } catch (e) {}
}
function formatOrderTime(ts) {
  if (!ts) return formatTime();
  try {
    const d = new Date(ts * 1000);
    return d.toLocaleTimeString([], {hour:'2-digit', minute:'2-digit'});
  } catch (e) { return formatTime(); }
}

async function refreshOrderBook() {
  try {
    const r = await fetch('/api/orders');
    const d = await r.json();
    const orders = d.orders || [];
    const grid = document.getElementById('orderbookGrid');
    const count = document.getElementById('orderbookCount');
    if (!grid) return;
    if (orders.length === 0) {
      grid.innerHTML = '<div class="orderbook-empty">No orders yet. Confirm an offer to see it here.</div>';
      if (count) count.textContent = '0 orders';
      return;
    }
    if (count) count.textContent = `${orders.length} order${orders.length === 1 ? '' : 's'}`;
    // Render as compact cards. Limit to the 12 most recent for sane DOM size.
    const recent = orders.slice(0, 12);
    grid.innerHTML = recent.map(o => {
      const item = (o.line_items && o.line_items[0]) || {};
      const product = item.name || (o.merchant_name || 'Order');
      const status = (o.status || 'pending').toLowerCase();
      const statusClass = ['confirmed','pending','failed'].includes(status) ? status : 'pending';
      const total = (o.total_amount != null) ? `RM${(o.total_amount/100).toFixed(2)}` : '—';
      const t = formatOrderTime(o.created_at);
      const merchant = o.merchant_name || o.merchant_id || '—';
      const childCount = 0;
      const childBadges = '';
      return `<div class="order-card" data-order-id="${escapeHtml(o.id)}">
        <div class="order-card-row1">
          <span class="order-card-id">${escapeHtml(o.id)}${childBadges}</span>
          <span class="order-card-status ${statusClass}">${escapeHtml(status)}</span>
        </div>
        <div class="order-card-product">${escapeHtml(product)}</div>
        <div class="order-card-meta">
          <span>${escapeHtml(merchant)} · ${escapeHtml(t)}</span>
          <span class="order-card-total">${escapeHtml(total)}</span>
        </div>
      </div>`;
    }).join('');
  } catch (e) {}
}

// === Session management ===
function startNewSession() {
  currentSessionId = '';
  pendingCart = null;
  chat.innerHTML = '';
  // Re-add the welcome message
  const welcome = document.createElement('div');
  welcome.className = 'msg';
  welcome.innerHTML = `<div class="msg-avatar"><svg><use href="#i-binoculars"/></svg></div><div class="msg-bubble"><div class="msg-meta"><span class="name">NemoHermes</span><span class="time">${formatTime()}</span></div><div class="msg-content"><p>Hi, I'm <strong>NemoHermes</strong> — your autonomous buying agent. What are you looking for today?</p></div></div>`;
  chat.appendChild(welcome);
  // Reset intent/offer cards
  ['intentItem','intentQty','intentPrice','intentMerchant','bestSeller','bestProduct','bestUnit','bestQty','bestTotal','bestOrder'].forEach(id => setCardText(id, '—'));
  // Reset chat header title
  const chatHeaderTitle = document.querySelector('.conversation-header-title');
  if (chatHeaderTitle) chatHeaderTitle.textContent = 'NemoHermes';
  chatInput.focus();
  // Switch back to Buy view if in History
  showBuyView();
  refreshRecentSessions();
}

async function showHistoryView() {
  // Hide chat area, show sessions list in center-body
  const conv = document.querySelector('.conversation');
  const chatInput2 = document.querySelector('.chat-input');
  const body = document.querySelector('.center-body');
  if (conv) conv.style.display = 'none';
  if (chatInput2) chatInput2.style.display = 'none';
  if (body) body.style.display = 'block';

  // Build sessions view HTML
  let html = '<div class="sessions-view"><div class="sessions-header"><h2>Session History</h2><button class="btn-new-session" onclick="startNewSession()" style="background:var(--green);color:#08111F;border:none;padding:8px 16px;border-radius:6px;cursor:pointer;font-weight:600;font-size:12px;">+ New Session</button></div><div class="sessions-list" id="sessionsList"><div class="session-card-empty">Loading sessions...</div></div></div>';

  // Insert into center-body
  const lowerCards = body.querySelector('.lower-cards');
  const orderbook = body.querySelector('.orderbook');
  if (lowerCards) lowerCards.style.display = 'none';
  if (orderbook) orderbook.style.display = 'none';

  // Remove any existing sessions view
  const existing = body.querySelector('.sessions-view');
  if (existing) existing.remove();
  body.insertAdjacentHTML('afterbegin', html);

  // Fetch sessions
  try {
    const r = await fetch('/api/sessions');
    const d = await r.json();
    const list = document.getElementById('sessionsList');
    const sessions = d.sessions || [];
    if (sessions.length === 0) {
      list.innerHTML = '<div class="session-card-empty">No sessions yet. Start a new conversation to begin.</div>';
    } else {
      list.innerHTML = sessions.map(s => {
        const dt = new Date(s.updated_at * 1000).toLocaleString([], {month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'});
        const orderBadge = s.order_ids && s.order_ids.length > 0 ? `<span class="session-card-badge">${s.order_ids.length} order${s.order_ids.length>1?'s':''}</span>` : '';
        return `<div class="session-card" onclick="loadSession('${s.id}')" tabindex="0" role="button">
          <div class="session-card-avatar"><svg><use href="#i-binoculars"/></svg></div>
          <div class="session-card-body">
            <div class="session-card-title">${escapeHtml(s.title)}</div>
            <div class="session-card-meta">${dt} · ${s.message_count} messages</div>
          </div>
          ${orderBadge}
        </div>`;
      }).join('');
    }
  } catch (e) {
    document.getElementById('sessionsList').innerHTML = '<div class="session-card-empty">Failed to load sessions.</div>';
  }
}

function setPageTitle(html, showSub = true) {
  const title = document.getElementById('pageTitle');
  if (title) title.innerHTML = html;
  const sub = document.querySelector('.center-sub');
  if (sub) sub.style.display = showSub ? '' : 'none';
}

function showBuyView() {
  // Restore chat area, hide sessions/orders views
  const conv = document.querySelector('.conversation');
  const chatInput2 = document.querySelector('.chat-input');
  const body = document.querySelector('.center-body');
  if (conv) conv.style.display = '';
  if (chatInput2) chatInput2.style.display = '';
  const sessionsView = body ? body.querySelector('.sessions-view') : null;
  if (sessionsView) sessionsView.remove();
  const ordersView = body ? body.querySelector('.orders-page') : null;
  if (ordersView) ordersView.remove();
  const detailView = body ? body.querySelector('.order-detail-page') : null;
  if (detailView) detailView.remove();
  const lowerCards = body.querySelector('.lower-cards');
  const orderbook = body.querySelector('.orderbook');
  if (lowerCards) lowerCards.style.display = '';
  if (orderbook) orderbook.style.display = '';
  if (body) body.style.display = '';
  setPageTitle('Buy with <span class="green">Nemo</span><em>Hermes</em>');
  setActiveNav('buy');
  chatInput.focus();
}

async function loadSession(sid) {
  try {
    const r = await fetch('/api/sessions/' + sid);
    const s = await r.json();
    if (s.error) { showToast('Failed to load session', 'error'); return; }
    currentSessionId = sid;
    // Rebuild chat from session messages
    chat.innerHTML = '';
    for (const m of s.messages) {
      if (m.role === 'user') {
        addUserMessage(m.content);
      } else if (m.role === 'assistant') {
        addHermesMessage(md(m.content));
      }
    }
    // Switch back to Buy view
    showBuyView();
    // Show session title in chat header (inside conversation box)
    const chatHeaderTitle = document.querySelector('.conversation-header-title');
    if (chatHeaderTitle) chatHeaderTitle.textContent = s.title || 'New Session';
    // Restore cart or confirmation state from metadata
    await restoreSessionState(s);
    refreshRecentSessions();
    showToast('Session resumed — ' + s.messages.length + ' messages loaded', 'info');
  } catch (e) {
    showToast('Failed to load session: ' + e.message, 'error');
  }
}

async function saveSessionState() {
  if (!currentSessionId) return;
  const meta = {};
  if (pendingCart) {
    meta.pendingCart = pendingCart;
  }
  try {
    await fetch('/api/sessions/' + currentSessionId, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ metadata_patch: meta })
    });
  } catch (e) {}
}

function renderConfirmCard(order) {
  const items = order.line_items || order.items || [];
  const itemCount = items.reduce((sum, i) => sum + (i.quantity || 1), 0);
  const totalCents = order.total_cents != null ? order.total_cents : (order.total_amount || 0);
  const itemsHTML = items.map(item => {
    const name = escapeHtml(item.description || item.name || '—');
    const lineTotal = (() => {
      if (item.line_total_cents != null) return item.line_total_cents;
      if (item.total_cents != null) return item.total_cents;
      if (item.unit_amount != null && item.quantity != null) return item.unit_amount * item.quantity;
      if (item.totals && item.totals.length) {
        const t = item.totals.find(x => x.type === 'total');
        if (t) return t.amount;
      }
      return 0;
    })();
    return `<div class="confirm-item"><span>${name} × ${item.quantity || 1}</span><span class="confirm-item-total">RM${(lineTotal / 100).toFixed(2)}</span></div>`;
  }).join('');
  return `
  <div class="confirm-card">
    <div class="confirm-header">
      <div class="confirm-icon">✓</div>
      <div class="confirm-info"><div class="confirm-title">Order Confirmed</div><div class="confirm-subtitle">${itemCount} item${itemCount !== 1 ? 's' : ''}</div></div>
      <div class="confirm-total">RM${(totalCents / 100).toFixed(2)}</div>
    </div>
    <div class="confirm-order-id">Order ${escapeHtml(order.id)}</div>
    ${items.length > 0 ? `<div class="confirm-items">${itemsHTML}</div>` : ''}
    <div class="confirm-actions"><button class="btn-view-order" onclick="addOrderDetailsMessage('${order.id}')">View order details →</button></div>
  </div>`;
  }

  async function addOrderDetailsMessage(orderId) {
  const r = await fetch('/api/order/' + encodeURIComponent(orderId));
  const d = await r.json();
  if (!d.order) {
  addHermesMessage('<b>Order not found.</b>');
  return;
  }
  const o = d.order;
  const pay = o.payment || {};
  const total = o.total_amount != null ? 'RM' + (o.total_amount/100).toFixed(2) : '—';
  const items = o.line_items || [];
  const itemTotal = i => {
  if (i.line_total_cents != null) return 'RM' + (i.line_total_cents/100).toFixed(2);
  if (i.unit_amount != null && i.quantity != null) return 'RM' + ((i.unit_amount * i.quantity)/100).toFixed(2);
  if (i.totals && i.totals.length) {
    const t = i.totals.find(x => x.type === 'total');
    if (t) return 'RM' + (t.amount/100).toFixed(2);
  }
  return '—';
  };
  const rows = items.map(i => `<tr><td>${escapeHtml(i.description || i.name || '—')}</td><td>${i.quantity || 1}</td><td>${i.unit_amount != null ? 'RM' + (i.unit_amount/100).toFixed(2) : '—'}</td><td>${itemTotal(i)}</td></tr>`).join('');
  const itemsHtml = items.length > 0 ? `<table class="order-items-table"><thead><tr><th>Item</th><th>Qty</th><th>Unit</th><th>Total</th></tr></thead><tbody>${rows}</tbody></table>` : '';
  const payHtml = [
  ['PSP', pay.psp || '—'],
  ['Status', pay.status || '—'],
  ['Environment', pay.environment || '—'],
  ['Method', pay.payment_method || '—'],
  ].map(([k, v]) => `<div class="k">${k}</div><div class="v">${escapeHtml(v)}</div>`).join('');
  const html = `
  <div class="order-detail-card">
    <div class="order-detail-card-title">Order Details</div>
    <div class="order-detail-kv">
      <div class="k">Order ID</div><div class="v">${escapeHtml(o.id)}</div>
      <div class="k">Status</div><div class="v">${escapeHtml(o.status || '—')}</div>
      <div class="k">Merchant</div><div class="v">${escapeHtml(o.merchant_name || o.merchant_id || '—')}</div>
      <div class="k">Total</div><div class="v" style="color:var(--green-soft);font-weight:600">${escapeHtml(total)}</div>
    </div>
    ${itemsHtml}
    <div class="order-detail-card-title" style="margin-top:16px">Payment</div>
    <div class="order-detail-kv">${payHtml}</div>
  </div>`;
  addHermesMessage(html);
  }

async function restoreSessionState(s) {
  const meta = s.metadata || {};
  if (meta.pendingCart) {
    pendingCart = meta.pendingCart;
    const total = pendingCart.reduce((sum, it) => sum + (it.total_cents || 0), 0);
    renderCart(pendingCart, total, meta.pendingCartMessage || 'Your cart is ready.', { skipSave: true });
  }
  // Restore all completed orders from this session, not just the last one
  const orderIds = s.order_ids || meta.order_ids || [];
  if (orderIds.length > 0) {
    for (const id of orderIds) {
      try {
        const r = await fetch('/api/order/' + encodeURIComponent(id));
        const d = await r.json();
        if (d.order) addHermesMessage(renderConfirmCard(d.order));
      } catch (e) {}
    }
  }
  // Also support legacy lastOrder metadata
  if (meta.lastOrder && !orderIds.includes(meta.lastOrder.id)) {
    addHermesMessage(renderConfirmCard(meta.lastOrder));
  }
}

// === Notification bell ===
let notifSeenCount = parseInt(localStorage.getItem('nemohermes:notifSeen') || '0', 10);
let notifItems = [];

async function refreshNotifications() {
  try {
    const r = await fetch('/api/orders');
    const d = await r.json();
    const orders = d.orders || [];
    // New orders since last seen
    const newOrders = orders.slice(0, Math.max(0, orders.length - notifSeenCount));
    notifItems = newOrders.map(o => {
      const item = (o.line_items && o.line_items[0]) || {};
      const total = o.total_amount != null ? 'RM' + (o.total_amount / 100).toFixed(2) : '';
      return {
        id: o.id,
        text: `Order confirmed: ${item.name || o.id} — ${total}`,
        time: o.created_at ? new Date(o.created_at * 1000).toLocaleString([], { hour: '2-digit', minute: '2-digit' }) : '',
        orderId: o.id
      };
    });
    const badge = document.getElementById('notifBadge');
    if (notifItems.length > 0) {
      if (badge) { badge.textContent = notifItems.length; badge.style.display = 'flex'; }
    } else {
      if (badge) badge.style.display = 'none';
    }
  } catch (e) {}
}

async function toggleNotifDropdown() {
  const dd = document.getElementById('notifDropdown');
  if (!dd) return;
  if (dd.style.display === 'none') {
    const list = document.getElementById('notifList');
    if (notifItems.length === 0) {
      list.innerHTML = '<div style="padding:16px;color:var(--text-muted);font-size:12px;text-align:center">No new notifications</div>';
    } else {
      list.innerHTML = notifItems.map(n => `<div style="padding:10px 16px;border-bottom:1px solid var(--border-soft);cursor:pointer" onclick="showOrderDetailPage('${n.orderId}');document.getElementById('notifDropdown').style.display='none'"><div style="font-size:12px;color:var(--text)">${escapeHtml(n.text)}</div><div style="font-size:10px;color:var(--text-muted);margin-top:2px">${escapeHtml(n.time)}</div></div>`).join('');
    }
    dd.style.display = 'block';
    // Mark as seen
    try {
      const r = await fetch('/api/orders');
      const d = await r.json();
      notifSeenCount = (d.orders || []).length;
    } catch (e) {}
    localStorage.setItem('nemohermes:notifSeen', String(notifSeenCount));
    const badge = document.getElementById('notifBadge');
    if (badge) badge.style.display = 'none';
  } else {
    dd.style.display = 'none';
  }
}

document.getElementById('notifBell')?.addEventListener('click', () => toggleNotifDropdown());
// Close dropdown when clicking outside
document.addEventListener('click', (e) => {
  const dd = document.getElementById('notifDropdown');
  const bell = document.getElementById('notifBell');
  if (dd && dd.style.display === 'block' && !dd.contains(e.target) && !bell?.contains(e.target)) {
    dd.style.display = 'none';
  }
});

// Wire History nav item + New Session button
document.querySelectorAll('.sb-nav-item[data-action="history"]').forEach(el => {
  el.addEventListener('click', showHistoryView);
  el.addEventListener('keydown', (e) => { if (e.key === 'Enter') showHistoryView(); });
});

// === Orders page ===
let ordersCache = [];

async function showOrdersView() {
  const conv = document.querySelector('.conversation');
  const chatInput2 = document.querySelector('.chat-input');
  const body = document.querySelector('.center-body');
  if (conv) conv.style.display = 'none';
  if (chatInput2) chatInput2.style.display = 'none';
  if (body) body.style.display = 'block';

  // Hide dashboard sub-sections
  const lowerCards = body.querySelector('.lower-cards');
  const orderbook = body.querySelector('.orderbook');
  if (lowerCards) lowerCards.style.display = 'none';
  if (orderbook) orderbook.style.display = 'none';

  // Remove existing views
  const existing = body.querySelector('.orders-page, .order-detail-page, .sessions-view');
  if (existing) existing.remove();

  setPageTitle('Orders');
  setActiveNav('orders');

  // Build orders page
  body.insertAdjacentHTML('afterbegin', '<div class="orders-page"><div class="orders-header"><h2>Order Book</h2></div><div class="orders-toolbar"><input class="orders-search" id="ordersSearch" placeholder="Search by order ID, product, or merchant..." /><select class="orders-filter" id="ordersFilter"><option value="">All statuses</option><option value="confirmed">Confirmed</option><option value="pending">Pending</option><option value="cancelled">Cancelled</option></select></div><div id="ordersTableWrap"><div class="orders-empty">Loading orders...</div></div></div>');

  // Fetch orders
  try {
    const r = await fetch('/api/orders');
    const d = await r.json();
    ordersCache = d.orders || [];
    renderOrdersTable(ordersCache);
  } catch (e) {
    document.getElementById('ordersTableWrap').innerHTML = '<div class="orders-empty">Failed to load orders.</div>';
  }

  // Wire search + filter
  document.getElementById('ordersSearch').addEventListener('input', () => {
    const q = document.getElementById('ordersSearch').value.toLowerCase();
    const f = document.getElementById('ordersFilter').value;
    renderOrdersTable(ordersCache.filter(o => {
      const item = (o.line_items && o.line_items[0]) || {};
      const matches = !q || (o.id || '').toLowerCase().includes(q) || (item.name || '').toLowerCase().includes(q) || (o.merchant_name || o.merchant_id || '').toLowerCase().includes(q);
      const statusMatch = !f || (o.status || '') === f;
      return matches && statusMatch;
    }));
  });
  document.getElementById('ordersFilter').addEventListener('change', () => {
    document.getElementById('ordersSearch').dispatchEvent(new Event('input'));
  });
}

function renderOrdersTable(orders) {
  const wrap = document.getElementById('ordersTableWrap');
  if (!orders || orders.length === 0) {
    wrap.innerHTML = '<div class="orders-empty">No orders found. Confirm an offer to see it here.</div>';
    return;
  }
  let rows = orders.map(o => {
    const item = (o.line_items && o.line_items[0]) || {};
    const total = o.total_amount != null ? 'RM' + (o.total_amount / 100).toFixed(2) : '—';
    const status = o.status || '—';
    const dt = o.created_at ? new Date(o.created_at * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '—';
    return `<tr onclick="showOrderDetailPage('${o.id}')">
      <td class="order-id">${escapeHtml(o.id || '—')}</td>
      <td>${escapeHtml(item.name || '—')}</td>
      <td>${escapeHtml(o.merchant_name || o.merchant_id || '—')}</td>
      <td>${escapeHtml(total)}</td>
      <td><span class="order-status ${status.toLowerCase()}">${escapeHtml(status)}</span></td>
      <td>${escapeHtml(dt)}</td>
    </tr>`;
  }).join('');
  wrap.innerHTML = `<table class="orders-table"><thead><tr><th>Order ID</th><th>Product</th><th>Merchant</th><th>Total</th><th>Status</th><th>Date</th></tr></thead><tbody>${rows}</tbody></table>`;
}

async function showOrderDetailPage(orderId) {
  const body = document.querySelector('.center-body');
  const ordersPage = body.querySelector('.orders-page');
  if (ordersPage) ordersPage.style.display = 'none';

  // Remove existing detail page
  const existing = body.querySelector('.order-detail-page');
  if (existing) existing.remove();

  setPageTitle('Order Details');

  body.insertAdjacentHTML('afterbegin', '<div class="order-detail-page"><div class="order-detail-back" onclick="showOrdersView()">← Back to Orders</div><div class="order-detail-title">Order Details</div><div class="order-detail-id">' + escapeHtml(orderId) + '</div><div id="orderDetailContent"><div class="orders-empty">Loading order...</div></div></div>');

  try {
    const r = await fetch('/api/order/' + encodeURIComponent(orderId));
    const d = await r.json();
    if (!d.order) {
      document.getElementById('orderDetailContent').innerHTML = '<div class="orders-empty">Order not found.</div>';
      return;
    }
    const o = d.order;
    const pay = o.payment || {};
    const total = o.total_amount != null ? 'RM' + (o.total_amount/100).toFixed(2) : '—';
    const status = o.status || '—';
    const dt = o.created_at ? new Date(o.created_at * 1000).toLocaleString() : '—';
    const items = o.line_items || [];

    const itemsHtml = items.length > 0
      ? `<div class="order-detail-items"><table class="order-items-table"><thead><tr><th>Item</th><th>Qty</th><th>Unit</th><th>Total</th></tr></thead><tbody>${items.map(i => {
        const lineName = escapeHtml(i.description || i.name || '—');
        const lineTotal = (() => {
          if (i.line_total_cents != null) return 'RM' + (i.line_total_cents/100).toFixed(2);
          if (i.unit_amount != null && i.quantity != null) return 'RM' + ((i.unit_amount * i.quantity)/100).toFixed(2);
          if (i.totals && i.totals.length) {
            const t = i.totals.find(x => x.type === 'total');
            if (t) return 'RM' + (t.amount/100).toFixed(2);
          }
          return '—';
        })();
        return `<tr><td>${lineName}</td><td>${escapeHtml(String(i.quantity || 1))}</td><td>${i.unit_amount != null ? 'RM' + (i.unit_amount/100).toFixed(2) : '—'}</td><td>${lineTotal}</td></tr>`;
      }).join('')}</tbody></table></div>`
      : '';

    // Build cancel/auto-charged section
    let actionsHtml = '';
    if (status.toLowerCase() === 'pending') {
      actionsHtml = `<div class="order-detail-actions"><button onclick="cancelOrder('${o.id}')" style="background:rgba(255,80,80,0.12);color:#ff6b6b;border:1px solid rgba(255,80,80,0.3);padding:8px 16px;border-radius:6px;cursor:pointer;font-weight:600;font-size:12px;">Cancel this order</button></div>`;
    } else if (pay.status === 'succeeded') {
      actionsHtml = `<div class="order-detail-actions"><div class="policy-badge allowed">⚡ Instant Payment — charged via Stripe (test mode). For refunds, ask NemoHermes in chat.</div></div>`;
    }

    document.getElementById('orderDetailContent').innerHTML = `
      <div class="order-detail-grid">
        <div class="order-detail-section">
          <div class="order-detail-section-title">Summary</div>
          <div class="order-detail-kv">
            <div class="k">Status</div><div class="v"><span class="order-status ${status.toLowerCase()}">${escapeHtml(status)}</span></div>
            <div class="k">Merchant</div><div class="v">${escapeHtml(o.merchant_name || o.merchant_id || '—')}</div>
            <div class="k">Total</div><div class="v" style="color:var(--green-soft);font-weight:600">${escapeHtml(total)}</div>
            <div class="k">Created</div><div class="v">${escapeHtml(dt)}</div>
          </div>
        </div>
        <div class="order-detail-section">
          <div class="order-detail-section-title">Payment</div>
          <div class="order-detail-kv">
            <div class="k">PSP</div><div class="v">${escapeHtml(pay.psp || '—')}</div>
            <div class="k">Status</div><div class="v">${escapeHtml(pay.status || '—')}</div>
            <div class="k">Environment</div><div class="v">${escapeHtml(pay.environment || '—')}</div>
            <div class="k">Method</div><div class="v">${escapeHtml(pay.payment_method || '—')}</div>
          </div>
        </div>
      </div>
      ${itemsHtml}
      ${actionsHtml}
      
      <div class="order-detail-audit" id="orderDetailAudit"><div class="order-detail-section-title">Audit Report</div><div style="color:var(--text-muted);font-size:12px">Loading audit...</div></div>
    `;

    // Fetch audit report with timeout
    try {
      const ar = await Promise.race([
        fetch('/api/order/' + encodeURIComponent(orderId) + '/audit'),
        new Promise((_, reject) => setTimeout(() => reject(new Error('timeout')), 5000))
      ]);
      const ad = await ar.json();
      const auditEl = document.getElementById('orderDetailAudit');
      if (ad.audit) {
        const auditId = 'audit_' + orderId;
        auditEl.innerHTML = '<div style="display:flex;justify-content:space-between;align-items:center"><div class="order-detail-section-title" style="margin-bottom:0">Audit Report</div><button onclick="downloadAudit(\'' + orderId + '\')" style="background:var(--bg-deep);border:1px solid var(--border);color:var(--text);padding:4px 12px;border-radius:4px;cursor:pointer;font-size:11px;font-weight:500">Download</button></div><pre id="' + auditId + '" style="margin-top:12px">' + escapeHtml(ad.audit) + '</pre>';
      } else {
        auditEl.innerHTML = '<div class="order-detail-section-title">Audit Report</div><div style="color:var(--text-muted);font-size:12px">No audit report available.</div>';
      }
    } catch (e) {
      const auditEl = document.getElementById('orderDetailAudit');
      if (auditEl) auditEl.innerHTML = '<div class="order-detail-section-title">Audit Report</div><div style="color:var(--text-muted);font-size:12px">No audit report available.</div>';
    }
  } catch (e) {
    document.getElementById('orderDetailContent').innerHTML = '<div class="orders-empty">Error loading order: ' + escapeHtml(e.message) + '</div>';
  }
}

// Wire nav items
document.querySelectorAll('.sb-nav-item[data-action="orders"]').forEach(el => {
  el.addEventListener('click', showOrdersView);
  el.addEventListener('keydown', (e) => { if (e.key === 'Enter') showOrdersView(); });
});
document.querySelectorAll('.sb-nav-item[data-action="new"]').forEach(el => {
  el.addEventListener('click', startNewSession);
  el.addEventListener('keydown', (e) => { if (e.key === 'Enter') startNewSession(); });
});
document.querySelectorAll('.sb-nav-item[data-action="settings"]').forEach(el => {
  el.addEventListener('click', () => { const m = document.getElementById('settingsModal'); if (m) m.classList.add('open'); });
  el.addEventListener('keydown', (e) => { if (e.key === 'Enter') { const m = document.getElementById('settingsModal'); if (m) m.classList.add('open'); } });
});

// Download audit report as .txt file
function downloadAudit(orderId) {
  const pre = document.getElementById('audit_' + orderId);
  if (!pre) return;
  const text = pre.textContent || '';
  const blob = new Blob([text], { type: 'text/plain' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'audit_' + orderId + '.txt';
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(a.href);
}

// Track active nav item
function setActiveNav(action) {
  document.querySelectorAll('.sb-nav-item').forEach(el => {
    el.classList.remove('active');
    if (el.dataset.action === action) el.classList.add('active');
  });
}

async function sendMessage() {
  const query = chatInput.value.trim();
  if (!query || isRunning) return;
  isRunning = true;
  sendBtn.disabled = true;
  chatInput.value = '';
  lastQuery = query;
  addUserMessage(query);
  resetRoute();
  setStep(1);

  const thinking = addThinkingMessage('Parsing your request…');
  try {
    updateThinking(thinking, 'Searching the catalog for matching products…');
    const r = await fetch('/api/intent', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ query, session_id: currentSessionId })
    });
    const d = await r.json();
    removeThinking(thinking);

    if (d.session_id) currentSessionId = d.session_id;

    if (!d.success) {
      showToast(d.error || 'Failed to parse intent', 'error');
      const msg = d.detail ? `${d.detail}` : (d.error || 'unknown');
      let friendly = msg;
      if (d.error === 'cart_empty') {
        friendly = 'I understood your request, but I could not match any products from our catalog. Try naming specific items like "5 apples" or "2 chicken breasts".';
      }
      addHermesMessage(`<b>I couldn't build a cart:</b> ${escapeHtml(friendly)}`);
      return;
    }

    const newItems = d.cart || [];
    if (pendingCart && pendingCart.length > 0) {
      // Merge new items into existing cart by name; increase quantity if present.
      for (const it of newItems) {
        const existing = pendingCart.find(p => p.name === it.name);
        if (existing) {
          existing.quantity += it.quantity || 1;
          existing.total_cents = (existing.unit_cents || 0) * existing.quantity;
        } else {
          pendingCart.push(it);
        }
      }
    } else {
      pendingCart = newItems;
    }
    const mergedTotal = pendingCart.reduce((sum, it) => sum + (it.total_cents || 0), 0);
    const itemCount = pendingCart.reduce((sum, it) => sum + (it.quantity || 1), 0);
    const mergeMessage = `I updated your cart — you now have **${itemCount}** item${itemCount !== 1 ? 's' : ''} totaling **RM${(mergedTotal/100).toFixed(2)}**.`;
    renderCart(pendingCart, mergedTotal, mergeMessage);
  } catch (err) {
    removeThinking(thinking);
    addHermesMessage(`<b>Error:</b> ${escapeHtml(err.message || String(err))}`);
  } finally {
    isRunning = false;
    sendBtn.disabled = false;
  }
}

function formatCents(c) {
  const n = Number(c);
  if (!isFinite(n)) return '—';
  return 'RM' + (n / 100).toFixed(2);
}

function setCardText(id, text) {
  const el = document.getElementById(id);
  if (!el) return;
  const empty = text == null || text === '' || text === '—' || text === '-';
  el.textContent = empty ? '—' : text;
  el.classList.toggle('kv-empty', empty);
  const row = el.closest('.kv-row');
  if (row) row.classList.toggle('has-value', !empty);
}
function setKvVal(id, value) { setCardText(id, value); }

// Parse a natural-language buyer request into a coarse intent object.
// Used to pre-fill the Extracted Intent card from the most recent query.
function parseIntentFromQuery(q) {
  if (!q) return null;
  const text = String(q).trim();
  if (!text) return null;
  const out = { item: null, quantity: null, maxPrice: null, merchant: null };
  // Merchant
  const m = text.match(/\bfrom\s+(bob|alice)(?:'s)?(?:\s+pc\s+parts|\s+office\s+supplies)?/i);
  if (m) {
    const who = m[1].toLowerCase();
    out.merchant = who === 'bob' ? "Nous Market" : "Nous Market";
  } else if (/\bbob\b/i.test(text)) {
    out.merchant = "Nous Market";
  }
  // Max price: under/below/less than/max/at most/≤/<= RM X  OR  rm X  OR  $X.
  // Capture the FULL match string so we can subtract it before hunting for quantity.
  const priceRegex = /(?:under|below|less\s+than|max(?:\s+price)?|at\s+most|budget|≤|<=)\s*(?:rm|myr|\$)?\s*[0-9]+(?:\.[0-9]+)?|\b(?:rm|myr|\$)\s*[0-9]+(?:\.[0-9]+)?/i;
  const pm = text.match(priceRegex);
  if (pm) {
    const num = pm[0].match(/[0-9]+(?:\.[0-9]+)?/);
    if (num) {
      const cents = Math.round(parseFloat(num[0]) * 100);
      out.maxPrice = 'RM' + (cents/100).toFixed(2);
    }
  }
  // Quantity: look for explicit units markers ("X units", "X pcs", "X pairs", "buy 2", "qty N").
  // Skip numbers that appeared in the price clause above.
  let stripped = text;
  if (pm) stripped = stripped.replace(pm[0], ' ');
  const explicitQty = stripped.match(/\b(?:qty|quantity)\s*[:=]?\s*(\d+)/i)
                  || stripped.match(/\b(\d+)\s*(?:units?|pcs?|pieces?|pairs?|sets?|bundles?|boxes?|packs?)\b/i)
                  || stripped.match(/^(?:please\s+)?(?:i\s+)?(?:want|need|to\s+)?(?:can\s+you\s+)?(?:could\s+you\s+)?(?:please\s+)?(?:go\s+ahead\s+and\s+)?(?:buy|purchase|get|order|find|search\s+for|grab|pick\s+up)\s+(\d+)\b/i);
  if (explicitQty) {
    out.quantity = parseInt(explicitQty[1], 10);
  } else {
    // No explicit units marker — don't treat bare numbers as quantity.
    // A bare number like "150" with no unit is almost always part of a price
    // the regex missed, not a quantity.
    out.quantity = 1;
  }
  // Item: strip leading verbs, merchant clauses, and quantifiers, take the rest
  let item = text
    .replace(/^(please\s+)?(i\s+)?(want|need|to\s+)?(can\s+you\s+)?(could\s+you\s+)?(please\s+)?(go\s+ahead\s+and\s+)?(buy|purchase|get|order|find|search\s+for|grab|pick\s+up)\s+/i, '')
    .replace(/\b\d+\s*(?:units?|x|pcs?|pieces?|pairs?|sets?)?\b/ig, '')
    .replace(/\b(?:from|bob(?:'s)?(?:\s+pc\s+parts)?|alice(?:'s)?(?:\s+office\s+supplies)?)\b/ig, '')
    .replace(/\b(?:under|below|less\s+than|max(?:\s+price)?|at\s+most|budget|≤|<=)\s*(?:rm|myr|\$)?\s*[0-9]+(?:\.[0-9]+)?/ig, '')
    .replace(/\b(?:rm|myr|\$)\s*[0-9]+(?:\.[0-9]+)?/ig, '')
    .replace(/\b(?:for\s+(?:me|us|the\s+office))\b/ig, '')
    .replace(/[?.!,]+$/g, '')
    .replace(/\s+/g, ' ')
    .trim();
  if (item && item.length < 80) {
    out.item = item.charAt(0).toUpperCase() + item.slice(1);
  }
  return (out.item || out.quantity || out.maxPrice || out.merchant) ? out : null;
}

// Parse a markdown price table cell like "| RM129.00 |" out of an LLM message.
// Tries to find the product price, not the budget amount (which appears with "under"/"below").
function parsePriceFromMessage(msg) {
  if (!msg) return null;
  const text = String(msg);
  // Strategy 1: Look for prices in markdown table cells: | RM25.00 | or | **RM25.00** |
  const tableMatches = text.match(/\|\s*\**\s*RM\s*([0-9]+(?:\.[0-9]+)?)\s*\**\s*\|/gi);
  if (tableMatches && tableMatches.length > 0) {
    // Take the first table cell price (usually the cheapest/best offer)
    const m = tableMatches[0].match(/RM\s*([0-9]+(?:\.[0-9]+)?)/i);
    if (m) {
      const n = parseFloat(m[1]);
      if (isFinite(n) && n > 0) return 'RM' + n.toFixed(2);
    }
  }
  // Strategy 2: Find all RM prices and return the first one NOT preceded by "under"/"below"/"max"/"budget"
  const allPrices = [...text.matchAll(/RM\s*([0-9]+(?:\.[0-9]+)?)/gi)];
  for (const match of allPrices) {
    const idx = match.index;
    const before = text.slice(Math.max(0, idx - 20), idx).toLowerCase();
    if (!/under|below|less\s+than|max|at\s+most|budget/.test(before)) {
      const n = parseFloat(match[1]);
      if (isFinite(n) && n > 0) return 'RM' + n.toFixed(2);
    }
  }
  // Fallback: first RM price
  const m = text.match(/RM\s*([0-9]+(?:\.[0-9]+)?)/i);
  if (m) {
    const n = parseFloat(m[1]);
    if (isFinite(n) && n > 0) return 'RM' + n.toFixed(2);
  }
  return null;
}
function parseMerchantFromMessage(msg) {
  if (!msg) return null;
  // Pull the first merchant cell from a markdown table that lists products/prices.
  const tableMatch = msg.match(/\|\s*([^|\n]+?)\s*\|[^|]*USB-C/i);
  if (tableMatch) {
    const name = tableMatch[1].trim();
    if (name && !/^merchant$/i.test(name) && !/product/i.test(name)) return name;
  }
  // Fallback to explicit merchant names in the text.
  if (/bob'?s\s+fresh\s+market/i.test(msg)) return "Nous Market";
  return null;
}
function applyIntentFromQuery(q) {
  const parsed = parseIntentFromQuery(q);
  const src = document.getElementById('intentSource');
  if (src) src.textContent = parsed && parsed.item ? 'From: ' + parsed.item : 'Awaiting your request';
  if (parsed) {
    if (parsed.item) setCardText('intentItem', parsed.item);
    if (parsed.quantity) setCardText('intentQty', parsed.quantity);
    if (parsed.maxPrice) setCardText('intentPrice', parsed.maxPrice);
    if (parsed.merchant) setCardText('intentMerchant', parsed.merchant);
  } else {
    if (src) src.textContent = 'Awaiting your request';
  }
}

function clearStaticActivity() {
  const feed = document.getElementById('activityFeed');
  if (!feed) return;
  while (feed.firstChild) feed.removeChild(feed.firstChild);
}
clearStaticActivity();

async function acceptOffer() {
  if (isRunning) return;
  if (!lastQuery) {
    addHermesMessage('<b>Send a request first.</b> Then I can quote you an offer to accept.');
    return;
  }
  if (!lastOfferCard) {
    addHermesMessage('<i>No quoted offer yet — send a request first so I can find a product for you.</i>');
    return;
  }
  // Show a review panel in chat — user must click Pay Now to actually charge
  const product = lastOfferCard.product || '—';
  const merchant = lastOfferCard.merchant || '—';
  const unitPrice = lastOfferCard.unit_cents != null ? formatCents(lastOfferCard.unit_cents) : '—';
  const qty = lastOfferCard.qty || 1;
  const total = lastOfferCard.total_cents != null ? formatCents(lastOfferCard.total_cents) : (lastOfferCard.unit_cents != null ? formatCents(lastOfferCard.unit_cents * qty) : '—');

  addHermesMessage(`<div class="pay-review">
    <div class="pay-review-title">Review your order</div>
    <div class="pay-review-row"><span>Product</span><span>${escapeHtml(product)}</span></div>
    <div class="pay-review-row"><span>Merchant</span><span>${escapeHtml(merchant)}</span></div>
    <div class="pay-review-row"><span>Unit Price</span><span>${escapeHtml(unitPrice)}</span></div>
    <div class="pay-review-row"><span>Quantity</span><span>${qty}</span></div>
    <div class="pay-review-row pay-review-total"><span>Total</span><span>${escapeHtml(total)}</span></div>
    <div class="pay-review-status">⚡ Instant Payment — your card will be charged immediately via Stripe (test mode)</div>
    <button class="btn-pay-now" onclick="payNow()">Pay Now — ${escapeHtml(total)}</button>
    <button class="btn-cancel-review" onclick="this.closest('.msg').remove()">Cancel</button>
  </div>`);
  if (acceptBtn) acceptBtn.disabled = true;
}

async function payNow() {
  if (isRunning) return;
  if (!lastQuery) {
    showToast('No active request to pay for', 'error');
    return;
  }
  if (!lastOfferCard || !lastOfferCard.total_cents) {
    showToast('No offer to pay for', 'error');
    return;
  }
  const totalRM = lastOfferCard.total_cents / 100;
  if (userSettings.dailyCapRM > 0 && totalRM > userSettings.dailyCapRM) {
    showToast(`Total RM${totalRM.toFixed(2)} exceeds your daily cap of RM${userSettings.dailyCapRM}`, 'error');
    return;
  }
  isRunning = true;
  acceptBtn.disabled = true;
  negotiateBtn.disabled = true;
  alternativesBtn.disabled = true;
  sendBtn.disabled = true;
  addActivity('Processing payment', formatTime());
  setStep(4);
  const spinner = addSpinner();
  try {
    const r = await fetch('/api/confirm', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ query: lastQuery, confirmed: true, session_id: currentSessionId, settings: userSettings, quantity: lastOfferCard.qty || 1 })
    });
    const d = await r.json();
    if (spinner.parentNode) chat.removeChild(spinner);
    if (d.session_id) currentSessionId = d.session_id;
    if (!d.success) {
      showToast(d.error || 'Payment failed', 'error');
      addHermesMessage(`<b>Payment failed:</b> ${escapeHtml(d.error || 'unknown')}`);
      return;
    }
    if (d.mode === 'llm_agent') {
      addHermesMessage(md(d.message || 'Payment confirmed.'));
      const toolCalls = (d.trace && d.trace.tool_calls) || [];
      if (toolCalls.length > 0) addToolTrace(toolCalls);
      const buyCall = toolCalls.find(tc => tc.tool === 'buy' && tc.result_summary && tc.result_summary.order_id);
      if (buyCall) {
        const rs = buyCall.result_summary || {};
        lastOffer = Object.assign({}, lastOfferCard || {}, {
          order_id: rs.order_id,
          merchant: (lastOfferCard && lastOfferCard.merchant) || d.selected_merchant || '—',
          raw: d,
        });
        setCardText('bestOrder', rs.order_id || '—');
        if (lastOffer.merchant) setCardText('bestSeller', lastOffer.merchant);
        addActivity(`Order ${rs.order_id || 'placed'}`, formatTime());
        refreshPurchaseKpis();
        refreshOrderBook();
        showToast('Payment successful — ' + (rs.order_id || ''), 'success');
        addHermesMessage(`<div class="order-success-card">
          <div class="order-success-title">✓ Payment successful</div>
          <div class="order-success-row"><span>Order ID</span><span class="mono">${escapeHtml(rs.order_id || '—')}</span></div>
          <div class="order-success-row"><span>Product</span><span>${escapeHtml(lastOfferCard?.product || '—')}</span></div>
          <div class="order-success-row"><span>Total</span><span class="green">${escapeHtml(lastOfferCard?.total_cents != null ? formatCents(lastOfferCard.total_cents) : '—')}</span></div>
          <div class="order-success-actions">
            <button class="btn-view-order" onclick="showOrderDetails('${escapeHtml(rs.order_id || '')}')">View order details →</button>
          </div>
        </div>`);
      } else {
        addActivity('Payment acknowledged', formatTime());
      }
      return;
    }
    addHermesMessage(md(d.message || 'Payment confirmed.'));
  } catch (err) {
    if (spinner.parentNode) chat.removeChild(spinner);
    showToast(err.message || 'Payment error', 'error');
    addHermesMessage(`<b>Error:</b> ${escapeHtml(err.message || String(err))}`);
  } finally {
    isRunning = false;
    acceptBtn.disabled = false;
    negotiateBtn.disabled = false;
    alternativesBtn.disabled = false;
    sendBtn.disabled = false;
    chatInput.focus();
  }
}

function negotiate() {
  if (!lastQuery) {
    addHermesMessage('<b>Send a request first.</b> I need a quoted offer to negotiate.');
    return;
  }
  const followup = `Negotiate a better price for: ${lastQuery}. Ask the seller for a discount or matched price; do not buy yet.`;
  chatInput.value = followup;
  isAutoNegotiateFollowup = true;
  sendMessage();
}

function findAlternatives() {
  if (!lastQuery) {
    addHermesMessage('<b>Send a request first.</b> I need a quoted offer to find alternatives for.');
    return;
  }
  const followup = `Find alternative options for: ${lastQuery}. Compare at least 3 sellers if possible; do not buy yet.`;
  chatInput.value = followup;
  sendMessage();
}

sendBtn.addEventListener('click', sendMessage);
chatInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') sendMessage(); });
if (acceptBtn) acceptBtn.addEventListener('click', acceptOffer);
if (negotiateBtn) negotiateBtn.addEventListener('click', negotiate);
if (alternativesBtn) alternativesBtn.addEventListener('click', findAlternatives);

chat.addEventListener('click', (e) => {
  const row = e.target.closest('tr');
  if (!row) return;
  const table = row.closest('table');
  if (!table) return;
  // Only product catalog tables: rows with at least two cells and a price in the second cell.
  const cells = row.querySelectorAll('td');
  if (cells.length < 2) return;
  const product = cells[0].textContent.trim();
  const priceText = cells[1].textContent.trim();
  if (!/RM\s*[0-9]/.test(priceText)) return;
  if (!product || product.toLowerCase().includes('item')) return;

  // Find merchant from the nearest preceding heading in the same message bubble.
  const bubble = row.closest('.msg-bubble');
  let merchant = '';
  if (bubble) {
    const headings = bubble.querySelectorAll('h3, h4, p, strong, li');
    for (const h of headings) {
      const text = h.textContent;

    }
  }

  const merchantClause = merchant ? ` from ${merchant}` : '';
  chatInput.value = `Buy ${product}${merchantClause}`;
  addActivity('User selected product from list');
  sendMessage();
});

// Ensure the Accept Offer button is enabled whenever a live offer is present.
function updateOfferButtons(hasOffer) {
  if (acceptBtn) { acceptBtn.disabled = !hasOffer; }
  if (negotiateBtn) { negotiateBtn.disabled = !hasOffer; }
  if (alternativesBtn) { alternativesBtn.disabled = !hasOffer; }
}

// Chat view state: 3 modes — 'normal' (default), 'expanded' (chat fills viewport,
// lower panels hidden), 'minimized' (chat hidden, floating bar at top of
// lower-panels area with a snippet of the latest message).

chatInput.focus();
refreshKpis();
refreshPurchaseKpis();
refreshRecentSessions();
refreshRecentActivity();
setInterval(refreshRecentActivity, 10000);
// P1: periodic refresh so KPIs and activity stay current without a manual reload.
setInterval(refreshKpis, 10000);
setInterval(refreshPurchaseKpis, 10000);


// P4: order details modal
async function showOrderDetails(orderId) {
  const modal = document.getElementById('orderModal');
  const orderIdEl = document.getElementById('modalOrderId');
  const summaryEl = document.getElementById('modalSummary');
  const paymentEl = document.getElementById('modalPayment');
  const auditEl = document.getElementById('modalAudit');
  if (!modal || !orderId) return;
  orderIdEl.textContent = orderId;
  summaryEl.innerHTML = '<span class="k">Loading…</span>';
  paymentEl.innerHTML = '<span class="k">Loading…</span>';
  auditEl.textContent = 'Loading…';
  auditEl.classList.add('empty');
  // Reset cancel/auto-charged sections
  const cancelSec = document.getElementById('modalCancelSection');
  const autoSec = document.getElementById('modalAutoChargedSection');
  if (cancelSec) cancelSec.style.display = 'none';
  if (autoSec) autoSec.style.display = 'none';
  modal.classList.add('open');

  try {
    const r = await fetch('/api/order/' + encodeURIComponent(orderId));
    const d = await r.json();
    if (!d.order) {
      summaryEl.innerHTML = '<span class="k">Not found</span>';
      paymentEl.innerHTML = '<span class="k">—</span>';
      return;
    }
    const o = d.order;
    const pay = o.payment || {};
    const total = (o.total_amount != null) ? `RM${(o.total_amount/100).toFixed(2)}` : '—';
    const items = o.line_items || [];
    const itemName = i => escapeHtml(i.description || i.name || '—');
    const itemTotal = i => {
      if (i.line_total_cents != null) return 'RM' + (i.line_total_cents/100).toFixed(2);
      if (i.unit_amount != null && i.quantity != null) return 'RM' + ((i.unit_amount * i.quantity)/100).toFixed(2);
      if (i.totals && i.totals.length) {
        const totalEntry = i.totals.find(t => t.type === 'total');
        if (totalEntry) return 'RM' + (totalEntry.amount/100).toFixed(2);
      }
      return '—';
    };
    const itemsHtml = items.length > 0
      ? `<div style="margin:12px 0"><div class="modal-section-title">Items</div><table class="modal-items-table"><thead><tr><th>Item</th><th>Qty</th><th>Unit</th><th>Total</th></tr></thead><tbody>${items.map(i => {
        const lineName = escapeHtml(i.description || i.name || '—');
        const qty = escapeHtml(String(i.quantity || 1));
        const unit = i.unit_amount != null ? 'RM' + (i.unit_amount/100).toFixed(2) : '—';
        return `<tr><td>${lineName}</td><td>${qty}</td><td>${unit}</td><td>${itemTotal(i)}</td></tr>`;
      }).join('')}</tbody></table></div>`
      : '';
    summaryEl.innerHTML = [
      ['Status',     `<span class="v">${escapeHtml(o.status || '—')}</span>`],
      ['Merchant',   `<span class="v">${escapeHtml(o.merchant_name || o.merchant_id || '—')}</span>`],
      ['Total',      `<span class="v green">${escapeHtml(total)}</span>`],
      ['Created',    `<span class="v">${escapeHtml(formatOrderTime(o.created_at) + '  ' + new Date((o.created_at||0)*1000).toLocaleDateString())}</span>`],
    ].map(([k, v]) => `<div class="k">${escapeHtml(k)}</div>${v}`).join('') + itemsHtml;

    // Show cancel or auto-charged section based on status
    const orderStatus = (o.status || '').toLowerCase();
    const paymentMode = pay.payment_mode || (pay.status === 'succeeded' ? 'auto_pay' : '');
    if (orderStatus === 'pending' && cancelSec) {
      cancelSec.style.display = 'block';
      const cancelBtn = document.getElementById('modalCancelBtn');
      if (cancelBtn) cancelBtn.onclick = () => cancelOrder(orderId);
    } else if (paymentMode === 'auto_pay' || pay.status === 'succeeded') {
      if (autoSec) autoSec.style.display = 'block';
    }
    paymentEl.innerHTML = [
      ['PSP',          `<span class="v">${escapeHtml(pay.psp || '—')}</span>`],
      ['Status',       `<span class="v">${escapeHtml(pay.status || '—')}</span>`],
      ['Environment',  `<span class="v">${escapeHtml(pay.environment || '—')}</span>`],
      ['Method',       `<span class="v">${escapeHtml(pay.payment_method || '—')}</span>`],
      ['Stripe PI',    `<span class="v">${escapeHtml(pay.stripe_payment_intent_id || '—')}</span>`],
    ].map(([k, v]) => `<div class="k">${escapeHtml(k)}</div>${v}`).join('');
  } catch (e) {
    summaryEl.innerHTML = `<span class="k">Error: ${escapeHtml(e.message || String(e))}</span>`;
  }

  // Audit with timeout
  try {
    const r = await Promise.race([
      fetch('/api/order/' + encodeURIComponent(orderId) + '/audit'),
      new Promise((_, reject) => setTimeout(() => reject(new Error('timeout')), 5000))
    ]);
    const ad = await r.json();
    if (ad.audit) {
      auditEl.textContent = ad.audit;
      auditEl.classList.remove('empty');
    } else {
      auditEl.textContent = 'No audit report available for this order.';
      auditEl.classList.add('empty');
    }
  } catch (e) {
    auditEl.textContent = 'No audit report available for this order.';
    auditEl.classList.add('empty');
  }
}
function hideOrderDetails() {
  const modal = document.getElementById('orderModal');
  if (modal) modal.classList.remove('open');
}

async function cancelOrder(orderId) {
  if (!orderId) return;
  if (!confirm('Are you sure you want to cancel order ' + orderId + '?')) return;
  try {
    const r = await fetch('/api/cancel_order', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ order_id: orderId })
    });
    const d = await r.json();
    if (d.error) {
      showToast(d.detail || d.error, 'error');
    } else {
      showToast('Order ' + orderId + ' cancelled', 'success');
      hideOrderDetails();
      setTimeout(refreshOrderBook, 400);
      setTimeout(refreshPurchaseKpis, 400);
    }
  } catch (e) {
    showToast('Cancel failed: ' + e.message, 'error');
  }
}
document.getElementById('orderbookGrid').addEventListener('click', (e) => {
  const card = e.target.closest('.order-card');
  if (card && card.dataset.orderId) showOrderDetails(card.dataset.orderId);
});
document.getElementById('modalCloseBtn').addEventListener('click', hideOrderDetails);
document.getElementById('orderModal').addEventListener('click', (e) => {
  if (e.target.id === 'orderModal') hideOrderDetails();
});
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') hideOrderDetails(); });

// === P5: Toast notifications ===
function showToast(message, variant) {
  variant = variant || 'info';
  const container = document.getElementById('toastContainer');
  if (!container) return;
  const t = document.createElement('div');
  t.className = 'toast toast-' + variant + ' show';
  const icons = { error: '✕', success: '✓', info: 'i', warning: '!' };
  t.innerHTML = `<span class="toast-icon">${icons[variant] || 'i'}</span><span class="toast-msg"></span><button class="toast-close" aria-label="Dismiss">×</button>`;
  t.querySelector('.toast-msg').textContent = message;
  const dismiss = () => { t.classList.remove('show'); setTimeout(() => t.remove(), 300); };
  t.querySelector('.toast-close').addEventListener('click', dismiss);
  container.appendChild(t);
  setTimeout(dismiss, 4000);
}
function showRetry(message) {
  const m = document.createElement('div');
  m.className = 'msg';
  m.innerHTML = `<div class="msg-avatar" style="width:28px;height:28px"><svg><use href="#i-binoculars"/></svg></div><div class="msg-bubble"><div class="msg-content">${escapeHtml(message || 'Request failed.')}</div><div style="margin-top:10px"><button class="btn-accept" id="retryLastBtn">Retry last request</button></div></div>`;
  chat.appendChild(m);
  chat.scrollTop = chat.scrollHeight;
  const btn = m.querySelector('#retryLastBtn');
  if (btn) btn.addEventListener('click', () => { m.remove(); if (lastQuery) { chatInput.value = lastQuery; sendMessage(); } });
}

// === P6: Settings modal (localStorage persistence) ===
const SETTINGS_KEY = 'nemohermes:settings';
let userSettings = { autoNegotiate: false, dailyCapRM: 0, preferredSeller: 'any' };
function loadSettings() {
  try {
    const raw = localStorage.getItem(SETTINGS_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (typeof parsed === 'object' && parsed !== null) Object.assign(userSettings, parsed);
    }
  } catch (e) { console.warn('settings parse failed', e); }
}
function saveSettings() {
  try { localStorage.setItem(SETTINGS_KEY, JSON.stringify(userSettings)); } catch (e) {}
}
function openSettings() {
  const m = document.getElementById('settingsModal');
  if (!m) return;
  // hydrate the form from current settings
  const tog = document.getElementById('settingsAutoNegotiateToggle');
  const cap = document.getElementById('settingsDailyCap');
  const sel = document.getElementById('settingsPreferredSeller');
  if (tog) { tog.classList.toggle('on', !!userSettings.autoNegotiate); tog.setAttribute('aria-checked', userSettings.autoNegotiate ? 'true' : 'false'); }
  if (cap) cap.value = String(userSettings.dailyCapRM || 0);
  if (sel) sel.value = userSettings.preferredSeller || 'any';
  m.classList.add('open');
  // Focus the first interactive element for accessibility.
  setTimeout(() => { if (tog) tog.focus(); }, 50);
}
function closeSettings() {
  const m = document.getElementById('settingsModal');
  if (m) m.classList.remove('open');
}
function commitSettings() {
  const tog = document.getElementById('settingsAutoNegotiateToggle');
  const cap = document.getElementById('settingsDailyCap');
  const sel = document.getElementById('settingsPreferredSeller');
  if (tog) {
    const on = tog.classList.contains('on');
    userSettings.autoNegotiate = on;
    tog.setAttribute('aria-checked', on ? 'true' : 'false');
  }
  if (cap) {
    const n = parseInt(cap.value, 10);
    userSettings.dailyCapRM = (isFinite(n) && n >= 0) ? n : 0;
  }
  if (sel) userSettings.preferredSeller = sel.value || 'any';
  saveSettings();
  syncSidebarFromSettings();
  showToast('Settings saved', 'success');
  closeSettings();
}
function syncSidebarFromSettings() {
  const sub = document.getElementById('sidebarSubAuto');
  const toggle = document.getElementById('sidebarAutoToggle');
  const subSpending = document.getElementById('sidebarSubSpending');
  const subSellers = document.getElementById('sidebarSubSellers');
  if (sub) sub.textContent = userSettings.autoNegotiate ? 'On — let Hermes counter-offer' : 'Off — accept at quoted price';
  if (toggle) { toggle.classList.toggle('on', !!userSettings.autoNegotiate); toggle.setAttribute('aria-checked', userSettings.autoNegotiate ? 'true' : 'false'); }
  if (subSpending) subSpending.textContent = userSettings.dailyCapRM > 0 ? `RM${userSettings.dailyCapRM}/day cap` : 'No limit';
  const sellerNames = { any: 'Any trusted seller', bob: "Nous Market" };
  if (subSellers) subSellers.textContent = sellerNames[userSettings.preferredSeller] || sellerNames.any;
}
// Sidebar row click → open settings modal
document.querySelectorAll('.settings-clickable').forEach(row => {
  row.addEventListener('click', () => openSettings());
  row.setAttribute('role', 'button');
  row.setAttribute('tabindex', '0');
  row.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openSettings(); } });
});
const _settingsSaveBtn = document.getElementById('settingsSaveBtn');
if (_settingsSaveBtn) _settingsSaveBtn.addEventListener('click', commitSettings);
const _settingsCancelBtn = document.getElementById('settingsCancelBtn');
if (_settingsCancelBtn) _settingsCancelBtn.addEventListener('click', closeSettings);
const _settingsCloseBtn = document.getElementById('settingsCloseBtn');
if (_settingsCloseBtn) _settingsCloseBtn.addEventListener('click', closeSettings);
const _settingsToggle = document.getElementById('settingsAutoNegotiateToggle');
if (_settingsToggle) _settingsToggle.addEventListener('click', () => {
  _settingsToggle.classList.toggle('on');
  const on = _settingsToggle.classList.contains('on');
  _settingsToggle.setAttribute('aria-checked', on ? 'true' : 'false');
});
const _settingsModal = document.getElementById('settingsModal');
if (_settingsModal) _settingsModal.addEventListener('click', (e) => { if (e.target.id === 'settingsModal') closeSettings(); });

// === P3.4: View order link click delegation ===
// Use document-level delegation because the real click target may be a text
// node inside the <a> (e.target.closest(...) returns null for text nodes).
document.addEventListener('click', (e) => {
  const link = e.target.closest && e.target.closest('a');
  if (!link) return;
  if (link.classList.contains('view-order-link')) {
    e.preventDefault();
    const orderId = link.getAttribute('data-order');
    if (orderId) showOrderDetails(orderId);
    return;
  }
  const action = link.getAttribute('data-action');
  if (action === 'open-settings') {
    e.preventDefault();
    openSettings();
  }
});

// === P7: Esc closes settings modal too ===
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    const m = document.getElementById('settingsModal');
    if (m && m.classList.contains('open')) closeSettings();
  }
});

// === Load settings on boot ===
loadSettings();
syncSidebarFromSettings();
refreshNotifications();
setInterval(refreshNotifications, 30000); // Check every 30s
const _welcomeTime = document.getElementById('welcomeTime');
if (_welcomeTime) _welcomeTime.textContent = formatTime();



</script>

</body>
</html>
'''


def main():
    server = ThreadedHTTPServer(("0.0.0.0", PORT), BuyerDashboardHandler)
    print(f"[buyer-dashboard] listening on http://0.0.0.0:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[buyer-dashboard] shutting down")


if __name__ == "__main__":
    main()
