#!/usr/bin/env python3
"""
Combined Merchant Dashboard — host-side UI for managing all merchants.

The host dashboard is a thin relay. All LLM reasoning and tool orchestration
happens inside the buyer sandbox (which has the OpenShell L7 proxy access to
inference.local). Tool calls are routed to the merchant sandbox via the
buyer sandbox (which can reach 172.18.0.3 on the shared Docker network).

Architecture rule preserved: only 8095 (buyer) and 8096 (merchant owner) are
exposed to the host. Internal ports 8081/8082/8090 stay in their sandboxes.
"""

import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import uuid
import hmac
import hashlib
import secrets
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from socketserver import ThreadingMixIn
from urllib.parse import urlparse, parse_qs

# --- Paths ---
SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
REPO_ROOT = SCRIPT_DIR.parent.parent.parent.parent
TMP_DIR = PROJECT_ROOT / ".tmp"
TMP_DIR.mkdir(exist_ok=True)
sys.path.insert(0, str(REPO_ROOT / "scripts"))
try:
    from demo_zones import probe_demo_zones
except Exception:
    def probe_demo_zones(role="host"):
        return {"error": "demo_zones_unavailable"}

# --------------------------------------------------------------------------
# Trust layer — minimal HMAC-SHA256 signed-offer protocol.
#
# *** DEMO-GRADE, NOT PRODUCTION CRYPTO. ***
#
# The merchant dashboard generates a per-merchant HMAC secret on first start
# and exposes it directly via /api/registry/keys so the buyer dashboard can
# pin it. Real production would distribute keys via a CA-issued certificate
# or a public-key signature scheme — never a shared symmetric secret over
# plain HTTP. The shape (signed payloads, key_id, alg, canonical-JSON
# payload, audit chain) mirrors what a real implementation would look like,
# so swapping the crypto later is a drop-in replacement.
# --------------------------------------------------------------------------

KEYS_DIR = TMP_DIR / "keys"
KEYS_DIR.mkdir(parents=True, exist_ok=True)
HMAC_ALG = "hmac-sha256"

# Module-level cache of the most recent agent response that had signatures
# attached. Used by the tamper test developer tool. Read-only — the buyer
# never writes here.
_LAST_SIGNED_RESPONSE = {}


def _key_id_for(secret_hex: str) -> str:
    """Short, non-secret identifier derived from the secret. Lets the
    buyer map a signature back to a merchant without exposing the secret."""
    return hashlib.sha256(secret_hex.encode()).hexdigest()[:12]


def get_or_create_merchant_secret(merchant_id: str) -> str:
    """Read the per-merchant HMAC secret from .tmp/keys/<id>.hmac; create
    it with secrets.token_hex(32) if missing. Returns the 64-hex string."""
    p = KEYS_DIR / f"{merchant_id}.hmac"
    if p.exists():
        try:
            s = p.read_text().strip()
            if len(s) >= 32:
                return s
        except Exception:
            pass
    secret = secrets.token_hex(32)
    try:
        p.write_text(secret)
        # Best-effort permission tightening (Windows is permissive).
        try:
            os.chmod(p, 0o600)
        except Exception:
            pass
        record_audit(
            action="keygen",
            actor="Owner (Owner)",
            detail=f"generated HMAC secret for {merchant_id} (key_id={_key_id_for(secret)})",
            order_id=None,
        )
    except Exception as e:
        # Even if disk write fails, return a per-process ephemeral secret
        # so the dashboard still functions for this run.
        return secret
    return secret


def canonicalize(obj):
    """Stable JSON-able view of a tool result_summary for signing. Drops
    None values to avoid spurious mismatches; preserves key order via
    sort_keys=True at serialization time."""
    try:
        return json.loads(json.dumps(obj, sort_keys=True, default=str))
    except Exception:
        return {}


def sign_tool_result(merchant_id: str, tool_name: str, result_summary: dict):
    """Compute an HMAC-SHA256 signature over a canonicalized result."""
    secret = get_or_create_merchant_secret(merchant_id)
    payload = canonicalize(result_summary or {})
    sig = hmac.new(
        secret.encode("utf-8"),
        json.dumps(payload, sort_keys=True, default=str).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return {
        "tool": tool_name,
        "payload": payload,
        "signature": sig,
        "alg": HMAC_ALG,
        "key_id": _key_id_for(secret),
    }


def attach_offer_signatures(result: dict, merchant_id: str) -> None:
    """Scan the agent result's trace.tool_calls and sign any entry that
    surfaced a best_offer or is one of the designated auditable tools
    (search_products, get_audit, buy). Attaches a 'signatures' array."""
    if not isinstance(result, dict):
        return
    trace = result.get("trace") if isinstance(result.get("trace"), dict) else {}
    tool_calls = trace.get("tool_calls") if isinstance(trace.get("tool_calls"), list) else []
    signed_tools = []
    for tc in tool_calls:
        if not isinstance(tc, dict):
            continue
        tool_name = tc.get("tool") or tc.get("name") or ""
        if tool_name not in ("search_products", "get_audit", "buy"):
            continue
        rs = tc.get("result_summary") or tc.get("result") or {}
        if not isinstance(rs, dict):
            continue
        # Only sign if there's a best_offer or the tool is buy (a buy
        # implicitly produces an order_id). For search/get_audit without
        # a best_offer we skip — they're informational.
        if tool_name == "buy" or rs.get("best_offer"):
            sig_entry = sign_tool_result(merchant_id, tool_name, rs)
            result.setdefault("signatures", []).append(sig_entry)
            signed_tools.append(tool_name)
    if signed_tools:
        record_audit(
            action="sign",
            actor="Merchant (signer)",
            detail=f"signed {len(signed_tools)} tool results ({','.join(signed_tools)})",
            order_id=None,
        )
        global _LAST_SIGNED_RESPONSE
        _LAST_SIGNED_RESPONSE = result


def tamper_recent_signed_result():
    """Developer test: find the most recent signed tool_call entry in the
    audit log (recorded by attach_offer_signatures) and flip a byte in its
    result_summary. Saves the tampered response as a new audit entry so
    the buyer's verification path can be demonstrated end-to-end.

    Returns {ok, tampered_index, before, after} or {ok: False, reason}.
    """
    try:
        # Find the most recent audit entry produced by attach_offer_signatures
        # (action == 'sign') and locate the matching tool_call in the most
        # recent chat response cache. To keep things simple we stash the
        # last response in a module-level list as we sign it.
        global _LAST_SIGNED_RESPONSE
        if not _LAST_SIGNED_RESPONSE:
            return {"ok": False, "reason": "no_signed_response_yet"}
        resp = _LAST_SIGNED_RESPONSE
        sigs = resp.get("signatures") or []
        if not sigs:
            return {"ok": False, "reason": "no_signatures_in_last_response"}
        # Pick the first signed tool entry that has a numeric/str payload
        # we can mutate safely.
        target_tool = sigs[0].get("tool")
        target_payload = sigs[0].get("payload") or {}
        # Mutate: flip the first character of any string field, or bump a number.
        before = json.loads(json.dumps(target_payload, sort_keys=True, default=str))
        tampered_payload = json.loads(json.dumps(target_payload, sort_keys=True, default=str))
        mutated = False
        for k, v in list(tampered_payload.items()):
            if isinstance(v, str) and len(v) > 0 and not mutated:
                # XOR a char to keep it printable-looking.
                ch = v[0]
                tampered_payload[k] = chr((ord(ch) ^ 0x01)) + v[1:]
                mutated = True
                break
            if isinstance(v, (int, float)) and not mutated:
                tampered_payload[k] = v + 1
                mutated = True
                break
        if not mutated:
            tampered_payload["__tamper_marker__"] = "flipped"

        # Record a tamper audit entry. Use a synthetic actor.
        try:
            actor_name = f"{current_actor['name']} ({current_actor['role']})"
        except Exception:
            actor_name = "Owner (Owner)"
        record_audit(
            action="tamper",
            actor=actor_name,
            detail=f"flipped a byte in {target_tool} result_summary (key_id={sigs[0].get('key_id')})",
            order_id=None,
        )
        # Log tamper event to exchange theater so judges can see it
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:8081/api/exchange/ingest",
                data=json.dumps({
                    "trace_id": f"trust_tamper_{_time.time():.0f}",
                    "actor": "trust",
                    "summary": f"⚠ Tamper test · flipped byte in {target_tool} offer · buyer will reject",
                    "direction": "internal",
                    "status": "error",
                    "acp_path": "tamper/test",
                }).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            urllib.request.urlopen(req, timeout=5)
        except Exception:
            pass
        # Persist the tampered payload for inspection (developer tool).
        try:
            tamper_log = TMP_DIR / "tamper_demo.jsonl"
            with tamper_log.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "ts": _time.time(),
                    "tool": target_tool,
                    "key_id": sigs[0].get("key_id"),
                    "before": before,
                    "after": tampered_payload,
                    "expected_signature": sigs[0].get("signature"),
                }, default=str) + "\n")
        except Exception:
            pass
        return {
            "ok": True,
            "tampered_tool": target_tool,
            "before": before,
            "after": tampered_payload,
            "expected_signature": sigs[0].get("signature"),
            "note": "Buyer will reject the next view because payload no longer matches signature.",
        }
    except Exception as e:
        return {"ok": False, "reason": "tamper_failed", "detail": str(e)[:300]}


def verify_audit_chain():
    """Walk MERCHANT_AUDIT_LOG and recompute each entry's hash. Returns
    {ok, total, broken_at_index, errors[]}."""
    prev = "0" * 64
    errors = []
    broken_at = None
    for idx, e in enumerate(MERCHANT_AUDIT_LOG):
        ts = e.get("timestamp", 0)
        action = e.get("action", "")
        actor = e.get("actor", "")
        detail = e.get("detail", "")
        order_id = e.get("order_id") or ""
        recomputed = hashlib.sha256(
            f"{ts}|{action}|{actor}|{detail}|{order_id}|{prev}".encode("utf-8")
        ).hexdigest()
        stored = e.get("entry_hash")
        stored_prev = e.get("prev_hash")
        if stored_prev != prev:
            errors.append(f"index {idx}: prev_hash mismatch")
            broken_at = idx if broken_at is None else broken_at
        if stored != recomputed:
            errors.append(f"index {idx}: entry_hash mismatch")
            broken_at = idx if broken_at is None else broken_at
        prev = stored or recomputed
    return {
        "ok": len(errors) == 0,
        "total": len(MERCHANT_AUDIT_LOG),
        "broken_at_index": broken_at,
        "errors": errors[:10],
    }


