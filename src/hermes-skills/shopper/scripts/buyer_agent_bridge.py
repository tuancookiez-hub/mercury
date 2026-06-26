#!/usr/bin/env python3
"""
Hermes Buyer Agent Bridge — LLM-driven

Runs inside the NemoClaw buyer sandbox (nous-hackathon-hermes) and executes
cross-merchant ACP purchases as a single JSON-in/JSON-out command. The
orchestration is done by the Hermes LLM (via the NemoClaw inference proxy
at https://inference.local/v1) which decides which ACP tools to call
(discover / search / compare / policy / buy / audit) and how to respond
to the user in natural language.

Usage from inside the buyer sandbox:
    python3 buyer_agent_bridge.py '{"query": "show me whats in alice's office supplies"}'
    python3 buyer_agent_bridge.py '{"query": "Buy 2 gel pen sets from Alice"}'
    python3 buyer_agent_bridge.py '{"query": "Buy a mouse from Bob", "confirmed": true}'

Returns JSON with the full trace + the LLM's natural-language message.
"""

import argparse
import json
import os
import re
import ssl
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

# ------------------------------------------------------------------
# SSRF allowlist: only callback to known merchant/registry/proxy hosts+ports.
# The merchant ACP servers live inside the Docker sandbox at 172.18.0.3.
# ------------------------------------------------------------------
ALLOWED_MERCHANT_HOSTS = {
    "172.18.0.2",            # merchant sandbox (registry + Bob + Alice)
    "172.18.0.3",            # merchant sandbox (alternate IP)
    "127.0.0.1",             # loopback (sandbox-internal)
    "host.docker.internal",  # docker host bridge
    "inference.local",       # NemoClaw LLM endpoint
    "10.200.0.1",            # OpenShell L7 proxy
}
ALLOWED_MERCHANT_PORTS = {
    8090,  # registry
    8081,  # Nous Market (default merchant)
    3128,  # LLM proxy
}

# ------------------------------------------------------------------
# Environment defaults for sandbox
# ------------------------------------------------------------------
# Inside the buyer sandbox, reach the merchant sandbox directly via its
# Docker network IP (172.18.0.3). The merchant sandbox runs registry + Bob
# bound only to that IP, so nothing is exposed on the host.
os.environ.setdefault("REGISTRY_HOST", "172.18.0.3")
os.environ.setdefault("REGISTRY_PORT", "8090")
os.environ.setdefault("ACP_HOST", "172.18.0.3")
os.environ.setdefault("ACP_PORT", "8081")

# ------------------------------------------------------------------
# LLM client (OpenAI-compatible via OpenShell proxy)
# ------------------------------------------------------------------
# NemoClaw wires these env vars into the buyer sandbox. The LLM endpoint
# is only reachable through the OpenShell L7 proxy at 10.200.0.1:3128
# (which uses a self-signed cert, so we disable verification).
LLM_BASE_URL = os.environ.get("NEMOCLAW_INFERENCE_BASE_URL", "https://inference.local/v1")
LLM_API_KEY = os.environ.get("NEMOCLAW_PROVIDER_KEY", "inference")
LLM_MODEL = os.environ.get("NEMOCLAW_MODEL", "nvidia/nemotron-3-super-120b-a12b")
PROXY_URL = "http://10.200.0.1:3128"

# If a token file exists at /tmp/nous_token.txt, read it as the API key.
# This allows the buyer dashboard to inject a fresh Nous OAuth token
# without needing to modify the container's environment.
_TOKEN_FILE = os.environ.get("NEMOCLAW_TOKEN_FILE", "/tmp/nous_token.txt")
if os.path.isfile(_TOKEN_FILE):
    try:
        with open(_TOKEN_FILE) as _f:
            _token = _f.read().strip()
        if _token:
            LLM_API_KEY = _token
            # When using a Nous token, route directly to the public Nous API
            # (not through the OpenShell proxy).
            LLM_BASE_URL = "https://inference-api.nousresearch.com/v1"
            LLM_MODEL = "nvidia/nemotron-3-super-120b-a12b"
    except Exception:
        pass


