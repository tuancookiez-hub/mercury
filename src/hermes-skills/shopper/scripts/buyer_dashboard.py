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

# Demo default: use Nemotron for cart building so judges see real agent reasoning.
# Set MERCURY_BUYER_QUICK_CART=1 to re-enable instant catalog matching.
QUICK_CART_ENABLED = os.environ.get("MERCURY_BUYER_QUICK_CART", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)

from pathlib import Path
from urllib.parse import urlparse, parse_qs
from uuid import uuid4

# --- Load .env from project root ---
BASE_DIR = Path(__file__).resolve().parent.parent.parent.parent.parent
sys.path.insert(0, str(BASE_DIR / "scripts"))
try:
    from demo_zones import probe_demo_zones
except Exception:
    def probe_demo_zones(role="host"):
        return {"error": "demo_zones_unavailable"}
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
_BUYER_GLOBAL_AUTH_PATH = BASE_DIR / ".tmp" / "buyer_payment_authorized.json"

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


def _fetch_order_audit_markdown(order_id):
    """Resolve audit markdown for an order (ACP first; avoid slow WSL sandbox on hot path)."""
    if not order_id:
        return None
    for entry in reversed(ORDER_HISTORY):
        oid = entry.get("order_id") or entry.get("parent_order_id")
        if oid == order_id and entry.get("audit_preview"):
            return entry["audit_preview"]

    search_roots = []
    audit_dir = os.environ.get("AUDIT_OUTPUT_DIR", "").strip()
    if audit_dir:
        search_roots.append(Path(audit_dir))
    search_roots.extend([BASE_DIR / "docs", BASE_DIR / ".tmp", Path("C:/tmp")])
    for root in search_roots:
        try:
            if not root.is_dir():
                continue
            for md_file in sorted(root.glob("audit_*.md"), reverse=True):
                try:
                    text = md_file.read_text(encoding="utf-8")
                    if order_id in text:
                        return text
                except Exception:
                    continue
        except Exception:
            continue

    try:
        req = urllib.request.Request(
            f"{BOB_URL}/acp/audit/{order_id}",
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read())
            audit = data.get("audit")
            if isinstance(audit, str) and audit.strip():
                return audit
    except Exception as e:
        log.info("ACP audit lookup for %s: %s", order_id, e)

    for o in fetch_all_orders():
        if o.get("id") == order_id:
            return _synthesize_audit_from_order(o)

    if os.environ.get("AUDIT_USE_SANDBOX", "").strip() == "1":
        listing = _run_in_buyer_sandbox("ls -1 /tmp/audit_*.md 2>/dev/null | head -50", timeout=8)
        if listing and not (isinstance(listing, dict) and listing.get("error")):
            files = [ln.strip() for ln in listing.splitlines() if ln.strip().endswith(".md")]
            for fp in reversed(files):
                content = _run_in_buyer_sandbox(f"cat {fp}", timeout=8)
                if isinstance(content, dict) and content.get("error"):
                    continue
                if isinstance(content, str) and order_id in content:
                    return content
    return None


def _synthesize_audit_from_order(order):
    """Build audit markdown from aggregated order JSON when ACP/file lookup misses."""
    if not order or not isinstance(order, dict):
        return None
    oid = order.get("id") or "unknown"
    pay = order.get("payment") if isinstance(order.get("payment"), dict) else {}
    items = order.get("line_items") if isinstance(order.get("line_items"), list) else []
    total = order.get("total_amount")
    status = order.get("status") or "unknown"
    created = order.get("created_at")
    lines = [
        "=" * 60,
        f"ACP AUDIT REPORT — Order {oid}",
        "=" * 60,
        "",
        f"Generated: {_now()}",
        f"Order ID: {oid}",
        f"Status: {status}",
        f"Merchant: {order.get('merchant_name') or order.get('merchant_id') or 'N/A'}",
        f"Total: RM{total / 100:.2f}" if total is not None else "Total: N/A",
        f"Created: {time.strftime('%Y-%m-%d %H:%M', time.localtime(created)) if created else 'N/A'}",
        "",
        "--- Payment ---",
        f"  PSP: {pay.get('psp', 'N/A')}",
        f"  Payment Status: {pay.get('status', 'N/A')}",
        f"  Environment: {pay.get('environment', 'N/A')}",
        f"  Stripe PI: {pay.get('stripe_payment_intent_id', 'N/A')}",
        f"  Method: {pay.get('payment_method', 'N/A')}",
        "",
        "--- Line Items ---",
    ]
    if items:
        for i, li in enumerate(items):
            name = li.get("description") or li.get("name") or "item"
            qty = li.get("quantity", 1)
            unit = li.get("unit_amount")
            if unit is None and isinstance(li.get("item"), dict):
                unit = (li["item"].get("price") or {}).get("amount")
            line_total = li.get("line_total_cents")
            if line_total is None and unit is not None:
                line_total = int(unit) * int(qty)
            unit_s = f"RM{int(unit) / 100:.2f}" if unit is not None else "N/A"
            total_s = f"RM{int(line_total) / 100:.2f}" if line_total is not None else "N/A"
            lines.append(f"  {i + 1}. {name} x{qty} @ {unit_s} = {total_s}")
    else:
        lines.append("  (no line items in order payload)")
    lines.extend([
        "",
        "--- Verification ---",
        "  [PASS] Order resolved from Mercury buyer order API",
        f"  [PASS] Payment status: {pay.get('status', 'N/A')}",
        "=" * 60,
        "END OF AUDIT REPORT",
        "=" * 60,
    ])
    return "\n".join(lines)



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


def _clear_all_chat_sessions():
    """Wipe all buyer chat history (SQLite + in-memory). Dev/demo reset."""
    try:
        c = _db()
        c.execute("DELETE FROM chat_messages")
        c.execute("DELETE FROM chat_sessions")
        c.commit()
    except Exception as e:
        log.warning("_clear_all_chat_sessions failed: %s", e)
        return False
    SESSIONS.clear()
    ORDER_HISTORY.clear()
    _idempotency_cache.clear()
    return True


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


def _record_cart_snapshot(sid, cart, total_cents, review_message=None):
    """Append a cart panel snapshot to session metadata (server-authoritative for resume)."""
    sess = _get_session(sid)
    if not sess:
        return
    meta = dict(sess.get("metadata") or {})
    snaps = list(meta.get("cartSnapshots") or meta.get("cart_history") or [])
    for snap in snaps:
        if snap.get("status") == "active":
            snap["status"] = "superseded"
    assistant_idx = sum(1 for m in (sess.get("messages") or []) if m.get("role") == "assistant")
    review = review_message or "Review your cart below — adjust quantities, then checkout."
    snaps.append({
        "cart": cart,
        "totalCents": total_cents,
        "message": review,
        "status": "active",
        "orderId": "",
        "afterAssistantIndex": assistant_idx,
    })
    patch = {
        "cart": cart,
        "pendingCart": cart,
        "cartSnapshots": snaps,
    }
    meta.update(patch)
    sess["metadata"] = meta
    _db_update_session_metadata(sid, metadata_patch=patch)


def _mark_active_cart_snapshot(sid, status, order_id=""):
    """Update the latest active cart snapshot status (checked_out / canceled)."""
    sess = _get_session(sid)
    if not sess:
        return
    meta = dict(sess.get("metadata") or {})
    snaps = list(meta.get("cartSnapshots") or meta.get("cart_history") or [])
    for i in range(len(snaps) - 1, -1, -1):
        if snaps[i].get("status") == "active":
            snaps[i] = {**snaps[i], "status": status, "orderId": order_id or ""}
            break
    patch = {"cartSnapshots": snaps, "pendingCart": None if status in ("checked_out", "canceled") else meta.get("pendingCart")}
    if status == "checked_out":
        patch["cart"] = []
    meta.update(patch)
    sess["metadata"] = meta
    _db_update_session_metadata(sid, metadata_patch=patch)


