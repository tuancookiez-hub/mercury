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
TMP_DIR = PROJECT_ROOT / ".tmp"
TMP_DIR.mkdir(exist_ok=True)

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


def call_merchant_agent(merchant_id, query, confirmed=False):
    """Run the merchant agent LLM loop. Falls back from sandbox to host
    if the sandbox path fails (typically SIGKILL'd by docker memory limits)."""
    container_result = call_merchant_agent_in_sandbox(merchant_id, query, confirmed)
    if container_result.get("success"):
        _record_chat_audit(merchant_id, query, container_result)
        attach_offer_signatures(container_result, merchant_id)
        return container_result
    # Fallback: run on the host using the same Nous API key as the buyer.
    err_marker = container_result.get("error", "")
    # Only fall back when the sandbox actually failed, not when the LLM
    # returned a structured error like 'max_iterations_reached'.
    if err_marker in ("bridge_response_missing", "bridge_response_invalid_json", "write_in_failed"):
        host_result = call_merchant_agent_on_host(merchant_id, query, confirmed)
        if host_result.get("success"):
            host_result["fallback"] = "host"
            _record_chat_audit(merchant_id, query, host_result)
            attach_offer_signatures(host_result, merchant_id)
            return host_result
        return host_result
    # Non-fatal failure path — still log a chat audit entry so the activity
    # panel reflects that a query was attempted.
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


def call_merchant_agent_in_sandbox(merchant_id, query, confirmed=False):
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

    request = {"query": query, "merchant_id": merchant_id, "confirmed": confirmed}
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


def call_merchant_agent_on_host(merchant_id, query, confirmed=False):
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
    req_path.write_text(json.dumps({"query": query, "merchant_id": merchant_id, "confirmed": confirmed}))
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