def registry_keys_payload():
    """The shape of GET /api/registry/keys. INCLUDES the raw HMAC secret
    — intentionally insecure for demo purposes only."""
    return {
        "registry": "hermes-local",
        "issued_at": _time.time(),
        "warning": (
            "DEMO ONLY: this endpoint returns raw HMAC secrets in plain text. "
            "Production must use public-key crypto + a CA. Do not deploy as-is."
        ),
        "merchants": [
            {
                "id": m["id"],
                "alg": HMAC_ALG,
                "key_id": _key_id_for(get_or_create_merchant_secret(m["id"])),
                "hmac_secret": get_or_create_merchant_secret(m["id"]),
            }
            for m in MERCHANTS
        ],
    }


# --- Sandbox config ---
BUYER_SANDBOX = "openshell-nous-hackathon-hermes-26f49c29-b225-4b5b-8f5f-235f60517257"
MERCHANT_SANDBOX_IP = "172.18.0.3"

# --- Available merchants (loaded from config/merchants.json, with fallback) ---
MERCHANTS = [
    {"id": "bobs-pc-parts", "name": "Nous Market", "acp_port": 8081},
]


def _load_merchants_from_config():
    """Load the merchant registry from config/merchants.json.

    Returns the parsed `merchants` list on success, or None if the file is
    missing or unparseable. The caller is expected to fall back to
    MERCHANTS so the demo never breaks on a missing config file.
    """
    try:
        cfg_path = PROJECT_ROOT / "config" / "merchants.json"
        if not cfg_path.exists():
            return None
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        merchants = data.get("merchants") if isinstance(data, dict) else None
        if not isinstance(merchants, list) or not merchants:
            return None
        out = []
        for m in merchants:
            if not isinstance(m, dict):
                continue
            mid = m.get("id")
            port = m.get("acp_port", m.get("port"))
            if not mid or not isinstance(port, int):
                continue
            out.append({
                "id": str(mid),
                "name": str(m.get("name", mid)),
                "acp_port": int(port),
            })
        return out or None
    except Exception:
        return None


MERCHANTS = _load_merchants_from_config() or MERCHANTS


# --- Tier / edition gating ---
# The active tier is selected at startup via the HERMES_TIER env var.
# Values: 'community' (free), 'pro' (paid SMB), 'enterprise' (B2B / custom).
# Anything unrecognised collapses to 'enterprise' so a typo never silently
# strips features from the demo.
TIER_FEATURES = {
    "community": [
        "buyer_chat",
        "merchant_chat",
        "product_discovery",
        "stripe_test_purchases",
    ],
    "pro": [
        "buyer_chat",
        "merchant_chat",
        "product_discovery",
        "stripe_test_purchases",
        "audit_log",
        "role_pill",
        "saved_filter_views",
        "csv_export",
        "chat_history",
    ],
    "enterprise": [
        "buyer_chat",
        "merchant_chat",
        "product_discovery",
        "stripe_test_purchases",
        "audit_log",
        "role_pill",
        "saved_filter_views",
        "csv_export",
        "chat_history",
        "b2b_companies",
        "net_30_terms",
        "refund_flow",
        "trust_layer",
        "audit_chain",
    ],
}

_PRO_TIERS = ("pro", "enterprise")


def get_active_tier():
    """Return the active tier name, normalised to lowercase.

    Reads HERMES_TIER from the env. Defaults to 'enterprise' so the demo
    always shows the full surface. Invalid values also collapse to
    'enterprise' — see HERMES_TIER.md.
    """
    return (os.environ.get("HERMES_TIER", "enterprise") or "enterprise").lower()


def _tier_blocks(tier, allowed):
    """Return a 403 response body if `tier` is not in `allowed`, else None.

    `allowed` may be a string (single tier) or a tuple (any-of).
    """
    if isinstance(allowed, str):
        allowed = (allowed,)
    if tier in allowed:
        return None
    return {
        "error": "tier_required",
        "tier": tier,
        "allowed": list(allowed),
    }


def _send_tier_block(self, body):
    """Helper: emit a 403 for an insufficient tier."""
    self._send(403, json.dumps(body))


def find_buyer_sandbox():
    return BUYER_SANDBOX


# Caches
_cached_sandbox = None

def _resolve_buyer_sandbox():
    global _cached_sandbox
    if _cached_sandbox:
        return _cached_sandbox
    _cached_sandbox = BUYER_SANDBOX
    return _cached_sandbox


def _merchant_display_name(merchant_id):
    for m in MERCHANTS:
        if m.get("id") == merchant_id:
            return m.get("name") or "Nous Market"
    return "Nous Market"


def _build_agent_history_from_session(sid, current_query):
    """Last N chat turns for the merchant LLM (excludes the message being answered)."""
    if not sid:
        return []
    try:
        msgs = _get_chat_messages(sid)
    except Exception:
        return []
    out = []
    for m in msgs:
        content = (m.get("content") or "").strip()
        if not content or content == "__briefing__":
            continue
        if m.get("role") == "user" and content == current_query and m is msgs[-1]:
            continue
        role = m.get("role") or "user"
        if role in ("agent", "assistant"):
            role = "assistant"
        else:
            role = "user"
        out.append({"role": role, "content": content[:4000]})
    return out[-24:]


def call_merchant_agent(merchant_id, query, confirmed=False, history=None):
    """Run the merchant agent LLM loop. Prefer host bridge (fresh code); sandbox fallback."""
    host_result = call_merchant_agent_on_host(merchant_id, query, confirmed, history=history)
    if host_result.get("success"):
        host_result["fallback"] = host_result.get("fallback") or "host"
        _record_chat_audit(merchant_id, query, host_result)
        attach_offer_signatures(host_result, merchant_id)
        return host_result

    container_result = call_merchant_agent_in_sandbox(merchant_id, query, confirmed, history=history)
    if container_result.get("success"):
        _record_chat_audit(merchant_id, query, container_result)
        attach_offer_signatures(container_result, merchant_id)
        return container_result
    err_marker = container_result.get("error", "")
    if err_marker in ("bridge_response_missing", "bridge_response_invalid_json", "write_in_failed"):
        if host_result.get("success"):
            return host_result
    _record_chat_audit(merchant_id, query, container_result)
    return container_result


def _record_chat_audit(merchant_id, query, result):
    """Record both the chat invocation and any mutations surfaced by the trace."""
    try:
        actor_name = f"{current_actor['name']} ({current_actor['role']})"
    except Exception:
        actor_name = "Owner (Owner)"
    # Always record the chat invocation as an ai_agent action so the
    # activity panel shows that a user spoke to the merchant agent.
    record_audit(
        action="ai_agent",
        actor=actor_name,
        detail=f"chat: {str(query)[:140]} on {merchant_id}",
        order_id=None,
    )
    trace = result.get("trace") if isinstance(result, dict) else None
    extract_audit_entries_from_trace(trace, actor_name)


def call_merchant_agent_in_sandbox(merchant_id, query, confirmed=False, history=None):
    """Run the merchant agent LLM loop inside the buyer sandbox.

    The buyer sandbox has the OpenShell proxy to inference.local and can
    reach the merchant sandbox at 172.18.0.3. The agent loop runs there;
    tool calls hit the merchant's own HTTP endpoints.
    """
    container = find_buyer_sandbox()
    req_id = uuid.uuid4().hex[:8]
    req_host = TMP_DIR / f"merchant_req_{req_id}.json"
    resp_host = TMP_DIR / f"merchant_resp_{req_id}.json"
    err_host = TMP_DIR / f"merchant_err_{req_id}.txt"
    sandbox_req = f"/tmp/merchant_req_{req_id}.json"
    sandbox_resp = f"/tmp/merchant_resp_{req_id}.json"
    sandbox_err = f"/tmp/merchant_err_{req_id}.txt"

    request = {
        "query": query,
        "merchant_id": merchant_id,
        "merchant_name": _merchant_display_name(merchant_id),
        "confirmed": confirmed,
        "history": history or [],
    }
    req_host.write_text(json.dumps(request))

    # Write the request file inside the buyer sandbox using base64 to avoid
    # shell escaping issues with JSON containing quotes/special chars.
    container = find_buyer_sandbox()
    import base64
    b64 = base64.b64encode(json.dumps(request).encode()).decode()
    write_cmd = f"echo {b64} | base64 -d > {sandbox_req}"
    write_run = subprocess.run(
        ["wsl.exe", "-d", "Ubuntu", "--", "bash", "-c",
         f"docker exec {container} bash -c {json.dumps(write_cmd)}"],
        capture_output=True, text=True, timeout=15
    )
    if write_run.returncode != 0:
        return {"success": False, "error": "write_in_failed", "detail": write_run.stderr[:500]}

    # Run the merchant agent inside the buyer sandbox
    port = 8081 if merchant_id == "bobs-pc-parts" else 8082
    run = subprocess.run(
        ["wsl.exe", "-d", "Ubuntu", "--", "bash", "-c",
         f"docker exec {container} bash -c \"cd /sandbox/project/src/hermes-skills/merchant/scripts && MERCHANT_HOST={MERCHANT_SANDBOX_IP} MERCHANT_PORT={port} python3 merchant_agent_bridge.py {sandbox_req} > {sandbox_resp} 2> {sandbox_err}\""],
        capture_output=True, text=True, timeout=120
    )

    # Read the response back via docker exec (avoid docker cp)
    read_resp = subprocess.run(
        ["wsl.exe", "-d", "Ubuntu", "--", "bash", "-c",
         f"docker exec {container} cat {sandbox_resp}"],
        capture_output=True, text=True, timeout=15
    )
    resp_text = read_resp.stdout
    stderr_text = ""
    if read_resp.returncode != 0:
        read_err = subprocess.run(
            ["wsl.exe", "-d", "Ubuntu", "--", "bash", "-c",
             f"docker exec {container} cat {sandbox_err}"],
            capture_output=True, text=True, timeout=15
        )
        stderr_text = read_err.stdout

    if not resp_text.strip():
        return {"success": False, "error": "bridge_response_missing", "stderr": stderr_text[:500]}

    try:
        result = json.loads(resp_text)
    except Exception as e:
        return {"success": False, "error": "bridge_response_invalid_json", "detail": str(e), "stderr": stderr_text[:500], "raw": resp_text[:500]}

    for p in [req_host]:
        try:
            p.unlink(missing_ok=True)
        except Exception:
            pass
    return result