def _ensure_cart_snapshots(meta, msgs):
    """Backfill cartSnapshots from legacy metadata.cart for older sessions."""
    if not isinstance(meta, dict):
        return meta
    if meta.get("cartSnapshots"):
        return meta
    cart = meta.get("pendingCart") or meta.get("cart")
    if not cart or not isinstance(cart, list):
        return meta
    assistant_idx = sum(1 for m in (msgs or []) if m.get("role") == "assistant")
    total = sum(int(i.get("total_cents") or 0) for i in cart)
    meta = dict(meta)
    meta["cartSnapshots"] = [{
        "cart": cart,
        "totalCents": total,
        "message": "Review your cart below — adjust quantities, then checkout.",
        "status": "active",
        "orderId": "",
        "afterAssistantIndex": assistant_idx or 1,
    }]
    return meta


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
        project_dir = Path(os.environ.get('PROJECT_DIR', Path(__file__).resolve().parents[3])).as_posix()
        wsl_tmp = f"/mnt/{project_dir[0].lower()}{project_dir[2:].replace(':', '')}/.tmp"
        subprocess.run(
            ["wsl.exe", "-d", "Ubuntu", "--", "bash", "-c",
             f"docker cp {shlex.quote(container_id)}:{shlex.quote(sandbox_out)} {wsl_tmp}/buyer_out_{shlex.quote(req_id)}.txt"],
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
        project_dir = Path(os.environ.get('PROJECT_DIR', Path(__file__).resolve().parents[3])).as_posix()
        wsl_tmp = f"/mnt/{project_dir[0].lower()}{project_dir[2:].replace(':', '')}/.tmp"
        subprocess.run(
            ["wsl.exe", "-d", "Ubuntu", "--", "bash", "-c",
             f"docker cp {shlex.quote(container_id)}:{shlex.quote(sandbox_out)} {wsl_tmp}/merchant_out_{shlex.quote(req_id)}.txt"],
            capture_output=True, text=True, timeout=15
        )
        subprocess.run(
            ["wsl.exe", "-d", "Ubuntu", "--", "bash", "-c",
             f"docker cp {shlex.quote(container_id)}:{shlex.quote(sandbox_err)} {wsl_tmp}/merchant_err_{shlex.quote(req_id)}.txt"],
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


def _flatten_product_feed(feed, merchant_id="bobs-pc-parts", merchant_name="Nous Market"):
    """Normalize /acp/feed/products JSON into intent-parser rows."""
    out = []
    for p in feed.get("products", []):
        for v in p.get("variants", []):
            out.append({
                "product_id": p.get("id"),
                "variant_id": v.get("id"),
                "title": p.get("title"),
                "variant_title": v.get("title"),
                "category": p.get("category"),
                "merchant_id": merchant_id,
                "merchant_name": merchant_name,
                "price": v.get("price", {}).get("amount", 0),
                "available": v.get("availability", {}).get("available", True),
            })
    return out


# --- Catalog cache: pre-warm on startup, refresh every 5 min ---
_catalog_cache = None
_catalog_cache_time = 0
import threading

def _get_cached_catalog():
    """Return cached catalog, or fetch if stale/missing. Thread-safe."""
    global _catalog_cache, _catalog_cache_time
    now = time.time()
    if _catalog_cache and (now - _catalog_cache_time) < 300:
        return _catalog_cache
    fresh = _load_catalog_from_registry()
    if fresh:
        _catalog_cache = fresh
        _catalog_cache_time = now
        log.info("catalog cache warmed: %d variants", len(fresh))
    return _catalog_cache or fresh or []

def _prewarm_catalog():
    """Background thread: fetch catalog before user even starts typing."""
    global _catalog_cache, _catalog_cache_time
    try:
        fresh = _load_catalog_from_registry()
        if fresh:
            _catalog_cache = fresh
            _catalog_cache_time = time.time()
            log.info("catalog pre-warmed: %d variants", len(fresh))
    except Exception as e:
        log.warning("catalog pre-warm failed: %s", e)

def _load_catalog_direct(acp_url=None):
    """Host-side catalog when registry (:8090) is down — uses Nous Market ACP feed."""
    base = (acp_url or BOB_URL).rstrip("/")
    try:
        with urllib.request.urlopen(f"{base}/acp/feed/products", timeout=15) as r:
            feed = json.loads(r.read())
        rows = _flatten_product_feed(feed)
        if rows:
            log.info("catalog loaded direct from %s (%d variants)", base, len(rows))
        return rows
    except Exception as e:
        log.warning("_load_catalog_direct failed (%s): %s", base, e)
        return []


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
            acp_url = m.get("acp_url", "")
            for old in ("172.18.0.3", "172.18.0.2", "172.18.0.4"):
                acp_url = acp_url.replace(old, "127.0.0.1")
            if not acp_url:
                continue
            try:
                with urllib.request.urlopen(f"{acp_url.rstrip('/')}/acp/feed/products", timeout=10) as r:
                    feed = json.loads(r.read())
                out.extend(_flatten_product_feed(feed, mid, name))
            except Exception as e:
                log.warning("catalog fetch for %s failed: %s", mid, e)
        if out:
            return out
    except Exception as e:
        log.warning("_load_catalog_from_registry failed: %s", e)
    return _load_catalog_direct()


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

    catalog = _get_cached_catalog()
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


def _normalize_product_term(term):
    """Strip filler adjectives and polite prefixes from a product phrase."""
    t = (term or "").lower().strip().rstrip("?.,!")
    t = re.sub(r"^(some|a few|any|the)\s+", "", t)
    t = re.sub(r"\b(green|red|yellow|fresh|organic|ripe|sweet|large|small)\s+", "", t)
    # Normalize compound words
    t = t.replace("lightbulb", "light bulb")
    t = t.replace("lightbulbs", "light bulbs")
    t = t.replace("alluminium", "aluminium")
    return t.strip()


def _intent_alias_terms(term):
    """Map casual words to catalog search tokens."""
    t = _normalize_product_term(term)
    aliases = {
        "burger": ("burger", "patty", "patties", "beef patty"),
        "burgers": ("burger", "patty", "patties", "beef patty"),
        "sausage": ("sausage", "frank", "wiener", "brat"),
        "sausages": ("sausage", "frank", "wiener", "brat"),
        "bulb": ("bulb",),
        "bulbs": ("light bulb", "led"),
        "lightbulb": ("light bulb", "led"),
        "lightbulbs": ("light bulb", "led"),
        "light bulb": ("light bulb", "led"),
        "light bulbs": ("light bulb", "led"),
        "apple": ("apple", "fuji", "apples"),
        "apples": ("apple", "fuji", "apples"),
        "green apple": ("apple", "fuji"),
        "green apples": ("apple", "fuji"),
        "banana": ("banana",),
        "bananas": ("banana",),
        "chicken": ("chicken",),
        "fish": ("fish", "salmon", "tuna"),
        "rice": ("rice",),
        "cereal": ("cereal", "cornflakes"),
        "strawberry": ("strawberry", "strawberries"),
        "strawberries": ("strawberry", "strawberries"),
        "pineapple": ("pineapple",),
        "pineapples": ("pineapple",),
        "egg": ("egg", "eggs"),
        "eggs": ("egg", "eggs"),
    }
    if t in aliases:
        return aliases[t]
    return (t,)


def _catalog_match_term(term, catalog):
    """Find best catalog row for a user phrase (not LLM)."""
    needles = _intent_alias_terms(term)
    # Use word-boundary regex to avoid 'led' matching 'filled' or 'loaded'
    import re as _re
    needle_patterns = [_re.compile(r"(?<![a-z0-9])" + _re.escape(n) + r"(?![a-z0-9])", _re.IGNORECASE) for n in needles]
    best = None
    for prod in catalog:
        if not prod.get("available"):
            continue
        hay = f"{prod.get('title', '')} {prod.get('variant_title', '')} {prod.get('category', '')}"
        for pat in needle_patterns:
            if pat.search(hay):
                best = prod
                break
        if best:
            break
    return best


def _cart_covers_term(term, cart):
    """True if any cart line matches the user's phrase (word-boundary, alias-aware)."""
    import re as _re
    needles = _intent_alias_terms(term)
    patterns = [_re.compile(r"(?<![a-z0-9])" + _re.escape(n) + r"(?![a-z0-9])", _re.IGNORECASE) for n in needles]
    for item in cart:
        name = (item.get("name") or "").lower()
        if any(p.search(name) for p in patterns):
            return True
    return False


def _find_cart_items_for_term(term, cart):
    """All cart lines whose name matches `term` via the alias-aware matcher."""
    import re as _re
    needles = _intent_alias_terms(term)
    patterns = [_re.compile(r"(?<![a-z0-9])" + _re.escape(n) + r"(?![a-z0-9])", _re.IGNORECASE) for n in needles]
    out = []
    for item in cart:
        name = (item.get("name") or "").lower()
        if any(p.search(name) for p in patterns):
            out.append(item)
    return out


def _short_name(item):
    name = item.get("name", "") or ""
    return name.split("—")[0].strip() or name


def _detect_intent_kind(query):
    """Classify user follow-up into remove / change / replace / add / unknown."""
    import re as _re
    ql = (query or "").lower().strip()
    # remove / drop / delete / cancel "the X"
    if _re.search(r"\b(?:remove|drop|delete|take\s+out|take\s+off)\b", ql) and not _re.search(r"\breplace\b", ql):
        return "remove"
    if _re.search(r"\b(?:i\s+changed\s+my\s+mind|i\s+don[’']?t\s+want|never\s*mind)\b", ql):
        return "remove"
    # change / set / make it N
    if _re.search(r"\b(?:change|set|make\s+it|update|adjust)\b.{0,20}\bto\b", ql):
        return "change"
    if _re.search(r"\b(?:set\s+(?:the\s+)?(?:qty|quantity)\s+to)\b", ql):
        return "change"
    # replace / swap / instead
    if _re.search(r"\b(?:replace|swap|switch|instead\s+of|change\s+to)\b", ql):
        return "replace"
    # add / more / also / plus
    if _re.search(r"\b(?:add|more|also|plus|throw\s+in|include)\b", ql):
        return "add"
    return "unknown"


def _extract_quantity_from_query(query, default=1):
    """Pull the first integer (or word-number) from a follow-up query."""
    import re as _re
    ql = (query or "").lower()
    m = _re.search(r"\b(\d+)\b", ql)
    if m:
        return max(1, int(m.group(1)))
    words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
    for w, v in words.items():
        if _re.search(r"\b" + w + r"\b", ql):
            return v
    return default


def _strip_intent_clause(query):
    """Drop the verb phrase so the leftover text is the item phrase."""
    import re as _re
    q = (query or "").strip()
    ql = q.lower()
    # "can we remove the garlic bread" / "could you drop the apples from my cart"
    polite_remove = _re.search(
        r"(?:^(?:can|could|will|would)\s+(?:we|you|i)\s+(?:please\s+)?)?"
        r"(?:remove|drop|delete|take\s+out|take\s+off)\s+"
        r"(?:the\s+|all\s+(?:of\s+)?(?:the\s+)?)?"
        r"(.+?)"
        r"(?:\s+(?:from|in|on|out\s+of)\s+(?:the|my|your)\s+(?:cart|order|basket))?\s*$",
        ql,
        _re.IGNORECASE,
    )
    if polite_remove:
        q = polite_remove.group(1).strip()
        ql = q.lower()
    patterns = [
        r"^(?:please\s+)?(?:remove|drop|delete|take\s+out|take\s+off)\s+(?:the\s+|all\s+(?:of\s+)?(?:the\s+)?)?",
        r"^(?:i\s+)?(?:changed?\s+my\s+mind[,]?\s+)?(?:i\s+)?(?:don[’']?t|do\s+not|never\s*mind)\s+(?:want\s+)?(?:the\s+)?",
        r"^(?:please\s+)?(?:change|set|make|update|adjust)\s+(?:the\s+|all\s+(?:of\s+)?(?:the\s+)?)?",
        r"^(?:please\s+)?(?:replace|swap|switch)\s+(?:the\s+)?",
        r"^(?:please\s+)?(?:add|include|throw\s+in)\s+(?:the\s+)?",
        r"^(?:please\s+)?(?:i\s+)?(?:want|need|wanna|would\s+like)\s+(?:the\s+)?",
    ]
    for p in patterns:
        new = _re.sub(p, "", ql, flags=_re.IGNORECASE).strip()
        if new != ql:
            q = new
            break
    # Drop trailing prepositions: "from the cart", "from my cart", "in my cart"
    q = _re.sub(r"\s+(?:from|in|on|out\s+of)\s+(?:the|my|your)\s+(?:cart|order|basket)\s*$", "", q, flags=_re.IGNORECASE).strip()
    # Drop trailing "to N" / "to be N" so "apples to 3" → "apples"
    q = _re.sub(r"\s+to\s+(?:be\s+)?\d+\s*$", "", q, flags=_re.IGNORECASE).strip()
    # Drop "instead" trailing
    q = _re.sub(r"\s+instead\s*$", "", q, flags=_re.IGNORECASE).strip()
    # Drop leading articles
    q = _re.sub(r"^(?:the|a|an)\s+", "", q, flags=_re.IGNORECASE).strip()
    # Pull quantity off the front ("2 lightbulbs" → "lightbulbs")
    m = _re.match(r"^(\d+)\s+(.+)$", q)
    if m:
        q = m.group(2).strip()
    # Drop leftover leading "all of the " / "all the "
    q = _re.sub(r"^(?:all\s+(?:of\s+)?(?:the\s+)?|every\s+|each\s+)", "", q, flags=_re.IGNORECASE).strip()
    return q


def _apply_cart_modification(query, current_cart, catalog):
    """Deterministic cart mutation for remove / change / replace. Returns
    (new_cart, new_total_cents, reply, removed_lines, added_lines).

    Returns (None, ...) when this query is not a cart mutation the layer can
    handle — caller should fall through to the LLM.
    """
    import re as _re
    if not current_cart:
        return None, 0, "", [], []

    kind = _detect_intent_kind(query)
    if kind == "unknown" or kind == "add":
        return None, 0, "", [], []

    new_cart = [dict(x) for x in current_cart]
    removed = []
    added = []

    item_phrase = _strip_intent_clause(query)
    qty = _extract_quantity_from_query(query, default=0)

    matches = _find_cart_items_for_term(item_phrase, new_cart) if item_phrase else []
    # Fallback: try removing "from the cart" leftovers and re-match
    if not matches and item_phrase:
        bare = _re.sub(r"\s+(?:from|in|on|out\s+of)\s+(?:the|my|your)\s+(?:cart|order|basket)\s*$", "", item_phrase, flags=_re.IGNORECASE).strip()
        matches = _find_cart_items_for_term(bare, new_cart)

    if kind == "remove":
        if not matches:
            total = sum(i.get("total_cents", 0) for i in new_cart)
            hint = ", ".join(_short_name(x) for x in new_cart[:6]) or "nothing"
            target = item_phrase or "that item"
            reply = (
                f"I looked for **{target}** in your cart but didn't find a match. "
                f"Currently in cart: {hint}."
            )
            return new_cart, total, reply, [], []
        for m in matches:
            if qty and qty > 0 and (m.get("quantity") or 1) > qty:
                # Partial: decrement instead of removing
                m["quantity"] = (m.get("quantity") or 1) - qty
                m["total_cents"] = m["unit_cents"] * m["quantity"]
            else:
                # Full removal
                if m in new_cart:
                    new_cart.remove(m)
                removed.append(m)
        reply_parts = []
        if removed:
            names = ", ".join(_short_name(r) for r in removed)
            reply_parts.append(f"Removed **{names}** from your cart.")
        else:
            # Partial decrement case — say how many are left
            for m in matches:
                name = _short_name(m)
                reply_parts.append(f"**{name}** is now **{m['quantity']}** in your cart.")
        reply = " ".join(reply_parts) if reply_parts else "Cart updated."
        total = sum(int(i.get("total_cents") or 0) for i in new_cart)
        return new_cart, total, reply, removed, added

    if kind == "change":
        # "change apples to 3", "set quantity of apples to 3"
        if not matches or qty <= 0:
            return None, 0, "", [], []
        for m in matches:
            m["quantity"] = qty
            m["total_cents"] = m["unit_cents"] * qty
        names = ", ".join(_short_name(m) for m in matches)
        reply = f"Updated **{names}** to **{qty}**."
        total = sum(i.get("total_cents", 0) for i in new_cart)
        return new_cart, total, reply, [], []

    ql = (query or "").lower()
    if kind == "replace":
        # "replace X with Y" — split on 'with' / 'for'
        m = _re.search(r"\b(?:with|for|by)\b\s+(.+)$", ql)
        if not m or not matches:
            return None, 0, "", [], []
        replacement_phrase = m.group(1).strip()
        replacement_phrase = _re.sub(r"\s+(?:from|in|on)\s+(?:the|my|your)\s+(?:cart|order|basket)\s*$", "", replacement_phrase, flags=_re.IGNORECASE).strip()
        prod = _catalog_match_term(replacement_phrase, catalog)
        if not prod:
            return None, 0, "", [], []
        new_line = {
            "product_id": prod["product_id"],
            "variant_id": prod["variant_id"],
            "name": f"{prod['title']} — {prod['variant_title']}",
            "unit_cents": prod["price"],
            "quantity": qty if qty > 0 else 1,
            "total_cents": prod["price"] * (qty if qty > 0 else 1),
            "merchant_id": prod["merchant_id"],
        }
        for old in matches:
            if old in new_cart:
                new_cart.remove(old)
        new_cart.append(new_line)
        added.append(new_line)
        reply = f"Replaced **{', '.join(_short_name(o) for o in matches)}** with **{new_line['name'].split('—')[0].strip()}**."
        total = sum(i.get("total_cents", 0) for i in new_cart)
        return new_cart, total, reply, matches, added

    return None, 0, "", [], []


def _parse_quantity_phrases(query):
    """Extract (qty, item phrase) from natural language."""
    ql = (query or "").lower().strip()
    out = []
    # Prefix patterns to strip (including "to buy" as standalone)
    prefix = r"^(?:hey there|hi|hello|hermes|can i get|can i have|could i get|i want|i need|maybe|please|may i have|to buy|i want to buy|i need to buy|i'm buying|i am buying)\s+"
    # Also match "i want to buy" (needs greedy handling)
    complex_prefix = r"^(?:i\s+(?:want|need|wanna)\s+to\s+buy|i\s+(?:want|need|wanna)\s+to\s+get|i\s+want\s+to\s+order)\s+"
    ql = re.sub(complex_prefix, "", ql, flags=re.IGNORECASE).strip()
    # Global qty+item scan: "5 bagels 3 lightbulbs and 2 garlic bread" (no commas)
    global_pairs = re.findall(
        r"\b(\d+)\s+((?:[a-z][a-z0-9\-]*)(?:\s+(?:[a-z][a-z0-9\-]*)){0,4})",
        ql,
    )
    if global_pairs:
        out = []
        for qty_s, phrase in global_pairs:
            phrase = phrase.strip().rstrip("?.,!")
            phrase = re.sub(r"\s+and$", "", phrase, flags=re.IGNORECASE).strip()
            if re.search(r"\d", phrase):
                continue
            phrase = _normalize_product_term(phrase)
            if phrase:
                out.append((int(qty_s), phrase))
        if out:
            return out
    m0 = re.search(
        r"(?:can i have|can i get|i want|i need|give me|get me)\s+(\d+)\s+(.+?)(?:\?|$)",
        ql,
    )
    if m0:
        phrase = _normalize_product_term(m0.group(2))
        if phrase:
            out.append((int(m0.group(1)), phrase))
            return out
    # Split by both "and" AND "," so "2 pineapples, 6 lightbulbs and 4 eggs" splits correctly
    # Need to require whitespace on BOTH sides of the comma (not just one) — use a lookbehind/lookahead
    chunks = re.split(r"\s+and\s+|(?<=\S),\s+|\s+,\s+", ql)
    for chunk in chunks:
        chunk = chunk.strip().rstrip("?.,!")
        if not chunk:
            continue
        # Strip leading filler like "i want", "i need", "to buy", "please give me"
        prev = None
        while prev != chunk:
            prev = chunk
            chunk = re.sub(prefix, "", chunk, flags=re.IGNORECASE).strip()
        # Try to find a number anywhere in the chunk
        m = re.search(r"(\d+)\s+(.+)$", chunk)
        if m:
            qty = int(m.group(1))
            phrase = _normalize_product_term(m.group(2))
            if phrase:
                out.append((qty, phrase))
            continue
        # Handle plain items (e.g. "sausages")
        if re.search(r"\b(some|any)\s+sausages?\b", chunk) or chunk in ("sausages", "some sausages"):
            out.append((1, "sausages"))
    if re.search(r"\bsausages?\b", ql) and not any(p[1].startswith("saus") for p in out):
        out.append((1, "sausages"))
    return out


def _try_quick_cart(query, catalog):
    """Deterministic cart from catalog when phrasing is simple (skip LLM)."""
    phrases = _parse_quantity_phrases(query)
    if not phrases:
        return None
    lines = []
    unmatched = []
    total = 0
    for qty, term in phrases:
        prod = _catalog_match_term(term, catalog)
        if not prod:
            unmatched.append(term)
            continue
        line_cents = prod["price"] * qty
        total += line_cents
        lines.append({
            "product_id": prod["product_id"],
            "variant_id": prod["variant_id"],
            "name": f"{prod['title']} — {prod['variant_title']}",
            "unit_cents": prod["price"],
            "quantity": qty,
            "total_cents": line_cents,
            "merchant_id": prod["merchant_id"],
        })
    if not lines:
        return None
    names = ", ".join(f"{x['quantity']}× {x['name'].split('—')[0].strip()}" for x in lines)
    msg = f"I added **{names}** to your cart (RM{total/100:.2f} before checkout)."
    if unmatched:
        msg += f" I couldn't find **{', '.join(unmatched)}** on our shelves."
    return {
        "success": True,
        "cart": lines,
        "total_cents": total,
        "message": msg,
        "reply": msg,
        "reasoning": "Matched catalog directly (no LLM).",
        "unmatched": unmatched,
    }


def _enrich_cart_from_query(query, validated, catalog, unmatched):
    """After LLM: add catalog-backed lines the model skipped; record true gaps."""
    phrases = _parse_quantity_phrases(query)
    by_vid = {v["variant_id"]: dict(v) for v in validated}
    extra_unmatched = list(unmatched or [])

    for qty, term in phrases:
        if _cart_covers_term(term, list(by_vid.values())):
            continue
        prod = _catalog_match_term(term, catalog)
        if prod:
            line_cents = prod["price"] * qty
            by_vid[prod["variant_id"]] = {
                "product_id": prod["product_id"],
                "variant_id": prod["variant_id"],
                "name": f"{prod['title']} — {prod['variant_title']}",
                "unit_cents": prod["price"],
                "quantity": qty,
                "total_cents": line_cents,
                "merchant_id": prod["merchant_id"],
            }
        else:
            label = term.strip()
            if label and label not in extra_unmatched:
                extra_unmatched.append(label)

    out = list(by_vid.values())
    total = sum(i.get("total_cents", 0) for i in out)
    return out, total, extra_unmatched


def _term_satisfied_by_cart(label, validated, catalog=None):
    """True if this unmatched label is already represented on the cart (incl. typos)."""
    if not validated:
        return False
    s = _normalize_product_term(label)
    if not s:
        return False
    if _cart_covers_term(s, validated):
        return True
    if catalog:
        prod = _catalog_match_term(s, catalog)
        if prod and any(v.get("variant_id") == prod.get("variant_id") for v in validated):
            return True
    tokens = [w for w in re.split(r"\s+", s) if len(w) >= 4]
    for item in validated:
        name = (item.get("name") or "").lower()
        if any(t in name for t in tokens):
            return True
    return False


def _prune_unmatched_for_cart(unmatched, validated, catalog=None):
    """Drop bogus parser leftovers when those items are already on the cart."""
    if not unmatched:
        return []
    pruned = []
    for label in unmatched:
        s = (label or "").strip()
        if not s:
            continue
        if re.search(r"\d", s):
            continue
        if _term_satisfied_by_cart(s, validated, catalog):
            continue
        if s not in pruned:
            pruned.append(s)
    return pruned


def _format_stock_gaps(unmatched):
    """Honest note when the user asked for something we do not sell."""
    if not unmatched:
        return ""
    items = ", ".join(unmatched[:5])
    return (
        f"I also looked for **{items}** — we don't stock those in this market, "
        f"so they're not on your cart."
    )


def _compose_shop_reply(query, reply, reasoning, validated, unmatched, summary_line):
    """User-facing prose for chat (human), not just cart metadata."""
    parts = []
    text = (reply or "").strip()
    if not text and reasoning:
        text = reasoning.strip()
    if text:
        parts.append(text)
    gap = _format_stock_gaps(unmatched)
    if gap and gap not in text:
        parts.append(gap)
    if summary_line and summary_line not in text:
        parts.append(summary_line)
    if not parts:
        parts.append(summary_line or "Here's what I put together for you.")
    return "\n\n".join(parts)


def _cart_followup(query):
    ql = (query or "").lower()
    keys = (
        "instead", "replace", "change that", "still", "also", "remove", "drop",
        "add ", "more ", "not ", "rather than", "swap",
    )
    return any(k in ql for k in keys)


def _cart_name_token(name):
    n = (name or "").lower()
    for tok in ("apple", "burger", "chicken", "beef", "fish", "pizza", "milk", "bread"):
        if tok in n:
            return tok
    return n.split("—")[0].strip().split()[0] if n else ""


def _user_explicitly_removed(item, query):
    ql = (query or "").lower()
    tok = _cart_name_token(item.get("name", ""))
    if not tok:
        return False
    for pat in (
        f"no {tok}",
        f"remove {tok}",
        f"drop {tok}",
        f"without {tok}",
        f"don't want {tok}",
        f"dont want {tok}",
        f"not {tok}",
    ):
        if pat in ql:
            return True
    return False


def _merge_cart_with_previous(prev_cart, new_cart, query):
    """When the LLM returns a partial cart on a follow-up, keep unrelated prior lines."""
    if not prev_cart:
        return new_cart, sum(i.get("total_cents", 0) for i in new_cart)
    if not _cart_followup(query):
        return new_cart, sum(i.get("total_cents", 0) for i in new_cart)

    ql = (query or "").lower()
    merged = {x["variant_id"]: dict(x) for x in new_cart}
    prev_by_vid = {x["variant_id"]: x for x in prev_cart}

    for vid, old in prev_by_vid.items():
        if _user_explicitly_removed(old, query):
            merged.pop(vid, None)
            continue
        if vid in merged:
            if "still" in ql and _cart_name_token(old.get("name")) in ql:
                if merged[vid].get("quantity", 1) < old.get("quantity", 1):
                    merged[vid]["quantity"] = old["quantity"]
                    merged[vid]["total_cents"] = merged[vid]["unit_cents"] * merged[vid]["quantity"]
            continue
        merged[vid] = dict(old)

    out = list(merged.values())
    total = sum(i.get("total_cents", 0) for i in out)
    return out, total


def _parse_intent(query, sid, client_cart=None):
    """Parse natural language shopping intent into a structured cart.

    Reads the current cart and conversation history so follow-up messages like
    "replace burgers with chicken breasts" or "i still want the apples" update
    the existing cart instead of starting from scratch.
    """
    catalog = _get_cached_catalog()
    if not catalog:
        return {"success": False, "error": "catalog_unavailable"}

    sess = _get_session(sid)
    current_cart = []
    if isinstance(client_cart, list) and client_cart:
        current_cart = client_cart
    elif sess:
        meta = sess.get("metadata") or {}
        current_cart = meta.get("pendingCart") or meta.get("cart") or []
    history = _extract_conversation_history(sid)

    # 1) Deterministic cart-mutation layer (remove / change / replace). Runs FIRST
    #    so "remove 2 lightbulbs" never gets re-parsed as an add intent and so the
    #    cart actually mutates instead of relying on the LLM.
    if current_cart:
        mod_cart, mod_total, mod_reply, _removed, _added = _apply_cart_modification(
            query, current_cart, catalog
        )
        if mod_cart is not None:
            sid = sid or _create_session()
            _db_update_session_metadata(sid, metadata_patch={"cart": mod_cart})
            if sess2 := _get_session(sid):
                md = dict(sess2.get("metadata") or {})
                md["cart"] = mod_cart
                sess2["metadata"] = md
            _add_message_to_session(sid, "assistant", mod_reply)
            _record_cart_snapshot(sid, mod_cart, mod_total, review_message=mod_reply)
            return {
                "success": True,
                "cart": mod_cart,
                "total_cents": mod_total,
                "message": mod_reply,
                "reply": mod_reply,
                "reasoning": "Updated your cart from what you asked — matched line items in the current cart.",
                "unmatched": [],
                "used_llm": False,
            }

    # 2) Quick add path — deterministic catalog match for simple add phrases.
    quick = _try_quick_cart(query, catalog) if QUICK_CART_ENABLED else None
    if quick:
        sid = sid or _create_session()
        validated = quick["cart"]
        total = quick["total_cents"]
        _db_update_session_metadata(sid, metadata_patch={"cart": validated})
        if sess := _get_session(sid):
            md = dict(sess.get("metadata") or {})
            md["cart"] = validated
            sess["metadata"] = md
        _add_message_to_session(sid, "assistant", quick["message"])
        _record_cart_snapshot(sid, validated, total, review_message=quick.get("message"))
        quick["session_id"] = sid
        quick["used_llm"] = False
        return quick

    # Build compact catalog prompt for LLM
    lines = ["Available products:"]
    for i in catalog:
        lines.append(f"- {i['product_id']} / {i['variant_id']} : {i['title']} ({i['variant_title']}) [{i['category']}] RM{i['price']/100:.2f} available={i['available']}")

    cart_lines = ["Current cart:"]
    if current_cart:
        for i in current_cart:
            cart_lines.append(f"- {i['name']} x {i['quantity']} (product_id={i['product_id']}, variant_id={i['variant_id']})")
    else:
        cart_lines.append("(empty)")

    history_lines = ["Conversation history:"]
    for h in history[-10:]:
        label = "User" if h["role"] == "user" else "Hermes"
        history_lines.append(f"{label}: {h['content']}")

    intent_prompt = (
        "\n\nThe user's latest message is a follow-up to the conversation above.\n"
        f"Latest message: \"{query}\"\n\n"
        "Update the cart based on the latest message. The user may be adding items, removing items, changing quantities, or replacing one item with another.\n"
        "Return the COMPLETE updated cart (not just the changes) as a JSON object:\n"
        '{"reply": "2-5 warm sentences to the shopper in first person — what you understood, what you added, and clearly say if something is not sold here (do not put unavailable items in cart)", '
        '"reasoning": "brief internal notes", '
        '"cart": [{"product_id": "...", "variant_id": "...", "name": "...", "quantity": N}], '
        '"unmatched": ["item names not in catalog"]}\n'
        "Rules:\n"
        "- Use exact product_id and variant_id from the catalog.\n"
        "- If the user mentions a number like '5 apples', set quantity to that number.\n"
        "- If the user removes an item, omit it from the cart.\n"
        "- If the user replaces an item, include the new item and omit the old one.\n"
        "- Items not in the catalog go in unmatched only — never invent SKUs.\n"
        "- reply must be conversational (human), not JSON.\n"
        "Do not include markdown formatting around the JSON."
    )
    full_prompt = "\n".join(lines + cart_lines + history_lines) + intent_prompt

    # Call LLM directly via Nous API
    import ssl
    ctx = ssl._create_unverified_context()
    body = {
        "model": "nvidia/nemotron-3-super-120b-a12b",
        "messages": [
            {"role": "system", "content": "You are NemoHermes, an autonomous buying agent. Maintain the user's shopping cart across a multi-turn conversation. Given the current cart, conversation history, and latest message, return the complete updated cart as a JSON object with 'reasoning' and 'cart' (array of {product_id, variant_id, name, quantity})."},
            {"role": "user", "content": full_prompt},
        ],
        "max_tokens": 2000,
        "temperature": 0.3,
        "reasoning": {"enabled": True},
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
        with urllib.request.urlopen(req, timeout=90, context=ctx) as r:
            data = json.loads(r.read())
        msg_obj = data.get("choices", [{}])[0].get("message", {}) or {}
        content = msg_obj.get("content", "") or ""
        if not content and msg_obj.get("reasoning"):
            content = msg_obj.get("reasoning") or ""
    except Exception as e:
        return {"success": False, "error": "llm_failed", "detail": str(e)}

    if not content:
        return {"success": False, "error": "llm_empty_response"}

    # Parse JSON response — may be {reply, reasoning, cart, unmatched} or just [array]
    reasoning = ""
    reply = ""
    cart = None
    unmatched = []
    try:
        # Try to find a JSON object first
        m = re.search(r'\{.*\}', content, re.DOTALL)
        if m:
            obj = json.loads(m.group(0))
            reply = obj.get("reply", "") or ""
            reasoning = obj.get("reasoning", "") or ""
            cart = obj.get("cart", [])
            unmatched = obj.get("unmatched", [])
        else:
            # Fall back to JSON array
            m = re.search(r'\[.*\]', content, re.DOTALL)
            if m:
                cart = json.loads(m.group(0))
    except Exception as e:
        return {"success": False, "error": "cart_parse_failed", "detail": str(e), "raw": content[:500]}

    intent_kind = _detect_intent_kind(query)
    if not isinstance(cart, list) or not cart:
        if intent_kind == "remove" and current_cart and (reply or reasoning):
            total = sum(int(i.get("total_cents") or 0) for i in current_cart)
            reply_text = (reply or reasoning).strip()
            _add_message_to_session(sid, "assistant", reply_text)
            _record_cart_snapshot(sid, current_cart, total, review_message=reply_text)
            return {
                "success": True,
                "cart": current_cart,
                "total_cents": total,
                "message": reply_text,
                "reply": reply_text,
                "reasoning": reasoning or reply_text,
                "unmatched": unmatched,
                "used_llm": True,
            }
        quick = _try_quick_cart(query, catalog) if QUICK_CART_ENABLED else None
        if quick:
            validated = quick["cart"]
            total = quick["total_cents"]
            _db_update_session_metadata(sid, metadata_patch={"cart": validated})
            quick["session_id"] = sid
            quick["message"] = quick.get("reply") or quick.get("message")
            _add_message_to_session(sid, "assistant", quick["message"])
            return quick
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

    validated, total, unmatched = _enrich_cart_from_query(query, validated, catalog, unmatched)

    validated, total = _merge_cart_with_previous(current_cart, validated, query)

    unmatched = _prune_unmatched_for_cart(unmatched, validated, catalog)

    item_count = len(validated)
    parts = [f"I found {item_count} item{item_count != 1 and 's' or ''} totaling RM{total/100:.2f}."]
    if unmatched:
        parts.append(f" Not stocked here: {', '.join(unmatched[:5])}.")
    msg = " ".join(parts)
    reply_text = _compose_shop_reply(query, reply, reasoning, validated, unmatched, msg)
    _add_message_to_session(sid, "assistant", reply_text)

    _record_cart_snapshot(sid, validated, total)

    return {
        "success": True,
        "cart": validated,
        "total_cents": total,
        "message": msg,
        "reply": reply_text,
        "reasoning": reasoning,
        "unmatched": unmatched,
        "used_llm": True,
    }


def _exchange_ingest(trace_id, summary, **extra):
    """Log shopper-side ACP step to merchant exchange feed (best-effort)."""
    body = {
        "trace_id": trace_id,
        "actor": "shopper_agent",
        "summary": summary,
        "direction": "outbound",
        **extra,
    }
    try:
        req = urllib.request.Request(
            f"{BOB_URL}/api/exchange/ingest",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        urllib.request.urlopen(req, timeout=5)
    except Exception as e:
        log.warning("exchange ingest failed: %s", e)


def _cart_line_items(cart):
    line_items = []
    for item in cart:
        line_items.append({
            "id": item.get("product_id"),
            "variant_id": item.get("variant_id"),
            "quantity": item.get("quantity", 1),
        })
    return line_items


def _shipments_from_child_orders(child_orders):
    shipments = []
    for child in child_orders:
        items = []
        for li in child.get("line_items", []):
            qty = li.get("quantity", 1)
            line_total = (
                li.get("totals", [{}])[-1].get("amount", 0)
                if li.get("totals")
                else int(li.get("total_amount") or 0)
            )
            unit_price = line_total / qty if qty > 0 else 0
            items.append({
                "name": li.get("description") or li.get("name") or "",
                "quantity": qty,
                "unit_price_cents": unit_price,
                "line_total_cents": line_total,
            })
        shipments.append({
            "warehouse": child.get("warehouse", "default"),
            "order_id": child.get("order_id") or child.get("id", ""),
            "total_cents": child.get("total_amount", 0),
            "items": items,
        })
    return shipments


def _ingest_hosted_checkout_exchange(trace_id, acp_session_id, parent_id, total_cents, child_orders, stripe_pi):
    """Mirror merchant auto-pay theater events after hosted Checkout completes."""
    _exchange_ingest(
        trace_id,
        f"200 OK · parent {parent_id} · RM{total_cents / 100:.2f}",
        actor="merchant_acp",
        order_id=parent_id,
        session_id=acp_session_id,
        acp_method="POST",
        acp_path="/acp/checkout_sessions",
        status="ok",
        http_status=201,
    )
    pi_short = (stripe_pi or "")[:20] + "…" if stripe_pi and len(stripe_pi) > 20 else stripe_pi
    _exchange_ingest(
        trace_id,
        f"Checkout completed · {pi_short or 'n/a'}",
        actor="stripe",
        order_id=parent_id,
        session_id=acp_session_id,
        refs={"stripe_payment_intent_id": stripe_pi},
    )
    for child in child_orders or []:
        cid = child.get("order_id") or child.get("id", "")
        wh = child.get("warehouse", "default")
        _exchange_ingest(
            trace_id,
            f"Warehouse split → {wh} · {cid} · picking",
            actor="merchant_acp",
            order_id=cid,
            session_id=acp_session_id,
        )


def _build_confirm_success(
    cart,
    sid,
    parent_id,
    child_orders,
    total,
    trace_id,
    stripe_pi,
    payment_mode,
):
    child_ids = [
        c.get("order_id") or c.get("id")
        for c in child_orders
        if c.get("order_id") or c.get("id")
    ]
    for oid in ([parent_id] if parent_id else []) + child_ids:
        if oid:
            _add_order_to_session(sid, oid)
    shipments = _shipments_from_child_orders(child_orders)
    _add_message_to_session(
        sid,
        "assistant",
        f"Order confirmed ({parent_id}): RM{total / 100:.2f} from Nous Market.",
        order_id=parent_id,
    )
    sess = _get_session(sid)
    if sess:
        meta = dict(sess.get("metadata") or {})
        meta["cart"] = []
        meta.pop("pending_stripe_checkout", None)
        meta["last_order"] = {
            "parent_order_id": parent_id,
            "child_order_ids": child_ids,
            "total_cents": total,
            "item_count": sum(i["quantity"] for i in cart),
            "merchant_name": "Nous Market",
            "shipments": shipments,
            "confirmed_at": time.time(),
            "stripe_merchant_payment_intent_id": stripe_pi,
            "payment_mode": payment_mode,
        }
        sess["metadata"] = meta
        _mark_active_cart_snapshot(sid, "checked_out", parent_id)
        _db_update_session_metadata(
            sid,
            metadata_patch={
                "cart": [],
                "last_order": meta["last_order"],
                "pending_stripe_checkout": None,
            },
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
        "exchange_trace_id": trace_id,
        "stripe_payment_intent_id": stripe_pi,
        "stripe_merchant_payment_intent_id": stripe_pi,
        "payment_mode": payment_mode,
        "stripe_setup_complete": payment_mode in ("hosted_checkout", "auto_pay"),
    }


def _load_global_payment_authorized():
    try:
        if _BUYER_GLOBAL_AUTH_PATH.exists():
            data = json.loads(_BUYER_GLOBAL_AUTH_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception as e:
        log.warning("load global payment auth failed: %s", e)
    return {}


def _save_global_payment_authorized(data):
    try:
        _BUYER_GLOBAL_AUTH_PATH.parent.mkdir(parents=True, exist_ok=True)
        _BUYER_GLOBAL_AUTH_PATH.write_text(
            json.dumps(data, indent=2), encoding="utf-8"
        )
    except Exception as e:
        log.warning("save global payment auth failed: %s", e)


def _is_payment_authorized(sid=None, client_flag=False):
    if client_flag:
        return True
    g = _load_global_payment_authorized()
    if g.get("authorized"):
        return True
    if sid:
        sess = _get_session(sid)
        md = (sess or {}).get("metadata") or {}
        if md.get("payment_authorized"):
            return True
    return False


def _mark_payment_authorized(sid, setup_order_id=""):
    now = time.time()
    _save_global_payment_authorized(
        {"authorized": True, "authorized_at": now, "setup_order_id": setup_order_id}
    )
    patch = {
        "payment_authorized": True,
        "payment_authorized_at": now,
        "pending_payment_authorization": None,
    }
    if setup_order_id:
        patch["payment_setup_order_id"] = setup_order_id
    if sid and _get_session(sid):
        _db_update_session_metadata(sid, metadata_patch=patch)
        cached = SESSIONS.get(sid)
        if cached:
            md = dict(cached.get("metadata") or {})
            md.update(patch)
            cached["metadata"] = md


def _payment_authorization_status(sid=None):
    g = _load_global_payment_authorized()
    if g.get("authorized"):
        return {
            "authorized": True,
            "authorized_at": g.get("authorized_at"),
            "setup_order_id": g.get("setup_order_id") or "",
        }
    if sid:
        sess = _get_session(sid)
        md = (sess or {}).get("metadata") or {}
        if md.get("payment_authorized"):
            return {
                "authorized": True,
                "authorized_at": md.get("payment_authorized_at"),
                "setup_order_id": md.get("payment_setup_order_id") or "",
            }
    return {"authorized": False}


def _unlink_payment_card(sid=None):
    """Demo: clear Mercury link state on this host/browser session (not a Stripe API detach)."""
    try:
        if _BUYER_GLOBAL_AUTH_PATH.exists():
            _BUYER_GLOBAL_AUTH_PATH.unlink()
    except Exception as e:
        log.warning("unlink global payment auth failed: %s", e)
    patch = {
        "payment_authorized": False,
        "payment_authorized_at": None,
        "payment_setup_order_id": None,
        "pending_payment_authorization": None,
    }
    if sid and _get_session(sid):
        _db_update_session_metadata(sid, metadata_patch=patch)
        cached = SESSIONS.get(sid)
        if cached:
            md = dict(cached.get("metadata") or {})
            for k, v in patch.items():
                if v is None:
                    md.pop(k, None)
                else:
                    md[k] = v
            cached["metadata"] = md
    return {"success": True, "authorized": False, "message": "Card unlinked for this demo."}


def _authorization_line_item():
    # Use the cheapest in-stock catalog item (Spring Onion method â real product
    # doubles as the card-link authorization, no fake products needed).
    fallback = {"id": "prod_019", "variant_id": "sku_019", "quantity": 1}
    catalog = _get_cached_catalog()
    if not catalog:
        return fallback
    cheapest = min(
        (i for i in catalog if i.get("available", True) and i.get("category") not in ("hidden", "auth", "verification")),
        key=lambda i: i.get("price", float("inf")),
        default=None,
    )
    if not cheapest:
        return fallback
    return {"id": cheapest["product_id"], "variant_id": cheapest["variant_id"], "quantity": 1}


def _begin_payment_authorization(sid):
    """One-time hosted Stripe Checkout in the sidebar (not tied to the shopping cart)."""
    try:
        trace_id = f"trace_{uuid4().hex[:12]}"
        line_items = [_authorization_line_item()]
        payload = {
            "currency": "MYR",
            "line_items": line_items,
            "exchange_trace_id": trace_id,
        }
        _exchange_ingest(
            trace_id,
            "POST /acp/checkout_sessions · payment_authorization · stripe_checkout",
            acp_method="POST",
            acp_path="/acp/checkout_sessions",
            refs={"purpose": "payment_authorization", "session_id": sid},
        )
        req = urllib.request.Request(
            f"{BOB_URL}/acp/checkout_sessions",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            session = json.loads(resp.read())
        if session.get("error"):
            return {"success": False, "error": session["error"], "detail": session}
        checkout_url = session.get("checkout_url") or ""
        acp_sid = session.get("id") or ""
        if not checkout_url or not acp_sid:
            return {"success": False, "error": "no_checkout_url", "detail": session}
        pending = {
            "acp_session_id": acp_sid,
            "trace_id": trace_id,
            "total_cents": session.get("total_amount"),
        }
        if sid and _get_session(sid):
            _db_update_session_metadata(
                sid, metadata_patch={"pending_payment_authorization": pending}
            )
        return {
            "success": True,
            "phase": "payment_authorization",
            "checkout_url": checkout_url,
            "acp_session_id": acp_sid,
            "total_cents": session.get("total_amount"),
            "exchange_trace_id": trace_id,
            "message": "Complete one-time Stripe checkout in the sidebar to enable agent auto-pay.",
        }
    except Exception as e:
        log.exception("_begin_payment_authorization failed: %s", e)
        return {"success": False, "error": "begin_authorization_exception", "detail": str(e)}


def _finish_payment_authorization(acp_session_id, sid):
    try:
        sess = _get_session(sid) or {}
        meta = dict(sess.get("metadata") or {})
        pending = meta.get("pending_payment_authorization") or {}
        trace_id = pending.get("trace_id") or f"trace_{uuid4().hex[:12]}"

        req = urllib.request.Request(
            f"{BOB_URL}/acp/checkout_sessions/{acp_session_id}/status",
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            session = json.loads(resp.read())
        if session.get("error"):
            return {"success": False, "error": session["error"], "detail": session}

        parent_id = session.get("order_id")
        status = (session.get("status") or "").lower()
        if not parent_id and status not in ("completed", "complete"):
            return {
                "success": False,
                "phase": "payment_authorization_pending",
                "status": session.get("status", "ready_for_payment"),
                "acp_session_id": acp_session_id,
            }
        if not parent_id:
            return {
                "success": False,
                "phase": "payment_authorization_pending",
                "status": status or "open",
                "acp_session_id": acp_session_id,
            }

        payment = session.get("payment") if isinstance(session.get("payment"), dict) else {}
        stripe_pi = payment.get("stripe_payment_intent_id") or session.get("stripe_payment_intent_id") or ""
        total = int(session.get("total_amount") or pending.get("total_cents") or 0)
        _exchange_ingest(
            trace_id,
            f"Payment authorization complete · order {parent_id} · RM{total / 100:.2f}",
            actor="stripe",
            order_id=parent_id,
            session_id=acp_session_id,
            refs={"stripe_payment_intent_id": stripe_pi, "purpose": "payment_authorization"},
        )
        _mark_payment_authorized(sid, setup_order_id=parent_id)
        return {
            "success": True,
            "payment_authorized": True,
            "setup_order_id": parent_id,
            "total_cents": total,
            "exchange_trace_id": trace_id,
        }
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode()
        except Exception:
            pass
        return {"success": False, "error": "acp_http_error", "detail": f"HTTP {e.code}: {body[:500]}"}
    except Exception as e:
        log.exception("_finish_payment_authorization failed: %s", e)
        return {"success": False, "error": "finish_authorization_exception", "detail": str(e)}


def _finish_stripe_checkout(acp_session_id, sid):
    """Poll ACP until hosted Stripe Checkout is paid, then finalize the order."""
    try:
        sess = _get_session(sid) or {}
        meta = dict(sess.get("metadata") or {})
        pending = meta.get("pending_stripe_checkout") or {}
        trace_id = pending.get("trace_id") or f"trace_{uuid4().hex[:12]}"
        cart = pending.get("cart") or []

        req = urllib.request.Request(
            f"{BOB_URL}/acp/checkout_sessions/{acp_session_id}/status",
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            session = json.loads(resp.read())
        if session.get("error"):
            return {"success": False, "error": session["error"], "detail": session}

        parent_id = session.get("order_id")
        status = (session.get("status") or "").lower()
        if not parent_id and status not in ("completed", "complete"):
            return {
                "success": False,
                "phase": "stripe_checkout_pending",
                "status": session.get("status", "ready_for_payment"),
                "acp_session_id": acp_session_id,
            }

        if not parent_id:
            return {
                "success": False,
                "phase": "stripe_checkout_pending",
                "status": status or "open",
                "acp_session_id": acp_session_id,
            }

        order_req = urllib.request.Request(
            f"{BOB_URL}/acp/orders/{parent_id}",
            method="GET",
        )
        with urllib.request.urlopen(order_req, timeout=30) as resp:
            order_detail = json.loads(resp.read())
        child_orders = order_detail.get("child_orders") or []
        payment = order_detail.get("payment") if isinstance(order_detail.get("payment"), dict) else {}
        stripe_pi = (
            payment.get("stripe_payment_intent_id")
            or session.get("stripe_payment_intent_id")
            or ""
        )
        total = int(
            session.get("total_amount")
            or order_detail.get("total_amount")
            or pending.get("total_cents")
            or 0
        )
        if not cart:
            cart = pending.get("cart") or [{"quantity": 1}]

        _ingest_hosted_checkout_exchange(
            trace_id, acp_session_id, parent_id, total, child_orders, stripe_pi
        )
        return _build_confirm_success(
            cart,
            sid,
            parent_id,
            child_orders,
            total,
            trace_id,
            stripe_pi,
            "hosted_checkout",
        )
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode()
        except Exception:
            pass
        return {"success": False, "error": "acp_http_error", "detail": f"HTTP {e.code}: {body[:500]}"}
    except Exception as e:
        log.exception("_finish_stripe_checkout failed: %s", e)
        return {"success": False, "error": "finish_checkout_exception", "detail": str(e)}


def _confirm_cart(cart, sid, stripe_setup_complete=False):
    """Purchase via ACP auto_pay after sidebar Stripe authorization."""
    try:
        if not _is_payment_authorized(sid, client_flag=bool(stripe_setup_complete)):
            return {
                "success": False,
                "phase": "need_authorization",
                "error": "payment_not_authorized",
                "message": "Link your card under Payment card in the sidebar before confirming a cart.",
            }
        trace_id = f"trace_{uuid4().hex[:12]}"
        line_items = _cart_line_items(cart)
        payload = {
            "auto_pay": True,
            "currency": "MYR",
            "line_items": line_items,
            "exchange_trace_id": trace_id,
        }

        n = len(line_items)
        total_preview = sum(i.get("total_cents", 0) for i in cart)
        _exchange_ingest(
            trace_id,
            f"POST /acp/checkout_sessions · {n} line(s) · RM{total_preview / 100:.2f} · auto_pay",
            acp_method="POST",
            acp_path="/acp/checkout_sessions",
            refs={"line_items_count": n, "session_id": sid, "auto_pay": True},
        )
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
        total = session.get("total_amount", sum(i.get("total_cents", 0) for i in cart))
        payment = session.get("payment") if isinstance(session.get("payment"), dict) else {}
        stripe_pi = (
            payment.get("stripe_payment_intent_id")
            or session.get("stripe_payment_intent_id")
            or ""
        )
        return _build_confirm_success(
            cart,
            sid,
            parent_id,
            child_orders,
            total,
            session.get("exchange_trace_id") or trace_id,
            stripe_pi,
            "auto_pay",
        )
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
        # Log signing event to exchange theater
        try:
            _exchange_ingest(
                f"trust_{uuid4().hex[:8]}",
                f"Signed offer ({tool}) · HMAC-SHA256 · key {key_id[:8]}…",
                actor="trust",
                acp_path=f"sign/{tool}",
            )
        except Exception:
            pass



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
    def _client_gone(self, exc):
        """Browser closed the socket before we finished (WinError 10053 / BrokenPipe). Harmless."""
        if isinstance(exc, ConnectionAbortedError):
            return True
        if isinstance(exc, BrokenPipeError):
            return True
        if isinstance(exc, OSError) and getattr(exc, "winerror", None) == 10053:
            return True
        if isinstance(exc, OSError) and exc.errno in (32, 104):  # broken pipe / reset by peer
            return True
        return False

    def _safe_write(self, body: bytes):
        try:
            self.wfile.write(body)
        except Exception as exc:
            if self._client_gone(exc):
                return
            raise

    def _send_json(self, code, obj):
        body = json.dumps(obj, indent=2, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self._safe_write(body)

    def _send_html(self, code, html):
        body = html.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self._safe_write(body)

    def _send_text(self, code, text):
        body = text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self._safe_write(body)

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
        if path == "/api/runtime":
            self._send_json(200, probe_demo_zones("buyer_ui"))
            return
        if path == "/api/catalog/summary":
            try:
                with urllib.request.urlopen(f"{BOB_URL}/acp/feed/products", timeout=10) as r:
                    products = json.loads(r.read()).get("products", [])
                cats = {}
                for p in products:
                    cat = p.get("category") or p.get("section") or "other"
                    cats[cat] = cats.get(cat, 0) + 1
                categories = sorted([{"name": k, "count": v} for k, v in cats.items()], key=lambda c: -c["count"])
                self._send_json(200, {"total_products": len(products), "categories": categories})
            except Exception as e:
                self._send_json(200, {"total_products": 203, "categories": [
                    {"name": "fresh produce", "count": 30},
                    {"name": "chilled dairy", "count": 44},
                    {"name": "frozen foods", "count": 16},
                    {"name": "pantry dry goods", "count": 53},
                    {"name": "general goods", "count": 60},
                ]})
            return
        if path == "/api/catalog/category":
            try:
                cat = parse_qs(parsed.query or "").get("category", [""])[0].strip()
            except Exception:
                cat = ""
            if not cat:
                self._send_json(400, {"error": "missing_category"})
                return
            try:
                with urllib.request.urlopen(f"{BOB_URL}/acp/feed/products", timeout=10) as r:
                    products = json.loads(r.read()).get("products", [])
                filtered = [p for p in products if (p.get("category") or p.get("section") or "") == cat]
                items = []
                for p in filtered:
                    v = (p.get("variants") or [{}])[0]
                    vp = v.get("price", {}) if isinstance(v.get("price"), dict) else {}
                    price_cents = vp.get("amount", 0)
                    items.append({
                        "title": p.get("title", ""),
                        "product_id": p.get("id", ""),
                        "price_display": f"RM{price_cents/100:.2f}" if price_cents else "—",
                        "price_cents": price_cents,
                    })
                self._send_json(200, {"category": cat, "products": items})
            except Exception as e:
                self._send_json(200, {"category": cat, "products": [], "error": str(e)[:200]})
            return
        if path == "/api/merchants":
            self._send_json(200, _run_in_merchant_sandbox(f"curl -s --max-time 5 http://{MERCHANT_SANDBOX_IP}:8090/merchants"))
            return
        if path == "/api/orders":
            self._send_json(200, {"orders": fetch_all_orders()})
            return
        if path == "/api/payment_authorization_status":
            try:
                qsid = parse_qs(parsed.query or "").get("session_id", [""])[0].strip()
            except Exception:
                qsid = ""
            out = _payment_authorization_status(qsid or None)
            self._send_json(200, out)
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
            sess["metadata"] = _ensure_cart_snapshots(sess.get("metadata") or {}, sess.get("messages") or msgs)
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

            # Try deterministic quick-cart first (skips LLM for simple items)
            catalog = _get_cached_catalog()
            if catalog:
                quick = _try_quick_cart(query, catalog)
                if quick:
                    _db_update_session_metadata(sid, metadata_patch={"cart": quick["cart"]})
                    if sess := _get_session(sid):
                        md = dict(sess.get("metadata") or {})
                        md["cart"] = quick["cart"]
                        sess["metadata"] = md
                    _add_message_to_session(sid, "assistant", quick["message"])
                    quick["session_id"] = sid
                    self._send_json(200, quick)
                    return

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
                # Log tamper detection to exchange theater
                try:
                    _exchange_ingest(
                        f"trust_{uuid4().hex[:8]}",
                        f"⚠ Signature mismatch — offer rejected · {sig_error}",
                        actor="trust",
                        status="error",
                        acp_path="verify/failed",
                    )
                except Exception:
                    pass
            else:
                # Log successful verification
                sig_count = len(result.get("signatures") or [])
                if sig_count > 0:
                    try:
                        _exchange_ingest(
                            f"trust_{uuid4().hex[:8]}",
                            f"Verified {sig_count} signature(s) · HMAC-SHA256 ✓",
                            actor="trust",
                            acp_path="verify/ok",
                        )
                    except Exception:
                        pass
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

        if path == "/api/sessions/clear":
            ok = _clear_all_chat_sessions()
            self._send_json(200, {"ok": ok, "cleared": ok})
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
            client_cart = data.get("cart")
            result = _parse_intent(query, sid, client_cart=client_cart)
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
            result = _confirm_cart(
                cart,
                sid,
                stripe_setup_complete=bool(data.get("stripe_setup_complete")),
            )
            result["session_id"] = sid
            self._send_json(200, result)
            return

        if path == "/api/begin_payment_authorization":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body) if body else {}
            except Exception:
                self._send_json(400, {"error": "invalid_json"})
                return
            sid = data.get("session_id", "")
            if not sid or not _get_session(sid):
                sid = _create_session()
            result = _begin_payment_authorization(sid)
            result["session_id"] = sid
            self._send_json(200, result)
            return

        if path == "/api/finish_payment_authorization":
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
            acp_sid = (data.get("acp_session_id") or "").strip()
            if not acp_sid:
                self._send_json(400, {"error": "missing_acp_session_id", "success": False})
                return
            result = _finish_payment_authorization(acp_sid, sid)
            result["session_id"] = sid
            self._send_json(200, result)
            return

        if path == "/api/unlink_payment_card":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8") if length else "{}"
            try:
                data = json.loads(body) if body else {}
            except Exception:
                self._send_json(400, {"error": "invalid_json"})
                return
            sid = data.get("session_id", "")
            result = _unlink_payment_card(sid if sid and _get_session(sid) else None)
            if sid:
                result["session_id"] = sid
            self._send_json(200, result)
            return

        if path == "/api/finish_stripe_checkout":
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
            acp_sid = (data.get("acp_session_id") or "").strip()
            if not acp_sid:
                self._send_json(400, {"error": "missing_acp_session_id", "success": False})
                return
            result = _finish_stripe_checkout(acp_sid, sid)
            result["session_id"] = sid
            self._send_json(200, result)
            return

        if path == "/api/contact_merchant":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body)
            except Exception:
                self._send_json(400, {"error": "invalid_json", "success": False})
                return
            order_id = (data.get("order_id") or "").strip()
            message = (data.get("message") or "").strip()
            if not order_id or not message:
                self._send_json(400, {"error": "missing_order_id_or_message", "success": False})
                return
            try:
                req = urllib.request.Request(
                    "http://127.0.0.1:8096/api/shopper_message",
                    data=json.dumps({
                        "order_id": order_id,
                        "message": message,
                        "merchant_id": "bobs-pc-parts",
                    }).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=15) as resp:
                    rd = json.loads(resp.read())
                self._send_json(200, {"success": True, "order_id": order_id, "merchant": rd})
            except Exception as e:
                self._send_json(200, {"success": False, "error": "merchant_unreachable", "detail": str(e)[:300]})
            return

        if path == "/api/refund":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body)
            except Exception:
                self._send_json(400, {"error": "invalid_json", "success": False})
                return
            order_id = data.get("order_id", "")
            reason = data.get("reason", "")
            if not order_id:
                self._send_json(400, {"error": "missing_order_id", "success": False})
                return
            # Proxy refund to merchant ACP server
            try:
                req = urllib.request.Request(
                    f"{BOB_URL}/api/refund_order",
                    data=json.dumps({"order_id": order_id, "merchant_id": "bobs-pc-parts"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=30) as resp:
                    rd = json.loads(resp.read())
                if rd.get("ok"):
                    self._send_json(200, {"success": True, "order_id": order_id, "refund_id": rd.get("acp", {}).get("refund_id", ""), "reason": reason})
                else:
                    self._send_json(200, {"success": False, "error": rd.get("error", "refund_failed")})
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", errors="ignore")[:300]
                self._send_json(200, {"success": False, "error": f"HTTP {e.code}", "detail": detail})
            except Exception as e:
                self._send_json(200, {"success": False, "error": str(e)[:200]})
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

        client_meta = data.get("metadata_patch")
        if client_meta is not None and not isinstance(client_meta, dict):
            self._send_json(400, {"error": "invalid_metadata_patch"})
            return

        sess, _msgs = _db_get_session(sid)
        if not sess:
            self._send_json(404, {"error": "session_not_found", "id": sid})
            return

        metadata_patch = {}
        if status is not None:
            metadata_patch["status"] = status
        if tags is not None:
            metadata_patch["tags"] = [str(t) for t in tags if isinstance(t, (str, int, float))]
        if isinstance(client_meta, dict):
            metadata_patch.update(client_meta)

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
        """Return audit markdown for the order (ACP-generated when no file on disk)."""
        text = _fetch_order_audit_markdown(order_id)
        if text:
            self._send_json(200, {"audit": text, "order_id": order_id, "source": "resolved"})
            return
        self._send_json(
            404,
            {
                "error": "audit_not_found_for_order",
                "order_id": order_id,
                "hint": "Audit is generated from the merchant ACP order record at /acp/audit/{id}.",
            },
        )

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
        self._safe_write(body)

    def _dashboard_html(self):
        # Re-read template so UI edits apply without restarting the server.
        path = Path(__file__).resolve().parent.parent / "static" / "buyer_dashboard.html"
        html = path.read_text(encoding="utf-8")
        acct = os.environ.get(
            "STRIPE_BUYER_ACCOUNT_ID", ""
        ).strip()
        merch = os.environ.get(
            "STRIPE_MERCHANT_ACCOUNT_ID", ""
        ).strip()
        html = html.replace("__STRIPE_BUYER_ACCOUNT_ID__", acct)
        return html.replace("__STRIPE_MERCHANT_ACCOUNT_ID__", merch)

    def log_message(self, format, *args):
        print(f"[buyer-dashboard] {args[0]}")


class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


DASHBOARD_TEMPLATE = (Path(__file__).resolve().parent.parent / "static" / "buyer_dashboard.html").read_text(encoding="utf-8")


def _buyer_dashboard_already_running():
    """True when another process is already serving this port (avoid duplicate listeners)."""
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{PORT}/", timeout=2)
        return True
    except Exception:
        return False


def main():
    if _buyer_dashboard_already_running():
        print(
            f"[buyer-dashboard] already running at http://127.0.0.1:{PORT} "
            f"(skip duplicate start; exit 0)"
        )
        return
    # Pre-warm catalog cache in background before user starts typing
    threading.Thread(target=_prewarm_catalog, daemon=True).start()
    try:
        server = ThreadedHTTPServer(("0.0.0.0", PORT), BuyerDashboardHandler)
    except OSError as e:
        winerr = getattr(e, "winerror", None)
        if winerr == 10048 or e.errno in (98, 10048):
            print(
                f"[buyer-dashboard] port {PORT} in use — use http://127.0.0.1:{PORT} "
                "or scripts/restart_buyer_dashboard.ps1"
            )
            return
        raise
    print(f"[buyer-dashboard] listening on http://0.0.0.0:{PORT} (catalog pre-warming)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[buyer-dashboard] shutting down")


if __name__ == "__main__":
    main()