def _llm_chat(messages, tools=None, max_tokens=800, temperature=0.2):
    """Call the Hermes LLM via the OpenShell proxy. Returns parsed JSON."""
    body = {
        "model": LLM_MODEL,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "reasoning": {"enabled": False},
    }
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"

    ctx = ssl._create_unverified_context()
    # Use direct connection if base URL is public, proxy for internal inference.local
    if "inference.local" in LLM_BASE_URL or "10.200.0" in LLM_BASE_URL:
        proxy_handler = urllib.request.ProxyHandler({
            "https": PROXY_URL,
            "http": PROXY_URL,
        })
        opener = urllib.request.build_opener(
            proxy_handler,
            urllib.request.HTTPSHandler(context=ctx),
        )
    else:
        # Direct connection to public API (e.g. Nous Research)
        opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=ctx),
        )

    req = urllib.request.Request(
        LLM_BASE_URL.rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {LLM_API_KEY}",
        },
        method="POST",
    )
    try:
        with opener.open(req, timeout=60) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:
        return {"error": "llm_call_failed", "detail": str(e)[:500]}


# ------------------------------------------------------------------
# ACP tool implementations (deterministic, called by the LLM)
# ------------------------------------------------------------------
def _run_script(script_name, *args, env=None):
    """Run a shopper script and return its JSON output."""
    script_dir = Path(__file__).resolve().parent
    script = script_dir / script_name
    cmd = [sys.executable, str(script)] + list(args)
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, env=merged_env, timeout=60, check=True
        )
        return json.loads(result.stdout)
    except subprocess.CalledProcessError as e:
        for stream in (e.stdout, e.stderr):
            if stream:
                try:
                    return json.loads(stream)
                except Exception:
                    pass
        return {"error": "script_failed", "script": script_name, "detail": e.stderr or e.stdout}
    except json.JSONDecodeError as e:
        return {"error": "json_parse_failed", "script": script_name, "detail": str(e)}
    except Exception as e:
        return {"error": "unexpected", "script": script_name, "detail": str(e)}


def tool_discover_merchants():
    """List all ACP merchants currently reachable via the registry."""
    return _run_script("discover_merchants.py")


def tool_list_merchant_catalog(merchant_id):
    """Pull the full product feed from one merchant (or all if not specified)."""
    discovery = tool_discover_merchants()
    merchants = discovery.get("merchants", [])
    if merchant_id:
        merchants = [m for m in merchants if m.get("id") == merchant_id]
        if not merchants:
            return {"error": "merchant_not_found", "merchant_id": merchant_id}

    catalogs = []
    for m in merchants:
        # SSRF guard: only callback to known merchant/registry/proxy hosts+ports.
        # `acp_url` comes from the registry response, so an attacker controlling
        # the registry could try to pivot to internal services.
        try:
            _parsed = urllib.parse.urlparse(m.get("acp_url", ""))
            _host = (_parsed.hostname or "").lower()
            _port = _parsed.port
            if _port is None:
                # Default ports by scheme.
                _port = 443 if _parsed.scheme == "https" else 80
            if _host not in ALLOWED_MERCHANT_HOSTS or _port not in ALLOWED_MERCHANT_PORTS:
                catalogs.append({
                    "merchant_id": m.get("id"),
                    "error": "ssrf_blocked",
                    "host": _host,
                    "port": _port,
                })
                continue
        except Exception as _ssrf_err:
            catalogs.append({
                "merchant_id": m.get("id"),
                "error": "ssrf_blocked",
                "detail": str(_ssrf_err)[:200],
            })
            continue
        try:
            with urllib.request.urlopen(f"{m['acp_url']}/acp/feed/products", timeout=10) as r:
                feed = json.loads(r.read())
            catalogs.append({
                "merchant_id": m.get("id"),
                "merchant_name": m.get("name"),
                "products": [
                    {
                        "product_id": p.get("id"),
                        "title": p.get("title"),
                        "category": p.get("category"),
                        "description": p.get("description"),
                        "variants": [
                            {
                                "variant_id": v.get("id"),
                                "title": v.get("title"),
                                "price_myr_cents": v.get("price", {}).get("amount"),
                                "price_display": f"RM{v.get('price', {}).get('amount', 0) / 100:.2f}",
                                "available": v.get("availability", {}).get("available", True),
                            }
                            for v in p.get("variants", [])
                        ],
                    }
                    for p in feed.get("products", [])
                ],
            })
        except Exception as e:
            catalogs.append({"merchant_id": m.get("id"), "error": str(e)[:200]})
    return {"catalogs": catalogs}