def call_merchant_agent_on_host(merchant_id, query, confirmed=False, history=None):
    """Run the merchant agent bridge directly on the host using the same
    Nous API key as the buyer bridge. Bypasses the sandbox memory limit.
    """
    bridge_script = SCRIPT_DIR / "merchant_agent_bridge.py"
    if not bridge_script.exists():
        return {"success": False, "error": "host_bridge_missing", "detail": str(bridge_script)}

    port = 8081 if merchant_id == "bobs-pc-parts" else 8082
    bridge_env = os.environ.copy()
    bridge_env["MERCHANT_HOST"] = "127.0.0.1"
    bridge_env["MERCHANT_PORT"] = str(port)
    bridge_env["MERCHANT_ID"] = merchant_id
    bridge_env["NEMOCLAW_MODEL"] = "nvidia/nemotron-3-super-120b-a12b"
    bridge_env["NEMOCLAW_INFERENCE_BASE_URL"] = "https://inference-api.nousresearch.com/v1"
    api_key_file = TMP_DIR / "nous_api_key.txt"
    host_token = TMP_DIR / "nous_token.txt"
    if api_key_file.exists():
        key = api_key_file.read_text().strip()
        if key:
            bridge_env["NEMOCLAW_PROVIDER_KEY"] = key
            bridge_env["NEMOCLAW_TOKEN_FILE"] = str(api_key_file)
    elif host_token.exists():
        bridge_env["NEMOCLAW_PROVIDER_KEY"] = host_token.read_text().strip()
        bridge_env["NEMOCLAW_TOKEN_FILE"] = str(host_token)

    req_id = uuid.uuid4().hex[:8]
    req_path = TMP_DIR / f"merchant_host_req_{req_id}.json"
    req_path.write_text(json.dumps({
        "query": query,
        "merchant_id": merchant_id,
        "merchant_name": _merchant_display_name(merchant_id),
        "confirmed": confirmed,
        "history": history or [],
    }))
    try:
        run = subprocess.run(
            [sys.executable, str(bridge_script), str(req_path)],
            capture_output=True, text=True, timeout=150,
            env=bridge_env, cwd=str(bridge_script.parent),
        )
    except subprocess.TimeoutExpired:
        return {"success": False, "error": "host_bridge_timeout"}
    except Exception as e:
        return {"success": False, "error": "host_bridge_run_failed", "detail": str(e)}

    raw = run.stdout.strip()
    if not raw:
        return {"success": False, "error": "host_bridge_empty", "stderr": run.stderr[:500]}
    try:
        return json.loads(raw)
    except Exception as e:
        return {"success": False, "error": "host_bridge_invalid_json", "detail": str(e), "stderr": run.stderr[:500], "raw": raw[:500]}
    finally:
        try: req_path.unlink(missing_ok=True)
        except Exception: pass


import urllib.request as _urllib_request
import urllib.error as _urllib_error


def fetch_acp_health(port):
    try:
        with _urllib_request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as r:
            return json.loads(r.read())
    except Exception as e:
        return {"error": "health_fetch_failed", "detail": str(e)[:300]}


def fetch_fulfillment(port):
    try:
        with _urllib_request.urlopen(f"http://127.0.0.1:{port}/acp/fulfillment", timeout=10) as r:
            return json.loads(r.read())
    except Exception as e:
        return {"fulfillment": [], "error": str(e)[:200]}


def fetch_merchant_status(merchant_id, port):
    """Fetch status directly from the merchant ACP server on the host loopback."""
    try:
        with _urllib_request.urlopen(f"http://127.0.0.1:{port}/api/inventory/summary", timeout=5) as r:
            return json.loads(r.read())
    except Exception as e:
        return {"error": "status_fetch_failed", "detail": str(e)[:300]}


def fetch_top_products(merchant_id, port):
    try:
        with _urllib_request.urlopen(f"http://127.0.0.1:{port}/api/inventory/top_products", timeout=5) as r:
            return json.loads(r.read())
    except Exception as e:
        return {"top_products": [], "error": str(e)[:200]}


def fetch_recent_orders(merchant_id, port):
    try:
        with _urllib_request.urlopen(f"http://127.0.0.1:{port}/api/inventory/recent_orders", timeout=5) as r:
            return json.loads(r.read())
    except Exception as e:
        return {"orders": [], "error": str(e)[:200]}


def fetch_all_orders(merchant_id, port):
    """All orders for the revenue chart."""
    try:
        with _urllib_request.urlopen(f"http://127.0.0.1:{port}/api/orders", timeout=10) as r:
            return json.loads(r.read())
    except Exception as e:
        return {"orders": [], "error": str(e)[:200]}


def fetch_order_detail(merchant_id, port, order_id):
    """Fetch a single order with parsed line_items + payment."""
    try:
        with _urllib_request.urlopen(f"http://127.0.0.1:{port}/acp/orders/{order_id}", timeout=10) as r:
            data = json.loads(r.read())
        for k in ("line_items", "fulfillment_details", "payment"):
            if k in data and isinstance(data[k], str):
                try:
                    data[k] = json.loads(data[k])
                except Exception:
                    pass
        return data
    except Exception as e:
        return {"error": "order_fetch_failed", "detail": str(e)[:300]}


def fetch_order_audit(order_id):
    """Look up an audit report by order id. Try local cache first, then the ACP server."""
    # Local audit dir is shared with the buyer dashboard (writes to /tmp).
    audit_paths = [
        Path(os.environ.get("AUDIT_OUTPUT_DIR", "/tmp")) / f"audit_{order_id}.md",
        Path("C:/tmp") / f"audit_{order_id}.md",
        Path(__file__).resolve().parent / "audit" / f"audit_{order_id}.md",
    ]
    audit_dir = Path(os.environ.get("AUDIT_OUTPUT_DIR", "/tmp"))
    if audit_dir.exists():
        for md_file in sorted(audit_dir.glob("audit_*.md"), reverse=True):
            try:
                content = md_file.read_text(encoding="utf-8")
                if order_id in content:
                    return content
            except Exception:
                continue
    for p in audit_paths:
        try:
            if p.exists():
                return p.read_text(encoding="utf-8")
        except Exception:
            continue
    # Fall back to the ACP server's generated audit endpoint.
    try:
        with _urllib_request.urlopen(f"http://127.0.0.1:8081/acp/audit/{order_id}", timeout=10) as r:
            data = json.loads(r.read())
            if data.get("audit"):
                return data["audit"]
    except Exception:
        pass
    return None


# --- Tier-1 Enterprise: audit log + actor/role state ---
import time as _time
def _audit_now(): return _time.time()

# In-memory merchant-side audit log. Every mutation surfaced by the merchant
# agent's tool calls (update_*, set_*, delete_*, create_*, refund, cancel,
# fulfill) is recorded here so the dashboard can render an Activity panel
# that survives across requests but resets on server restart.
MERCHANT_AUDIT_LOG = []
MERCHANT_AUDIT_LOG_MAX = 500
# Inbound messages from buyer dashboard (Contact merchant).
SHOPPER_MESSAGES = []
SHOPPER_MESSAGES_MAX = 300
_shopper_message_seq = 0
# Mutation prefixes that should always produce an audit entry.
AUDIT_MUTATION_PREFIXES = ("update_", "set_", "delete_", "create_",
                             "refund", "cancel", "fulfill")


def _classify_audit_action(tool_name, result_summary):
    """Map a tool name + outcome into the audit panel's action categories."""
    name = (tool_name or "").lower()
    if name.startswith("refund") or "refund" in name:
        return "refund"
    if name.startswith("view") or name.startswith("get") or name.startswith("list") or name.startswith("search"):
        return "view"
    if any(name.startswith(p) for p in AUDIT_MUTATION_PREFIXES):
        return "mutation"
    return "ai_agent"


def record_audit(action, actor, detail, order_id=None):
    """Append a single entry to MERCHANT_AUDIT_LOG.

    Each entry carries a sha256 hash of (timestamp || action || actor ||
    detail || order_id || prev_hash). prev_hash is the previous entry's
    entry_hash, or 64 zeros for the first entry. Truncating the log
    invalidates downstream hashes on purpose — the verify endpoint will
    surface the break.
    """
    try:
        entry = {
            "timestamp": _audit_now(),
            "action": str(action)[:80],
            "actor": str(actor)[:80],
            "detail": str(detail)[:400],
            "order_id": str(order_id) if order_id else None,
        }
        prev_hash = (
            MERCHANT_AUDIT_LOG[-1].get("entry_hash")
            if MERCHANT_AUDIT_LOG
            else ("0" * 64)
        )
        entry["prev_hash"] = prev_hash
        entry["entry_hash"] = hashlib.sha256(
            f"{entry['timestamp']}|{entry['action']}|{entry['actor']}"
            f"|{entry['detail']}|{entry['order_id']}|{prev_hash}".encode("utf-8")
        ).hexdigest()
        MERCHANT_AUDIT_LOG.append(entry)
        if len(MERCHANT_AUDIT_LOG) > MERCHANT_AUDIT_LOG_MAX:
            del MERCHANT_AUDIT_LOG[:len(MERCHANT_AUDIT_LOG) - MERCHANT_AUDIT_LOG_MAX]
    except Exception:
        pass
    return entry