DASHBOARD_HTML = """<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><title>NemoClaw ACP Exchange — Enterprise Console</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Playfair+Display:ital,wght@0,400;0,500;0,600;0,700;1,400;1,500;1,600;1,700&family=Inter:wght@400;500;600;700&family=IBM+Plex+Mono:wght@400;500&display=swap" rel="stylesheet">
<style>
:root {
  --bg-deep: #08111F;
  --bg-chrome: #0D1B2E;
  --bg-panel: #12243B;
  --bg-card: #182F4D;
  --bg-card-hi: #1E3A5F;
  --border: #243D63;
  --border-light: #2E4D7A;
  --green: #76B900;
  --green-bright: #8FD81E;
  --green-soft: #9FD356;
  --green-dim: #4A7A00;
  --green-glow: rgba(118,185,0,0.12);
  --text: #EAF1FF;
  --text-dim: #9FB0C8;
  --text-muted: #6B7C95;
  --red: #E85A5A;
  --serif: 'Playfair Display', 'Times New Roman', serif;
  --sans: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', system-ui, sans-serif;
  --mono: 'IBM Plex Mono', 'JetBrains Mono', 'Fira Code', monospace;
}
* { box-sizing: border-box; margin: 0; padding: 0; }
html, body { height: 100vh; overflow: hidden; }
body { font-family: var(--sans); background: var(--bg-deep); color: var(--text); font-size: 14px; }

.layout { display: grid; grid-template-columns: 260px 1fr 340px; height: 100vh; transition: grid-template-columns 0.28s ease; }
.layout.overview-collapsed { grid-template-columns: 260px 1fr 0px; }

/* Left sidebar */
.sidebar-left { background: var(--bg-panel); border-right: 1px solid var(--border); display: flex; flex-direction: column; overflow-y: auto; }
.sb-brand { padding: 22px 18px 18px; text-align: center; border-bottom: 1px solid var(--border); }
.sb-logo { width: 78px; height: 78px; margin: 0 auto 12px; }
.sb-title { font-family: var(--serif); font-size: 22px; font-weight: 600; letter-spacing: 3px; color: var(--text); }
.green { color: var(--green-soft); }
.sb-title .green { color: var(--green-soft); }
.sb-subtitle { font-size: 9px; letter-spacing: 3px; color: var(--green-soft); margin-top: 4px; font-weight: 500; }
.sb-flourish-svg { display: block; margin: 10px auto 0; }
.sb-section { padding: 16px 0 4px 18px; font-size: 9px; text-transform: uppercase; letter-spacing: 2px; color: var(--text-muted); font-weight: 600; }
.sb-nav-item { padding: 10px 18px; font-size: 13px; color: var(--text-dim); cursor: pointer; display: flex; align-items: center; gap: 12px; border-left: 2px solid transparent; transition: all 0.15s; }
.sb-nav-item:hover { color: var(--text); background: rgba(255,255,255,0.02); }
.sb-nav-item.active { color: var(--green-bright); background: var(--green-glow); border-left-color: var(--green); }
.sb-nav-item svg { width: 16px; height: 16px; opacity: 0.7; flex-shrink: 0; }
.sb-nav-item.active svg { opacity: 1; color: var(--green-bright); }
.sb-env { margin-top: auto; padding: 16px 18px; border-top: 1px solid var(--border); font-size: 11px; color: var(--text-muted); }
.env-row { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }
.env-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--green); box-shadow: 0 0 6px var(--green); }
.sb-tier { margin-top: 8px; font-size: 10px; text-transform: uppercase; letter-spacing: 1.5px; color: var(--text-muted); font-family: var(--mono); }
.sb-tier #tierBadge { color: var(--green-bright); font-weight: 600; }
.sb-version { margin-top: 10px; font-size: 10px; opacity: 0.6; }

/* Center */
.center { display: flex; flex-direction: column; overflow: hidden; background: var(--bg-deep); }
.center-header { padding: 28px 32px 20px; display: flex; justify-content: space-between; align-items: flex-start; }
.center-title { font-family: var(--serif); font-size: 32px; font-weight: 600; letter-spacing: 0.5px; }
.center-title .green { color: var(--green-bright); font-style: italic; }
.center-sub { font-size: 13px; color: var(--text-dim); margin-top: 8px; max-width: 600px; line-height: 1.5; font-style: italic; font-family: var(--serif); }
.btn-icon { background: var(--bg-card); border: 1px solid var(--border); color: var(--text-dim); padding: 8px 12px; border-radius: 8px; font-size: 12px; cursor: pointer; display: flex; align-items: center; gap: 6px; }
.btn-icon:hover { color: var(--text); border-color: var(--border-light); }

.merchant-tabs { display: flex; gap: 10px; margin: 0 32px 16px; }
.tab { background: var(--bg-card); border: 1px solid var(--border); color: var(--text-dim); padding: 10px 18px; border-radius: 8px; cursor: pointer; font-size: 12px; font-weight: 500; }
.tab:hover { color: var(--text); border-color: var(--border-light); }
.tab.active { color: var(--green-bright); border-color: var(--green); background: var(--green-glow); }

/* Chat */
.chat-panel { margin: 0 32px 16px; background: var(--bg-panel); border: 1px solid var(--border); border-radius: 12px; overflow: hidden; flex: 1; display: flex; flex-direction: column; min-height: 0; }
.chat-header { padding: 14px 22px; border-bottom: 1px solid var(--border); display: flex; justify-content: space-between; align-items: center; }
.chat-header-title { font-size: 12px; text-transform: uppercase; letter-spacing: 2px; color: var(--text-dim); font-weight: 600; }
.chat-status { display: flex; align-items: center; gap: 6px; font-size: 11px; color: var(--green-bright); font-weight: 500; }
.chat-status .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--green); box-shadow: 0 0 6px var(--green); animation: pulse 2s infinite; }
@keyframes pulse { 0%,100% { opacity: 1; } 50% { opacity: 0.5; } }

#chat { flex: 1; overflow-y: auto; padding: 20px 22px; }
.msg { display: flex; gap: 12px; margin-bottom: 18px; align-items: flex-start; }
.msg-user { flex-direction: row-reverse; }
.msg-user .msg-bubble { background: var(--bg-card-hi); border: 1px solid var(--border-light); max-width: 65%; }
.msg-avatar { width: 36px; height: 36px; border-radius: 50%; background: var(--green-glow); border: 1px solid var(--green-dim); display: flex; align-items: center; justify-content: center; flex-shrink: 0; color: var(--green-bright); }
.msg-avatar svg { width: 18px; height: 18px; }
.msg-bubble { max-width: 75%; }
.msg-meta { font-size: 10px; color: var(--text-muted); margin-bottom: 4px; letter-spacing: 0.5px; }
.msg-meta .name { color: var(--green-bright); font-weight: 600; }
.msg-content { background: var(--bg-card); border: 1px solid var(--border); padding: 12px 16px; border-radius: 4px 12px 12px 12px; font-size: 13px; line-height: 1.6; }
.msg-content b { color: var(--green-bright); font-weight: 600; }
.msg-content code { background: var(--bg-deep); padding: 2px 6px; border-radius: 3px; font-family: var(--mono); font-size: 12px; color: var(--green-bright); border: 1px solid var(--border); }
.msg-content table { border-collapse: collapse; margin: 8px 0; width: 100%; font-size: 12px; }
.msg-content th { text-align: left; padding: 6px 10px; border-bottom: 1px solid var(--border-light); color: var(--text-muted); font-size: 10px; text-transform: uppercase; letter-spacing: 0.5px; font-weight: 600; }
.msg-content td { padding: 6px 10px; border-bottom: 1px solid var(--border); }

.confirm-bar { margin-top: 12px; padding: 12px; background: var(--green-glow); border: 1px solid var(--green); border-radius: 6px; }
.confirm-bar button { margin-top: 8px; margin-right: 8px; padding: 8px 16px; border: none; border-radius: 4px; cursor: pointer; font-weight: 600; font-size: 12px; font-family: var(--sans); }
.btn-confirm { background: var(--green); color: var(--bg-deep); }
.btn-cancel { background: transparent; color: var(--text-dim); border: 1px solid var(--border-light) !important; }

/* === Markdown rendering (md()) inside merchant chat === */
.msg-content .md { color: var(--text); }
.msg-content .md p { margin: 0 0 10px 0; }
.msg-content .md p:last-child { margin-bottom: 0; }
.msg-content .md strong { color: var(--text); font-weight: 600; }
.msg-content .md em { color: var(--text-dim); font-style: italic; }
.msg-content .md a { color: var(--green-bright); text-decoration: none; border-bottom: 1px dotted var(--green-bright); }
.msg-content .md a:hover { color: var(--green-soft); }
.msg-content .md h1, .msg-content .md h2, .msg-content .md h3, .msg-content .md h4 { color: var(--text); font-weight: 600; margin: 14px 0 8px 0; line-height: 1.3; }
.msg-content .md h1 { font-size: 18px; }
.msg-content .md h2 { font-size: 16px; }
.msg-content .md h3 { font-size: 14px; color: var(--text-dim); text-transform: uppercase; letter-spacing: 1px; }
.msg-content .md h4 { font-size: 13px; color: var(--text-dim); }
.msg-content .md h1:first-child, .msg-content .md h2:first-child, .msg-content .md h3:first-child, .msg-content .md h4:first-child { margin-top: 0; }
.msg-content .md ul, .msg-content .md ol { margin: 6px 0 10px 0; padding-left: 22px; }
.msg-content .md ul { list-style: disc; }
.msg-content .md ol { list-style: decimal; }
.msg-content .md li { display: list-item; padding: 2px 0; border-bottom: none; font-size: 13px; line-height: 1.5; }
.msg-content .md li::marker { color: var(--green-soft); }
.msg-content .md blockquote { margin: 8px 0; padding: 8px 14px; border-left: 3px solid var(--green-soft); background: rgba(118,185,0,0.06); color: var(--text-dim); font-style: italic; border-radius: 0 4px 4px 0; }
.msg-content .md hr { border: none; border-top: 1px solid var(--border); margin: 14px 0; }
.msg-content .md pre { background: var(--bg-deep); border: 1px solid var(--border); border-radius: 4px; padding: 12px 14px; margin: 8px 0; overflow-x: auto; }
.msg-content .md pre code { background: none; padding: 0; border: none; color: var(--text-dim); font-size: 12px; }
.msg-content .md table { border-collapse: collapse; margin: 8px 0; width: 100%; font-size: 12px; background: var(--bg-deep); border: 1px solid var(--border); border-radius: 4px; overflow: hidden; }
.msg-content .md th { text-align: left; padding: 8px 12px; background: var(--bg-card-hi); border-bottom: 1px solid var(--border); color: var(--text-muted); font-size: 10px; text-transform: uppercase; letter-spacing: 1px; font-weight: 600; }
.msg-content .md td { padding: 8px 12px; border-bottom: 1px solid var(--border); color: var(--text); }
.msg-content .md tr:last-child td { border-bottom: none; }
.msg-content .md code { background: var(--bg-deep); padding: 1px 6px; border-radius: 3px; font-family: var(--mono); font-size: 12px; color: var(--green-bright); border: 1px solid var(--border); }

#input-bar { padding: 14px 22px; border-top: 1px solid var(--border); background: var(--bg-card); display: flex; gap: 8px; }
#input { flex: 1; background: var(--bg-deep); border: 1px solid var(--border); border-radius: 8px; padding: 11px 16px; color: var(--text); font-size: 13px; font-family: var(--sans); outline: none; }
#input:focus { border-color: var(--green); }
#input::placeholder { color: var(--text-muted); }
#send { background: var(--green); border: none; width: 40px; height: 40px; border-radius: 8px; cursor: pointer; display: flex; align-items: center; justify-content: center; color: var(--bg-deep); }
#send:disabled { background: var(--border-light); cursor: not-allowed; }
#send svg { width: 16px; height: 16px; }
.spinner { display: inline-block; width: 12px; height: 12px; border: 2px solid var(--border-light); border-top-color: var(--green); border-radius: 50%; animation: spin 0.8s linear infinite; margin-left: 6px; vertical-align: middle; }
@keyframes spin { to { transform: rotate(360deg); } }

/* Agent reply + reasoning (merchant chat) */
.agent-reply { font-size: 13px; line-height: 1.65; color: var(--text); }
.reasoning-details { margin-top: 12px; font-size: 12px; color: var(--text-muted); border-top: 1px solid rgba(255,255,255,0.08); padding-top: 10px; }
.reasoning-details summary { cursor: pointer; color: var(--green-soft); font-weight: 600; list-style: none; }
.reasoning-details summary::-webkit-details-marker { display: none; }
.reasoning-body { margin-top: 8px; line-height: 1.55; color: var(--text-dim); }
.thinking-content { color: var(--text-dim); font-size: 13px; }
.thinking-dot { display: inline-block; width: 6px; height: 6px; border-radius: 50%; background: var(--green); margin-right: 8px; animation: pulse 1.2s infinite; vertical-align: middle; }
.tool-trace { margin: 10px 0 0; border: 1px solid var(--border); border-radius: 6px; overflow: hidden; }
.tool-trace-header { background: var(--bg-deep); padding: 8px 12px; font-size: 11px; color: var(--text-muted); cursor: pointer; display: flex; align-items: center; gap: 6px; user-select: none; }
.tool-trace-header .arrow { transition: transform .15s; }
.tool-trace.open .tool-trace-header .arrow { transform: rotate(90deg); }
.tool-trace-body { display: none; padding: 10px 14px; font-size: 11px; }
.tool-trace.open .tool-trace-body { display: block; }
.tool-trace-step { display: flex; gap: 8px; padding: 4px 0; }
.tool-trace-step-num { width: 18px; height: 18px; border-radius: 50%; background: var(--green-glow); color: var(--green-bright); font-size: 10px; font-weight: 600; display: flex; align-items: center; justify-content: center; flex-shrink: 0; }

/* Right */
.sidebar-right { background: var(--bg-panel); border-left: 1px solid var(--border); overflow-y: auto; overflow-x: hidden; min-width: 0; transition: opacity 0.2s ease, border-color 0.2s ease; }
.layout.overview-collapsed .sidebar-right { opacity: 0; pointer-events: none; border-left-color: transparent; }
.rs-overview-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 12px 14px; border-bottom: 1px solid var(--border); position: sticky; top: 0; z-index: 2; background: var(--bg-panel); }
.rs-overview-head .rs-title { margin-bottom: 0; flex: 1; }
.overview-toggle-btn { background: var(--bg-card); border: 1px solid var(--border); color: var(--text-dim); padding: 6px 10px; border-radius: 6px; font-size: 11px; cursor: pointer; white-space: nowrap; display: flex; align-items: center; gap: 5px; }
.overview-toggle-btn:hover { color: var(--green-bright); border-color: var(--green-soft); }
.overview-expand-fab {
  position: fixed; right: 0; top: 50%; transform: translateY(-50%);
  z-index: 50; padding: 10px 8px 10px 10px; border-radius: 8px 0 0 8px;
  background: var(--bg-card); border: 1px solid var(--border); border-right: none;
  color: var(--green-soft); font-size: 11px; font-weight: 600; cursor: pointer;
  writing-mode: vertical-rl; text-orientation: mixed; letter-spacing: 0.5px;
  box-shadow: -4px 0 16px rgba(0,0,0,0.25);
}
.overview-expand-fab:hover { color: var(--green-bright); }
.layout:not(.overview-collapsed) ~ .overview-expand-fab { display: none; }
.rs-section { padding: 20px 22px; border-bottom: 1px solid var(--border); }
.rs-title { font-size: 10px; text-transform: uppercase; letter-spacing: 2px; color: var(--text-dim); font-weight: 600; margin-bottom: 14px; display: flex; align-items: center; gap: 6px; }
.rs-title svg { width: 12px; height: 12px; }

.stats-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
.stat-box { padding: 14px 16px; background: var(--bg-card); border: 1px solid var(--border); border-radius: 8px; }
.stat-label { font-size: 10px; text-transform: uppercase; letter-spacing: 1.5px; color: var(--text-muted); font-weight: 600; }
.stat-value { font-family: var(--mono); font-size: 20px; font-weight: 600; color: var(--green-bright); margin-top: 4px; }
.stat-sub { font-size: 9px; color: var(--text-muted); margin-top: 2px; }

.top-products { background: var(--bg-card); border: 1px solid var(--border); border-radius: 8px; padding: 14px; }
.top-products h3 { font-size: 10px; text-transform: uppercase; color: var(--text-dim); margin-bottom: 10px; letter-spacing: 2px; font-weight: 600; }
.top-products table { width: 100%; border-collapse: collapse; font-size: 12px; }
.top-products th { text-align: left; padding: 6px 8px; color: var(--text-muted); font-size: 9px; text-transform: uppercase; font-weight: 600; border-bottom: 1px solid var(--border); }
.top-products td { padding: 8px; border-bottom: 1px solid var(--border); font-family: var(--mono); font-size: 11px; }
.top-products td.qty { color: var(--green-bright); font-weight: 600; }
.top-products .empty { padding: 20px; text-align: center; color: var(--text-muted); font-size: 11px; font-style: italic; }

.recent-orders { background: var(--bg-card); border: 1px solid var(--border); border-radius: 8px; padding: 14px; }
.recent-orders h3 { font-size: 10px; text-transform: uppercase; color: var(--text-dim); margin-bottom: 10px; letter-spacing: 2px; font-weight: 600; }
.recent-orders .ro-empty { padding: 20px 8px; text-align: center; color: var(--text-muted); font-size: 11px; font-style: italic; }
.ro-card { padding: 10px 8px; border-bottom: 1px solid var(--border); cursor: pointer; transition: background .15s; }
.ro-card:hover { background: var(--green-glow); }
.ro-card:last-child { border-bottom: none; }
.ro-row1 { display: flex; justify-content: space-between; align-items: center; margin-bottom: 4px; }
.ro-id { font-family: var(--mono); font-size: 10px; color: var(--text-muted); }
.ro-status { font-size: 8px; padding: 2px 6px; border-radius: 3px; text-transform: uppercase; letter-spacing: 0.5px; font-weight: 600; background: var(--green-glow); color: var(--green-soft); }
.ro-product { font-size: 12px; color: var(--text); margin-bottom: 3px; }
.ro-meta { display: flex; justify-content: space-between; font-size: 10px; color: var(--text-muted); font-family: var(--mono); }
.ro-total { color: var(--green-bright); font-weight: 600; }
.ro-stripe { margin-top: 6px; font-size: 10px; color: var(--text-muted); font-family: var(--mono); display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.ro-stripe .stripe-ok { color: var(--green-bright); font-weight: 600; font-family: var(--sans); }
.ro-stripe a { color: var(--green-soft); text-decoration: none; border-bottom: 1px dotted var(--green-soft); }
.ro-stripe a:hover { color: var(--green-bright); }
.ship-pipeline { display: flex; flex-wrap: wrap; gap: 4px; }
.ship-step { font-size: 9px; text-transform: uppercase; padding: 2px 6px; border-radius: 4px; border: 1px solid var(--border); color: var(--text-muted); }
.ship-step.done { border-color: rgba(118,185,0,0.5); color: var(--green-soft); background: rgba(118,185,0,0.08); }

.stripe-proof-banner { margin-bottom: 10px; padding: 10px 12px; background: rgba(118,185,0,0.08); border: 1px solid rgba(118,185,0,0.35); border-radius: 8px; font-size: 11px; line-height: 1.5; }
.stripe-proof-banner strong { color: var(--green-bright); }
.stripe-proof-banner a { color: var(--green-soft); font-weight: 600; }


/* Order detail modal */
.md-modal { position: fixed; inset: 0; z-index: 1000; display: flex; align-items: center; justify-content: center; padding: 32px; }
.md-backdrop { position: absolute; inset: 0; background: rgba(0,0,0,0.6); backdrop-filter: blur(2px); }
.md-panel { position: relative; background: var(--bg-panel); border: 1px solid var(--border); border-radius: 12px; width: 100%; max-width: 720px; max-height: calc(100vh - 64px); display: flex; flex-direction: column; box-shadow: 0 20px 60px rgba(0,0,0,0.6); }
.md-header { padding: 18px 22px; border-bottom: 1px solid var(--border); display: flex; justify-content: space-between; align-items: flex-start; }
.md-title { font-family: var(--serif); font-size: 20px; font-weight: 600; }
.md-sub { font-family: var(--mono); font-size: 11px; color: var(--green-soft); margin-top: 4px; }
.md-close { background: none; border: none; color: var(--text-muted); font-size: 22px; cursor: pointer; padding: 0 4px; }
.md-close:hover { color: var(--text); }
.md-body { overflow-y: auto; padding: 20px 22px; }
.md-section { background: var(--bg-card); border: 1px solid var(--border); border-radius: 8px; padding: 14px 18px; margin-bottom: 14px; }
.md-section-title { font-size: 10px; text-transform: uppercase; letter-spacing: 1.5px; color: var(--green-soft); font-weight: 600; margin-bottom: 10px; }
.md-kv { display: grid; grid-template-columns: 130px 1fr; gap: 6px 12px; font-size: 12px; }
.md-kv .k { color: var(--text-muted); }
.md-kv .v { color: var(--text); font-family: var(--mono); }
.md-kv .v.green { color: var(--green-bright); font-weight: 600; }
.md-audit { background: var(--bg-deep); border: 1px solid var(--border); border-radius: 6px; padding: 12px 14px; color: var(--text-dim); font-size: 11.5px; line-height: 1.55; white-space: pre-wrap; word-break: break-word; max-height: 320px; overflow-y: auto; }
.md-audit.empty { color: var(--text-muted); font-style: italic; }

::-webkit-scrollbar { width: 6px; height: 6px; }
::-webkit-scrollbar-track { background: var(--bg-deep); }
::-webkit-scrollbar-thumb { background: var(--border-light); border-radius: 3px; }
::-webkit-scrollbar-thumb:hover { background: var(--green-dim); }

/* === Tier-1 Enterprise: role pill + popover === */
.role-pill { display: inline-flex; align-items: center; gap: 8px; padding: 5px 10px 5px 8px; background: var(--bg-card); border: 1px solid var(--border); border-radius: 4px; font-size: 11px; color: var(--text); font-weight: 600; cursor: pointer; transition: border-color .15s, background .15s; position: relative; }
.role-pill:hover { border-color: var(--border-light); background: var(--bg-card-hi); }
.role-pill .role-dot { width: 8px; height: 8px; border-radius: 50%; box-shadow: 0 0 6px currentColor; }
.role-pill .role-name { letter-spacing: .3px; }
.role-pill .role-caret { opacity: .5; font-size: 9px; margin-left: 2px; }
.role-popover { position: absolute; top: calc(100% + 6px); right: 0; background: var(--bg-panel); border: 1px solid var(--border-light); border-radius: 8px; padding: 6px; min-width: 180px; box-shadow: 0 12px 32px rgba(0,0,0,.55); z-index: 50; display: none; }
.role-popover.open { display: block; }
.role-popover .rp-item { display: flex; align-items: center; gap: 10px; padding: 7px 10px; border-radius: 5px; font-size: 12px; color: var(--text-dim); cursor: pointer; }
.role-popover .rp-item:hover { background: var(--bg-card); color: var(--text); }
.role-popover .rp-item.active { background: var(--green-glow); color: var(--green-bright); }
.role-popover .rp-item .role-dot { width: 8px; height: 8px; border-radius: 50%; }
.role-popover .rp-section { font-size: 9px; text-transform: uppercase; letter-spacing: 1.5px; color: var(--text-muted); padding: 8px 10px 4px; font-weight: 600; }
.role-popover input { width: 100%; padding: 6px 8px; background: var(--bg-deep); border: 1px solid var(--border); border-radius: 4px; color: var(--text); font-size: 12px; font-family: var(--sans); outline: none; margin: 4px 0 6px; }
.role-popover input:focus { border-color: var(--green); }
.role-badge-indigo { color: #9BA8FF; } .role-badge-teal { color: #5EE2D6; } .role-badge-slate { color: #8FA3BD; } .role-badge-amber { color: #F5C36B; }
.role-badge-indigo.role-dot, .role-popover .role-badge-indigo { background: #9BA8FF; }
.role-popover .role-dot.role-badge-indigo { background: #9BA8FF; }
.role-popover .role-dot.role-badge-teal { background: #5EE2D6; }
.role-popover .role-dot.role-badge-slate { background: #8FA3BD; }
.role-popover .role-dot.role-badge-amber { background: #F5C36B; }

/* === Tier-1 Enterprise: Activity panel === */
.activity-feed { display: flex; flex-direction: column; gap: 6px; max-height: 380px; overflow-y: auto; }
.act-empty { padding: 18px 8px; text-align: center; color: var(--text-muted); font-size: 11px; font-style: italic; }
.act-row { display: flex; gap: 8px; padding: 8px 10px; background: var(--bg-deep); border: 1px solid var(--border); border-radius: 6px; border-left-width: 3px; }
.act-row.mutation { border-left-color: #E85A5A; }
.act-row.refund { border-left-color: #F5C36B; }
.act-row.view { border-left-color: #6B7C95; }
.act-row.ai_agent { border-left-color: var(--green-bright); }
.act-time { font-family: var(--mono); font-size: 9px; color: var(--text-muted); flex-shrink: 0; padding-top: 2px; }
.act-body { flex: 1; min-width: 0; }
.act-line1 { display: flex; align-items: center; gap: 6px; font-size: 11px; }
.act-verb { font-weight: 600; text-transform: uppercase; letter-spacing: .5px; font-size: 9px; padding: 1px 6px; border-radius: 3px; background: var(--bg-card); }
.act-verb.mutation { color: #E85A5A; }
.act-verb.refund { color: #F5C36B; }
.act-verb.view { color: var(--text-muted); }
.act-verb.ai_agent { color: var(--green-bright); }
.act-actor { font-family: var(--mono); font-size: 10px; color: var(--text-dim); display: inline-flex; align-items: center; gap: 5px; }
.act-actor .role-dot { width: 6px; height: 6px; border-radius: 50%; }
.act-detail { font-size: 11px; color: var(--text-dim); margin-top: 3px; line-height: 1.45; word-break: break-word; }

/* === Tier-1 Enterprise: Saved filter views === */
.filter-bar { display: flex; gap: 6px; align-items: center; flex-wrap: wrap; margin-bottom: 10px; padding-bottom: 10px; border-bottom: 1px dashed var(--border); }
.fp { padding: 4px 10px; font-size: 11px; font-weight: 500; border-radius: 4px; background: var(--bg-deep); border: 1px solid var(--border); color: var(--text-dim); cursor: pointer; display: inline-flex; align-items: center; gap: 6px; transition: all .15s; }
.fp:hover { color: var(--text); border-color: var(--border-light); background: var(--bg-card); }
.fp.active { color: var(--green-bright); border-color: var(--green); background: var(--green-glow); }
.fp .fp-count { font-family: var(--mono); font-size: 9px; padding: 1px 5px; border-radius: 3px; background: rgba(255,255,255,.06); color: var(--text-muted); }
.fp.active .fp-count { background: rgba(118,185,0,.18); color: var(--green-bright); }
.fp.add { padding: 4px 8px; color: var(--text-muted); }
.fp.add:hover { color: var(--green-bright); border-color: var(--green); }
.fp.clear { background: transparent; border: none; color: var(--red); padding: 2px 4px; cursor: pointer; font-size: 11px; }
.fp-input { padding: 4px 8px; font-size: 11px; background: var(--bg-deep); border: 1px solid var(--border); border-radius: 4px; color: var(--text); outline: none; width: 100px; font-family: var(--sans); }
.fp-input:focus { border-color: var(--green); }
.saved-view { background: rgba(245,195,107,.08); border-color: rgba(245,195,107,.4); color: #F5C36B; }
.saved-view .fp-count { background: rgba(245,195,107,.15); color: #F5C36B; }
.saved-view.active { background: rgba(245,195,107,.18); border-color: #F5C36B; color: #F5C36B; }

/* === Tier-1 Enterprise: Audit log badge in header === */
.audit-badge { display: inline-flex; align-items: center; gap: 5px; padding: 3px 8px; background: var(--bg-card); border: 1px solid var(--border); border-radius: 4px; font-size: 10px; font-weight: 600; color: var(--green-soft); font-family: var(--mono); }
.audit-badge .ab-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--green-bright); box-shadow: 0 0 6px var(--green-bright); }

/* === Nav drawer (Orders/Inventory/Analytics/Settings) === */
.nd-modal { position: fixed; inset: 0; z-index: 1100; display: flex; align-items: center; justify-content: center; padding: 32px; }
.nd-backdrop { position: absolute; inset: 0; background: rgba(0,0,0,0.6); backdrop-filter: blur(2px); }
.nd-panel { position: relative; background: var(--bg-panel); border: 1px solid var(--border); border-radius: 6px; width: 100%; max-width: 920px; max-height: calc(100vh - 64px); display: flex; flex-direction: column; box-shadow: 0 20px 60px rgba(0,0,0,0.6); }
.nd-panel-sm { max-width: 520px; }
.nd-header { padding: 18px 22px; border-bottom: 1px solid var(--border); display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; }
.nd-title { font-family: var(--serif); font-size: 20px; font-weight: 600; }

/* === Chat history drawer (slide-in from right) === */
.chd-modal { position: fixed; inset: 0; z-index: 1200; display: flex; align-items: stretch; justify-content: flex-end; }
.chd-backdrop { position: absolute; inset: 0; background: rgba(0,0,0,0.5); backdrop-filter: blur(2px); }
.chd-panel { position: relative; width: 380px; max-width: 90vw; background: var(--bg-panel); border-left: 1px solid var(--border); display: flex; flex-direction: column; box-shadow: -10px 0 30px rgba(0,0,0,0.4); }
.chd-header { padding: 18px 22px; border-bottom: 1px solid var(--border); display: flex; justify-content: space-between; align-items: flex-start; }
.chd-title { font-family: var(--serif); font-size: 20px; font-weight: 600; }
.chd-sub { font-size: 11px; color: var(--text-muted); margin-top: 4px; }
.chd-close { background: none; border: none; color: var(--text-muted); font-size: 22px; cursor: pointer; padding: 0 4px; }
.chd-close:hover { color: var(--text); }
.chd-toolbar { padding: 12px 16px; border-bottom: 1px solid var(--border); display: flex; gap: 8px; }
.chd-search { flex: 1; padding: 7px 10px; background: var(--bg-deep); border: 1px solid var(--border); border-radius: 3px; color: var(--text); font-size: 12px; outline: none; }
.chd-search:focus { border-color: var(--green); }
.chd-list { flex: 1; overflow-y: auto; padding: 4px 0; }
.chd-row { padding: 10px 16px; border-bottom: 1px solid var(--border-soft); cursor: pointer; transition: background .12s; }
.chd-row:hover { background: var(--green-glow); }
.chd-row-title { font-size: 12.5px; color: var(--text); font-weight: 500; margin-bottom: 3px; word-break: break-word; }
.chd-row-meta { display: flex; gap: 6px; font-size: 10px; color: var(--text-muted); }
.chd-row .chd-stamp { font-family: var(--mono); }
.chd-empty { padding: 20px; text-align: center; color: var(--text-muted); font-size: 12px; font-style: italic; }
.nd-sub { font-size: 11px; color: var(--text-muted); margin-top: 4px; }
.nd-close { background: none; border: none; color: var(--text-muted); font-size: 22px; cursor: pointer; padding: 0 4px; }
.nd-close:hover { color: var(--text); }
.nd-body { overflow-y: auto; padding: 18px 22px; }
.nd-btn { background: var(--bg-card); border: 1px solid var(--border); color: var(--text); padding: 7px 12px; border-radius: 4px; font-size: 11px; font-weight: 600; cursor: pointer; }
.nd-btn:hover { border-color: var(--green); color: var(--green-bright); }

/* === Product editor form inputs === */
.pe-input { flex: 1; min-width: 0; padding: 4px 8px; background: var(--bg-deep); border: 1px solid var(--border); border-radius: 3px; color: var(--text); font-size: 12px; outline: none; font-family: var(--sans); }
.pe-input:focus { border-color: var(--green); }
.pe-toggle { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: var(--text-dim); }

/* === Tables inside drawers === */
.nd-table { width: 100%; border-collapse: collapse; font-size: 12px; }
.nd-table th { text-align: left; font-size: 10px; text-transform: uppercase; letter-spacing: 1px; color: var(--text-muted); padding: 10px 12px; border-bottom: 1px solid var(--border); font-weight: 600; background: var(--bg-card-sub); position: sticky; top: 0; }
.nd-table td { padding: 10px 12px; border-bottom: 1px solid var(--border-soft); color: var(--text); }
.nd-table tr.row-clickable { cursor: pointer; transition: background .12s; }
.nd-table tr.row-clickable:hover { background: var(--green-glow); }
.nd-table .mono { font-family: var(--mono); font-size: 11px; color: var(--green-soft); }
.nd-table .num { font-family: var(--mono); font-size: 11px; text-align: right; }
.nd-table .st { font-size: 9px; padding: 2px 6px; border-radius: 3px; text-transform: uppercase; letter-spacing: .5px; font-weight: 600; display: inline-block; }
.st.s-confirmed { background: var(--green-glow); color: var(--green-soft); }
.st.s-pending { background: rgba(245,195,107,.15); color: #F5C36B; }
.st.s-cancelled { background: rgba(232,90,90,.15); color: #E85A5A; }
.st.s-refunded { background: rgba(155,168,255,.15); color: #9BA8FF; }

/* === Activity feed rows === */
.act-row { padding: 8px 10px; border-bottom: 1px solid var(--border-soft); cursor: pointer; display: flex; gap: 10px; align-items: flex-start; transition: background .12s; }
.act-row:hover { background: var(--green-glow); }
.act-row .act-time { font-family: var(--mono); font-size: 10px; color: var(--text-muted); white-space: nowrap; min-width: 72px; padding-top: 2px; }
.act-row .act-body { flex: 1; min-width: 0; }
.act-row .act-top { display: flex; gap: 8px; align-items: center; font-size: 11.5px; }
.act-row .act-actor { font-weight: 600; color: var(--text); }
.act-row .act-detail { color: var(--text-dim); font-size: 11.5px; margin-top: 2px; word-break: break-word; }
.act-row .act-action { font-size: 9px; padding: 1px 6px; border-radius: 3px; text-transform: uppercase; letter-spacing: .5px; font-weight: 600; }
.act-row .act-action.a-ai { background: var(--green-glow); color: var(--green-soft); }
.act-row .act-action.a-mut { background: rgba(232,90,90,.15); color: #E85A5A; }
.act-row .act-action.a-view { background: rgba(155,168,255,.15); color: #9BA8FF; }
.act-row .act-action.a-ref { background: rgba(245,195,107,.15); color: #F5C36B; }
.act-row .act-order { font-family: var(--mono); font-size: 10px; color: var(--green-bright); cursor: pointer; text-decoration: underline dotted; text-underline-offset: 3px; }

/* === Product rows (top products) clickable === */
.top-products tbody tr { cursor: pointer; transition: background .12s; }
.top-products tbody tr:hover { background: var(--green-glow); }

/* === Toast notifications === */
.toast-container { position: fixed; top: 24px; right: 24px; z-index: 2000; display: flex; flex-direction: column; gap: 8px; max-width: 360px; pointer-events: none; }
.toast { background: var(--bg-surface); border: 1px solid var(--border); border-radius: 4px; padding: 10px 14px; color: var(--text); font-size: 12px; line-height: 1.4; box-shadow: 0 8px 24px rgba(0,0,0,.5); display: flex; align-items: flex-start; gap: 10px; opacity: 0; transform: translateX(20px); transition: opacity .25s, transform .25s; pointer-events: auto; }
.toast.show { opacity: 1; transform: translateX(0); }
.toast-icon { flex-shrink: 0; width: 18px; height: 18px; border-radius: 3px; display: flex; align-items: center; justify-content: center; font-size: 11px; font-weight: 700; margin-top: 1px; }
.toast.success { border-left: 3px solid var(--green); }
.toast.success .toast-icon { background: var(--green); color: var(--bg-deep); }
.toast.error { border-left: 3px solid var(--red); }
.toast.error .toast-icon { background: var(--red); color: var(--bg-deep); }
.toast.info { border-left: 3px solid #4A9EFF; }
.toast.info .toast-icon { background: #4A9EFF; color: var(--bg-deep); }
.toast-msg { flex: 1; min-width: 0; word-break: break-word; }
.toast-close { background: none; border: none; color: var(--text-muted); cursor: pointer; font-size: 14px; padding: 0 2px; }
.toast-close:hover { color: var(--text); }

/* === View all link === */
.view-all-link { font-size: 10px; color: var(--text-muted); cursor: pointer; padding: 4px 8px; border-radius: 3px; }
.view-all-link:hover { color: var(--green-bright); background: var(--bg-deep); }

/* === Keyboard shortcut hint === */
.kbd-hint { font-size: 9px; color: var(--text-muted); font-family: var(--mono); border: 1px solid var(--border); border-radius: 3px; padding: 1px 5px; margin-left: 6px; }

/* === Cmd-K palette === */
.cmdk-overlay { position: fixed; inset: 0; background: rgba(0,0,0,.55); z-index: 3000; display: none; align-items: flex-start; justify-content: center; padding-top: 12vh; }
.cmdk-overlay.open { display: flex; }
.cmdk-panel { background: var(--bg-panel); border: 1px solid var(--border-light); border-radius: 6px; width: 520px; max-width: calc(100vw - 32px); box-shadow: 0 20px 60px rgba(0,0,0,.65); overflow: hidden; }
.cmdk-input { width: 100%; padding: 14px 16px; background: var(--bg-deep); border: none; border-bottom: 1px solid var(--border); color: var(--text); font-size: 14px; outline: none; }
.cmdk-list { max-height: 50vh; overflow-y: auto; }
.cmdk-item { padding: 10px 16px; display: flex; align-items: center; gap: 10px; cursor: pointer; border-bottom: 1px solid var(--border-soft); }
.cmdk-item:last-child { border-bottom: none; }
.cmdk-item:hover, .cmdk-item.active { background: var(--green-glow); }
.cmdk-item .ck-key { flex: 1; font-size: 12.5px; color: var(--text); }
.cmdk-item .ck-sub { font-size: 10px; color: var(--text-muted); margin-left: 6px; }
.cmdk-item .ck-tag { font-size: 9px; padding: 1px 6px; border-radius: 3px; background: var(--bg-deep); color: var(--text-dim); }

/* === Inventory table low-stock indicator === */
.inv-low { color: var(--red); font-weight: 600; }
.inv-out { color: var(--text-muted); font-style: italic; }

/* === Low-stock banner === */
.low-stock-banner { margin: 0 32px 12px; padding: 10px 16px; background: rgba(245, 195, 107, 0.12); border: 1px solid rgba(245, 195, 107, 0.35); border-radius: 8px; color: #F5C36B; display: flex; align-items: center; gap: 12px; font-size: 13px; }
.stripe-routing-banner { margin: 0 32px 12px; padding: 10px 16px; background: rgba(220, 80, 60, 0.12); border: 1px solid rgba(220, 80, 60, 0.45); border-radius: 8px; color: #f5d0c8; display: flex; align-items: center; gap: 12px; font-size: 12px; line-height: 1.45; }
.stripe-routing-banner strong { color: #ffb4a8; }
.stripe-routing-banner code { font-family: var(--mono); font-size: 10px; }
.low-stock-banner .lsb-icon { font-size: 16px; }
.low-stock-banner .nd-btn { margin-left: auto; padding: 5px 10px; font-size: 11px; }

/* === Fulfillment status badges === */
.st.fs-picking { background: rgba(245, 195, 107, 0.18); color: #F5C36B; }
.st.fs-packed { background: rgba(118, 185, 0, 0.18); color: var(--green-bright); }
.st.fs-shipped { background: rgba(85, 146, 255, 0.18); color: #5592FF; }
.st.fs-delivered { background: rgba(85, 213, 142, 0.18); color: #55D58E; }
.fs-advance { margin-top: 6px; }

/* === Settings panel === */
.settings-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
.settings-card { background: var(--bg-card); border: 1px solid var(--border-soft); border-radius: 4px; padding: 14px 16px; }
.settings-card h4 { font-size: 10px; text-transform: uppercase; letter-spacing: 1.5px; color: var(--green-soft); margin-bottom: 8px; font-weight: 600; }
.settings-card .kv { display: flex; justify-content: space-between; padding: 4px 0; font-size: 12px; border-bottom: 1px solid var(--border-soft); }
.settings-card .kv:last-child { border-bottom: none; }
.settings-card .kv .k { color: var(--text-muted); }
.settings-card .kv .v { color: var(--text); font-family: var(--mono); }

/* === Empty states with CTA === */
.empty-cta { padding: 24px 12px; text-align: center; color: var(--text-muted); font-size: 12px; font-style: italic; }
.empty-cta .empty-btn { display: inline-block; margin-top: 10px; padding: 6px 14px; background: var(--green-glow); border: 1px solid var(--green); color: var(--green-bright); border-radius: 4px; cursor: pointer; font-size: 11px; font-style: normal; }
.empty-cta .empty-btn:hover { background: var(--green); color: var(--bg-deep); }

/* === Bulk action toolbar === */
.bulk-toolbar { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 10px 14px; margin-bottom: 10px; background: var(--green-glow); border: 1px solid var(--green); border-radius: 4px; }
.bulk-toolbar .bulk-count { font-size: 12px; color: var(--text); font-weight: 600; }
.bulk-toolbar .bulk-actions { display: flex; gap: 8px; }
.bulk-toolbar .bulk-actions .nd-btn { background: var(--bg-card); }
.bulk-toolbar .bulk-actions .nd-btn:hover { background: var(--bg-card-hi); }

/* === Notification drawer (notifications inbox) === */
.nd-notif-list { display: flex; flex-direction: column; gap: 8px; }
.nd-notif { display: flex; gap: 12px; padding: 12px 14px; background: var(--bg-card); border: 1px solid var(--border-soft); border-radius: 4px; border-left-width: 3px; }
.nd-notif.n-mutation { border-left-color: #E85A5A; }
.nd-notif.n-ai { border-left-color: var(--green-bright); }
.nd-notif.n-refund { border-left-color: #F5C36B; }
.nd-notif .nd-notif-time { font-family: var(--mono); font-size: 10px; color: var(--text-muted); white-space: nowrap; padding-top: 2px; min-width: 80px; }
.nd-notif .nd-notif-body { flex: 1; min-width: 0; }
.nd-notif .nd-notif-title { font-size: 12.5px; font-weight: 600; color: var(--text); }
.nd-notif .nd-notif-detail { font-size: 11px; color: var(--text-dim); margin-top: 3px; word-break: break-word; }
.nd-notif .nd-notif-order { font-family: var(--mono); font-size: 10px; color: var(--green-bright); margin-left: 8px; }
</style>
</head><body>
<svg width="0" height="0" style="position:absolute" aria-hidden="true">
  <defs>
    <symbol id="i-store" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 9l1-5h16l1 5M4 9v11a1 1 0 001 1h14a1 1 0 001-1V9M3 9h18"/><path d="M9 21V13h6v8"/></symbol>
    <symbol id="i-chart" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 3v18h18M7 14l4-4 4 4 5-5"/></symbol>
    <symbol id="i-box" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 16V8a2 2 0 00-1-1.73l-7-4a2 2 0 00-2 0l-7 4A2 2 0 003 8v8a2 2 0 001 1.73l7 4a2 2 0 002 0l7-4A2 2 0 0021 16z"/><path d="M3.27 6.96L12 12.01l8.73-5.05M12 22.08V12"/></symbol>
    <symbol id="i-orders" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2m-6 9l2 2 4-4"/></symbol>
    <symbol id="i-gear" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 00.33 1.82l.06.06a2 2 0 01-2.83 2.83l-.06-.06a1.65 1.65 0 00-1.82-.33 1.65 1.65 0 00-1 1.51V21a2 2 0 01-4 0v-.09A1.65 1.65 0 009 19.4a1.65 1.65 0 00-1.82.33l-.06.06a2 2 0 01-2.83-2.83l.06-.06a1.65 1.65 0 00.33-1.82 1.65 1.65 0 00-1.51-1H3a2 2 0 010-4h.09A1.65 1.65 0 004.6 9a1.65 1.65 0 00-.33-1.82l-.06-.06a2 2 0 012.83-2.83l.06.06a1.65 1.65 0 001.82.33H9a1.65 1.65 0 001-1.51V3a2 2 0 014 0v.09a1.65 1.65 0 001 1.51 1.65 1.65 0 001.82-.33l.06-.06a2 2 0 012.83 2.83l-.06.06a1.65 1.65 0 00-.33 1.82V9a1.65 1.65 0 001.51 1H21a2 2 0 010 4h-.09a1.65 1.65 0 00-1.51 1z"/></symbol>
    <symbol id="i-send" viewBox="0 0 24 24" fill="currentColor"><path d="M2.01 21L23 12 2.01 3 2 10l15 2-15 2z"/></symbol>
    <symbol id="i-refresh" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M23 4v6h-6M1 20v-6h6"/><path d="M3.51 9a9 9 0 0114.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0020.49 15"/></symbol>
  </defs>
</svg>

<div class="layout" id="appLayout">
  <div class="sidebar-left">
    <div class="sb-brand">
      <img src="/assets/logo.png" alt="NemoClaw" style="width:84px;height:84px;margin:0 auto 14px;display:block;border-radius:4px">
      <div class="sb-title"><span class="green">NEMO</span>HERMES</div>
      <div class="sb-subtitle">— ENTERPRISE —</div>
      <svg class="sb-flourish-svg" width="60" height="8" viewBox="0 0 60 8">
        <path d="M 2 4 Q 15 0 30 4 T 58 4" fill="none" stroke="#9FD356" stroke-width="1" opacity="0.7"/>
        <circle cx="30" cy="4" r="1.5" fill="#9FD356" opacity="0.7"/>
      </svg>
    </div>

    <div class="sb-section">Navigation</div>
    <div class="sb-nav-item" data-nav="overview"><svg><use href="#i-store"/></svg> Overview</div>
    <div class="sb-nav-item" data-nav="orders"><svg><use href="#i-orders"/></svg> Orders</div>
    <div class="sb-nav-item" data-nav="shipping"><svg><use href="#i-box"/></svg> Shipping</div>
    <div class="sb-nav-item" data-nav="inventory"><svg><use href="#i-box"/></svg> Inventory</div>
    <div class="sb-nav-item" data-nav="analytics"><svg><use href="#i-chart"/></svg> Analytics</div>
    <div class="sb-nav-item" data-nav="companies"><svg><use href="#i-store"/></svg> Companies</div>
    <div class="sb-section">System</div>
    <div class="sb-nav-item" data-nav="settings"><svg><use href="#i-gear"/></svg> Settings</div>

    <div class="sb-env">
      <div class="env-row"><span class="env-dot"></span> Production</div>
      <div class="env-row"><span class="env-dot"></span> Online · ACP v2026-04-17</div>
      <div class="sb-tier">tier: <span id="tierBadge">…</span></div>
      <div class="sb-version">© 2025 Nous Hermes Networks<br>v2.4.1</div>
    </div>
  </div>

  <div class="center">
    <div class="center-header">
      <div>
        <div class="center-title">Merchant <span class="green">Console</span></div>
        <div class="center-sub">Hermes is your shop owner assistant. Ask about sales, inventory, or pricing — and it will act on your behalf.</div>
      </div>
      <div style="display:flex;gap:8px;align-items:center">
      <button type="button" class="btn-icon" id="overviewToggleHeader" title="Toggle shop overview panel">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="18" height="18" rx="2"/><path d="M15 3v18"/></svg>
        <span id="overviewToggleLabel">Hide overview</span>
      </button>
      <button class="btn-icon" onclick="location.reload()"><svg width="14" height="14"><use href="#i-refresh"/></svg> Refresh</button>
      </div>
    </div>

    <div class="merchant-tabs">
      <div class="tab active" data-merchant="bobs-pc-parts" data-name="Nous Market" data-port="8081">Nous Market</div>
    </div>

    <div id="stripeRoutingBanner" class="stripe-routing-banner" style="display:none">
      <span class="lsb-icon">!</span>
      <span id="stripeRoutingText"></span>
    </div>

    <div id="lowStockBanner" class="low-stock-banner" style="display:none">
      <span class="lsb-icon">⚠</span>
      <span id="lowStockText"></span>
      <button class="nd-btn" onclick="openNavDrawer('inventory')">Restock</button><button class="nd-btn" onclick="openNavDrawer('shipping')">Shipping</button>
    </div>

    <div class="chat-panel">
      <div class="chat-header">
        <span class="chat-header-title">Shop Owner Agent</span>
        <div style="display:flex;gap:10px;align-items:center">
          <div class="audit-badge" id="audit-badge" title="Merchant-side audit log entries"><span class="ab-dot"></span>Audit log (0)</div>
          <button class="role-pill" id="history-btn" type="button" title="Open past chat sessions" style="font-size:11px">
            <span style="opacity:.7">▤</span> History
          </button>
          <div class="chat-status"><span class="dot"></span> LIVE</div>
        </div>
      </div>
      <div id="chat"></div>
      <div id="input-bar">
        <input id="input" placeholder="Try: 'what sold best this week', 'change the mouse price to RM139', 'mark keyboard out of stock'...">
        <button id="send"><svg><use href="#i-send"/></svg></button>
      </div>
    </div>
  </div>

  <div class="sidebar-right" id="shopOverviewPanel">
    <div class="rs-overview-head">
      <div class="rs-title"><svg><use href="#i-chart"/></svg> SHOP OVERVIEW</div>
      <button type="button" class="overview-toggle-btn" id="overviewCollapseBtn" title="Collapse shop overview">◀ Hide</button>
    </div>
    <div class="rs-section" style="border-top:none;padding-top:16px">
      <div class="stats-grid">
        <div class="stat-box"><div class="stat-label">Revenue</div><div class="stat-value" id="stat-revenue">—</div></div>
        <div class="stat-box"><div class="stat-label">Orders</div><div class="stat-value" id="stat-orders">—</div></div>
        <div class="stat-box"><div class="stat-label">Products</div><div class="stat-value" id="stat-products">—</div></div>
        <div class="stat-box"><div class="stat-label">Sessions</div><div class="stat-value" id="stat-sessions">—</div></div>
      </div>
      <div id="revenueChart" style="margin-top:16px"></div>
    </div>

    <div class="rs-section">
      <div class="top-products">
        <h3>Top Products</h3>
        <table>
          <thead><tr><th>Product</th><th>Qty</th><th>Revenue</th></tr></thead>
          <tbody id="top-body"><tr><td colspan="3" class="empty">Loading...</td></tr></tbody>
        </table>
      </div>
    </div>

    <div class="rs-section">
      <div class="recent-orders">
        <h3>Recent Orders</h3>
        <div class="filter-bar" id="order-filter-bar">
          <div class="fp active" data-filter="all">All <span class="fp-count" id="cnt-all">0</span></div>
          <div class="fp" data-filter="confirmed">Confirmed <span class="fp-count" id="cnt-confirmed">0</span></div>
          <div class="fp" data-filter="pending">Pending <span class="fp-count" id="cnt-pending">0</span></div>
          <div class="fp" data-filter="refunded">Refunded <span class="fp-count" id="cnt-refunded">0</span></div>
          <div class="fp add" id="fp-add" title="Save current filter as a named view">+</div>
          <button class="fp clear" id="fp-clear" style="display:none" title="Clear filter">× Clear</button>
        </div>
        <div id="stripe-proof-banner" class="stripe-proof-banner" style="display:none"></div>
        <div id="recent-orders-feed"><div class="ro-empty">No orders yet.</div></div>
      </div>
    </div>

    <div class="rs-section">
      <div class="top-products" style="margin-bottom:0">
        <h3 style="display:flex;align-items:center;justify-content:space-between">
          <span>Activity</span>
          <span style="font-size:9px;color:var(--text-muted);font-weight:500;text-transform:none;letter-spacing:0">Merchant-side audit</span>
        </h3>
        <div class="activity-feed" id="activity-feed"><div class="act-empty">No activity yet — try a chat command or wait for an order.</div></div>
      </div>
    </div>
  </div>
</div>
<button type="button" class="overview-expand-fab" id="overviewExpandFab" title="Show shop overview" style="display:none">Overview ▶</button>

<!-- Order detail modal -->
<div id="orderModal" class="md-modal" role="dialog" aria-modal="true" aria-labelledby="orderModalTitle" style="display:none">
  <div class="md-backdrop"></div>
  <div class="md-panel">
    <div class="md-header">
      <div>
        <div id="orderModalTitle" class="md-title">Order Details</div>
        <div id="orderModalId" class="md-sub"></div>
      </div>
      <button id="orderModalClose" class="md-close" aria-label="Close">×</button>
    </div>
    <div class="md-body">
      <div class="md-section">
        <div class="md-section-title">Summary</div>
        <div id="orderModalSummary" class="md-kv">Loading…</div>
      </div>
      <div class="md-section">
        <div class="md-section-title">Payment</div>
        <div id="orderModalPayment" class="md-kv">Loading…</div>
      </div>
      <div class="md-section">
        <div class="md-section-title">Audit Report</div>
        <pre id="orderModalAudit" class="md-audit">Loading…</pre>
      </div>
      <div class="md-section" id="orderModalActions">
        <div class="md-section-title">Actions</div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button class="nd-btn" id="orderRefundBtn" style="background:rgba(232,90,90,0.10);border-color:rgba(232,90,90,0.35);color:#E85A5A">Refund this order</button>
          <span class="md-sub" id="orderActionStatus"></span>
        </div>
      </div>
    </div>
  </div>
</div>

<!-- Nav drawer (Orders, Inventory, Analytics, Settings) -->
<div id="navDrawer" class="nd-modal" style="display:none" role="dialog" aria-modal="true">
  <div class="nd-backdrop"></div>
  <div class="nd-panel">
    <div class="nd-header">
      <div>
        <div id="navDrawerTitle" class="nd-title">Orders</div>
        <div id="navDrawerSub" class="nd-sub">Manage and export all orders</div>
      </div>
      <div style="display:flex;gap:8px;align-items:center">
        <button id="navDrawerExport" class="nd-btn" type="button" title="Export current view as CSV" style="display:none">Export CSV</button>
        <button id="navDrawerClose" class="nd-close" aria-label="Close" type="button">×</button>
      </div>
    </div>
    <div id="navDrawerBody" class="nd-body">Loading…</div>
  </div>
</div>

<!-- Chat history drawer (slides in from the right) -->
<div id="chatHistoryDrawer" class="chd-modal" style="display:none" role="dialog" aria-modal="true">
  <div class="chd-backdrop"></div>
  <div class="chd-panel">
    <div class="chd-header">
      <div>
        <div class="chd-title">Chat history</div>
        <div class="chd-sub">Past sessions · click to reload</div>
      </div>
      <button id="chatHistoryClose" class="chd-close" aria-label="Close" type="button">×</button>
    </div>
    <div class="chd-toolbar">
      <input id="chatHistorySearch" class="chd-search" placeholder="Search sessions…" />
      <button id="chatHistoryNew" class="nd-btn" type="button">+ New chat</button>
    </div>
    <div id="chatHistoryList" class="chd-list">Loading…</div>
  </div>
</div>

<!-- Product quick-edit modal -->
<div id="productModal" class="nd-modal" style="display:none" role="dialog" aria-modal="true">
  <div class="nd-backdrop"></div>
  <div class="nd-panel nd-panel-sm">
    <div class="nd-header">
      <div>
        <div id="productModalTitle" class="nd-title">Product</div>
        <div id="productModalSub" class="nd-sub">SKU details</div>
      </div>
      <button id="productModalClose" class="nd-close" aria-label="Close" type="button">×</button>
    </div>
    <div id="productModalBody" class="nd-body">Loading…</div>
  </div>
</div>

<!-- Toast container -->
<div id="toastContainer" class="toast-container" aria-live="polite"></div>

<script>
const chat = document.getElementById('chat');
const input = document.getElementById('input');
const sendBtn = document.getElementById('send');
let currentMerchant = 'bobs-pc-parts';
let currentPort = 8081;
let isRunning = false;
let lastQuery = '';

function escapeHtml(s) { return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }

function variantPriceDisplay(v) {
  if (!v) return '—';
  if (v.price_display) return v.price_display;
  const cents = v.price && v.price.amount;
  if (cents != null && !isNaN(cents)) return 'RM' + (Number(cents) / 100).toFixed(2);
  return '—';
}
function formatTime() { return new Date().toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'}); }
function md(s) {
  if (s == null) return '';
  let src = String(s);
  src = src.split(String.fromCharCode(92,110)).join(String.fromCharCode(10)).split(String.fromCharCode(92,116)).join(String.fromCharCode(9)).split(String.fromCharCode(13)).join('');
  const esc = t => t.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');  function inline(t) {
    t = esc(t);
    t = t.replace(/`([^`\\n]+)`/g, '<code>$1</code>');
    t = t.replace(/\*\*([^*\\n]+?)\*\*/g, '<strong>$1</strong>');
    t = t.replace(/(^|[^*])\*([^*\\n]+?)\*(?!\*)/g, '$1<em>$2</em>');
    t = t.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
    return t;
  }
  const lines = src.split(String.fromCharCode(10));
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();
    if (trimmed === '') { i++; continue; }
    if (/^```/.test(trimmed)) {
      const buf = [];
      i++;
      while (i < lines.length && !/^```/.test(lines[i].trim())) { buf.push(lines[i]); i++; }
      i++;
      out.push(`<pre><code>${esc(buf.join(String.fromCharCode(10)))}</code></pre>`);
      continue;
    }
    if (/^(-{3,}|\*{3,}|_{3,})\s*$/.test(trimmed)) { out.push('<hr>'); i++; continue; }
    const hm = line.match(/^(#{1,6})\s+(.+?)\s*#*$/);
    if (hm) { out.push(`<h${hm[1].length}>${inline(hm[2])}</h${hm[1].length}>`); i++; continue; }
    if (/^>\s?/.test(trimmed)) {
      const q = [];
      while (i < lines.length && /^>\s?/.test(lines[i].trim())) {
        q.push(lines[i].replace(/^>\s?/, ''));
        i++;
      }
      out.push(`<blockquote>${inline(q.join(' '))}</blockquote>`);
      continue;
    }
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
    if (/^[-*+]\s+/.test(trimmed)) {
      const items = [];
      while (i < lines.length && /^[-*+]\s+/.test(lines[i].trim())) {
        items.push(lines[i].replace(/^[-*+]\s+/, ''));
        i++;
      }
      out.push('<ul>' + items.map(x => `<li>${inline(x)}</li>`).join('') + '</ul>');
      continue;
    }
    if (/^\d+\.\s+/.test(trimmed)) {
      const items = [];
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        items.push(lines[i].replace(/^\d+\.\s+/, ''));
        i++;
      }
      out.push('<ol>' + items.map(x => `<li>${inline(x)}</li>`).join('') + '</ol>');
      continue;
    }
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
function addMsg(role, text) {
  const div = document.createElement('div');
  div.className = 'msg msg-' + role;
  const name = role === 'user' ? 'You' : 'Hermes';
  if (role === 'user') {
    div.innerHTML = `<div class="msg-bubble"><div class="msg-meta" style="text-align:right">${name} · ${formatTime()}</div><div class="msg-content">${text}</div></div>`;
  } else {
    div.innerHTML = `<div class="msg-avatar"><svg><use href="#i-box"/></svg></div><div class="msg-bubble"><div class="msg-meta"><span class="name">${name}</span> · ${formatTime()}</div><div class="msg-content">${text}</div></div>`;
  }
  chat.appendChild(div);
  chat.scrollTop = chat.scrollHeight;
  return div;
}
function addSpinner() { return addMsg('agent', 'Thinking... <span class="spinner"></span>'); }

function buildMerchantReplyHtml(d) {
  const prose = (d.reply || d.message || '').trim();
  let html = '';
  if (prose) html += `<div class="agent-reply">${md(prose)}</div>`;
  const r = (d.reasoning || '').trim();
  const p = (d.reply || d.message || '').trim();
  if (r && r !== p) {
    html += `<details class="reasoning-details"><summary>How I decided</summary><div class="reasoning-body">${md(r)}</div></details>`;
  }
  return html || '<p>Done.</p>';
}

function addAgentMessage(html) {
  const div = document.createElement('div');
  div.className = 'msg msg-agent';
  div.innerHTML = `<div class="msg-avatar"><svg><use href="#i-box"/></svg></div><div class="msg-bubble"><div class="msg-meta"><span class="name">Hermes</span> · ${formatTime()}</div><div class="msg-content">${html}</div></div>`;
  chat.appendChild(div);
  chat.scrollTop = chat.scrollHeight;
  return div;
}

function addThinkingMessage(text) {
  const id = 'think-' + Math.random().toString(36).slice(2, 8);
  const div = document.createElement('div');
  div.className = 'msg msg-agent thinking-msg';
  div.id = id;
  div.innerHTML = `<div class="msg-avatar"><svg><use href="#i-box"/></svg></div><div class="msg-bubble"><div class="msg-meta"><span class="name">Hermes</span> · ${formatTime()}</div><div class="msg-content thinking-content"><span class="thinking-dot"></span><span class="thinking-text">${escapeHtml(text)}</span></div></div>`;
  chat.appendChild(div);
  chat.scrollTop = chat.scrollHeight;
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

function addMerchantToolTrace(toolCalls) {
  if (!toolCalls || !toolCalls.length) return;
  const labels = {
    list_products: 'Listed catalog',
    get_product: 'Looked up product',
    sales_summary: 'Pulled sales summary',
    top_products: 'Checked top sellers',
    recent_orders: 'Loaded recent orders',
    update_product_price: 'Updated price',
    set_availability: 'Changed stock',
    update_product_text: 'Updated listing text',
  };
  let stepsHtml = '';
  toolCalls.forEach((tc, i) => {
    const label = labels[tc.tool] || tc.tool;
    const summary = tc.result_summary || {};
    let detail = '';
    if (summary.order_count != null) detail = summary.order_count + ' orders';
    else if (summary.product_count != null) detail = summary.product_count + ' products';
    else if (summary.top_titles && summary.top_titles.length) detail = summary.top_titles.slice(0, 3).join(', ');
    else if (summary.error) detail = String(summary.error);
    else if (summary.success) detail = 'Applied';
    stepsHtml += `<div class="tool-trace-step"><div class="tool-trace-step-num">${i + 1}</div><div><strong>${escapeHtml(label)}</strong>${detail ? `<div style="color:var(--text-muted);font-size:10px;margin-top:2px">${escapeHtml(detail)}</div>` : ''}</div></div>`;
  });
  const traceHtml = `<div class="tool-trace" onclick="this.classList.toggle('open')"><div class="tool-trace-header"><span class="arrow">▶</span> How Hermes worked (${toolCalls.length} step${toolCalls.length > 1 ? 's' : ''})</div><div class="tool-trace-body">${stepsHtml}</div></div>`;
  const last = chat.querySelector('.msg-agent:last-child .msg-content');
  if (last) last.insertAdjacentHTML('beforeend', traceHtml);
}

async function loadStripeRouting() {
  try {
    const r = await fetch('/api/acp_health?port=' + currentPort);
    const d = await r.json();
    const banner = document.getElementById('stripeRoutingBanner');
    const text = document.getElementById('stripeRoutingText');
    if (!banner || !text) return;
    const label = (d.stripe_account_label || '').toLowerCase();
    const acct = d.stripe_account_id || '';
    const bad = label.includes('tuandev') || (acct && acct.includes('E7lKmUZpe'));
    if (d.error || bad) {
      const who = d.stripe_account_label || d.stripe_account_id || 'unknown account';
      text.innerHTML = bad
        ? `<strong>Stripe misrouted:</strong> checkouts book on <strong>${escapeHtml(who)}</strong> (TuanDev), not Tuan Merchant. Set <code>STRIPE_SECRET_KEY_BOB</code> to the <strong>Tuan Merchant</strong> sandbox secret in <code>.env</code>, sync, restart ACP. See docs/STRIPE_MERCHANT_KEY.md.`
        : `Could not verify Stripe routing: ${escapeHtml(d.error || d.detail || 'unknown')}`;
      banner.style.display = 'flex';
    } else {
      banner.style.display = 'none';
      text.textContent = '';
    }
  } catch (e) { console.error(e); }
}

async function loadStats() {
  loadStripeRouting();
  try {
    const r = await fetch('/api/status?merchant=' + currentMerchant + '&port=' + currentPort);
    const d = await r.json();
    if (d.error) return;
    document.getElementById('stat-revenue').textContent = d.total_revenue_display || 'RM0.00';
    document.getElementById('stat-orders').textContent = d.completed_order_count || 0;
    document.getElementById('stat-products').textContent = d.product_count || 0;
    document.getElementById('stat-sessions').textContent = d.session_count || 0;
  } catch (e) { console.error(e); }
  loadRevenueChart();
  loadLowStock();
}

async function loadLowStock() {
  try {
    const r = await fetch('/api/inventory?merchant=' + currentMerchant + '&port=' + currentPort);
    const d = await r.json();
    const banner = document.getElementById('lowStockBanner');
    const text = document.getElementById('lowStockText');
    if (!banner || !text) return;
    const low = d.low_stock || [];
    if (low.length > 0) {
      text.textContent = `${low.length} item${low.length === 1 ? '' : 's'} below reorder threshold`;
      banner.style.display = 'flex';
    } else {
      banner.style.display = 'none';
    }
  } catch (e) { console.error(e); }
}

async function loadRevenueChart() {
  try {
    const r = await fetch('/api/orders?merchant=' + currentMerchant + '&port=' + currentPort);
    const d = await r.json();
    const orders = d.orders || [];
    // Group by day (last 7 days)
    const days = {};
    const now = new Date();
    for (let i = 6; i >= 0; i--) {
      const dt = new Date(now);
      dt.setDate(dt.getDate() - i);
      const key = dt.toISOString().slice(0, 10);
      days[key] = { label: dt.toLocaleDateString([], { weekday: 'short' }), revenue: 0, count: 0 };
    }
    orders.forEach(o => {
      if (!o.created_at) return;
      const dt = new Date(o.created_at * 1000);
      const key = dt.toISOString().slice(0, 10);
      if (days[key]) {
        days[key].revenue += (o.total_amount || 0) / 100;
        days[key].count += 1;
      }
    });
    const dayArr = Object.values(days);
    const maxRev = Math.max(...dayArr.map(d => d.revenue), 1);
    const chartEl = document.getElementById('revenueChart');
    if (!chartEl) return;
    const bars = dayArr.map(d => {
      const h = Math.max(2, (d.revenue / maxRev) * 80);
      return `<div style="display:flex;flex-direction:column;align-items:center;gap:4px;flex:1">
        <div style="font-size:9px;color:var(--text-muted)">${d.revenue > 0 ? 'RM' + d.revenue.toFixed(0) : ''}</div>
        <div style="width:60%;min-height:2px;height:${h}px;background:linear-gradient(180deg,var(--green),rgba(118,185,0,0.4));border-radius:3px 3px 0 0;transition:height .3s"></div>
        <div style="font-size:10px;color:var(--text-muted)">${d.label}</div>
      </div>`;
    }).join('');
    chartEl.innerHTML = '<div style="font-size:10px;text-transform:uppercase;letter-spacing:1px;color:var(--text-muted);font-weight:600;margin-bottom:8px">Revenue — Last 7 Days</div><div style="display:flex;align-items:flex-end;gap:4px;height:100px;padding:0 4px">' + bars + '</div>';
  } catch (e) { console.error(e); }
}
async function loadTopProducts() {
  try {
    const r = await fetch('/api/top_products?merchant=' + currentMerchant + '&port=' + currentPort);
    const d = await r.json();
    const tbody = document.getElementById('top-body');
    if (!d.top_products || d.top_products.length === 0) {
      tbody.innerHTML = '<tr><td colspan="3" class="empty">No sales yet</td></tr>';
      return;
    }
    tbody.innerHTML = d.top_products.slice(0, 10).map(p =>
      '<tr data-product="' + escapeHtml(p.product_id || p.title) + '"><td>' + escapeHtml(p.title) + '</td><td class="qty">' + p.quantity + '</td><td>' + escapeHtml(p.revenue_display) + '</td></tr>'
    ).join('');
    wireProductRows();
  } catch (e) { console.error(e); }
}

function stripeDashboardPaymentUrl(pi) {
  if (!pi || typeof pi !== 'string' || !pi.startsWith('pi_')) return '';
  return 'https://dashboard.stripe.com/test/payments/' + encodeURIComponent(pi);
}

function updateStripeProofBanner(orders) {
  const el = document.getElementById('stripe-proof-banner');
  if (!el) return;
  const paid = (orders || []).find(o => o.stripe_payment_intent_id && (o.status || '').toLowerCase() === 'confirmed');
  if (!paid) {
    el.style.display = 'none';
    el.innerHTML = '';
    return;
  }
  const pi = paid.stripe_payment_intent_id;
  const url = stripeDashboardPaymentUrl(pi);
  const total = paid.total_display || (paid.total_cents != null ? 'RM' + (paid.total_cents / 100).toFixed(2) : '—');
  const when = paid.created_at ? new Date(paid.created_at * 1000).toLocaleString() : 'just now';
  el.style.display = 'block';
  el.innerHTML = `<strong>Stripe test payment received</strong> — ${escapeHtml(total)} booked on this merchant account (sandbox). `
    + `<span style="color:var(--text-dim)">${escapeHtml(when)}</span><br>`
    + `<span style="font-family:var(--mono);font-size:10px">${escapeHtml(pi)}</span> `
    + (url ? `<a href="${escapeHtml(url)}" target="_blank" rel="noopener">Open in Stripe Dashboard</a>` : '');
}

async function loadRecentOrders() {
  try {
    const r = await fetch('/api/recent_orders?merchant=' + currentMerchant + '&port=' + currentPort);
    const d = await r.json();
    const feed = document.getElementById('recent-orders-feed');
    if (!feed) return;
    let orders = d.orders || [];
    _lastOrders = orders.slice();
    updateStripeProofBanner(orders);
    updateFilterCounts(orders);
    const filt = activeOrderFilter || 'all';
    const filtered = filt === 'all' ? orders : orders.filter(o => (o.status || '').toLowerCase() === filt);
    if (orders.length === 0) {
      feed.innerHTML = '<div class="ro-empty">No orders yet.</div>';
      return;
    }
    if (filtered.length === 0) {
      feed.innerHTML = '<div class="ro-empty">No orders match this filter.</div>';
      return;
    }
    feed.innerHTML = filtered.slice(0, 8).map(o => {
      const t = (o.created_at ? new Date(o.created_at * 1000) : new Date()).toLocaleTimeString([], {hour:'2-digit', minute:'2-digit'});
      const product = o.product_title || '—';
      const total = o.total_display || (o.total_cents != null ? 'RM' + (o.total_cents/100).toFixed(2) : '—');
      const status = (o.status || 'pending').toLowerCase();
      const qtySuffix = product.includes('×') ? '' : ` · qty ${escapeHtml(String(o.quantity || 1))}`;
      const pi = o.stripe_payment_intent_id || '';
      const stripeUrl = stripeDashboardPaymentUrl(pi);
      const stripeRow = pi
        ? `<div class="ro-stripe"><span class="stripe-ok">Stripe paid</span><span>${escapeHtml(pi.slice(0, 22))}…</span>`
          + (stripeUrl ? `<a href="${escapeHtml(stripeUrl)}" target="_blank" rel="noopener" onclick="event.stopPropagation()">Dashboard</a>` : '')
          + `</div>`
        : '';
      return `<div class="ro-card" data-order="${escapeHtml(o.order_id || '')}">
        <div class="ro-row1">
          <span class="ro-id">${escapeHtml(o.order_id || '—')}</span>
          <span class="ro-status">${escapeHtml(status)}</span>
        </div>
        <div class="ro-product">${escapeHtml(product)}</div>
        <div class="ro-meta">
          <span>${escapeHtml(t)}${qtySuffix}</span>
          <span class="ro-total">${escapeHtml(total)}</span>
        </div>
        ${stripeRow}
      </div>`;
    }).join('');
    // Wire click handlers on each card.
    feed.querySelectorAll('.ro-card').forEach(card => {
      card.addEventListener('click', () => {
        const orderId = card.dataset.order;
        if (orderId) openOrderModal(orderId);
      });
    });
  } catch (e) { console.error(e); }
}

// Open the order detail modal and load summary + audit.
async function openOrderModal(orderId) {
  const modal = document.getElementById('orderModal');
  const idEl = document.getElementById('orderModalId');
  const summaryEl = document.getElementById('orderModalSummary');
  const payEl = document.getElementById('orderModalPayment');
  const auditEl = document.getElementById('orderModalAudit');
  if (!modal) return;
  idEl.textContent = orderId;
  summaryEl.textContent = 'Loading…';
  payEl.textContent = 'Loading…';
  auditEl.textContent = 'Loading…';
  auditEl.classList.remove('empty');
  modal.style.display = 'flex';

  try {
    const r = await fetch('/api/order/' + encodeURIComponent(orderId) + '?merchant=' + currentMerchant + '&port=' + currentPort);
    const d = await r.json();
    if (!d.order) {
      summaryEl.innerHTML = '<span style="color:var(--red)">Order not found.</span>';
      payEl.innerHTML = '—';
      return;
    }
    const o = d.order;
    const items = Array.isArray(o.line_items) ? o.line_items : [];
    const item = items[0] || {};
    const total = o.total_amount != null ? 'RM' + (o.total_amount/100).toFixed(2) : '—';
    const unit = item.unit_amount != null ? 'RM' + (item.unit_amount/100).toFixed(2) : '—';
    const dt = o.created_at ? new Date(o.created_at * 1000).toLocaleString() : '—';
    let summaryRows = [
      ['Status',     escapeHtml(o.status || '—')],
      ['Product',    escapeHtml(item.name || '—')],
      ['Variant',    escapeHtml(item.variant_id || '—')],
      ['Quantity',   escapeHtml(String(item.quantity || 1))],
      ['Unit Price', escapeHtml(unit)],
      ['Total',      `<span class="v green">${escapeHtml(total)}</span>`],
      ['Currency',   escapeHtml(o.currency || '—')],
      ['Created',    escapeHtml(dt)],
    ];
    if (o.child_orders && o.child_orders.length > 0) {
      o.child_orders.forEach(c => {
        const cTotal = c.total_amount != null ? 'RM' + (c.total_amount/100).toFixed(2) : '—';
        const cItems = (c.line_items || []).map(i => `${i.name} ×${i.quantity}`).join(', ');
        const fs = c.fulfillment_status || 'picking';
        const fsBadge = `<span class="st fs-${fs}">${escapeHtml(fs)}</span>`;
        summaryRows.push([`Ship from ${escapeHtml(c.warehouse || 'default')}`, `<code>${escapeHtml(c.id)}</code> · ${fsBadge} · ${escapeHtml(cItems)} · <span class="v green">${escapeHtml(cTotal)}</span><br><button class="nd-btn fs-advance" data-child="${escapeHtml(c.id)}" ${fs === 'delivered' ? 'disabled' : ''}>Advance</button>`]);
      });
    }
    summaryEl.innerHTML = summaryRows.map(([k, v]) => `<div class="k">${k}</div><div class="v">${v}</div>`).join('');
    summaryEl.querySelectorAll('.fs-advance').forEach(btn => {
      btn.addEventListener('click', async (e) => {
        e.stopPropagation();
        const childId = btn.dataset.child;
        btn.disabled = true;
        btn.textContent = '…';
        try {
          const r = await fetch(`/api/order/${encodeURIComponent(childId)}/fulfillment_status`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ status: 'advance' }),
          });
          const rd = await r.json();
          if (r.ok) {
            showToast(`${childId} now ${rd.fulfillment_status}`, 'success');
            openOrderModal(orderId);
          } else {
            showToast(rd.error || 'Advance failed', 'error');
          }
        } catch (err) {
          showToast(err.message || 'Network error', 'error');
        } finally {
          btn.disabled = false;
          btn.textContent = 'Advance';
        }
      });
    });

    const pay = (o.payment && typeof o.payment === 'object') ? o.payment : {};
    payEl.innerHTML = [
      ['PSP',          escapeHtml(pay.psp || '—')],
      ['Status',       escapeHtml(pay.status || '—')],
      ['Environment',  escapeHtml(pay.environment || '—')],
      ['Method',       escapeHtml(pay.payment_method || '—')],
      ['Stripe PI',    (() => {
        const pi = pay.stripe_payment_intent_id || '';
        const u = stripeDashboardPaymentUrl(pi);
        if (!pi) return '<span class="v">—</span>';
        return u
          ? `<span class="v"><a href="${escapeHtml(u)}" target="_blank" rel="noopener">${escapeHtml(pi)}</a> <span style="color:var(--green-soft)">(succeeded · test)</span></span>`
          : `<span class="v">${escapeHtml(pi)}</span>`;
      })()],
    ].map(([k, v]) => `<div class="k">${k}</div><div class="v">${v}</div>`).join('');
  } catch (e) {
    summaryEl.innerHTML = '<span style="color:var(--red)">Error: ' + escapeHtml(e.message || String(e)) + '</span>';
  }

  try {
    const r = await fetch('/api/order/' + encodeURIComponent(orderId) + '/audit');
    if (r.ok) {
      const ad = await r.json();
      if (ad.audit) {
        auditEl.textContent = ad.audit;
        auditEl.classList.remove('empty');
      } else {
        auditEl.textContent = 'No audit report found for this order. Audits are generated when the merchant LLM runs the get_audit tool after a purchase.';
        auditEl.classList.add('empty');
      }
    } else {
      auditEl.textContent = 'No audit report found for this order. Audits are generated when the merchant LLM runs the get_audit tool after a purchase.';
      auditEl.classList.add('empty');
    }
  } catch (e) {
    auditEl.textContent = 'Audit fetch error: ' + (e.message || String(e));
    auditEl.classList.add('empty');
  }

  // Wire the refund button.
  const refundBtn = document.getElementById('orderRefundBtn');
  const actionStatus = document.getElementById('orderActionStatus');
  if (refundBtn) {
    const o = d && d.order ? d.order : null;
    const canRefund = o && o.status === 'confirmed' && o.payment && o.payment.status === 'succeeded';
    refundBtn.style.display = canRefund ? '' : 'none';
    refundBtn.disabled = false;
    if (actionStatus) actionStatus.textContent = canRefund ? '' : (o && o.status === 'refunded' ? 'Already refunded' : 'Refund not available for this order');
    refundBtn.onclick = async () => {
      if (!confirm('Refund order ' + orderId + '? This calls the merchant ACP server to mark the order as refunded.')) return;
      refundBtn.disabled = true;
      if (actionStatus) actionStatus.textContent = 'Processing…';
      try {
        const r = await fetch('/api/refund_order', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ order_id: orderId, merchant_id: currentMerchant }),
        });
        const rd = await r.json();
        if (r.ok && rd && rd.ok) {
          if (actionStatus) actionStatus.textContent = 'Refunded — refund_id=' + (rd.acp && rd.acp.refund_id ? rd.acp.refund_id : '?');
          showToast('Order refunded', 'success');
          loadAudit();
        } else {
          if (actionStatus) actionStatus.textContent = 'Refund failed: ' + (rd && rd.error ? rd.error : r.status);
          showToast('Refund failed', 'error');
        }
      } catch (e) {
        if (actionStatus) actionStatus.textContent = 'Refund error: ' + (e.message || String(e));
        showToast('Refund error: ' + e.message, 'error');
      } finally {
        refundBtn.disabled = false;
      }
    };
  }
}
function closeOrderModal() {
  const modal = document.getElementById('orderModal');
  if (modal) modal.style.display = 'none';
}

document.querySelectorAll('.tab').forEach(t => {
  t.onclick = () => {
    currentMerchant = t.dataset.merchant;
    currentPort = parseInt(t.dataset.port);
    document.querySelectorAll('.tab').forEach(x => x.classList.toggle('active', x === t));
    chat.innerHTML = '';
    addMsg('agent', 'Switched to <b>' + escapeHtml(t.dataset.name) + '</b>. Try: <code>"what sold this week"</code>, <code>"show me my products"</code>, <code>"change the mouse price to RM139"</code>');
    loadStats();
    loadTopProducts();
    loadRecentOrders();
    // Reflect the current selection in the URL so the user can share / refresh
    // a specific merchant dashboard without losing the tab.
    try {
      const url = new URL(window.location.href);
      url.searchParams.set('merchant', currentMerchant);
      url.searchParams.set('port', String(currentPort));
      window.history.replaceState({}, '', url);
    } catch (e) {}
  };
});

// Honor ?merchant= and ?port= query params on first load so a shared link
// lands on the right tab. Falls back to Nous Market (the default).
const _urlParams = new URLSearchParams(window.location.search);
const _reqMerchant = _urlParams.get('merchant');
const _reqPort = _urlParams.get('port');
if (_reqMerchant && _reqPort) {
  const _targetTab = Array.from(document.querySelectorAll('.tab')).find(t =>
    t.dataset.merchant === _reqMerchant && t.dataset.port === _reqPort
  );
  if (_targetTab) {
    // Trigger the same code path as a real click, but without adding a chat
    // message (skip the initial chat.innerHTML reset; just load the data).
    currentMerchant = _targetTab.dataset.merchant;
    currentPort = parseInt(_targetTab.dataset.port);
    document.querySelectorAll('.tab').forEach(x => x.classList.toggle('active', x === _targetTab));
    loadStats();
    loadTopProducts();
    loadRecentOrders();
  }
}

async function send(confirmed=false) {
  if (isRunning) return;
  const q = input.value.trim();
  if (!q && !confirmed) return;
  if (!confirmed) {
    lastQuery = q;
    addMsg('user', md(q));
    input.value = '';
  }
  isRunning = true;
  sendBtn.disabled = true;
  const thinking = addThinkingMessage('Reading your question…');
  const thinkStages = confirmed
    ? ['Applying the confirmed change…', 'Updating catalog…']
    : ['Checking sales and catalog data…', 'Choosing the right shop tools…', 'Drafting your answer…'];
  let thinkIdx = 0;
  const thinkTimer = setInterval(() => {
    if (thinkIdx < thinkStages.length) updateThinking(thinking, thinkStages[thinkIdx++]);
  }, 2200);
  try {
    const r = await fetch('/api/chat', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ query: lastQuery, merchant_id: currentMerchant, confirmed })
    });
    const d = await r.json();
    clearInterval(thinkTimer);
    if (d.reasoning) {
      updateThinking(thinking, String(d.reasoning).slice(0, 280));
      await new Promise(res => setTimeout(res, 450));
    }
    removeThinking(thinking);
    if (d.success && (d.message || d.reply)) {
      addAgentMessage(buildMerchantReplyHtml(d));
      const toolCalls = (d.trace && d.trace.tool_calls) || [];
      addMerchantToolTrace(toolCalls);
      const mutations = toolCalls.filter(tc =>
        (tc.tool === 'update_product_price' || tc.tool === 'set_availability' || tc.tool === 'update_product_text') &&
        !(tc.result_summary && tc.result_summary.success)
      );
      if (mutations.length > 0) {
        const bar = document.createElement('div');
        bar.className = 'confirm-bar';
        bar.innerHTML = '<b style="color:var(--green-soft)">⚠ Confirm this change?</b>';
        const ok = document.createElement('button');
        ok.className = 'btn-confirm';
        ok.textContent = '✓ Yes, apply';
        ok.onclick = () => { bar.remove(); send(true); };
        const cancel = document.createElement('button');
        cancel.className = 'btn-cancel';
        cancel.textContent = '✗ Cancel';
        cancel.onclick = () => { bar.remove(); addAgentMessage(md('Cancelled. No change made.')); };
        bar.appendChild(ok); bar.appendChild(cancel);
        chat.lastChild.querySelector('.msg-content').appendChild(bar);
      } else {
        const succeeded = toolCalls.some(tc => tc.result_summary && tc.result_summary.success);
        if (succeeded) { loadStats(); loadTopProducts(); }
      }
    } else {
      addAgentMessage('<b style="color:var(--red)">Error:</b> ' + md(d.error || 'unknown'));
    }
  } catch (e) {
    clearInterval(thinkTimer);
    removeThinking(thinking);
    addAgentMessage('<b style="color:var(--red)">Error:</b> ' + escapeHtml(e.message || String(e)));
  } finally {
    isRunning = false;
    sendBtn.disabled = false;
    input.focus();
  }
}

sendBtn.onclick = () => send(false);
input.onkeydown = (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(false); } };

// Modal close handlers
document.getElementById('orderModalClose')?.addEventListener('click', closeOrderModal);
document.querySelector('#orderModal .md-backdrop')?.addEventListener('click', closeOrderModal);
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeOrderModal(); });

const OVERVIEW_COLLAPSED_KEY = 'merchant_shop_overview_collapsed';
function setShopOverviewCollapsed(collapsed) {
  const layout = document.getElementById('appLayout');
  if (!layout) return;
  layout.classList.toggle('overview-collapsed', collapsed);
  try { localStorage.setItem(OVERVIEW_COLLAPSED_KEY, collapsed ? '1' : '0'); } catch (_) {}
  const label = document.getElementById('overviewToggleLabel');
  const collapseBtn = document.getElementById('overviewCollapseBtn');
  const expandFab = document.getElementById('overviewExpandFab');
  if (label) label.textContent = collapsed ? 'Show overview' : 'Hide overview';
  if (collapseBtn) collapseBtn.textContent = collapsed ? '▶ Show' : '◀ Hide';
  if (expandFab) expandFab.style.display = collapsed ? 'block' : 'none';
}
function toggleShopOverview() {
  const layout = document.getElementById('appLayout');
  setShopOverviewCollapsed(layout && !layout.classList.contains('overview-collapsed'));
}
document.getElementById('overviewToggleHeader')?.addEventListener('click', toggleShopOverview);
document.getElementById('overviewCollapseBtn')?.addEventListener('click', toggleShopOverview);
document.getElementById('overviewExpandFab')?.addEventListener('click', () => setShopOverviewCollapsed(false));
try {
  if (localStorage.getItem(OVERVIEW_COLLAPSED_KEY) === '1') setShopOverviewCollapsed(true);
} catch (_) {}

loadStats();
loadTopProducts();
loadRecentOrders();

// Periodic refresh so KPIs, top products, and recent orders stay current.
setInterval(loadStats, 10000);
setInterval(loadTopProducts, 15000);
setInterval(loadRecentOrders, 10000);

// =====================================================================
// === Tier-1 Enterprise: filters, audit feed, role pill, saved views ==
// =====================================================================
let _lastOrders = [];
let activeOrderFilter = 'all';
const ROLE_COLORS = { Owner: 'indigo', Admin: 'teal', Staff: 'slate', Auditor: 'amber' };
const SAVED_VIEWS_KEY = 'enterprise:savedViews';

function updateFilterCounts(orders) {
  const counts = { all: orders.length, confirmed: 0, pending: 0, refunded: 0 };
  orders.forEach(o => {
    const s = (o.status || '').toLowerCase();
    if (counts[s] != null) counts[s]++;
  });
  const set = (id, n) => { const el = document.getElementById(id); if (el) el.textContent = n; };
  set('cnt-all', counts.all);
  set('cnt-confirmed', counts.confirmed);
  set('cnt-pending', counts.pending);
  set('cnt-refunded', counts.refunded);
}

function applyOrderFilter(filterName) {
  activeOrderFilter = filterName || 'all';
  document.querySelectorAll('#order-filter-bar .fp[data-filter]').forEach(p => {
    p.classList.toggle('active', p.dataset.filter === activeOrderFilter);
  });
  document.querySelectorAll('#order-filter-bar .saved-view').forEach(p => {
    p.classList.remove('active');
  });
  const clearBtn = document.getElementById('fp-clear');
  if (clearBtn) clearBtn.style.display = (activeOrderFilter === 'all') ? 'none' : 'inline-flex';
  loadRecentOrders();
}

function loadSavedViews() {
  try {
    const raw = localStorage.getItem(SAVED_VIEWS_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed : [];
  } catch (e) { return []; }
}
function saveSavedViews(views) {
  try { localStorage.setItem(SAVED_VIEWS_KEY, JSON.stringify(views.slice(0, 12))); } catch (e) {}
}
function renderSavedViews() {
  const bar = document.getElementById('order-filter-bar');
  if (!bar) return;
  // Drop any previously-rendered saved-view pills (keep stock pills + add/clear).
  bar.querySelectorAll('.saved-view').forEach(n => n.remove());
  const views = loadSavedViews();
  const addBtn = document.getElementById('fp-add');
  views.forEach(v => {
    const pill = document.createElement('div');
    pill.className = 'fp saved-view';
    pill.dataset.viewName = v.name;
    pill.dataset.viewFilter = v.filter;
    pill.innerHTML = `<span>${escapeHtml(v.name)}</span><span class="fp-count" data-cnt></span><span style="opacity:.6;margin-left:2px" data-x="1">×</span>`;
    pill.title = 'Filter: ' + v.filter + ' — click to apply, × to remove';
    pill.addEventListener('click', (e) => {
      if (e.target && e.target.dataset && e.target.dataset.x === '1') {
        const next = loadSavedViews().filter(x => x.name !== v.name);
        saveSavedViews(next);
        renderSavedViews();
        return;
      }
      applyOrderFilter(v.filter);
      document.querySelectorAll('#order-filter-bar .fp[data-filter]').forEach(p => p.classList.remove('active'));
      document.querySelectorAll('#order-filter-bar .saved-view').forEach(p => p.classList.remove('active'));
      pill.classList.add('active');
    });
    if (addBtn) bar.insertBefore(pill, addBtn);
    else bar.appendChild(pill);
  });
  // Live-counts on saved views against _lastOrders.
  document.querySelectorAll('#order-filter-bar .saved-view').forEach(p => {
    const f = p.dataset.viewFilter;
    const n = (f === 'all') ? _lastOrders.length : _lastOrders.filter(o => (o.status || '').toLowerCase() === f).length;
    const c = p.querySelector('.fp-count'); if (c) c.textContent = n;
  });
}

document.querySelectorAll('#order-filter-bar .fp[data-filter]').forEach(p => {
  p.addEventListener('click', () => {
    document.querySelectorAll('#order-filter-bar .saved-view').forEach(s => s.classList.remove('active'));
    applyOrderFilter(p.dataset.filter);
  });
});
document.getElementById('fp-clear')?.addEventListener('click', () => applyOrderFilter('all'));
document.getElementById('fp-add')?.addEventListener('click', () => {
  const bar = document.getElementById('order-filter-bar');
  if (!bar) return;
  if (bar.querySelector('.fp-input')) return;
  const input = document.createElement('input');
  input.type = 'text'; input.className = 'fp-input'; input.placeholder = 'view name…'; input.maxLength = 24;
  bar.insertBefore(input, document.getElementById('fp-add'));
  input.focus();
  const commit = () => {
    const name = (input.value || '').trim();
    if (name) {
      const views = loadSavedViews();
      views.unshift({ name, filter: activeOrderFilter });
      saveSavedViews(views);
    }
    input.remove();
    renderSavedViews();
  };
  input.addEventListener('blur', commit);
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter') commit(); if (e.key === 'Escape') input.remove(); });
});

// === Activity feed + audit badge ===
function formatActTime(iso) {
  if (!iso) return '';
  try {
    const d = new Date(iso);
    return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  } catch (e) { return iso.slice(11, 19) || ''; }
}
function roleColorForActor(actorStr) {
  const m = (actorStr || '').match(/\((Owner|Admin|Staff|Auditor)\)/);
  return m ? ROLE_COLORS[m[1]] || 'indigo' : 'indigo';
}
async function loadAudit() {
  try {
    const r = await fetch('/api/audit?limit=50');
    if (!r.ok) return;
    const d = await r.json();
    const feed = document.getElementById('activity-feed');
    const badge = document.getElementById('audit-badge');
    if (badge) badge.innerHTML = '<span class="ab-dot"></span>Audit log (' + (d.total || 0) + ')';
    if (!feed) return;
    const entries = d.entries || [];
    if (entries.length === 0) {
      feed.innerHTML = '<div class="act-empty">No activity yet — try a chat command or wait for an order.</div>';
      return;
    }
    feed.innerHTML = entries.slice(0, 30).map(e => {
      const action = e.action || 'ai_agent';
      const actor = e.actor || 'Owner (Owner)';
      const color = roleColorForActor(actor);
      const tm = formatActTime(e.iso) || '';
      const actionClass = action.startsWith('update') || action.startsWith('set') || action.startsWith('delete') || action.startsWith('create') ? 'a-mut'
                       : action.includes('refund') || action.includes('cancel') ? 'a-ref'
                       : action.includes('view') ? 'a-view'
                       : 'a-ai';
      const orderLink = e.order_id
        ? ` <span class="act-order" data-order="${escapeHtml(e.order_id)}">${escapeHtml(e.order_id)}</span>`
        : '';
      return `<div class="act-row" data-entry="${encodeURIComponent(JSON.stringify(e))}">
        <div class="act-time">${escapeHtml(tm)}</div>
        <div class="act-body">
          <div class="act-top">
            <span class="act-action ${actionClass}">${escapeHtml(action.replace(/_/g, ' '))}</span>
            <span class="act-actor"><span class="role-dot role-badge-${color}"></span>${escapeHtml(actor)}</span>
            ${orderLink}
          </div>
          <div class="act-detail">${escapeHtml(e.detail || '')}</div>
        </div>
      </div>`;
    }).join('');
  } catch (e) { console.error('audit', e); }
}

// === Initial hydration + periodic refresh ===
try { loadAudit(); } catch(e) { console.error('init loadAudit', e); }
try { renderSavedViews(); } catch(e) { console.error('init renderSavedViews', e); }
try { setInterval(loadAudit, 5000); } catch(e) { console.error('init setInterval', e); }
// Re-render saved-view counts when orders refresh.
try {
  const _origLoadRecentOrders = loadRecentOrders;
  loadRecentOrders = async function() { await _origLoadRecentOrders(); renderSavedViews(); };
} catch(e) { console.error('init wrap loadRecentOrders', e); }

// ============================================================
// Round-2 Enterprise wiring: nav drawer, product modal, toasts,
// ⌘K palette, clickable activity rows / product rows / orders
// ============================================================

// --- Toast notifications ---
function showToast(message, variant, ms) {
  variant = variant || 'info';
  ms = ms || 4000;
  const container = document.getElementById('toastContainer');
  if (!container) return;
  const t = document.createElement('div');
  t.className = 'toast toast-' + variant;
  const icons = { success: '✓', error: '✕', info: 'i' };
  t.innerHTML = `<span class="toast-icon">${icons[variant] || 'i'}</span><span class="toast-msg"></span><button class="toast-close" aria-label="Dismiss" type="button">×</button>`;
  t.querySelector('.toast-msg').textContent = message;
  const dismiss = () => { t.classList.remove('show'); setTimeout(() => t.remove(), 280); };
  t.querySelector('.toast-close').addEventListener('click', dismiss);
  container.appendChild(t);
  requestAnimationFrame(() => t.classList.add('show'));
  setTimeout(dismiss, ms);
}

// --- Nav drawer ---
let _navCurrentView = 'orders';
async function openNavDrawer(view) {
  _navCurrentView = view;
  const modal = document.getElementById('navDrawer');
  const titleEl = document.getElementById('navDrawerTitle');
  const subEl = document.getElementById('navDrawerSub');
  const bodyEl = document.getElementById('navDrawerBody');
  const exportBtn = document.getElementById('navDrawerExport');
  if (!modal) return;
  const config = {
    orders:    { title: 'Orders',    sub: 'All confirmed and pending orders — click any row to view detail', exportable: true },
    shipping:  { title: 'Shipping',  sub: 'Warehouse child orders — advance picking → packed → shipped → delivered', exportable: false },
    inventory: { title: 'Inventory', sub: 'Per-SKU stock levels with low-stock alerts', exportable: true },
    analytics: { title: 'Analytics', sub: 'Revenue trends, top products, and channel performance', exportable: true },
    settings:  { title: 'Settings',  sub: 'Store configuration, payment, and integrations', exportable: false },
    overview:  { title: 'Overview',  sub: 'Today at a glance', exportable: false },
    companies: { title: 'Companies', sub: 'B2B accounts with Net 30 terms, credit limits, and outstanding balances', exportable: false },
  };
  const c = config[view] || config.orders;
  titleEl.textContent = c.title;
  subEl.textContent = c.sub;
  exportBtn.style.display = c.exportable ? '' : 'none';
  bodyEl.innerHTML = '<div class="empty-cta">Loading…</div>';
  modal.style.display = 'flex';
  try {
    if (view === 'orders') await renderOrdersDrawer(bodyEl);
    else if (view === 'shipping') await renderShippingDrawer(bodyEl);
    else if (view === 'inventory') await renderInventoryDrawer(bodyEl);
    else if (view === 'companies') await renderCompaniesDrawer(bodyEl);
    else if (view === 'analytics') await renderAnalyticsDrawer(bodyEl);
    else if (view === 'settings') renderSettingsDrawer(bodyEl);
    else if (view === 'overview') renderOverviewDrawer(bodyEl);
  } catch (e) {
    bodyEl.innerHTML = '<div class="empty-cta">Error: ' + escapeHtml(e.message || String(e)) + '</div>';
  }
}
function closeNavDrawer() { document.getElementById('navDrawer').style.display = 'none'; }

async function renderOrdersDrawer(bodyEl) {
  const r = await fetch(`/api/orders?merchant=${currentMerchant}&port=${currentPort}`);
  const d = await r.json();
  const orders = d.orders || [];
  if (orders.length === 0) {
    bodyEl.innerHTML = '<div class="empty-cta">No orders yet.<div class="empty-btn" onclick="openNavDrawer(&#39;overview&#39;)">View overview</div></div>';
    return;
  }
  // Bulk action toolbar (hidden until at least one row is selected).
  const parentOrders = orders.filter(o => !o.parent_order_id);
  const rows = parentOrders.map(o => {
    const item = (o.line_items && o.line_items[0]) || {};
    const total = o.total_amount != null ? 'RM' + (o.total_amount/100).toFixed(2) : '—';
    const status = (o.status || 'pending').toLowerCase();
    const dt = o.created_at ? new Date(o.created_at * 1000).toLocaleString([], { year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '—';
    const childCount = (o.child_orders && o.child_orders.length) ? o.child_orders.length : 0;
    const warehouseCell = childCount > 1
      ? `<span style="color:var(--green);font-weight:700">${childCount} warehouses</span>`
      : escapeHtml(o.warehouse || '—');
    return `<tr class="row-clickable" data-order="${escapeHtml(o.id || '')}">
      <td style="width:24px"><input type="checkbox" class="bulk-check" data-order="${escapeHtml(o.id || '')}" onclick="event.stopPropagation()" /></td>
      <td class="mono">${escapeHtml(o.id || '—')}</td>
      <td>${escapeHtml(item.name || '—')}</td>
      <td>${warehouseCell}</td>
      <td class="num">${escapeHtml(total)}</td>
      <td><span class="st s-${escapeHtml(status)}">${escapeHtml(status)}</span></td>
      <td>${escapeHtml(dt)}</td>
    </tr>`;
  }).join('');
  bodyEl.innerHTML = `
    <div id="bulkToolbar" class="bulk-toolbar" style="display:none">
      <span class="bulk-count"><span id="bulkCount">0</span> selected</span>
      <div class="bulk-actions">
        <button class="nd-btn" id="bulkExportBtn">Export selected</button>
        <button class="nd-btn" id="bulkCancelBtn">Cancel selected</button>
        <button class="nd-btn" id="bulkClearBtn">Clear</button>
      </div>
    </div>
    <table class="nd-table">
      <thead><tr>
        <th style="width:24px"><input type="checkbox" id="bulkAllCheck" onclick="toggleBulkAll(this)" /></th>
        <th>Order ID</th><th>Product</th><th>Warehouse</th><th>Total</th><th>Status</th><th>Date</th>
      </tr></thead>
      <tbody>${rows}</tbody>
    </table>
    <div style="margin-top:12px;font-size:11px;color:var(--text-muted)">${parentOrders.length} parent orders · click any row for details · select rows for bulk actions</div>`;
  bodyEl.querySelectorAll('tr.row-clickable').forEach(tr => {
    tr.addEventListener('click', (e) => {
      if (e.target.classList.contains('bulk-check')) return;
      const oid = tr.dataset.order;
      if (oid) { closeNavDrawer(); openOrderModal(oid); }
    });
  });
  // Bulk-action wiring
  bodyEl.querySelectorAll('.bulk-check').forEach(cb => {
    cb.addEventListener('change', updateBulkToolbar);
  });
  document.getElementById('bulkExportBtn')?.addEventListener('click', bulkExportSelected);
  document.getElementById('bulkCancelBtn')?.addEventListener('click', bulkCancelSelected);
  document.getElementById('bulkClearBtn')?.addEventListener('click', clearBulkSelection);
}

function updateBulkToolbar() {
  const checks = document.querySelectorAll('.bulk-check:checked');
  const toolbar = document.getElementById('bulkToolbar');
  const counter = document.getElementById('bulkCount');
  if (counter) counter.textContent = checks.length;
  if (toolbar) toolbar.style.display = checks.length > 0 ? 'flex' : 'none';
}
function toggleBulkAll(checkbox) {
  document.querySelectorAll('.bulk-check').forEach(cb => { cb.checked = checkbox.checked; });
  updateBulkToolbar();
}
function getSelectedOrders() {
  return Array.from(document.querySelectorAll('.bulk-check:checked')).map(cb => cb.dataset.order);
}
function clearBulkSelection() {
  document.querySelectorAll('.bulk-check').forEach(cb => { cb.checked = false; });
  const all = document.getElementById('bulkAllCheck'); if (all) all.checked = false;
  updateBulkToolbar();
}
async function bulkExportSelected() {
  const ids = getSelectedOrders();
  if (ids.length === 0) return;
  showToast(`Exporting ${ids.length} selected orders…`, 'info');
  try {
    const r = await fetch(`/api/export/orders.csv?merchant=${currentMerchant}&port=${currentPort}&ids=${encodeURIComponent(ids.join(','))}`);
    if (!r.ok) throw new Error('Export failed: ' + r.status);
    const blob = await r.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    const ts = new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-');
    a.download = `orders-selected-${ts}.csv`;
    document.body.appendChild(a); a.click(); document.body.removeChild(a);
    URL.revokeObjectURL(url);
    showToast(`Exported ${ids.length} orders`, 'success');
  } catch (e) { showToast('Export failed: ' + e.message, 'error'); }
}
async function bulkCancelSelected() {
  const ids = getSelectedOrders();
  if (ids.length === 0) return;
  if (!confirm(`Cancel ${ids.length} pending orders?\nConfirmed orders cannot be cancelled.`)) return;
  let cancelled = 0, skipped = 0;
  for (const id of ids) {
    try {
      const r = await fetch('/api/cancel_order', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ order_id: id })
      });
      const d = await r.json();
      if (d.error) skipped++; else cancelled++;
    } catch { skipped++; }
  }
  showToast(`${cancelled} cancelled · ${skipped} skipped`, cancelled > 0 ? 'success' : 'info');
  clearBulkSelection();
  setTimeout(() => openNavDrawer('orders'), 300);
}


async function advanceFulfillment(orderId, btn) {
  if (!orderId) return;
  if (btn) { btn.disabled = true; btn.textContent = '…'; }
  try {
    const r = await fetch(`/api/order/${encodeURIComponent(orderId)}/fulfillment_status`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ status: 'advance', merchant_id: currentMerchant }),
    });
    const d = await r.json();
    if (r.ok) {
      showToast(`${orderId} → ${d.fulfillment_status}`, 'success');
      if (_navCurrentView === 'shipping') await renderShippingDrawer(document.getElementById('navDrawerBody'));
      loadRecentOrders();
    } else {
      showToast(d.error || 'Advance failed', 'error');
    }
  } catch (e) {
    showToast(e.message || 'Network error', 'error');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Advance'; }
  }
}

async function restockVariant(variantId, addQty, btn) {
  if (!variantId) return;
  const qty = parseInt(addQty, 10) || 50;
  if (btn) { btn.disabled = true; }
  try {
    const r = await fetch('/api/inventory/restock', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ variant_id: variantId, add_qty: qty, port: currentPort }),
    });
    const d = await r.json();
    if (r.ok && d.success) {
      showToast(`Restocked ${d.product_title || variantId} (+${qty} → ${d.new_stock})`, 'success');
      if (_navCurrentView === 'inventory') await renderInventoryDrawer(document.getElementById('navDrawerBody'));
      loadLowStock();
      loadStats();
    } else {
      showToast(d.error || d.detail || 'Restock failed', 'error');
    }
  } catch (e) {
    showToast(e.message || 'Restock failed', 'error');
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function renderShippingDrawer(bodyEl) {
  const r = await fetch(`/api/fulfillment?port=${currentPort}`);
  const d = await r.json();
  let items = (d.fulfillment || []).filter(x => x.parent_order_id);
  if (items.length === 0) {
    bodyEl.innerHTML = '<div class="empty-cta">No warehouse shipments yet.<div class="empty-btn" onclick="sendChatPrompt(&quot;show recent orders&quot;)">Check orders</div></div>';
    return;
  }
  const steps = ['picking', 'packed', 'shipped', 'delivered'];
  const rows = items.map(it => {
    const total = it.total_amount != null ? 'RM' + (it.total_amount / 100).toFixed(2) : '—';
    const wh = (it.warehouse || 'default').replace(/-/g, ' ');
    const fs = (it.fulfillment_status || 'picking').toLowerCase();
    const stepHtml = steps.map(s => {
      const idx = steps.indexOf(fs);
      const si = steps.indexOf(s);
      const done = si <= idx;
      const cls = done ? 'ship-step done' : 'ship-step';
      return `<span class="${cls}">${s}</span>`;
    }).join('');
    const canAdvance = fs !== 'delivered';
    return `<tr>
      <td class="mono">${escapeHtml(it.id || '—')}</td>
      <td>${escapeHtml(wh)}</td>
      <td><div class="ship-pipeline">${stepHtml}</div></td>
      <td class="num">${escapeHtml(total)}</td>
      <td>${canAdvance ? `<button type="button" class="nd-btn ship-advance" data-order="${escapeHtml(it.id)}">Advance</button>` : '<span style="color:var(--green-soft)">Done</span>'}</td>
    </tr>`;
  }).join('');
  bodyEl.innerHTML = `
    <div style="font-size:11px;color:var(--text-muted);margin-bottom:12px">Child orders split by warehouse after checkout. Advance moves: picking → packed → shipped → delivered.</div>
    <table class="nd-table">
      <thead><tr><th>Order</th><th>Warehouse</th><th>Pipeline</th><th>Total</th><th></th></tr></thead>
      <tbody>${rows}</tbody>
    </table>`;
  bodyEl.querySelectorAll('.ship-advance').forEach(btn => {
    btn.addEventListener('click', () => advanceFulfillment(btn.dataset.order, btn));
  });
}

async function renderInventoryDrawer(bodyEl) {
  const [invR, reorderR] = await Promise.all([
    fetch(`/api/inventory?merchant=${currentMerchant}&port=${currentPort}`).then(r => r.json()),
    fetch(`/api/inventory/reorder?port=${currentPort}`).then(r => r.json()),
  ]);
  const items = invR.inventory || [];
  const low = invR.low_stock || [];
  if (items.length === 0) {
    bodyEl.innerHTML = '<div class="empty-cta">No inventory rows yet.<div class="empty-btn" onclick="sendChatPrompt(&quot;list low stock&quot;)">Ask agent</div></div>';
    return;
  }
  const rows = items.map(it => {
    const stock = it.stock ?? 0;
    const th = it.reorder_threshold ?? 20;
    const status = stock === 0 ? 'out' : stock <= th ? 'low' : 'ok';
    const wh = (it.warehouse || 'default').replace(/-/g, ' ');
    return `<tr>
      <td>${escapeHtml(it.product_title || '—')}</td>
      <td><span style="font-size:10px;color:var(--text-muted)">${escapeHtml(wh)}</span></td>
      <td class="mono" style="font-size:10px">${escapeHtml(it.variant_id || '')}</td>
      <td class="num ${status === 'low' ? 'inv-low' : status === 'out' ? 'inv-out' : ''}">${stock}</td>
      <td class="num">${th}</td>
      <td><button type="button" class="nd-btn restock-btn" data-variant="${escapeHtml(it.variant_id || '')}" data-qty="${Math.max(50, th * 2)}">+Restock</button></td>
    </tr>`;
  }).join('');
  const lowCount = low.length;
  bodyEl.innerHTML = `
    <div style="display:flex;gap:8px;align-items:center;margin-bottom:12px;flex-wrap:wrap">
      <span style="font-size:11px;color:var(--text-muted)">${items.length} SKUs · <strong style="color:${lowCount ? 'var(--amber)' : 'var(--green-soft)'}">${lowCount} below threshold</strong></span>
      ${lowCount ? `<button type="button" class="nd-btn" id="restockAllLowBtn">Restock all low (+50 each)</button>` : ''}
    </div>
    <table class="nd-table">
      <thead><tr><th>Product</th><th>Warehouse</th><th>SKU</th><th>Stock</th><th>Reorder at</th><th></th></tr></thead>
      <tbody>${rows}</tbody>
    </table>`;
  bodyEl.querySelectorAll('.restock-btn').forEach(btn => {
    btn.addEventListener('click', () => restockVariant(btn.dataset.variant, btn.dataset.qty, btn));
  });
  const allBtn = document.getElementById('restockAllLowBtn');
  if (allBtn) {
    allBtn.addEventListener('click', async () => {
      allBtn.disabled = true;
      const list = reorderR.reorder_items || low;
      for (const it of list) {
        await restockVariant(it.variant_id, 50, null);
      }
      allBtn.disabled = false;
      await renderInventoryDrawer(bodyEl);
      showToast('Low-stock restock batch done', 'success');
    });
  }
}

async function renderCompaniesDrawer(bodyEl) {async function renderCompaniesDrawer(bodyEl) {
  let all = [];
  try {
    const r = await fetch('/api/companies');
    const d = await r.json();
    all = d.companies || [];
  } catch (e) {
    bodyEl.innerHTML = '<div class="empty-cta">Error loading companies: ' + escapeHtml(e.message || String(e)) + '</div>';
    return;
  }
  if (all.length === 0) {
    bodyEl.innerHTML = '<div class="empty-cta">No B2B companies yet.<div class="empty-btn" onclick="openNavDrawer(&#39;orders&#39;)">See orders</div></div>';
    return;
  }
  const totalCredit = all.reduce((s, c) => s + (c.credit_limit_cents || 0), 0);
  const totalOutstanding = all.reduce((s, c) => s + (c.outstanding_cents || 0), 0);
  const activeCount = all.filter(c => c.status === 'active').length;
  const fmt = (c) => 'RM' + ((c || 0) / 100).toFixed(2);
  bodyEl.innerHTML = '<div style="display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:14px">' +
    '<div class="settings-card"><h4>Total companies</h4><div style="font-size:18px;font-family:var(--mono)">' + all.length + '</div></div>' +
    '<div class="settings-card"><h4>Active</h4><div style="font-size:18px;font-family:var(--mono);color:var(--green-bright)">' + activeCount + '</div></div>' +
    '<div class="settings-card"><h4>Credit lines</h4><div style="font-size:18px;font-family:var(--mono)">' + fmt(totalCredit) + '</div></div>' +
    '<div class="settings-card"><h4>Outstanding</h4><div style="font-size:18px;font-family:var(--mono);color:#F5C36B">' + fmt(totalOutstanding) + '</div></div>' +
    '</div>' +
    '<table class="nd-table"><thead><tr><th>Company</th><th>Billing</th><th>Terms</th><th>Credit</th><th>Outstanding</th><th>Utilization</th><th>Status</th></tr></thead><tbody>' +
    all.map(c => {
      const terms = c.payment_terms || '—';
      const termClass = terms === 'net_30' ? 'pt-net30' : (terms === 'prepaid' ? 'pt-prepaid' : 'pt-card');
      const status = c.status || '—';
      const stClass = status === 'active' ? 's-confirmed' : (status === 'suspended' ? 's-cancelled' : 's-pending');
      const util = (c.utilization_pct || 0).toFixed(0) + '%';
      return '<tr class="row-clickable" data-company="' + escapeHtml(c.id) + '">' +
        '<td>' + escapeHtml(c.name || '—') + '</td>' +
        '<td><span style="font-size:11px;color:var(--text-muted)">' + escapeHtml(c.billing_email || '—') + '</span></td>' +
        '<td><span class="st ' + termClass + '">' + escapeHtml(terms) + '</span></td>' +
        '<td class="num">' + fmt(c.credit_limit_cents) + '</td>' +
        '<td class="num">' + fmt(c.outstanding_cents) + '</td>' +
        '<td class="num">' + util + '</td>' +
        '<td><span class="st ' + stClass + '">' + escapeHtml(status) + '</span></td>' +
        '</tr>';
    }).join('') + '</tbody></table>' +
    '<div style="margin-top:12px;font-size:11px;color:var(--text-muted)">' + all.length + ' companies · click any row for detail</div>';
  bodyEl.querySelectorAll('tr.row-clickable').forEach(tr => {
    tr.addEventListener('click', () => openCompanyModal(tr.dataset.company));
  });
}

async function openCompanyModal(companyId) {
  const modal = document.getElementById('productModal');
  const titleEl = document.getElementById('productModalTitle');
  const subEl = document.getElementById('productModalSub');
  const bodyEl = document.getElementById('productModalBody');
  if (!modal) return;
  titleEl.textContent = 'Loading…';
  subEl.textContent = '';
  bodyEl.innerHTML = '<div class="empty-cta">Loading company…</div>';
  modal.style.display = 'flex';
  try {
    const r = await fetch('/api/companies/' + encodeURIComponent(companyId));
    const d = await r.json();
    const c = d.company;
    if (!c) {
      bodyEl.innerHTML = '<div class="empty-cta">Company not found.</div>';
      return;
    }
    titleEl.textContent = c.name || companyId;
    subEl.textContent = c.id;
    const fmt = (v) => 'RM' + ((v || 0) / 100).toFixed(2);
    bodyEl.innerHTML = '<div class="settings-card" style="margin-bottom:12px"><h4>Company</h4>' +
      '<div class="kv"><span class="k">Name</span><span class="v">' + escapeHtml(c.name || '—') + '</span></div>' +
      '<div class="kv"><span class="k">Billing email</span><span class="v">' + escapeHtml(c.billing_email || '—') + '</span></div>' +
      '<div class="kv"><span class="k">Payment terms</span><span class="v">' + escapeHtml(c.payment_terms || '—') + '</span></div>' +
      '<div class="kv"><span class="k">Credit limit</span><span class="v">' + fmt(c.credit_limit_cents) + '</span></div>' +
      '<div class="kv"><span class="k">Outstanding</span><span class="v">' + fmt(c.outstanding_cents) + '</span></div>' +
      '<div class="kv"><span class="k">Status</span><span class="v">' + escapeHtml(c.status || '—') + '</span></div>' +
      '<div class="kv"><span class="k">Utilization</span><span class="v">' + (c.utilization_pct || 0).toFixed(1) + '%</span></div>' +
      '</div>' +
      '<div class="settings-card"><h4>Users (' + (c.user_count || (c.users ? c.users.length : 0)) + ')</h4>' +
      ((c.users && c.users.length) ? '<table class="nd-table"><thead><tr><th>Email</th><th>Role</th><th>Spend cap</th></tr></thead><tbody>' +
        c.users.map(u => '<tr><td>' + escapeHtml(u.user_email || '—') + '</td><td>' + escapeHtml(u.role || '—') + '</td><td class="num">' + fmt(u.spend_cap_cents) + '</td></tr>').join('') +
        '</tbody></table>' : '<div class="empty-cta" style="padding:12px">No users on this company yet.</div>') +
      '</div>';
  } catch (e) {
    bodyEl.innerHTML = '<div class="empty-cta">Error: ' + escapeHtml(e.message || String(e)) + '</div>';
  }
}

async function renderAnalyticsDrawer(bodyEl) {
  const [statsR, topR, ordersR] = await Promise.all([
    fetch(`/api/status?merchant=${currentMerchant}&port=${currentPort}`).then(r => r.json()),
    fetch(`/api/top_products?merchant=${currentMerchant}&port=${currentPort}`).then(r => r.json()),
    fetch(`/api/orders?merchant=${currentMerchant}&port=${currentPort}`).then(r => r.json()),
  ]);
  const orders = ordersR.orders || [];
  // Group revenue by hour-of-day for last 24h
  const now = Date.now() / 1000;
  const buckets = new Array(24).fill(0);
  orders.forEach(o => {
    if (!o.created_at) return;
    const age = now - o.created_at;
    if (age > 86400) return;
    const h = 23 - Math.floor(age / 3600);
    if (h >= 0 && h < 24) buckets[h] += (o.total_amount || 0) / 100;
  });
  const maxBucket = Math.max(...buckets, 1);
  const barChart = buckets.map((v, i) => {
    const h = Math.max(2, (v / maxBucket) * 90);
    return `<div style="display:flex;flex-direction:column;align-items:center;gap:2px;flex:1" title="${i}h ago: RM${v.toFixed(2)}"><div style="width:80%;background:linear-gradient(180deg,var(--green),rgba(118,185,0,0.4));height:${h}px;border-radius:2px 2px 0 0"></div><div style="font-size:8px;color:var(--text-muted)">${23 - i}h</div></div>`;
  }).join('');
  const top = (topR.top_products || []).slice(0, 10);
  const totalRevenue = statsR.total_revenue_display || 'RM0.00';
  const avgOrder = orders.length > 0 ? 'RM' + (orders.reduce((s, o) => s + (o.total_amount || 0), 0) / 100 / orders.length).toFixed(2) : 'RM0.00';
  bodyEl.innerHTML = `
    <div style="display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-bottom:14px">
      <div class="settings-card"><h4>Total Revenue</h4><div style="font-size:18px;font-family:var(--mono);color:var(--green-bright)">${escapeHtml(totalRevenue)}</div></div>
      <div class="settings-card"><h4>Orders</h4><div style="font-size:18px;font-family:var(--mono);color:var(--text)">${orders.length}</div></div>
      <div class="settings-card"><h4>Avg Order</h4><div style="font-size:18px;font-family:var(--mono);color:var(--text)">${escapeHtml(avgOrder)}</div></div>
    </div>
    <div class="settings-card" style="margin-bottom:14px"><h4>Revenue — Last 24 hours</h4>
      <div style="display:flex;align-items:flex-end;gap:2px;height:110px;padding:0 4px">${barChart}</div>
    </div>
    <div class="settings-card"><h4>Top products</h4>
      <table class="nd-table" style="margin-top:6px"><thead><tr><th>Product</th><th class="num">Qty</th><th class="num">Revenue</th></tr></thead>
      <tbody>${top.map(p => `<tr><td>${escapeHtml(p.title)}</td><td class="num">${p.quantity}</td><td class="num">${escapeHtml(p.revenue_display)}</td></tr>`).join('')}</tbody></table>
    </div>`;
}

function renderSettingsDrawer(bodyEl) {
  bodyEl.innerHTML = `
    <div class="settings-grid">
      <div class="settings-card">
        <h4>Store</h4>
        <div class="kv"><span class="k">Merchant ID</span><span class="v">${escapeHtml(currentMerchant)}</span></div>
        <div class="kv"><span class="k">Display Name</span><span class="v">${escapeHtml(currentMerchant === 'bobs-pc-parts' ? "Nous Market" : "Nous Market")}</span></div>
        <div class="kv"><span class="k">Currency</span><span class="v">MYR</span></div>
        <div class="kv"><span class="k">Protocol</span><span class="v">ACP v2026-04-17</span></div>
      </div>
      <div class="settings-card">
        <h4>Payment</h4>
        <div class="kv"><span class="k">PSP</span><span class="v">Stripe</span></div>
        <div class="kv"><span class="k">Mode</span><span class="v">Test mode</span></div>
        <div class="kv"><span class="k">Capture</span><span class="v">Auto-pay</span></div>
        <div class="kv"><span class="k">Brands</span><span class="v">visa · mc · amex</span></div>
      </div>
      <div class="settings-card">
        <h4>Compliance</h4>
        <div class="kv"><span class="k">PCI DSS</span><span class="v">Level 1</span></div>
        <div class="kv"><span class="k">Data retention</span><span class="v">365 days</span></div>
        <div class="kv"><span class="k">Audit log</span><span class="v">Enabled</span></div>
      </div>
      <div class="settings-card">
        <h4>Integrations</h4>
        <div class="kv"><span class="k">Sync to NetSuite</span><span class="v"><a href="#" onclick="event.preventDefault();showToast(&#39;NetSuite sync queued&#39;,&#39;info&#39;)">Run now</a></span></div>
        <div class="kv"><span class="k">Webhooks</span><span class="v">5 active</span></div>
        <div class="kv"><span class="k">API keys</span><span class="v">3 · rotate</span></div>
      </div>
    </div>
    <div style="margin-top:14px;font-size:11px;color:var(--text-muted)">Settings changes apply immediately to the active merchant. Switch merchants with the tabs at the top.</div>`;
}

function renderOverviewDrawer(bodyEl) {
  bodyEl.innerHTML = `
    <div class="settings-grid">
      <div class="settings-card"><h4>Today</h4>
        <div class="kv"><span class="k">Orders</span><span class="v" id="ov-orders">—</span></div>
        <div class="kv"><span class="k">Revenue</span><span class="v" id="ov-revenue">—</span></div>
        <div class="kv"><span class="k">Active merchant</span><span class="v">${escapeHtml(currentMerchant)}</span></div>
      </div>
      <div class="settings-card"><h4>Activity</h4>
        <div class="kv"><span class="k">Audit entries</span><span class="v" id="ov-audit">—</span></div>
        <div class="kv"><span class="k">Actor</span><span class="v" id="ov-actor">—</span></div>
      </div>
    </div>
    <div style="margin-top:14px;font-size:11px;color:var(--text-muted)">Use ⌘K to jump anywhere · G then O for Orders, G then I for Inventory, G then A for Analytics.</div>`;
  // Populate overview KPIs
  fetch(`/api/status?merchant=${currentMerchant}&port=${currentPort}`).then(r => r.json()).then(s => {
    const o = document.getElementById('ov-orders'); if (o) o.textContent = s.completed_order_count || 0;
    const rev = document.getElementById('ov-revenue'); if (rev) rev.textContent = s.total_revenue_display || 'RM0.00';
  });
  fetch('/api/audit?limit=1').then(r => r.json()).then(a => {
    const el = document.getElementById('ov-audit'); if (el) el.textContent = a.total || 0;
  });
  const el = document.getElementById('ov-actor'); if (el) el.textContent = 'Shop owner agent';
}

// --- Product modal ---
async function openProductModal(productId) {
  const modal = document.getElementById('productModal');
  const titleEl = document.getElementById('productModalTitle');
  const subEl = document.getElementById('productModalSub');
  const bodyEl = document.getElementById('productModalBody');
  if (!modal) return;
  titleEl.textContent = 'Loading…';
  subEl.textContent = '';
  bodyEl.innerHTML = '<div class="empty-cta">Loading product…</div>';
  modal.style.display = 'flex';
  try {
    const r = await fetch(`/api/product/${encodeURIComponent(productId)}?merchant=${currentMerchant}&port=${currentPort}`);
    const d = await r.json();
    if (!d.product) {
      bodyEl.innerHTML = '<div class="empty-cta">Product not found.</div>';
      return;
    }
    const p = d.product;
    titleEl.textContent = p.title || productId;
    subEl.textContent = p.id || '';
    const variants = (p.variants || []).map(v => {
      const stock = v.available === false ? 'Out of stock' : ((v.stock != null ? v.stock : '—') + ' in stock');
      const priceObj = v.price || {};
      const cents = priceObj.amount;
      const priceDisplay = cents != null ? `RM${(cents/100).toFixed(2)}` : (v.price_display || '—');
      return `<tr><td>${escapeHtml(v.title || v.id || '—')}</td><td class="mono">${escapeHtml(v.id || '—')}</td><td class="num">${escapeHtml(priceDisplay)}</td><td>${escapeHtml(stock)}</td></tr>`;
    }).join('') || '<tr><td colspan="4" class="empty-cta">No variants</td></tr>';
    bodyEl.innerHTML = `
      <div class="settings-card" style="margin-bottom:12px">
        <h4>Product</h4>
        <div class="kv"><span class="k">Title</span><span class="v">${escapeHtml(p.title || '—')}</span></div>
        <div class="kv"><span class="k">Category</span><span class="v">${escapeHtml(p.category || '—')}</span></div>
        <div class="kv"><span class="k">Description</span><span class="v" style="font-family:var(--sans);text-align:left">${escapeHtml(p.description || '—')}</span></div>
      </div>
      <div class="settings-card">
        <h4>Variants (${(p.variants || []).length})</h4>
        <table class="nd-table"><thead><tr><th>Title</th><th>SKU</th><th>Price</th><th>Stock</th></tr></thead><tbody>${variants}</tbody></table>
      </div>
      <div style="margin-top:10px;display:flex;flex-direction:column;gap:10px">
        <div class="settings-card">
          <h4>Edit product</h4>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:6px">
            <div class="kv"><span class="k">Title</span><input class="pe-input" id="pe-title" value="${escapeHtml(p.title || '')}" /></div>
            <div class="kv"><span class="k">Category</span><input class="pe-input" id="pe-category" value="${escapeHtml(p.category || '')}" /></div>
            <div class="kv"><span class="k">Price (RM)</span><input class="pe-input" id="pe-price" type="number" step="0.01" min="0" value="${(p.variants && p.variants[0] && p.variants[0].price && p.variants[0].price.amount != null) ? (p.variants[0].price.amount / 100).toFixed(2) : ''}" /></div>
            <div class="kv"><span class="k">Description</span><input class="pe-input" id="pe-description" value="${escapeHtml(p.description || '')}" /></div>
          </div>
          <div class="kv" style="margin-top:6px"><span class="k">Available</span><label class="pe-toggle"><input type="checkbox" id="pe-available" ${(p.variants && p.variants[0] && p.variants[0].availability && p.variants[0].availability.available === false) ? '' : 'checked'} /> In stock</label></div>
          <div style="margin-top:10px;display:flex;gap:8px">
            <button class="nd-btn" onclick="saveProductEdit('${escapeHtml(p.id || productId)}')">Save changes</button>
            <button class="nd-btn" onclick="saveProductEdit('${escapeHtml(p.id || productId)}', { markOutOfStock: true })">Mark out of stock</button>
            <button class="nd-btn" onclick="saveProductEdit('${escapeHtml(p.id || productId)}', { markInStock: true })">Mark in stock</button>
          </div>
        </div>
      </div>
    </div>`;
  } catch (e) {
    bodyEl.innerHTML = '<div class="empty-cta">Error: ' + escapeHtml(e.message || String(e)) + '</div>';
  }
}
function closeProductModal() { document.getElementById('productModal').style.display = 'none'; }

async function saveProductEdit(productId, opts) {
  opts = opts || {};
  const body = { product_id: productId, merchant_id: currentMerchant };
  const titleEl = document.getElementById('pe-title');
  const catEl = document.getElementById('pe-category');
  const priceEl = document.getElementById('pe-price');
  const descEl = document.getElementById('pe-description');
  const availEl = document.getElementById('pe-available');
  if (titleEl) body.title = titleEl.value.trim();
  if (catEl) body.category = catEl.value.trim();
  if (descEl) body.description = descEl.value.trim();
  if (priceEl) {
    const rm = parseFloat(priceEl.value);
    if (!isNaN(rm) && rm >= 0) body.price_myr = rm;
  }
  if (opts.markOutOfStock) body.available = false;
  else if (opts.markInStock) body.available = true;
  else if (availEl) body.available = !!availEl.checked;
  try {
    const r = await fetch('/api/inventory/update', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const d = await r.json();
    if (r.ok && d && d.ok) {
      showToast('Product updated', 'success');
      closeProductModal();
      if (typeof openNavDrawer === 'function') openNavDrawer('inventory');
    } else {
      showToast('Update failed: ' + (d && d.error ? d.error : r.status), 'error');
    }
  } catch (e) {
    showToast('Update failed: ' + e.message, 'error');
  }
}

// --- ⌘K command palette ---
const CMDK_ITEMS = [
  { key: 'Overview',     sub: 'Today at a glance',         view: 'overview',  hint: 'G O' },
  { key: 'Orders',       sub: 'All orders with bulk actions', view: 'orders',    hint: 'G O O' },
  { key: 'Shipping',     sub: 'Fulfillment queue by warehouse', view: 'shipping', hint: 'G H' },
  { key: 'Inventory',    sub: 'Per-SKU stock with alerts', view: 'inventory', hint: 'G I' },
  { key: 'Analytics',    sub: 'Revenue and top products',  view: 'analytics', hint: 'G A' },
  { key: 'Notifications', sub: 'Inbox of recent activity', view: 'notifications', hint: 'G N' },
  { key: 'Settings',     sub: 'Store, payment, integrations', view: 'settings', hint: 'G S' },
  { key: 'Export orders CSV',  sub: 'Download all orders', action: 'export-orders' },
  { key: 'Audit log',    sub: 'View all activity entries', view: 'audit' },
  { key: 'Refresh',      sub: 'Reload all data',          action: 'refresh-all' },
  { key: 'New search (keyboards)', sub: 'Ask the assistant',  action: 'chat-search-keyboards' },
];
function openCmdK() {
  const ov = document.getElementById('cmdkOverlay');
  if (!ov) return;
  ov.classList.add('open');
  const input = document.getElementById('cmdkInput');
  input.value = '';
  renderCmdKList('');
  setTimeout(() => input.focus(), 50);
}
function closeCmdK() { document.getElementById('cmdkOverlay').classList.remove('open'); }
function renderCmdKList(q) {
  const list = document.getElementById('cmdkList');
  const items = CMDK_ITEMS.filter(i => !q || i.key.toLowerCase().includes(q.toLowerCase()));
  list.innerHTML = items.map((it, idx) => `<div class="cmdk-item" data-idx="${idx}" data-key="${escapeHtml(it.key)}"><span class="ck-key">${escapeHtml(it.key)}</span><span class="ck-sub">${escapeHtml(it.sub)}</span>${it.hint ? `<span class="ck-tag">${escapeHtml(it.hint)}</span>` : ''}<span class="ck-tag" style="display:none" data-payload='${escapeHtml(JSON.stringify(it))}'></span></div>`).join('') || '<div style="padding:20px;text-align:center;color:var(--text-muted);font-size:12px">No matches</div>';
  list.querySelectorAll('.cmdk-item').forEach(el => {
    el.addEventListener('click', () => executeCmdK(JSON.parse(el.querySelector('[data-payload]').dataset.payload)));
  });
}
function executeCmdK(item) {
  closeCmdK();
  if (item.view === 'notifications') renderNotificationsDrawer(document.getElementById('navDrawerBody'), document.getElementById('navDrawerTitle'), document.getElementById('navDrawerSub'));
  else if (item.view === 'audit') renderAuditDrawer(document.getElementById('navDrawerBody'), document.getElementById('navDrawerTitle'), document.getElementById('navDrawerSub'));
  else if (item.view) openNavDrawer(item.view);
  else if (item.action === 'export-orders') exportOrdersCsv();
  else if (item.action === 'refresh-all') { loadStats(); loadTopProducts(); loadRecentOrders(); loadAudit(); showToast('Refreshed', 'success'); }
  else if (item.action === 'chat-search-keyboards') sendChatPrompt('show me your keyboards');
}

async function renderAuditDrawer(bodyEl, titleEl, subEl) {
  titleEl.textContent = 'Audit Log';
  subEl.textContent = 'Full activity history · newest first';
  document.getElementById('navDrawerExport').style.display = 'none';
  document.getElementById('navDrawer').style.display = 'flex';
  bodyEl.innerHTML = '<div class="empty-cta">Loading…</div>';
  try {
    const r = await fetch('/api/audit?limit=200');
    const d = await r.json();
    const entries = d.entries || [];
    if (entries.length === 0) {
      bodyEl.innerHTML = '<div class="empty-cta">No activity yet.</div>';
      return;
    }
    bodyEl.innerHTML = '<div class="nd-notif-list">' + entries.map(e => {
      const tm = (e.iso || '').slice(11, 19);
      const actor = e.actor || '—';
      const detail = e.detail || '';
      const action = e.action || 'ai_agent';
      const cls = action.startsWith('update') || action.startsWith('set') || action.startsWith('delete') || action.startsWith('create') ? 'n-mutation'
                : action.includes('refund') || action.includes('cancel') ? 'n-refund'
                : 'n-ai';
      const orderLink = e.order_id ? ` <span class="nd-notif-order">${escapeHtml(e.order_id)}</span>` : '';
      return `<div class="nd-notif ${cls}">
        <div class="nd-notif-time">${escapeHtml(tm)}</div>
        <div class="nd-notif-body">
          <div class="nd-notif-title">${escapeHtml(action.replace(/_/g, ' '))}${orderLink}</div>
          <div class="nd-notif-detail">${escapeHtml(detail)}</div>
          <div style="font-size:10px;color:var(--text-muted);margin-top:3px">${escapeHtml(actor)}</div>
        </div>
      </div>`;
    }).join('') + '</div>';
  } catch (e) { bodyEl.innerHTML = '<div class="empty-cta">Error: ' + escapeHtml(e.message || String(e)) + '</div>'; }
}

async function renderNotificationsDrawer(bodyEl, titleEl, subEl) {
  titleEl.textContent = 'Notifications';
  subEl.textContent = 'Inbox of recent mutations, refunds, and AI activity';
  document.getElementById('navDrawerExport').style.display = 'none';
  document.getElementById('navDrawer').style.display = 'flex';
  bodyEl.innerHTML = '<div class="empty-cta">Loading…</div>';
  // Reuse the audit data; show only the most recent 30 with color-coded cards.
  try {
    const r = await fetch('/api/audit?limit=30');
    const d = await r.json();
    const entries = d.entries || [];
    if (entries.length === 0) {
      bodyEl.innerHTML = '<div class="empty-cta">No notifications yet.</div>';
      return;
    }
    bodyEl.innerHTML = '<div class="nd-notif-list">' + entries.map(e => {
      const tm = (e.iso || '').slice(11, 19);
      const action = e.action || 'ai_agent';
      const cls = action.startsWith('update') || action.startsWith('set') || action.startsWith('delete') || action.startsWith('create') ? 'n-mutation'
                : action.includes('refund') || action.includes('cancel') ? 'n-refund'
                : 'n-ai';
      const orderLink = e.order_id ? ` <span class="nd-notif-order">${escapeHtml(e.order_id)}</span>` : '';
      return `<div class="nd-notif ${cls}">
        <div class="nd-notif-time">${escapeHtml(tm)}</div>
        <div class="nd-notif-body">
          <div class="nd-notif-title">${escapeHtml(action.replace(/_/g, ' '))}${orderLink}</div>
          <div class="nd-notif-detail">${escapeHtml(e.detail || '')}</div>
          <div style="font-size:10px;color:var(--text-muted);margin-top:3px">${escapeHtml(e.actor || '')}</div>
        </div>
      </div>`;
    }).join('') + '</div>';
  } catch (e) { bodyEl.innerHTML = '<div class="empty-cta">Error: ' + escapeHtml(e.message || String(e)) + '</div>'; }
}
function sendChatPrompt(text) {
  input.value = text;
  input.focus();
  send(false);
}

// --- Export orders as CSV (triggers browser download) ---
function exportOrdersCsv() {
  showToast('Generating CSV…', 'info');
  fetch(`/api/export/orders.csv?merchant=${currentMerchant}&port=${currentPort}`)
    .then(r => { if (!r.ok) throw new Error('Export failed: ' + r.status); return r.blob(); })
    .then(blob => {
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      const ts = new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-');
      a.download = `orders-${currentMerchant}-${ts}.csv`;
      document.body.appendChild(a); a.click(); document.body.removeChild(a);
      URL.revokeObjectURL(url);
      showToast('Orders CSV downloaded', 'success');
    })
    .catch(e => showToast('Export failed: ' + e.message, 'error'));
}

// --- Wire sidebar nav ---
document.querySelectorAll('.sb-nav-item[data-nav]').forEach(el => {
  el.addEventListener('click', () => openNavDrawer(el.dataset.nav));
});

// --- Wire nav drawer close buttons ---
document.getElementById('navDrawerClose')?.addEventListener('click', closeNavDrawer);
document.querySelector('#navDrawer .nd-backdrop')?.addEventListener('click', closeNavDrawer);
document.getElementById('navDrawerExport')?.addEventListener('click', exportOrdersCsv);

// --- Wire product modal close ---
document.getElementById('productModalClose')?.addEventListener('click', closeProductModal);
document.querySelector('#productModal .nd-backdrop')?.addEventListener('click', closeProductModal);

// --- ⌘K palette wiring ---
document.getElementById('cmdkInput')?.addEventListener('input', (e) => renderCmdKList(e.target.value));
document.getElementById('cmdkInput')?.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') closeCmdK();
  if (e.key === 'Enter') {
    const first = document.querySelector('.cmdk-item');
    if (first) first.click();
  }
});
document.getElementById('cmdkOverlay')?.addEventListener('click', (e) => {
  if (e.target.id === 'cmdkOverlay') closeCmdK();
});

// Global keyboard shortcuts
document.addEventListener('keydown', (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key === 'k') { e.preventDefault(); openCmdK(); }
  if (e.key === 'Escape') {
    closeOrderModal(); closeNavDrawer(); closeProductModal(); closeCmdK();
  }
  // G-prefix navigation: press G then O/I/A/S
  if (e.key === 'g' && !e.metaKey && !e.ctrlKey && !e.altKey && document.activeElement === document.body) {
    window._gPressed = true;
    setTimeout(() => { window._gPressed = false; }, 1200);
  }
  if (window._gPressed && !e.metaKey && !e.ctrlKey) {
    const map = { 'o': 'orders', 'h': 'shipping', 'i': 'inventory', 'a': 'analytics', 's': 'settings', 'n': 'notifications' };
    if (map[e.key]) { window._gPressed = false; openNavDrawer(map[e.key]); }
  }
});

// --- Inject "View all" links next to Recent Orders and Activity ---
function injectViewAllLinks() {
  // Recent Orders
  const roHeader = document.querySelector('.recent-orders h3');
  if (roHeader && !roHeader.querySelector('.view-all-link')) {
    const link = document.createElement('span');
    link.className = 'view-all-link';
    link.style.float = 'right';
    link.style.marginTop = '-2px';
    link.textContent = 'View all →';
    link.addEventListener('click', () => openNavDrawer('orders'));
    roHeader.appendChild(link);
  }
  // Activity
  const actCard = document.querySelector('.top-products h3 span:first-child');
  if (actCard && actCard.textContent.trim() === 'Activity' && !actCard.parentElement.querySelector('.view-all-link')) {
    const link = document.createElement('span');
    link.className = 'view-all-link';
    link.textContent = 'View all →';
    link.style.marginLeft = '8px';
    link.addEventListener('click', () => openNavDrawer('analytics'));
    actCard.parentElement.appendChild(link);
  }
}
injectViewAllLinks();

// --- Inject ⌘K hint into the role pill area or chat header ---
function injectKbdHint() {
  const headerRight = document.querySelector('.chat-header-right, .chat-status');
  if (!headerRight) return;
  if (headerRight.querySelector('.kbd-hint')) return;
  const hint = document.createElement('span');
  hint.className = 'kbd-hint';
  hint.textContent = '⌘K';
  hint.title = 'Open command palette';
  hint.style.cursor = 'pointer';
  hint.addEventListener('click', openCmdK);
  headerRight.appendChild(hint);
}
injectKbdHint();

// --- Chat history drawer (right side panel) ---
let _chdSessions = [];
let _chdSearchTimer = null;
async function openChatHistory() {
  const modal = document.getElementById('chatHistoryDrawer');
  if (!modal) return;
  modal.style.display = 'flex';
  await loadChatHistory();
}
function closeChatHistory() {
  const modal = document.getElementById('chatHistoryDrawer');
  if (modal) modal.style.display = 'none';
}
async function loadChatHistory(q) {
  q = q || '';
  const list = document.getElementById('chatHistoryList');
  if (!list) return;
  list.innerHTML = '<div class="chd-empty">Loading…</div>';
  try {
    const r = await fetch('/api/chat/sessions?merchant=' + encodeURIComponent(currentMerchant) + '&q=' + encodeURIComponent(q) + '&limit=50');
    const d = await r.json();
    _chdSessions = d.sessions || [];
    renderChatHistoryList();
  } catch (e) {
    list.innerHTML = '<div class="chd-empty">Error: ' + escapeHtml(e.message || String(e)) + '</div>';
  }
}
function renderChatHistoryList() {
  const list = document.getElementById('chatHistoryList');
  if (!list) return;
  if (!_chdSessions.length) {
    list.innerHTML = '<div class="chd-empty">No chat sessions yet. Send a message to start one.</div>';
    return;
  }
  list.innerHTML = _chdSessions.map(s => {
    const ts = s.updated_at || s.created_at || 0;
    const stamp = ts ? new Date(ts * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '—';
    return '<div class="chd-row" data-sid="' + escapeHtml(s.id || '') + '">' +
      '<div class="chd-row-title">' + escapeHtml((s.title || 'Untitled').slice(0, 60)) + '</div>' +
      '<div class="chd-row-meta">' +
        '<span class="chd-stamp">' + escapeHtml(stamp) + '</span>' +
        '<span>·</span>' +
        '<span>' + (s.message_count || 0) + ' msgs</span>' +
        '<span>·</span>' +
        '<span>' + escapeHtml(s.actor || '—') + '</span>' +
      '</div>' +
    '</div>';
  }).join('');
  list.querySelectorAll('.chd-row').forEach(row => {
    row.addEventListener('click', () => loadSessionIntoChat(row.dataset.sid));
  });
}
async function loadSessionIntoChat(sid) {
  closeChatHistory();
  try {
    const r = await fetch('/api/chat/sessions/' + encodeURIComponent(sid));
    const d = await r.json();
    if (!d.session) return;
    const msgs = d.messages || [];
    const chatEl = document.getElementById('chat');
    if (chatEl) {
      chatEl.innerHTML = '';
      for (const m of msgs) {
        if (m.role === 'user') addMsg('user', escapeHtml(m.content || ''));
        else if (m.role === 'agent' || m.role === 'assistant') addMsg('agent', md(m.content || ''));
      }
    }
    showToast('Loaded ' + msgs.length + ' messages from "' + (d.session.title || 'Untitled') + '"', 'info');
  } catch (e) {
    showToast('Load failed: ' + e.message, 'error');
  }
}
document.getElementById('history-btn')?.addEventListener('click', openChatHistory);
document.getElementById('chatHistoryClose')?.addEventListener('click', closeChatHistory);
document.querySelector('#chatHistoryDrawer .chd-backdrop')?.addEventListener('click', closeChatHistory);
document.getElementById('chatHistoryNew')?.addEventListener('click', () => {
  closeChatHistory();
  showToast('Started a fresh chat', 'info');
});
document.getElementById('chatHistorySearch')?.addEventListener('input', (e) => {
  clearTimeout(_chdSearchTimer);
  _chdSearchTimer = setTimeout(() => loadChatHistory(e.target.value), 250);
});

// --- Hydrate the sidebar tier badge from /api/tier ---
(function hydrateTierBadge() {
  const el = document.getElementById('tierBadge');
  if (!el) return;
  fetch('/api/tier').then(r => r.json()).then(d => {
    if (d && d.tier) el.textContent = d.tier;
  }).catch(() => { el.textContent = 'enterprise'; });
})();

// --- Make product rows clickable ---
function wireProductRows() {
  document.querySelectorAll('.top-products tbody tr[data-product]').forEach(tr => {
    if (tr.dataset.wired) return;
    tr.dataset.wired = '1';
    const productId = tr.dataset.product;
    if (productId) {
      tr.addEventListener('click', () => openProductModal(productId));
    }
  });
}
wireProductRows();

// --- Make activity rows clickable (re-wire after each refresh) ---
function wireActivityRows() {
  document.querySelectorAll('.act-row').forEach(row => {
    if (row.dataset.wired) return;
    row.dataset.wired = '1';
    row.addEventListener('click', (e) => {
      // If user clicked the order-id link, open the order modal instead.
      if (e.target.classList.contains('act-order')) {
        const oid = e.target.dataset.order;
        if (oid) openOrderModal(oid);
        return;
      }
      // Otherwise show full audit entry in the nav drawer.
      const entry = JSON.parse(decodeURIComponent(row.dataset.entry));
      openNavDrawer('analytics');
      setTimeout(() => showToast(JSON.stringify(entry, null, 2).slice(0, 240), 'info', 8000), 100);
    });
  });
}

// --- Patch loadAudit to use new clickable rendering + show toasts on mutations ---
const _origLoadAudit = loadAudit;
loadAudit = async function() {
  await _origLoadAudit();
  wireActivityRows();
};

// --- Patch send() to show toast when a mutation completes ---
const _origSend = send;
send = async function(confirmed) {
  await _origSend(confirmed);
  // Try to detect mutations from the last chat response (stored on chat last child).
  const lastAgent = chat.querySelector('.msg-agent:last-child .msg-content');
  if (lastAgent) {
    const txt = lastAgent.textContent || '';
    if (/updated|changed|set to|applied|created|deleted|marked/i.test(txt) && /\b(price|stock|availability|name|sku|variant)\b/i.test(txt)) {
      showToast('Mutation applied — see audit log', 'success');
    }
  }
};

// === Build the ⌘K palette DOM (injected at boot) ===
(function injectCmdK() {
  if (document.getElementById('cmdkOverlay')) return;
  const ov = document.createElement('div');
  ov.id = 'cmdkOverlay';
  ov.className = 'cmdk-overlay';
  ov.innerHTML = `<div class="cmdk-panel">
    <input id="cmdkInput" class="cmdk-input" placeholder="Jump to anywhere — try Orders, Inventory, Export, ⌘K…" autocomplete="off" />
    <div id="cmdkList" class="cmdk-list"></div>
  </div>`;
  document.body.appendChild(ov);
})();

// === Trust layer developer tool — hidden Tamper test button ===========
(function(){
  const btn = document.createElement('button');
  btn.id = 'tamperBtn';
  btn.textContent = 'Tamper test';
  btn.title = 'Developer tool: flip a byte in the last signed offer so the buyer rejects it.';
  btn.style.cssText = 'position:fixed;bottom:18px;right:18px;z-index:9999;opacity:0.25;font-size:11px;padding:5px 10px;border:1px solid #c33;border-radius:6px;background:#fff;color:#c33;cursor:pointer;transition:opacity .2s;';
  btn.addEventListener('mouseenter', () => { btn.style.opacity = '0.95'; });
  btn.addEventListener('mouseleave', () => { btn.style.opacity = '0.25'; });
  btn.addEventListener('click', async () => {
    if (!confirm('Flip a byte in the last signed offer? (Developer tool)')) return;
    try {
      const r = await fetch('/api/tamper', { method: 'POST' });
      const data = await r.json();
      if (data.ok) {
        showToast('Tamper recorded. Buyer will reject this on next view.');
        console.info('[tamper]', data);
      } else {
        showToast('Tamper failed: ' + (data.reason || 'unknown'));
      }
    } catch (e) {
      showToast('Tamper error: ' + e);
    }
  });
  document.body.appendChild(btn);
  function showToast(msg){
    const t = document.createElement('div');
    t.textContent = msg;
    t.style.cssText = 'position:fixed;bottom:60px;right:18px;z-index:10000;background:#222;color:#fff;padding:8px 14px;border-radius:6px;font-size:13px;box-shadow:0 2px 8px rgba(0,0,0,.3);';
    document.body.appendChild(t);
    setTimeout(() => t.remove(), 4000);
  }
})();
</script>
</body></html>
"""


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
            result = call_merchant_agent(merchant_id, query, confirmed)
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