def tool_search_products(query, budget_myr_cents=None, category=None):
    """Search products across all merchants, optionally filtered by budget/category."""
    args = ["--query", query]
    if budget_myr_cents:
        args.extend(["--budget", str(budget_myr_cents)])
    return _run_script("compare_products.py", *args)


def tool_check_policy(mode, amount_myr_cents):
    """Validate a purchase amount against the budget policy."""
    return _run_script("check_policy.py", "--mode", mode, "--amount", str(amount_myr_cents))


def tool_buy(product_id, variant_id, quantity, merchant_id):
    """Execute a purchase with auto-pay (AI-to-AI mode). Returns order + Stripe PI."""
    return _run_script(
        "buy_product.py",
        "--product-id", product_id,
        "--variant-id", variant_id,
        "--quantity", str(quantity),
        "--merchant", merchant_id,
        "--auto-pay",
    )


def tool_get_audit(order_id, merchant_id, mode, query):
    """Generate the audit report for a completed order."""
    audit_dir = os.environ.get("AUDIT_OUTPUT_DIR", "/tmp")
    os.makedirs(audit_dir, exist_ok=True)
    return _run_script(
        "get_audit.py",
        "--order-id", order_id,
        "--merchant", merchant_id,
        "--mode", mode,
        "--query", query,
        env={"AUDIT_OUTPUT_DIR": audit_dir},
    )


# ------------------------------------------------------------------
# Tool schema (OpenAI function-calling format)
# ------------------------------------------------------------------
TOOL_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "discover_merchants",
            "description": "List all ACP merchants currently reachable via the registry. Use this to find out who sells what before searching products.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_merchant_catalog",
            "description": "Get the full product catalog from a merchant. Use this when the user asks 'what does X have' or 'show me everything from X'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "merchant_id": {
                        "type": "string",
                        "description": "Merchant ID like 'bobs-pc-parts'. Leave empty to list all merchants.",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_products",
            "description": "Search for products across all merchants by name/category. Use this when the user wants to find or buy a specific type of product.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search term like 'keyboard', 'mouse', 'pen'"},
                    "budget_myr_cents": {"type": "integer", "description": "Max price in MYR cents (e.g. 20000 = RM200)"},
                    "category": {"type": "string", "description": "Optional category filter"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_policy",
            "description": "Check if a purchase amount is allowed under the budget policy (consumer/enterprise mode).",
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "enum": ["consumer", "enterprise"]},
                    "amount_myr_cents": {"type": "integer"},
                },
                "required": ["mode", "amount_myr_cents"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "buy",
            "description": "Execute a purchase with auto-pay. Only call this AFTER the user has confirmed and policy has approved.",
            "parameters": {
                "type": "object",
                "properties": {
                    "product_id": {"type": "string"},
                    "variant_id": {"type": "string"},
                    "quantity": {"type": "integer", "default": 1},
                    "merchant_id": {"type": "string"},
                },
                "required": ["product_id", "variant_id", "merchant_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_audit",
            "description": "Generate an audit report for a completed order.",
            "parameters": {
                "type": "object",
                "properties": {
                    "order_id": {"type": "string"},
                    "merchant_id": {"type": "string"},
                    "mode": {"type": "string"},
                    "query": {"type": "string"},
                },
                "required": ["order_id", "merchant_id", "mode", "query"],
            },
        },
    },
]