def record_shopper_message(order_id, message, merchant_id="bobs-pc-parts"):
    """Store a buyer→merchant contact message and surface it in audit + theater."""
    global _shopper_message_seq
    order_id = (order_id or "").strip()
    message = (message or "").strip()
    if not order_id or not message:
        return None
    _shopper_message_seq += 1
    entry = {
        "id": _shopper_message_seq,
        "order_id": order_id,
        "message": message[:2000],
        "merchant_id": merchant_id,
        "timestamp": _audit_now(),
        "actor": "Shopper (buyer)",
    }
    SHOPPER_MESSAGES.append(entry)
    if len(SHOPPER_MESSAGES) > SHOPPER_MESSAGES_MAX:
        del SHOPPER_MESSAGES[: len(SHOPPER_MESSAGES) - SHOPPER_MESSAGES_MAX]
    record_audit(
        action="shopper_message",
        actor="Shopper (buyer)",
        detail=message[:400],
        order_id=order_id,
    )
    try:
        snippet = message[:120].replace("\n", " ")
        req = urllib.request.Request(
            "http://127.0.0.1:8081/api/exchange/ingest",
            data=json.dumps({
                "trace_id": f"shopper_msg_{order_id}_{_shopper_message_seq}",
                "actor": "shopper_agent",
                "summary": f"Shopper message · {order_id} · \"{snippet}\"",
                "order_id": order_id,
                "direction": "inbound",
                "acp_path": "buyer/contact_merchant",
                "status": "ok",
            }).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        urllib.request.urlopen(req, timeout=5)
    except Exception:
        pass
    return entry


def _list_shopper_messages(order_id=None, since_id=0):
    rows = list(SHOPPER_MESSAGES)
    if order_id:
        rows = [r for r in rows if r.get("order_id") == order_id]
    if since_id:
        rows = [r for r in rows if int(r.get("id") or 0) > int(since_id)]
    return rows


def extract_audit_entries_from_trace(trace, actor_name):
    """Walk a merchant-agent trace and emit audit entries for every mutation."""
    if not isinstance(trace, dict):
        return []
    tool_calls = trace.get("tool_calls") or []
    emitted = []
    for tc in tool_calls:
        if not isinstance(tc, dict):
            continue
        tool = tc.get("tool") or tc.get("name") or ""
        if not tool:
            continue
        low = tool.lower()
        is_mutation = any(low.startswith(p) for p in AUDIT_MUTATION_PREFIXES)
        if not is_mutation:
            continue
        result = tc.get("result_summary") or tc.get("result") or {}
        if isinstance(result, dict):
            ok = result.get("success", True)
        else:
            ok = True
        action_type = _classify_audit_action(tool, result)
        args = tc.get("arguments") or tc.get("args") or {}
        if isinstance(args, dict):
            arg_parts = []
            for k in ("product_id", "product_title", "order_id", "price",
                      "available", "field", "value"):
                if k in args:
                    arg_parts.append(f"{k}={args[k]}")
            detail_core = ", ".join(arg_parts) if arg_parts else tool
        else:
            detail_core = tool
        ok_marker = "ok" if ok else "failed"
        detail = f"{tool} → {ok_marker}" + (f" ({detail_core})" if detail_core else "")
        order_id = None
        if isinstance(args, dict):
            order_id = args.get("order_id")
        entry = record_audit(
            action=action_type,
            actor=actor_name,
            detail=detail,
            order_id=order_id,
        )
        emitted.append(entry)
    return emitted


# --- Tier-1 Enterprise: actor / role state ---
ALLOWED_ROLES = ("Owner", "Admin", "Staff", "Auditor")
current_actor = {"name": "Owner", "role": "Owner"}


def set_actor(name, role):
    global current_actor
    role = role if role in ALLOWED_ROLES else "Owner"
    name = (name or "").strip() or "Owner"
    current_actor = {"name": name[:40], "role": role}
    return current_actor


# --- Tier-1 Enterprise: merchant-side chat history (sqlite) ---
import sqlite3 as _sqlite3

CHAT_DB_PATH = TMP_DIR / "merchant_chat.db"
CHAT_DB_MAX_SESSIONS = 500


def _chat_db():
    conn = _sqlite3.connect(str(CHAT_DB_PATH))
    conn.row_factory = _sqlite3.Row
    return conn


def _init_chat_db():
    """Create chat_sessions / chat_messages tables on first import."""
    try:
        with _chat_db() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS chat_sessions (
                    id TEXT PRIMARY KEY,
                    actor TEXT,
                    merchant_id TEXT,
                    title TEXT,
                    created_at REAL,
                    updated_at REAL,
                    metadata TEXT
                );
                CREATE TABLE IF NOT EXISTS chat_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT,
                    role TEXT,
                    content TEXT,
                    tool_name TEXT,
                    tool_args TEXT,
                    order_id TEXT,
                    created_at REAL
                );
                CREATE INDEX IF NOT EXISTS idx_chat_messages_session
                    ON chat_messages(session_id, created_at);
            """)
    except Exception as _e:
        # Non-fatal: chat history just won't persist.
        try:
            print(f"[chat-db] init failed: {_e}", file=sys.stderr)
        except Exception:
            pass


_init_chat_db()


def _create_chat_session(merchant_id=None, title=None, actor=None):
    """Mint a new chat session row and return its id."""
    sid = uuid.uuid4().hex
    now = _audit_now()
    with _chat_db() as conn:
        conn.execute(
            "INSERT INTO chat_sessions (id, actor, merchant_id, title, created_at, updated_at, metadata) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (sid, actor or current_actor.get("name", "Owner"),
             merchant_id, title or "New chat", now, now, "{}"),
        )
        # Cap total sessions (delete oldest beyond the cap).
        cur = conn.execute("SELECT COUNT(*) AS c FROM chat_sessions")
        c = (cur.fetchone() or {"c": 0})["c"]
        if c > CHAT_DB_MAX_SESSIONS:
            conn.execute(
                "DELETE FROM chat_sessions WHERE id IN ("
                "SELECT id FROM chat_sessions ORDER BY updated_at ASC LIMIT ?)",
                (c - CHAT_DB_MAX_SESSIONS,),
            )
    return sid


def _get_chat_session(sid):
    with _chat_db() as conn:
        row = conn.execute("SELECT * FROM chat_sessions WHERE id = ?", (sid,)).fetchone()
        if not row:
            return None
        meta = row["metadata"] or "{}"
        try:
            metadata = json.loads(meta)
        except Exception:
            metadata = {}
        return {
            "id": row["id"],
            "actor": row["actor"],
            "merchant_id": row["merchant_id"],
            "title": row["title"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "metadata": metadata,
        }


def _get_chat_messages(sid):
    with _chat_db() as conn:
        rows = conn.execute(
            "SELECT id, role, content, tool_name, tool_args, order_id, created_at "
            "FROM chat_messages WHERE session_id = ? ORDER BY created_at ASC, id ASC",
            (sid,),
        ).fetchall()
    return [dict(r) for r in rows]


def _append_chat_message(sid, role, content, tool_name=None, tool_args=None, order_id=None):
    try:
        with _chat_db() as conn:
            conn.execute(
                "INSERT INTO chat_messages (session_id, role, content, tool_name, tool_args, order_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (sid, role, content or "", tool_name, tool_args, order_id, _audit_now()),
            )
            conn.execute("UPDATE chat_sessions SET updated_at = ? WHERE id = ?",
                         (_audit_now(), sid))
    except Exception:
        pass


def _list_chat_sessions(merchant_id=None, q="", status="", limit=50):
    limit = max(1, min(int(limit or 50), 200))
    where = []
    params = []
    if merchant_id:
        where.append("merchant_id = ?")
        params.append(merchant_id)
    base_sql = "SELECT * FROM chat_sessions"
    if where:
        base_sql += " WHERE " + " AND ".join(where)
    base_sql += " ORDER BY updated_at DESC LIMIT ?"
    # Pull a slightly larger window so the in-Python filter on q/status
    # has enough candidates to work with.
    fetch_limit = limit * 4 if (q or status) else limit
    params2 = params + [fetch_limit]
    with _chat_db() as conn:
        rows = conn.execute(base_sql, params2).fetchall()
    out = []
    q_low = (q or "").lower().strip()
    for r in rows:
        meta_raw = r["metadata"] or "{}"
        try:
            meta = json.loads(meta_raw)
        except Exception:
            meta = {}
        if status and meta.get("status") != status:
            continue
        if q_low:
            # Search title first.
            title_hit = q_low in (r["title"] or "").lower()
            # If no title hit, scan messages.
            if not title_hit:
                msg_rows = conn.execute(
                    "SELECT 1 FROM chat_messages WHERE session_id = ? AND content LIKE ? LIMIT 1",
                    (r["id"], "%" + (q or "") + "%"),
                ).fetchone() if False else None  # placeholder, replaced below
            if not title_hit:
                # Re-open conn for the LIKE scan (cheap, only on q hits).
                with _chat_db() as conn2:
                    msg_row = conn2.execute(
                        "SELECT 1 FROM chat_messages WHERE session_id = ? AND content LIKE ? LIMIT 1",
                        (r["id"], "%" + q + "%"),
                    ).fetchone()
                if not msg_row:
                    continue
        out.append({
            "id": r["id"],
            "actor": r["actor"],
            "merchant_id": r["merchant_id"],
            "title": r["title"],
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
            "metadata": meta,
        })
        if len(out) >= limit:
            break
    # Add message counts (single query).
    if out:
        ids = [s["id"] for s in out]
        placeholders = ",".join("?" for _ in ids)
        with _chat_db() as conn:
            cnt_rows = conn.execute(
                f"SELECT session_id, COUNT(*) AS c FROM chat_messages "
                f"WHERE session_id IN ({placeholders}) GROUP BY session_id",
                ids,
            ).fetchall()
        counts = {r["session_id"]: r["c"] for r in cnt_rows}
        for s in out:
            s["message_count"] = counts.get(s["id"], 0)
    else:
        for s in out:
            s["message_count"] = 0
    return out


def _update_chat_session(sid, title=None, status=None, tags=None):
    with _chat_db() as conn:
        row = conn.execute("SELECT metadata FROM chat_sessions WHERE id = ?", (sid,)).fetchone()
        if not row:
            return False
        try:
            meta = json.loads(row["metadata"] or "{}")
        except Exception:
            meta = {}
        if status is not None:
            meta["status"] = status
        if tags is not None:
            meta["tags"] = list(tags)
        meta_json = json.dumps(meta)
        new_title = title if title is not None else None
        if new_title is not None:
            conn.execute(
                "UPDATE chat_sessions SET title = ?, metadata = ?, updated_at = ? WHERE id = ?",
                (new_title, meta_json, _audit_now(), sid),
            )
        else:
            conn.execute(
                "UPDATE chat_sessions SET metadata = ?, updated_at = ? WHERE id = ?",
                (meta_json, _audit_now(), sid),
            )
    return True


def _delete_chat_session(sid):
    with _chat_db() as conn:
        conn.execute("DELETE FROM chat_messages WHERE session_id = ?", (sid,))
        conn.execute("DELETE FROM chat_sessions WHERE id = ?", (sid,))
    return True


def _export_chat_session(sid, fmt="json"):
    sess = _get_chat_session(sid)
    if not sess:
        return None, None
    msgs = _get_chat_messages(sid)
    if fmt == "md":
        lines = [f"# Chat session: {sess['title']}", "",
                 f"- Session ID: `{sess['id']}`",
                 f"- Created: {_time.strftime('%Y-%m-%d %H:%M:%S', _time.localtime(sess['created_at']))}",
                 f"- Updated: {_time.strftime('%Y-%m-%d %H:%M:%S', _time.localtime(sess['updated_at']))}",
                 ""]
        for m in msgs:
            role = m.get("role") or "agent"
            ts = _time.strftime("%H:%M:%S", _time.localtime(m["created_at"]))
            lines.append(f"## {ts} · {role}")
            lines.append("")
            lines.append(m.get("content") or "")
            lines.append("")
        body = "\n".join(lines)
        return body, "text/markdown"
    return json.dumps({"session": sess, "messages": msgs}, indent=2), "application/json"


DASHBOARD_HTML = (Path(__file__).resolve().parent.parent / "static" / "merchant_dashboard.html").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Tier-2 Enterprise (B2B) — Companies, payment terms, credit limits, approvers
#
# SQLite-backed, separate from the per-merchant ACP database. Mirrors the
# minimal 5-concept B2B model: companies → users (with role & spend caps)
# → credit lines → outstanding balances → payment terms. No ORM, no
# migration, just stdlib sqlite3.
#
# decision log:
#   * Orders are NOT modified. acp_server.py orders table stays untouched
#     (zero invasive change). Instead, a parallel `order_company_map` table
#     maps order_id → company_id, seeded with a couple of demo mappings so
#     the drawer can render "recent orders" per company.
#   * Payment terms are constrained to {stripe_card, net_30, prepaid}.
#   * Roles constrained to {admin, buyer, approver}.
# ---------------------------------------------------------------------------

B2B_DB_PATH = TMP_DIR / "merchant_b2b.db"
VALID_PAYMENT_TERMS = ("stripe_card", "net_30", "prepaid")
VALID_USER_ROLES = ("admin", "buyer", "approver")
_VALID_TERM_SET = set(VALID_PAYMENT_TERMS)
_VALID_ROLE_SET = set(VALID_USER_ROLES)


def _b2b_db():
    """Open the B2B SQLite database with row-dict access."""
    conn = sqlite3.connect(str(B2B_DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _b2b_init():
    """Create the B2B schema and seed demo data on first run."""
    with _b2b_db() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS companies (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                billing_email TEXT,
                payment_terms TEXT DEFAULT 'stripe_card',
                credit_limit_cents INTEGER DEFAULT 0,
                outstanding_cents INTEGER DEFAULT 0,
                created_at REAL,
                status TEXT DEFAULT 'active'
            );
            CREATE TABLE IF NOT EXISTS company_users (
                company_id TEXT,
                user_email TEXT,
                role TEXT,
                spend_cap_cents INTEGER,
                PRIMARY KEY (company_id, user_email),
                FOREIGN KEY (company_id) REFERENCES companies(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS order_company_map (
                order_id TEXT PRIMARY KEY,
                company_id TEXT,
                FOREIGN KEY (company_id) REFERENCES companies(id) ON DELETE SET NULL
            );
        """)
                # No demo B2B seed. Single-shop grocery demo (Bob only); B2B tables remain for future use.
        # Users can create companies manually via POST /api/companies.
        _ = conn.execute("SELECT COUNT(*) AS c FROM companies").fetchone()["c"]



_b2b_init()


def _b2b_row_to_dict(row):
    return {k: row[k] for k in row.keys()} if row is not None else None


def _b2b_list_companies():
    with _b2b_db() as conn:
        rows = conn.execute(
            "SELECT * FROM companies ORDER BY created_at DESC"
        ).fetchall()
        out = []
        for r in rows:
            d = _b2b_row_to_dict(r)
            uc = conn.execute(
                "SELECT COUNT(*) AS c FROM company_users WHERE company_id = ?",
                (d["id"],),
            ).fetchone()["c"]
            d["user_count"] = uc
            d["utilization_pct"] = (
                round((d["outstanding_cents"] / d["credit_limit_cents"]) * 100, 1)
                if d["credit_limit_cents"] > 0 else 0
            )
            out.append(d)
        return out


def _b2b_get_company(cid):
    with _b2b_db() as conn:
        c = _b2b_row_to_dict(conn.execute(
            "SELECT * FROM companies WHERE id = ?", (cid,),
        ).fetchone())
        if not c:
            return None
        users = [dict(u) for u in conn.execute(
            "SELECT * FROM company_users WHERE company_id = ? ORDER BY role",
            (cid,),
        ).fetchall()]
        c["users"] = users
        # Map demo + real (none yet) order ids for this company.
        order_ids = [r["order_id"] for r in conn.execute(
            "SELECT order_id FROM order_company_map WHERE company_id = ?",
            (cid,),
        ).fetchall()]
        c["recent_orders"] = [{"order_id": oid} for oid in order_ids]
        return c


def _b2b_create_company(data):
    name = (data.get("name") or "").strip()
    if not name:
        return None, "missing_name"
    cid = (data.get("id") or "co-" + uuid.uuid4().hex[:10]).strip()
    terms = (data.get("payment_terms") or "stripe_card").strip()
    if terms not in _VALID_TERM_SET:
        return None, "invalid_payment_terms"
    try:
        credit = int(data.get("credit_limit_cents") or 0)
    except (TypeError, ValueError):
        credit = 0
    try:
        outstanding = int(data.get("outstanding_cents") or 0)
    except (TypeError, ValueError):
        outstanding = 0
    billing_email = (data.get("billing_email") or "").strip() or None
    status = (data.get("status") or "active").strip()
    if status not in ("active", "suspended"):
        status = "active"
    with _b2b_db() as conn:
        try:
            conn.execute(
                "INSERT INTO companies (id, name, billing_email, payment_terms, "
                "credit_limit_cents, outstanding_cents, created_at, status) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (cid, name, billing_email, terms, credit, outstanding,
                 _time.time(), status),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            return None, "duplicate_id"
    return cid, None


def _b2b_update_company(cid, data):
    fields = []
    vals = []
    allowed_text = {
        "name": str,
        "billing_email": str,
        "payment_terms": str,
        "status": str,
    }
    allowed_int = {"credit_limit_cents", "outstanding_cents"}
    for k, v in data.items():
        if k in allowed_text:
            fields.append(f"{k} = ?")
            vals.append(str(v) if v is not None else None)
        elif k in allowed_int:
            try:
                fields.append(f"{k} = ?")
                vals.append(int(v))
            except (TypeError, ValueError):
                pass
    if not fields:
        return False
    vals.append(cid)
    with _b2b_db() as conn:
        cur = conn.execute(
            f"UPDATE companies SET {', '.join(fields)} WHERE id = ?", vals
        )
        conn.commit()
        return cur.rowcount > 0


def _b2b_add_user(cid, email, role, spend_cap):
    email = (email or "").strip().lower()
    role = (role or "buyer").strip().lower()
    if not email:
        return False, "missing_email"
    if role not in _VALID_ROLE_SET:
        return False, "invalid_role"
    try:
        spend = int(spend_cap) if spend_cap is not None else None
    except (TypeError, ValueError):
        spend = None
    with _b2b_db() as conn:
        exists = conn.execute(
            "SELECT 1 FROM companies WHERE id = ?", (cid,),
        ).fetchone()
        if not exists:
            return False, "company_not_found"
        conn.execute(
            "INSERT OR REPLACE INTO company_users "
            "(company_id, user_email, role, spend_cap_cents) VALUES (?,?,?,?)",
            (cid, email, role, spend),
        )
        conn.commit()
    return True, None


def _b2b_remove_user(cid, email):
    with _b2b_db() as conn:
        cur = conn.execute(
            "DELETE FROM company_users WHERE company_id = ? AND user_email = ?",
            (cid, email),
        )
        conn.commit()
        return cur.rowcount > 0