def _require_arg(args, name, tool_name):
    """Return (value, None) if the required arg is present and non-empty,
    else (None, error_dict)."""
    v = args.get(name, "")
    if v == "" or v is None:
        return None, {"error": "missing_arg", "arg": name, "tool": tool_name}
    return v, None


def _execute_tool(name, args):
    """Dispatch a tool call to the right implementation."""
    try:
        if name == "discover_merchants":
            return tool_discover_merchants()
        if name == "list_merchant_catalog":
            return tool_list_merchant_catalog(args.get("merchant_id", ""))
        if name == "search_products":
            query, err = _require_arg(args, "query", name)
            if err:
                return err
            return tool_search_products(
                query=query,
                budget_myr_cents=args.get("budget_myr_cents"),
                category=args.get("category"),
            )
        if name == "check_policy":
            mode, err = _require_arg(args, "mode", name)
            if err:
                return err
            amount, err = _require_arg(args, "amount_myr_cents", name)
            if err:
                return err
            return tool_check_policy(mode, amount)
        if name == "buy":
            product_id, err = _require_arg(args, "product_id", name)
            if err:
                return err
            variant_id, err = _require_arg(args, "variant_id", name)
            if err:
                return err
            merchant_id, err = _require_arg(args, "merchant_id", name)
            if err:
                return err
            result = tool_buy(
                product_id=product_id,
                variant_id=variant_id,
                quantity=args.get("quantity", 1),
                merchant_id=merchant_id,
            )
            # Promote order_id so the dashboard doesn't need to scrape the trace.
            if isinstance(result, dict) and result.get("order_id"):
                result["order_id"] = result["order_id"]
            return result
        if name == "get_audit":
            order_id, err = _require_arg(args, "order_id", name)
            if err:
                return err
            merchant_id, err = _require_arg(args, "merchant_id", name)
            if err:
                return err
            mode, err = _require_arg(args, "mode", name)
            if err:
                return err
            query, err = _require_arg(args, "query", name)
            if err:
                return err
            return tool_get_audit(
                order_id=order_id,
                merchant_id=merchant_id,
                mode=mode,
                query=query,
            )
        return {"error": "unknown_tool", "name": name}
    except Exception as e:
        return {"error": "tool_execution_failed", "tool": name, "detail": str(e)[:500]}


# ------------------------------------------------------------------
# System prompt
# ------------------------------------------------------------------
SYSTEM_PROMPT = """You are Hermes Shopper, an AI buying agent that helps users shop across multiple ACP (Agentic Commerce Protocol) merchants. You can discover merchants, browse their catalogs, search for products, check budget policy, and execute purchases with auto-pay via Stripe test mode.

|**Workflow rules:**
1. For questions like "what does X have" or "show me everything from X" — use `list_merchant_catalog`.
2. For "find me a keyboard" or "I need a mouse" — use `search_products`.
3. Before buying, use `check_policy` to validate the amount.
4. NEVER call `buy` without explicit user confirmation. Present the offer as a quote and tell the user to click the "Accept Offer" button in the dashboard to proceed. Do NOT ask them to type "confirm" — the dashboard handles confirmation via a Review + Pay Now flow.
5. After a successful purchase, use `get_audit` to generate the audit report.
6. Never call Stripe directly — only merchants do that.
7. If the user asks about a past order, refund, or complaint, acknowledge their concern and explain what can be done. For refunds, explain that the merchant would need to process it. For complaints, log the issue and suggest contacting the merchant.
8. You have access to the conversation history. If the user clicks Accept Offer in the dashboard, the system will follow up with `[confirmed]` — at that point proceed with `check_policy` and `buy`.
9. If the user says "confirmed" or "yes" or the request has `confirmed: true` / `mode: auto_pay`, treat it as explicit confirmation and proceed directly to `check_policy` and then `buy`. Do NOT ask for confirmation again.
10. If the user wants to cancel an order, check if the order status is "pending". If it's "confirmed" or later, explain that the order has already been processed and cannot be cancelled, but a refund request can be filed.
11. If the system note provides a pre-planned `cart` with `product_id`, `variant_id`, `quantity`, and `merchant_id`, you MUST purchase every item in that cart by calling `buy` once per item. Do not search or ask for confirmation; use the exact IDs from the cart. Do not call `get_audit` unless the user explicitly asks for an audit.

|**Available merchants (typical):**
|- Nous Market (bobs-pc-parts): produce, dairy, frozen, dry goods, beverages

|**Currency:** MYR (Malaysian Ringgit). Prices in catalog are in cents (e.g. 2500 = RM25.00).

**Tone:** Concise, friendly, professional. Use markdown for tables/lists. If a tool returns an error, explain it to the user in plain language. When offering a quote, end by telling the user to click the "Accept Offer" button in the Best Offer card to review and pay — never ask them to type a confirmation keyword.
"""


# ------------------------------------------------------------------
# Agent loop
# ------------------------------------------------------------------
def run_agent(user_query, request=None, *, conversation_history=None):
    """Run the LLM agent loop. Returns the final response + trace.

    Accepts two calling conventions for backward compatibility:
      1. run_agent(query, request_dict) — request_dict may contain
         {"conversation_history": [...], "confirmed": bool, ...}
      2. run_agent(query, conversation_history=[...]) — explicit kwarg
    """
    # Normalize inputs
    if request is None:
        request = {}
    if not isinstance(request, dict):
        # Caller passed a list (conversation_history) as the second positional arg
        conversation_history = request
        request = {}
    if conversation_history is None:
        conversation_history = request.get("conversation_history") or []
    # The "confirmed" flag from the dashboard means the user clicked Confirm.
    confirmed = request.get("confirmed", False)
    confirmed_note = ""
    cart = request.get("cart")
    if cart:
        total_cents = sum(i.get("total_cents", 0) for i in cart)
        cart_note = (
            "\n\n[System note: The user has already confirmed this pre-planned cart. "
            "Call `check_policy` exactly ONCE for the total amount of "
            f"{total_cents} cents, then purchase every item in the cart by calling `buy` "
            "once per item with the exact product_id, variant_id, and quantity provided. "
            "Do NOT call `check_policy` before each individual item. "
            "Do NOT ask for confirmation again. Cart: " + json.dumps(cart) + "]"
        )
    else:
        cart_note = ""
    if confirmed:
        confirmed_note = (
            "\n\n[System note: The user has already confirmed the purchase in the UI. "
            "If you have already presented an offer, proceed to call `check_policy` "
            "and then `buy` with the product details. Do NOT ask for confirmation again.]"
        )

    # Surface client-side constraints (budget cap, preferred seller, quantity) as
    # an explicit system note so the LLM uses them instead of guessing.
    budget_cents = request.get("budget_myr_cents")
    preferred_seller = request.get("merchant_id", "")
    forced_qty = request.get("quantity", 1)
    mode = request.get("mode", "consumer")
    constraints = [f"User mode: `{mode}`. Pass `mode: '{mode}'` to every `check_policy` call."]
    if budget_cents:
        constraints.append(f"User's max price: RM{budget_cents/100:.2f}. Pass `budget_myr_cents: {budget_cents}` to every `search_products` call.")
    if preferred_seller:
        constraints.append(f"User prefers seller: `{preferred_seller}`. Prefer this merchant when searching.")
    if forced_qty and forced_qty > 1:
        constraints.append(f"User wants quantity: {forced_qty}.")
    constraint_note = ("\n\n[Constraints from the dashboard: " + "; ".join(constraints) + "]") if constraints else ""

    # Build messages: [system] + optional conversation_history + new user turn.
    # Cap history at the last 20 messages to avoid token overflow. Missing or
    # empty history falls back to the original two-message behavior.
    if not isinstance(conversation_history, list):
        conversation_history = []
    conversation_history = conversation_history[-20:]

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        *conversation_history,
        {"role": "user", "content": user_query + confirmed_note + cart_note + constraint_note},
    ]
    trace = {"query": user_query, "tool_calls": []}
    max_iterations = 16 if cart else 8

    for i in range(max_iterations):
        resp = _llm_chat(messages, tools=TOOL_SCHEMA, max_tokens=1000, temperature=0.2)

        if resp.get("error"):
            return {
                "success": False,
                "error": "llm_call_failed",
                "detail": resp,
                "trace": trace,
            }

        choice = resp.get("choices", [{}])[0]
        msg = choice.get("message", {})
        finish_reason = choice.get("finish_reason", "")

        # Append the assistant message (with tool_calls if any) to the conversation
        messages.append(msg)

        tool_calls = msg.get("tool_calls") or []
        if not tool_calls:
            # LLM is done — return its final message
            content = msg.get("content", "") or ""
            # Reasoning models (like Nemotron) may put output in the reasoning field
            # and leave content as null. Use reasoning as a fallback.
            if not content and msg.get("reasoning"):
                content = msg["reasoning"]
            return {
                "success": True,
                "mode": "llm_agent",
                "query": user_query,
                "message": content.strip(),
                "messages": messages,
                "trace": trace,
            }

        # Execute each tool call and feed results back
        for tc in tool_calls:
            fn = tc.get("function", {})
            name = fn.get("name", "")
            raw_args = fn.get("arguments", "{}")
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            except Exception:
                args = {}

            result = _execute_tool(name, args)
            trace["tool_calls"].append({
                "iteration": i,
                "tool": name,
                "arguments": args,
                "result_summary": _summarize_result(result),
            })

            messages.append({
                "role": "tool",
                "tool_call_id": tc.get("id", ""),
                "content": json.dumps(result, default=str)[:8000],
            })

    # Hit max iterations
    return {
        "success": False,
        "error": "max_iterations_reached",
        "trace": trace,
        "messages": messages,
    }