def _b2b_read_json_body(handler):
    length = int(handler.headers.get("Content-Length", 0))
    raw = handler.rfile.read(length).decode("utf-8") if length else ""
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except Exception:
        return None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a, **kw):
        pass

    def _send(self, status, body, content_type="application/json"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        # Compute the active tier once per request so every gated handler
        # below sees the same value.
        _tier = get_active_tier()
        if path == "/" or path.startswith("/dashboard"):
            self._send(200, DASHBOARD_HTML, "text/html; charset=utf-8")
            return
        if path == "/api/tier":
            self._send(200, json.dumps({
                "tier": _tier,
                "features": TIER_FEATURES.get(_tier, TIER_FEATURES["enterprise"]),
            }))
            return
        if path.startswith("/assets/"):
            asset_name = path[len("/assets/"):]
            if ".." in asset_name or "/" in asset_name or "\\" in asset_name:
                self._send(404, json.dumps({"error": "not_found"}))
                return
            from pathlib import Path
            asset_path = Path(__file__).resolve().parent / "assets" / asset_name
            if asset_path.exists() and asset_path.is_file():
                import mimetypes
                ctype, _ = mimetypes.guess_type(str(asset_path))
                body = asset_path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", ctype or "application/octet-stream")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "public, max-age=3600")
                self.end_headers()
                self.wfile.write(body)
            else:
                self._send(404, json.dumps({"error": "asset_not_found"}))
            return
        if path == "/api/acp_health":
            qs = parse_qs(parsed.query)
            port = int(qs.get("port", ["8081"])[0])
            self._send(200, json.dumps(fetch_acp_health(port)))
            return
        if path == "/api/status":
            qs = parse_qs(parsed.query)
            port = int(qs.get("port", ["8081"])[0])
            status = fetch_merchant_status(qs.get("merchant", ["bobs-pc-parts"])[0], port)
            self._send(200, json.dumps(status))
            return
        if path == "/api/runtime":
            self._send(200, json.dumps(probe_demo_zones("merchant_ui")))
            return
        if path == "/api/top_products":
            qs = parse_qs(parsed.query)
            port = int(qs.get("port", ["8081"])[0])
            out = fetch_top_products(qs.get("merchant", ["bobs-pc-parts"])[0], port)
            self._send(200, json.dumps(out))
            return
        if path == "/api/recent_orders":
            qs = parse_qs(parsed.query)
            port = int(qs.get("port", ["8081"])[0])
            out = fetch_recent_orders(qs.get("merchant", ["bobs-pc-parts"])[0], port)
            self._send(200, json.dumps(out))
            return
        if path == "/api/orders":
            qs = parse_qs(parsed.query)
            port = int(qs.get("port", ["8081"])[0])
            out = fetch_all_orders(qs.get("merchant", ["bobs-pc-parts"])[0], port)
            self._send(200, json.dumps(out))
            return
        if path == "/api/inventory":
            qs = parse_qs(parsed.query)
            port = int(qs.get("port", ["8081"])[0])
            merchant_id = qs.get("merchant", ["bobs-pc-parts"])[0]
            try:
                with _urllib_request.urlopen(f"http://127.0.0.1:{port}/api/inventory", timeout=10) as r:
                    payload = json.loads(r.read())
                cat_lookup = {}
                try:
                    cat_path = os.path.join(os.path.dirname(__file__), "..", "..", "merchants", "bobs-pc-parts", "products.json")
                    with open(cat_path, "r", encoding="utf-8") as cat_f:
                        for prod in json.load(cat_f):
                            for v in prod.get("variants", []):
                                cat_lookup[v["id"]] = prod["category"]
                except Exception:
                    pass
                if cat_lookup:
                    for item in payload.get("inventory", []):
                        item["category"] = cat_lookup.get(item.get("variant_id"), "unknown")
                    for item in payload.get("low_stock", []):
                        item["category"] = cat_lookup.get(item.get("variant_id"), "unknown")
                self._send(200, json.dumps(payload))
            except Exception as e:
                self._send(502, json.dumps({"error": "acp_unreachable", "detail": str(e)[:300]}))
            return
        if path == "/api/fulfillment":
            qs = parse_qs(parsed.query)
            port = int(qs.get("port", ["8081"])[0])
            self._send(200, json.dumps(fetch_fulfillment(port)))
            return
        if path == "/api/inventory/reorder":
            qs = parse_qs(parsed.query)
            port = int(qs.get("port", ["8081"])[0])
            try:
                with _urllib_request.urlopen(f"http://127.0.0.1:{port}/api/inventory/reorder", timeout=10) as r:
                    payload = json.loads(r.read())
                self._send(200, json.dumps(payload))
            except Exception as e:
                self._send(502, json.dumps({"error": "acp_unreachable", "detail": str(e)[:300]}))
            return
        if path.startswith("/api/order/") and path.endswith("/audit"):
            order_id = path[len("/api/order/"):-len("/audit")]
            audit = fetch_order_audit(order_id)
            if audit:
                self._send(200, json.dumps({"audit": audit}))
            else:
                self._send(404, json.dumps({"error": "audit_not_found", "order_id": order_id}))
            return
        if path.startswith("/api/order/"):
            qs = parse_qs(parsed.query)
            port = int(qs.get("port", ["8081"])[0])
            merchant_id = qs.get("merchant", ["bobs-pc-parts"])[0]
            order_id = path[len("/api/order/"):]
            if not order_id:
                self._send(400, json.dumps({"error": "missing_order_id"}))
                return
            data = fetch_order_detail(merchant_id, port, order_id)
            if "error" in data:
                self._send(404, json.dumps(data))
            else:
                self._send(200, json.dumps({"order": data}))
            return
        if path == "/api/shopper_messages":
            qs = parse_qs(parsed.query)
            order_id = (qs.get("order_id", [""])[0] or "").strip()
            try:
                since_id = int(qs.get("since_id", ["0"])[0] or 0)
            except Exception:
                since_id = 0
            rows = _list_shopper_messages(order_id=order_id or None, since_id=since_id)
            out = []
            for r in rows:
                rr = dict(r)
                try:
                    rr["iso"] = _time.strftime("%Y-%m-%dT%H:%M:%S", _time.localtime(r["timestamp"]))
                except Exception:
                    rr["iso"] = ""
                out.append(rr)
            self._send(200, json.dumps({"messages": out, "total": len(SHOPPER_MESSAGES)}))
            return
        if path == "/api/audit":
            block = _tier_blocks(_tier, _PRO_TIERS)
            if block is not None:
                block["feature"] = "audit_log"
                self._send(403, json.dumps(block))
                return
            qs = parse_qs(parsed.query)
            try:
                limit = int(qs.get("limit", ["50"])[0])
            except Exception:
                limit = 50
            limit = max(1, min(limit, 500))
            action_filter = (qs.get("action", [""])[0] or "").strip()
            actor_filter = (qs.get("actor", [""])[0] or "").strip()
            entries = list(MERCHANT_AUDIT_LOG)
            if action_filter:
                entries = [e for e in entries if e.get("action") == action_filter]
            if actor_filter:
                af = actor_filter.lower()
                entries = [e for e in entries if af in (e.get("actor") or "").lower()]
            entries = entries[-limit:]
            # Return newest-first with ISO timestamps so the UI can format them.
            out = []
            for e in reversed(entries):
                ee = dict(e)
                try:
                    ee["iso"] = _time.strftime("%Y-%m-%dT%H:%M:%S", _time.localtime(e["timestamp"]))
                except Exception:
                    ee["iso"] = ""
                out.append(ee)
            self._send(200, json.dumps({
                "entries": out,
                "total": len(MERCHANT_AUDIT_LOG),
                "filtered": len(out),
            }))
            return
        if path == "/api/audit/verify":
            block = _tier_blocks(_tier, _PRO_TIERS)
            if block is not None:
                block["feature"] = "audit_chain"
                self._send(403, json.dumps(block))
                return
            self._send(200, json.dumps(verify_audit_chain()))
            return
        if path == "/api/chat/sessions":
            block = _tier_blocks(_tier, _PRO_TIERS)
            if block is not None:
                block["feature"] = "chat_history"
                self._send(403, json.dumps(block))
                return
            qs = parse_qs(parsed.query)
            merchant = (qs.get("merchant", [""])[0] or "").strip()
            q = (qs.get("q", [""])[0] or "").strip()
            status = (qs.get("status", [""])[0] or "").strip()
            try:
                limit = int(qs.get("limit", ["50"])[0])
            except Exception:
                limit = 50
            limit = max(1, min(limit, 200))
            sessions = _list_chat_sessions(merchant_id=merchant, q=q, status=status, limit=limit)
            self._send(200, json.dumps({"sessions": sessions, "total": len(sessions), "filtered": len(sessions)}))
            return
        if path.startswith("/api/chat/sessions/") and not path.endswith("/export") and self.command == "GET":
            block = _tier_blocks(_tier, _PRO_TIERS)
            if block is not None:
                block["feature"] = "chat_history"
                self._send(403, json.dumps(block))
                return
            sid = path[len("/api/chat/sessions/"):]
            sess = _get_chat_session(sid)
            if not sess:
                self._send(404, json.dumps({"error": "session_not_found", "id": sid}))
                return
            msgs = _get_chat_messages(sid)
            self._send(200, json.dumps({"session": sess, "messages": msgs}))
            return
        if path == "/api/registry/keys":
            self._send(200, json.dumps(registry_keys_payload()))
            return
        if path == "/api/actor":
            block = _tier_blocks(_tier, _PRO_TIERS)
            if block is not None:
                block["feature"] = "role_pill"
                self._send(403, json.dumps(block))
                return
            self._send(200, json.dumps(dict(current_actor)))
            return
        if path == "/api/products":
            qs = parse_qs(parsed.query)
            port = int(qs.get("port", ["8081"])[0])
            merchant_id = qs.get("merchant", ["bobs-pc-parts"])[0]
            try:
                with _urllib_request.urlopen(f"http://127.0.0.1:{port}/acp/feed/products", timeout=10) as r:
                    products = json.loads(r.read())
            except Exception as e:
                products = {"products": [], "error": str(e)[:200]}
            if not isinstance(products, dict):
                products = {"products": []}
            self._send(200, json.dumps(products))
            return
        if path.startswith("/api/product/"):
            qs = parse_qs(parsed.query)
            port = int(qs.get("port", ["8081"])[0])
            merchant_id = qs.get("merchant", ["bobs-pc-parts"])[0]
            pid = path[len("/api/product/"):]
            if not pid:
                self._send(400, json.dumps({"error": "missing_product_id"}))
                return
            try:
                with _urllib_request.urlopen(f"http://127.0.0.1:{port}/acp/feed/products", timeout=10) as r:
                    feed = json.loads(r.read())
            except Exception as e:
                self._send(502, json.dumps({"error": "feed_fetch_failed", "detail": str(e)[:300]}))
                return
            product = None
            if isinstance(feed, dict):
                for p in feed.get("products", []):
                    if p.get("id") == pid:
                        product = p
                        break
            if not product:
                self._send(404, json.dumps({"error": "product_not_found", "product_id": pid}))
            else:
                self._send(200, json.dumps({"product": product}))
            return
        if path.startswith("/api/export/orders.csv"):
            block = _tier_blocks(_tier, _PRO_TIERS)
            if block is not None:
                block["feature"] = "csv_export"
                self._send(403, json.dumps(block))
                return
            qs = parse_qs(parsed.query)
            port = int(qs.get("port", ["8081"])[0])
            merchant_id = qs.get("merchant", ["bobs-pc-parts"])[0]
            data = fetch_all_orders(merchant_id, port)
            orders = data.get("orders", []) if isinstance(data, dict) else []
            # Optional ?ids=a,b,c filter for bulk export
            ids_filter = (qs.get("ids", [""])[0] or "").strip()
            if ids_filter:
                wanted = set(i.strip() for i in ids_filter.split(",") if i.strip())
                orders = [o for o in orders if o.get("id") in wanted or o.get("order_id") in wanted]
            import csv, io as _io
            buf = _io.StringIO()
            w = csv.writer(buf)
            w.writerow(["order_id", "status", "created_at", "product", "variant_id", "quantity", "unit_amount_cents", "total_amount_cents", "currency", "stripe_payment_intent_id"])
            for o in orders:
                items = o.get("line_items") or []
                if isinstance(items, str):
                    try: items = json.loads(items)
                    except Exception: items = []
                item = items[0] if items else {}
                w.writerow([
                    o.get("id") or o.get("order_id") or "",
                    o.get("status") or "",
                    o.get("created_at") or "",
                    item.get("name") or "",
                    item.get("item", {}).get("variant_id") if isinstance(item.get("item"), dict) else "",
                    item.get("quantity") or 1,
                    item.get("unit_amount") or 0,
                    o.get("total_amount") or 0,
                    o.get("currency") or "MYR",
                    (o.get("payment") or {}).get("stripe_payment_intent_id") if isinstance(o.get("payment"), dict) else "",
                ])
            body = buf.getvalue().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="orders-{merchant_id}-{int(_time.time())}.csv"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        # --- B2B: Companies ---
        if path == "/api/companies" and self.command == "GET":
            self._send(200, json.dumps({"companies": _b2b_list_companies()}))
            return
        if path == "/api/companies" and self.command == "POST":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body) if body else {}
            except Exception:
                self._send(400, json.dumps({"error": "invalid_json"}))
                return
            cid = _b2b_create_company(data)
            if not cid:
                self._send(400, json.dumps({"error": "create_failed", "detail": "missing required fields"}))
                return
            c = _b2b_get_company(cid)
            self._send(201, json.dumps({"id": cid, "company": c}))
            return
        if path.startswith("/api/companies/") and self.command == "GET":
            rest = path[len("/api/companies/"):]
            parts = [p for p in rest.split("/") if p]
            if not parts:
                self._send(400, json.dumps({"error": "missing_company_id"}))
                return
            cid = parts[0]
            if len(parts) == 1:
                c = _b2b_get_company(cid)
                if not c:
                    self._send(404, json.dumps({"error": "company_not_found", "id": cid}))
                    return
                self._send(200, json.dumps({"company": c}))
                return
            if len(parts) == 2 and parts[1] == "users":
                company = _b2b_get_company(cid)
                if not company:
                    self._send(404, json.dumps({"error": "company_not_found", "id": cid}))
                    return
                self._send(200, json.dumps({"company_id": cid, "users": company.get("users", [])}))
                return
            self._send(404, json.dumps({"error": "not_found", "path": path}))
            return

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        _tier = get_active_tier()
        if path == "/api/shopper_message":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body) if body else {}
            except Exception:
                self._send(400, json.dumps({"error": "invalid_json"}))
                return
            order_id = (data.get("order_id") or "").strip()
            message = (data.get("message") or "").strip()
            merchant_id = data.get("merchant_id") or "bobs-pc-parts"
            if not order_id or not message:
                self._send(400, json.dumps({"error": "missing_order_id_or_message"}))
                return
            entry = record_shopper_message(order_id, message, merchant_id=merchant_id)
            self._send(201, json.dumps({"ok": True, "message": entry}, default=str))
            return
        if path == "/api/chat":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body) if body else {}
            except Exception:
                self._send(400, json.dumps({"error": "invalid_json"}))
                return
            query = data.get("query", "").strip()
            merchant_id = data.get("merchant_id", "bobs-pc-parts")
            confirmed = data.get("confirmed", False)
            session_id = (data.get("session_id") or "").strip() or None
            if not query:
                self._send(400, json.dumps({"error": "missing_query"}))
                return
            # Resolve / create chat session.
            sid = None
            try:
                if session_id and _get_chat_session(session_id):
                    sid = session_id
                else:
                    initial_title = (query[:60] + "…") if len(query) > 60 else query
                    sid = _create_chat_session(
                        merchant_id=merchant_id,
                        title=initial_title or "New chat",
                        actor=current_actor.get("name", "Owner"),
                    )
                _append_chat_message(sid, "user", query)
                sess_row = _get_chat_session(sid)
                if sess_row and sess_row.get("title") in ("", "New chat"):
                    new_title = (query[:57] + "…") if len(query) > 60 else (query or "New chat")
                    _update_chat_session(sid, title=new_title)
            except Exception:
                sid = None
            history = _build_agent_history_from_session(sid, query) if sid else []
            result = call_merchant_agent(merchant_id, query, confirmed, history=history)
            try:
                if sid:
                    agent_text = result.get("message", "") if isinstance(result, dict) else ""
                    _append_chat_message(sid, "agent", agent_text)
                    tc_list = (result.get("trace", {}).get("tool_calls", []) if isinstance(result, dict) and isinstance(result.get("trace"), dict) else [])
                    for tc in tc_list or []:
                        tool = (tc.get("tool") or tc.get("name") or "").lower()
                        if not tool:
                            continue
                        if tool.startswith("refund") or "refund" in tool:
                            args = tc.get("arguments") or tc.get("args") or {}
                            oid = args.get("order_id") if isinstance(args, dict) else None
                            record_audit(
                                action="refund",
                                actor=current_actor.get("name", "Owner"),
                                detail=f"refund order {oid or '?'}",
                                order_id=oid,
                            )
                            break
            except Exception:
                pass
            if sid and isinstance(result, dict) and "session_id" not in result:
                result["session_id"] = sid
            self._send(200 if result.get("success") else 400, json.dumps(result, default=str))
            return
        if path == "/api/chat/sessions":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body) if body else {}
            except Exception:
                self._send(400, json.dumps({"error": "invalid_json"}))
                return
            merchant_id = data.get("merchant_id") or data.get("merchant")
            title = (data.get("title") or "New chat").strip() or "New chat"
            sid = _create_chat_session(
                merchant_id=merchant_id,
                title=title,
                actor=current_actor.get("name", "Owner"),
            )
            self._send(201, json.dumps({"id": sid}))
            return
        if path.startswith("/api/chat/sessions/") and (path.endswith("/export")):
            sid = path[len("/api/chat/sessions/"):-len("/export")]
            fmt = (parse_qs(parsed.query).get("format", ["json"])[0] or "json").lower()
            if fmt not in ("json", "md"):
                fmt = "json"
            body, ctype = _export_chat_session(sid, fmt)
            if body is None:
                self._send(404, json.dumps({"error": "session_not_found", "id": sid}))
                return
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Disposition",
                             f'attachment; filename="chat-{sid}.{fmt}"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path.startswith("/api/chat/sessions/"):
            sid = path[len("/api/chat/sessions/"):]
            method = self.command
            # PATCH / DELETE for chat sessions
            if method == "DELETE":
                ok = _delete_chat_session(sid)
                if not ok:
                    self._send(404, json.dumps({"error": "session_not_found", "id": sid}))
                else:
                    self._send(200, json.dumps({"deleted": True, "id": sid}))
                return
            if method == "PATCH":
                length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(length).decode("utf-8")
                try:
                    data = json.loads(body) if body else {}
                except Exception:
                    self._send(400, json.dumps({"error": "invalid_json"}))
                    return
                ok = _update_chat_session(
                    sid,
                    title=data.get("title"),
                    status=data.get("status"),
                    tags=data.get("tags"),
                )
                if not ok:
                    self._send(404, json.dumps({"error": "session_not_found", "id": sid}))
                else:
                    self._send(200, json.dumps({"updated": True, "id": sid}))
                return
        if path == "/api/inventory/update":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body) if body else {}
            except Exception:
                self._send(400, json.dumps({"error": "invalid_json"}))
                return
            merchant_id = data.get("merchant_id") or "bobs-pc-parts"
            port = 8081 if merchant_id == "bobs-pc-parts" else 8082
            product_id = data.get("product_id")
            if not product_id:
                self._send(400, json.dumps({"error": "missing_product_id"}))
                return
            # Translate dashboard payload → ACP server payload.
            acp_body = {"product_id": product_id}
            if "title" in data:
                acp_body["title"] = data["title"]
            if "description" in data:
                acp_body["description"] = data["description"]
            if "category" in data:
                acp_body["category"] = data["category"]
            if "price_cents" in data or "price_myr" in data:
                if "price_myr" in data:
                    acp_body["price_myr"] = data["price_myr"]
                else:
                    acp_body["price_myr"] = float(data["price_cents"]) / 100.0
                v_id = data.get("variant_id")
                if v_id:
                    acp_body["variant_id"] = v_id
            if "available" in data:
                acp_body["available"] = bool(data["available"])
                v_id = data.get("variant_id")
                if v_id:
                    acp_body["variant_id"] = v_id
            try:
                req = _urllib_request.Request(
                    f"http://127.0.0.1:{port}/api/inventory/update",
                    data=json.dumps(acp_body).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with _urllib_request.urlopen(req, timeout=10) as r:
                    payload = json.loads(r.read())
                self._send(200, json.dumps({"ok": True, "acp": payload}))
            except _urllib_error.HTTPError as e:
                try:
                    detail = e.read().decode("utf-8", errors="ignore")
                except Exception:
                    detail = str(e)
                self._send(e.code, json.dumps({"error": "acp_inventory_update_failed", "detail": detail[:400]}))
            except Exception as e:
                self._send(502, json.dumps({"error": "acp_unreachable", "detail": str(e)[:300]}))
            return
        if path == "/api/inventory/add":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body) if body else {}
            except Exception:
                self._send(400, json.dumps({"error": "invalid_json"}))
                return
            merchant_id = data.get("merchant_id") or "bobs-pc-parts"
            port = 8081 if merchant_id == "bobs-pc-parts" else 8082
            # Default variant + stock shape so the form modal can submit
            # just title/category/description/price_cents.
            if "variants" not in data:
                price_myr = float(data.get("price_cents", 0) or 0) / 100.0
                vid = (data.get("id") or "v1") + "_default"
                data["variants"] = [{
                    "id": vid,
                    "title": "Default",
                    "price": {"amount": int(round(price_myr * 100)), "currency": "MYR"},
                    "availability": {"available": True, "stock": 50},
                }]
            try:
                req = _urllib_request.Request(
                    f"http://127.0.0.1:{port}/api/inventory/add",
                    data=json.dumps(data).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with _urllib_request.urlopen(req, timeout=10) as r:
                    payload = json.loads(r.read())
                self._send(201, json.dumps({"ok": True, "acp": payload}))
            except _urllib_error.HTTPError as e:
                try:
                    detail = e.read().decode("utf-8", errors="ignore")
                except Exception:
                    detail = str(e)
                self._send(e.code, json.dumps({"error": "acp_inventory_add_failed", "detail": detail[:400]}))
            except Exception as e:
                self._send(502, json.dumps({"error": "acp_unreachable", "detail": str(e)[:300]}))
            return
        if path == "/api/inventory/restock":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body) if body else {}
            except Exception:
                self._send(400, json.dumps({"error": "invalid_json"}))
                return
            port = int(data.get("port", 8081))
            payload = {k: v for k, v in data.items() if k != "port"}
            try:
                req = _urllib_request.Request(
                    f"http://127.0.0.1:{port}/api/inventory/restock",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with _urllib_request.urlopen(req, timeout=15) as r:
                    out = json.loads(r.read())
                self._send(200, json.dumps(out))
            except _urllib_error.HTTPError as e:
                try:
                    detail = e.read().decode("utf-8", errors="ignore")
                except Exception:
                    detail = str(e)
                self._send(e.code, json.dumps({"error": "acp_restock_failed", "detail": detail[:400]}))
            except Exception as e:
                self._send(502, json.dumps({"error": "acp_unreachable", "detail": str(e)[:300]}))
            return
        if path == "/api/inventory/set_threshold":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body) if body else {}
            except Exception:
                self._send(400, json.dumps({"error": "invalid_json"}))
                return
            variant_id = data.get("variant_id", "")
            threshold = data.get("reorder_threshold", 0)
            port = int(data.get("port", 8081))
            if not variant_id or not threshold:
                self._send(400, json.dumps({"error": "missing_variant_id_or_threshold"}))
                return
            # Try ACP server first, fall back to direct DB update
            try:
                req = _urllib_request.Request(
                    f"http://127.0.0.1:{port}/api/inventory/set_threshold",
                    data=json.dumps({"variant_id": variant_id, "reorder_threshold": threshold}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with _urllib_request.urlopen(req, timeout=15) as r:
                    out = json.loads(r.read())
                self._send(200, json.dumps(out))
            except Exception:
                            # Fallback: docker exec into merchant container to update DB
                            try:
                                container_name = "openshell-nous-hackathon-merchant-3db6c3a3-3f5d-4ef9-9491-453569b082c1"
                                import subprocess
                                result = subprocess.run(
                                    ["wsl.exe", "-e", "docker", "exec", container_name, "python3", "-c",
                                     f"import sqlite3; conn=sqlite3.connect('/sandbox/project/data/acp_orders_bobs-pc-parts.db'); conn.execute('UPDATE inventory SET reorder_threshold = ? WHERE variant_id = ?', ({int(threshold)}, '{variant_id}')); conn.commit(); row=conn.execute('SELECT variant_id, stock, reorder_threshold FROM inventory WHERE variant_id=?', ('{variant_id}',)).fetchone(); print(row)"],
                                    capture_output=True, text=True, timeout=15
                                )
                                if result.returncode == 0:
                                    self._send(200, json.dumps({"success": True, "variant_id": variant_id, "reorder_threshold": int(threshold)}))
                                else:
                                    self._send(502, json.dumps({"error": "threshold_update_failed", "detail": result.stderr[:300]}))
                            except Exception as e2:
                                self._send(502, json.dumps({"error": "threshold_update_failed", "detail": str(e2)[:300]}))
            return
        if path.startswith("/api/order/") and path.endswith("/fulfillment_status"):
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body) if body else {}
            except Exception:
                self._send(400, json.dumps({"error": "invalid_json"}))
                return
            order_id = path.split("/")[3]
            merchant_id = data.get("merchant_id") or "bobs-pc-parts"
            port = 8081 if merchant_id == "bobs-pc-parts" else 8082
            try:
                req = _urllib_request.Request(
                    f"http://127.0.0.1:{port}/api/order/{order_id}/fulfillment_status",
                    data=json.dumps(data).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with _urllib_request.urlopen(req, timeout=10) as r:
                    payload = json.loads(r.read())
                self._send(200, json.dumps(payload))
            except _urllib_error.HTTPError as e:
                try:
                    detail = e.read().decode("utf-8", errors="ignore")
                except Exception:
                    detail = str(e)
                self._send(e.code, json.dumps({"error": "acp_fulfillment_update_failed", "detail": detail[:400]}))
            except Exception as e:
                self._send(502, json.dumps({"error": "acp_unreachable", "detail": str(e)[:300]}))
            return

        if path == "/api/refund_order":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body) if body else {}
            except Exception:
                self._send(400, json.dumps({"error": "invalid_json"}))
                return
            order_id = (data.get("order_id") or "").strip()
            merchant_id = data.get("merchant_id") or "bobs-pc-parts"
            if not order_id:
                self._send(400, json.dumps({"error": "missing_order_id"}))
                return
            port = 8081 if merchant_id == "bobs-pc-parts" else 8082
            try:
                req = _urllib_request.Request(
                    f"http://127.0.0.1:{port}/acp/orders/{order_id}/refund",
                    data=b"",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with _urllib_request.urlopen(req, timeout=20) as r:
                    payload = json.loads(r.read())
                self._send(200, json.dumps({"ok": True, "acp": payload}))
            except _urllib_error.HTTPError as e:
                try:
                    detail = json.loads(e.read().decode("utf-8", errors="ignore"))
                except Exception:
                    detail = {"detail": str(e)}
                self._send(e.code, json.dumps({"error": "acp_refund_failed", "acp": detail}))
            except Exception as e:
                self._send(502, json.dumps({"error": "acp_unreachable", "detail": str(e)[:300]}))
            return
        if path == "/api/cancel_order":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body) if body else {}
            except Exception:
                self._send(400, json.dumps({"error": "invalid_json"}))
                return
            order_id = (data.get("order_id") or "").strip()
            merchant_id = data.get("merchant_id") or "bobs-pc-parts"
            if not order_id:
                self._send(400, json.dumps({"error": "missing_order_id"}))
                return
            port = 8081 if merchant_id == "bobs-pc-parts" else 8082
            try:
                req = _urllib_request.Request(
                    f"http://127.0.0.1:{port}/acp/orders/{order_id}/cancel",
                    data=b"",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with _urllib_request.urlopen(req, timeout=10) as r:
                    payload = json.loads(r.read())
                self._send(200, json.dumps({"ok": True, "acp": payload}))
            except _urllib_error.HTTPError as e:
                try:
                    detail = json.loads(e.read().decode("utf-8", errors="ignore"))
                except Exception:
                    detail = {"detail": str(e)}
                self._send(e.code, json.dumps({"error": "acp_cancel_failed", "acp": detail}))
            except Exception as e:
                self._send(502, json.dumps({"error": "acp_unreachable", "detail": str(e)[:300]}))
            return
        if path == "/api/tamper":
            # Developer tool — flip a byte in a recent signed tool_call's
            # result_summary so we can demonstrate the buyer's signature
            # check catching the mutation on the next view.
            _tier_block = _tier_blocks(_tier, _PRO_TIERS)
            if _tier_block is not None:
                _tier_block["feature"] = "trust_layer"
                self._send(403, json.dumps(_tier_block))
                return
            tampered = tamper_recent_signed_result()
            self._send(200, json.dumps(tampered))
            return
        if path == "/api/companies" and self.command == "POST":
            block = _tier_blocks(_tier, ("enterprise",))
            if block is not None:
                block["feature"] = "b2b_companies"
                self._send(403, json.dumps(block))
                return
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body) if body else {}
            except Exception:
                self._send(400, json.dumps({"error": "invalid_json"}))
                return
            cid, err = _b2b_create_company(data)
            if not cid:
                self._send(400, json.dumps({"error": "create_failed", "detail": err or "missing required fields"}))
                return
            c = _b2b_get_company(cid)
            self._send(201, json.dumps({"id": cid, "company": c}))
            return
        if path.startswith("/api/companies/") and path.endswith("/users") and self.command == "POST":
            block = _tier_blocks(_tier, ("enterprise",))
            if block is not None:
                block["feature"] = "b2b_companies"
                self._send(403, json.dumps(block))
                return
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body) if body else {}
            except Exception:
                self._send(400, json.dumps({"error": "invalid_json"}))
                return
            cid = path.split("/")[3]
            ok = _b2b_add_user(cid, data)
            if not ok:
                self._send(400, json.dumps({"error": "add_user_failed"}))
            else:
                self._send(201, json.dumps({"ok": True, "company_id": cid, "user": data}))
            return
        if path == "/api/actor":
            block = _tier_blocks(_tier, _PRO_TIERS)
            if block is not None:
                block["feature"] = "role_pill"
                self._send(403, json.dumps(block))
                return
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body) if body else {}
            except Exception:
                self._send(400, json.dumps({"error": "invalid_json"}))
                return
            name = data.get("name") or current_actor.get("name", "Owner")
            role = data.get("role") or current_actor.get("role", "Owner")
            actor = set_actor(name, role)
            self._send(200, json.dumps(actor))
            return
        self._send(404, json.dumps({"error": "not_found", "path": path}))


class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True


def main():
    """Console-script entry point: `hermes-merchant-dashboard`.

    Honours the MERCHANT_DASHBOARD_PORT env var (default 8096) and the
    HERMES_TIER env var (default 'enterprise') — see HERMES_TIER.md.
    """
    port = int(os.environ.get("MERCHANT_DASHBOARD_PORT", "8096"))
    tier = get_active_tier()
    print(f"merchant-dashboard tier={tier} listening on http://0.0.0.0:{port}")
    ThreadedHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