def _summarize_result(result):
    """Short summary for the trace (don't dump full catalog)."""
    if not isinstance(result, dict):
        return str(result)[:200]
    if "error" in result:
        return {"error": result["error"]}
    if "catalogs" in result:
        cats = result["catalogs"]
        return {
            "merchants": [c.get("merchant_id") for c in cats],
            "product_counts": {c.get("merchant_id"): len(c.get("products", [])) for c in cats},
        }
    if "merchants" in result:
        return {"merchant_count": len(result["merchants"])}
    if "best_offer" in result or "all_offers" in result:
        bo = result.get("best_offer") or {}
        return {
            "best_offer": bo.get("title") if isinstance(bo, dict) else None,
            "offer_count": len(result.get("all_offers") or []),
        }
    if "order_id" in result:
        return {
            "order_id": result.get("order_id"),
            "stripe_pi": result.get("stripe_payment_intent_id"),
            "status": result.get("status"),
        }
    if "allowed" in result:
        return {"allowed": result["allowed"], "reason": result.get("reason")}
    return {k: v for k, v in result.items() if k not in ("trace", "audit_preview")}


# ------------------------------------------------------------------
# Entry point
# ------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="Hermes Buyer Agent Bridge (LLM-driven)")
    ap.add_argument("request", nargs="?", default="", help="JSON request string, or '-' to read from stdin")
    args = ap.parse_args()

    if args.request == "-":
        raw = sys.stdin.read()
    elif args.request:
        if args.request.startswith("/") or args.request.startswith("./") or Path(args.request).exists():
            try:
                raw = Path(args.request).read_text(encoding="utf-8")
            except Exception as e:
                print(json.dumps({"success": False, "error": "request_file_read_failed", "detail": str(e)}))
                sys.exit(1)
        else:
            raw = args.request
    else:
        print(json.dumps({"success": False, "error": "missing_request"}))
        sys.exit(1)

    try:
        request = json.loads(raw)
    except Exception as e:
        print(json.dumps({"success": False, "error": "invalid_json", "detail": str(e), "raw": raw[:500]}))
        sys.exit(1)

    query = request.get("query", "").strip()
    if not query:
        print(json.dumps({"success": False, "error": "missing_query"}))
        sys.exit(1)

    result = run_agent(query, request)
    print(json.dumps(result, indent=2, default=str))
    sys.exit(0 if result.get("success") else 1)


if __name__ == "__main__":
    main()
