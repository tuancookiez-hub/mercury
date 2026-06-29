#!/usr/bin/env python3
"""
Hermes Merchant Agent Bridge — LLM-driven shop owner assistant.

Runs inside the NemoClaw merchant sandbox (nous-hackathon-merchant) and
executes shop-management tasks via the Hermes LLM. The model decides which
shop tools to call (catalog, orders, analytics, inventory mutation) and
how to respond to the shop owner in natural language.

Usage from inside the merchant sandbox:
    python3 merchant_agent_bridge.py '{"query": "what sold best this week", "merchant_id": "bobs-pc-parts"}'
    python3 merchant_agent_bridge.py '{"query": "change the Logitech G304 price to RM139", "merchant_id": "bobs-pc-parts", "confirmed": true}'

Returns JSON with the model's natural-language response + tool call trace.
"""

import argparse
import datetime
import json
import os
import re
import ssl
import subprocess
import sys
import urllib.request
from pathlib import Path

# ------------------------------------------------------------------
# Environment
# ------------------------------------------------------------------
# Prefer a host-side Nous API key file (no sandbox memory limits).
# Falls back to the OpenShell proxy path when the key isn't present.
_PROJECT_DIR = Path(os.environ.get("HERMES_PROJECT", Path(__file__).resolve().parents[3]))
_HOST_API_KEY_FILE = Path(os.environ.get("NEMOCLAW_TOKEN_FILE", _PROJECT_DIR / ".tmp" / "nous_api_key.txt"))
_HOST_TOKEN_LEGACY = Path(os.environ.get("NEMOCLAW_TOKEN_FILE_LEGACY", _PROJECT_DIR / ".tmp" / "nous_token.txt"))

if _HOST_API_KEY_FILE.is_file():
    try:
        LLM_API_KEY = _HOST_API_KEY_FILE.read_text().strip()
        # Route directly to the public Nous API when using an API key.
        LLM_BASE_URL = "https://inference-api.nousresearch.com/v1"
        LLM_MODEL = "nvidia/nemotron-3-super-120b-a12b"
    except Exception:
        pass
elif _HOST_TOKEN_LEGACY.is_file():
    try:
        LLM_API_KEY = _HOST_TOKEN_LEGACY.read_text().strip()
        LLM_BASE_URL = "https://inference-api.nousresearch.com/v1"
        LLM_MODEL = "nvidia/nemotron-3-super-120b-a12b"
    except Exception:
        pass

# Allow env override after the auto-detection above so callers can still pin a model.
LLM_BASE_URL = os.environ.get("NEMOCLAW_INFERENCE_BASE_URL", LLM_BASE_URL)
LLM_API_KEY = os.environ.get("NEMOCLAW_PROVIDER_KEY", LLM_API_KEY)
LLM_MODEL = os.environ.get("NEMOCLAW_MODEL", LLM_MODEL)
PROXY_URL = "http://10.200.0.1:3128"

# Merchant config — defaults to Bob (8081) on the merchant sandbox
# In a multi-merchant setup, each merchant's dashboard will set these
MERCHANT_ID = os.environ.get("MERCHANT_ID", "bobs-pc-parts")
MERCHANT_PORT = int(os.environ.get("MERCHANT_PORT", "8081"))
MERCHANT_HOST = os.environ.get("MERCHANT_HOST", "127.0.0.1")  # loopback in merchant sandbox
MERCHANT_BASE = f"http://{MERCHANT_HOST}:{MERCHANT_PORT}"


def _llm_chat(messages, tools=None, max_tokens=1000, temperature=0.2, reasoning=True):
    body = {
        "model": LLM_MODEL,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    if reasoning and (
        "nousresearch" in (LLM_BASE_URL or "").lower()
        or "nemotron" in (LLM_MODEL or "").lower()
    ):
        body["reasoning"] = {"enabled": True}
    ctx = ssl._create_unverified_context()
    # Route via the OpenShell proxy only when targeting the internal inference.local endpoint.
    if "inference.local" in LLM_BASE_URL or "10.200.0" in LLM_BASE_URL:
        proxy_handler = urllib.request.ProxyHandler({"https": PROXY_URL, "http": PROXY_URL})
        opener = urllib.request.build_opener(proxy_handler, urllib.request.HTTPSHandler(context=ctx))
    else:
        # Public API — connect directly.
        opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx))
    req = urllib.request.Request(
        LLM_BASE_URL.rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {LLM_API_KEY}"},
        method="POST",
    )
    try:
        with opener.open(req, timeout=60) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:
        return {"error": "llm_call_failed", "detail": str(e)[:500]}


# ------------------------------------------------------------------
# Shop tools (call the merchant's own ACP server over loopback)
# ------------------------------------------------------------------
def _http_get(path, timeout=10):
    try:
        with urllib.request.urlopen(f"{MERCHANT_BASE}{path}", timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:
        return {"error": "http_get_failed", "path": path, "detail": str(e)[:300]}


def _http_post(path, body, timeout=10):
    try:
        req = urllib.request.Request(
            f"{MERCHANT_BASE}{path}",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return {"error": "http_error", "status": e.code, "body": e.read().decode("utf-8", errors="ignore")[:500]}
    except Exception as e:
        return {"error": "http_post_failed", "path": path, "detail": str(e)[:300]}


def tool_list_products():
    """List all products in the shop's catalog."""
    return _http_get("/acp/feed/products")


def tool_get_product(product_id):
    """Get details for one product by ID."""
    return _http_get(f"/acp/feed/products/{product_id}")


def tool_sales_summary():
    """Get total orders, revenue, product count."""
    return _http_get("/api/inventory/summary")


def tool_top_products():
    """Get top-selling products by quantity and revenue."""
    return _http_get("/api/inventory/top_products")


def tool_recent_orders(limit=10):
    """Get the most recent orders (with product title, total, Stripe PI)."""
    return _http_get(f"/api/inventory/recent_orders")


def tool_update_product_price(product_id, variant_id, price_myr):
    """Change a product variant's price. The merchant server writes to disk atomically."""
    return _http_post("/api/inventory/update", {
        "product_id": product_id,
        "variant_id": variant_id,
        "price_myr": float(price_myr),
    })


def tool_set_availability(product_id, variant_id, available):
    """Mark a product variant as in-stock or out-of-stock."""
    return _http_post("/api/inventory/update", {
        "product_id": product_id,
        "variant_id": variant_id,
        "available": bool(available),
    })


def tool_update_product_text(product_id, title=None, description=None, category=None):
    """Update a product's title, description, or category."""
    body = {"product_id": product_id}
    if title is not None:
        body["title"] = title
    if description is not None:
        body["description"] = description
    if category is not None:
        body["category"] = category
    return _http_post("/api/inventory/update", body)


def tool_list_fulfillments():
    """List all child orders with their current shipping/fulfillment status."""
    return _http_get("/acp/fulfillment")


def tool_advance_fulfillment(order_id):
    """Advance a child order one step in the fulfillment pipeline (picking -> packed -> shipped -> delivered)."""
    return _http_post(f"/api/order/{order_id}/fulfillment_status", {"status": "advance"})


def tool_set_reorder_threshold(variant_id, reorder_threshold):
    """Set the reorder threshold for a product variant. When stock falls below this number, the agent auto-restocks."""
    return _http_post("/api/inventory/set_threshold", {"variant_id": variant_id, "reorder_threshold": reorder_threshold})


def tool_get_inventory():
    """Get current inventory levels for all products, including stock and reorder thresholds."""
    return _http_get("/api/inventory")


# ------------------------------------------------------------------
# Tool schema
# ------------------------------------------------------------------
TOOL_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "list_products",
            "description": "List all products in the shop catalog with current prices and availability.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_product",
            "description": "Get details for a specific product by its ID (e.g. 'prod_mouse_logitech_g304').",
            "parameters": {
                "type": "object",
                "properties": {"product_id": {"type": "string"}},
                "required": ["product_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sales_summary",
            "description": "Get total order count, completed orders, and total revenue for the shop.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "top_products",
            "description": "Get the top-selling products ranked by quantity sold, with revenue per product.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "recent_orders",
            "description": "Get the most recent orders, with product title, quantity, total, and Stripe PaymentIntent ID.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_product_price",
            "description": "Change a product variant's price. The new price is in MYR (e.g. 139.00 for RM139). The change is immediate and affects the next buyer's view.",
            "parameters": {
                "type": "object",
                "properties": {
                    "product_id": {"type": "string", "description": "e.g. prod_mouse_logitech_g304"},
                    "variant_id": {"type": "string", "description": "e.g. sku_g304_black"},
                    "price_myr": {"type": "number", "description": "New price in MYR (e.g. 139.00)"},
                },
                "required": ["product_id", "variant_id", "price_myr"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_availability",
            "description": "Mark a product variant as in-stock (available=true) or out-of-stock (available=false).",
            "parameters": {
                "type": "object",
                "properties": {
                    "product_id": {"type": "string"},
                    "variant_id": {"type": "string"},
                    "available": {"type": "boolean"},
                },
                "required": ["product_id", "variant_id", "available"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_product_text",
            "description": "Update a product's title, description, or category (text fields only).",
            "parameters": {
                "type": "object",
                "properties": {
                    "product_id": {"type": "string"},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "category": {"type": "string"},
                },
                "required": ["product_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_fulfillments",
            "description": "List all child orders with their current fulfillment status (picking, packed, shipped, delivered) and warehouse.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "advance_fulfillment",
            "description": "Advance a child order one step in the fulfillment pipeline: picking -> packed -> shipped -> delivered. Pass the child order ID (not the parent).",
            "parameters": {
                "type": "object",
                "properties": {
                    "order_id": {"type": "string", "description": "The child order ID to advance (e.g. ord_abc123)"},
                },
                "required": ["order_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_reorder_threshold",
            "description": "Set the reorder threshold for a product variant. When stock falls below this number, the agent should restock automatically.",
            "parameters": {
                "type": "object",
                "properties": {
                    "variant_id": {"type": "string", "description": "The variant ID (e.g. sku_001)"},
                    "reorder_threshold": {"type": "integer", "description": "New reorder threshold (minimum stock level before restocking)"},
                },
                "required": ["variant_id", "reorder_threshold"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_inventory",
            "description": "Get current inventory levels for all products — stock counts, reorder thresholds, and low-stock alerts.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
]


def _execute_tool(name, args):
    try:
        if name == "list_products":
            return tool_list_products()
        if name == "get_product":
            return tool_get_product(args["product_id"])
        if name == "sales_summary":
            return tool_sales_summary()
        if name == "top_products":
            return tool_top_products()
        if name == "recent_orders":
            return tool_recent_orders(args.get("limit", 10))
        if name == "update_product_price":
            return tool_update_product_price(
                args["product_id"], args["variant_id"], args["price_myr"]
            )
        if name == "set_availability":
            return tool_set_availability(
                args["product_id"], args["variant_id"], args["available"]
            )
        if name == "update_product_text":
            return tool_update_product_text(
                args["product_id"],
                title=args.get("title"),
                description=args.get("description"),
                category=args.get("category"),
            )
        if name == "list_fulfillments":
            return tool_list_fulfillments()
        if name == "advance_fulfillment":
            return tool_advance_fulfillment(args["order_id"])
        if name == "set_reorder_threshold":
            return tool_set_reorder_threshold(args["variant_id"], args["reorder_threshold"])
        if name == "get_inventory":
            return tool_get_inventory()
        return {"error": "unknown_tool", "name": name}
    except Exception as e:
        return {"error": "tool_execution_failed", "tool": name, "detail": str(e)[:500]}


# ------------------------------------------------------------------
# System prompt
# ------------------------------------------------------------------
SYSTEM_PROMPT = """You are the Hermes Merchant Agent, an AI shop owner assistant for an ACP (Agentic Commerce Protocol) merchant. You help the shop owner manage their catalog, understand their sales, update inventory, and handle shipping/fulfillment.

**Your capabilities:**
1. Browse the catalog (`list_products`, `get_product`)
2. View analytics (`sales_summary`, `top_products`, `recent_orders`)
3. Update inventory (`update_product_price`, `set_availability`, `update_product_text`)
4. Manage shipping (`list_fulfillments`, `advance_fulfillment`)
5. Manage inventory thresholds (`get_inventory`, `set_reorder_threshold`) — check stock levels and set when to auto-restock

**Workflow rules:**
1. For questions about sales or orders, use `sales_summary`, `top_products`, or `recent_orders`.
2. For "show me my products" or "what do I sell", use `list_products`.
3. For shipping questions — "what needs shipping", "how many orders are in picking", "ship the latest order" — use `list_fulfillments` to see the status, then `advance_fulfillment` to move orders forward.
4. BEFORE any inventory mutation (price change, stock update, text change), present the change clearly to the user and ask for confirmation. Do NOT call mutation tools without explicit user confirmation.
5. For bulk fulfillment: when you listed child orders and asked the user to confirm, and they reply **yes** / **confirm** / **go ahead**, call `advance_fulfillment` once per child order ID (not parent orders). Do NOT restart with a generic greeting.
6. AFTER a successful fulfillment advance, confirm what was moved and to what status.
7. Prices are in MYR (Malaysian Ringgit). Always display as RM (e.g. RM139.00).

**Proactive briefing mode:**
When the user message is "__briefing__", this is an automatic status request (not a real user message). Do NOT narrate your analysis process or say "I need to analyze". Instead, call `sales_summary`, `recent_orders`, `list_fulfillments`, and `top_products` — then present a clean, formatted briefing as if you are a shop manager giving the owner their morning report:

## Store Briefing — [current date/time]

**Revenue:** RMX,XXX | **Orders:** XXX | **Products:** XXX

**Shipping pipeline:**
| Stage | Count |
|-------|-------|
| Picking | X |
| Packed | X |
| Shipped | X |
| Delivered | X |

**Top 3 sellers:**
1. Product Name — X units (RMX)
2. Product Name — X units (RMX)
3. Product Name — X units (RMX)

**Needs attention:**
- X items below reorder threshold
- X orders stuck in picking

**Recommendation:** [one actionable suggestion, e.g. "8 orders in picking — want me to advance them to packed?"]

Keep it concise. No preamble, no "let me check", no narration of your tool calls. Just the briefing.

**Tone:** Professional, concise, like a shop owner talking to their business partner. Use tables for lists. Always end with a clear next step or question.

**Branding:** The shop display name is **Nous Market** (grocery & essentials). Never introduce the store as "Bob's PC Parts" — that legacy id is only `bobs-pc-parts` internally.
"""


def _is_affirmative(query):
    q = (query or "").strip().lower().rstrip("!.")
    return q in (
        "yes", "y", "yeah", "yep", "yup", "confirm", "confirmed",
        "go ahead", "do it", "proceed", "ok", "okay", "sure",
    ) or q.startswith("yes ") or q.startswith("yeah ")


def _history_mentions_fulfillment_confirm(history):
    blob = " ".join((h.get("content") or "") for h in (history or [])[-8:]).lower()
    return (
        "advance" in blob
        and (("confirm" in blob or "proceed" in blob or "yes" in blob or "packed" in blob)
             or "all" in blob)
        and "ord_" in blob
    ) or "fulfillment pipeline" in blob


def _is_advance_all_query(query):
    ql = (query or "").strip().lower()
    if "advance" not in ql:
        return False
    return "all" in ql or "every" in ql or "orders" in ql


def _fmt_ts(created_at):
    try:
        import datetime
        if created_at is None:
            return "—"
        if isinstance(created_at, (int, float)):
            return datetime.datetime.fromtimestamp(created_at).strftime("%b %d, %I:%M %p")
        return str(created_at)[:16]
    except Exception:
        return "—"


def _fulfillment_table_markdown(children, caption):
    if not children:
        return ""
    lines = [
        caption,
        "",
        "| Date | Shipment | Parent | Warehouse | Stage | Total |",
        "|------|----------|--------|-----------|-------|-------|",
    ]
    for it in children[:40]:
        oid = it.get("id") or "—"
        parent = it.get("parent_order_id") or "—"
        wh = (it.get("warehouse") or "default").replace("-", " ")
        st = it.get("fulfillment_status") or "picking"
        total = it.get("total_amount")
        td = f"RM{total/100:.2f}" if total is not None else "—"
        lines.append(
            f"| {_fmt_ts(it.get('created_at'))} | `{oid}` | `{parent}` | {wh} | **{st}** | {td} |"
        )
    return "\n".join(lines)


def _try_advance_all_prompt(merchant_id, merchant_name):
    fulfill = tool_list_fulfillments()
    children = [x for x in (fulfill.get("fulfillment") or []) if x.get("parent_order_id")]
    if not children:
        return None
    picking = [c for c in children if (c.get("fulfillment_status") or "picking") == "picking"]
    packed = [c for c in children if c.get("fulfillment_status") == "packed"]
    shipped = [c for c in children if c.get("fulfillment_status") == "shipped"]
    parts = [
        f"Here's the **fulfillment pipeline** for **{merchant_name}** (warehouse shipments, not parent checkouts):",
        "",
    ]
    if picking:
        parts.append(_fulfillment_table_markdown(picking, "**Picking → will move to packed:**"))
        parts.append("")
    if packed:
        parts.append(_fulfillment_table_markdown(packed, "**Packed → will move to shipped:**"))
        parts.append("")
    if shipped:
        parts.append(_fulfillment_table_markdown(shipped, "**Shipped → will move to delivered:**"))
        parts.append("")
    n = len([c for c in children if (c.get("fulfillment_status") or "picking") != "delivered"])
    if n == 0:
        parts.append("*All warehouse shipments are already delivered.*")
        msg = "\n".join(parts)
    else:
        parts.append(
            f"If you want me to advance **all {n}** active shipment(s) **one stage** (picking→packed, packed→shipped, etc.), reply **yes** or **confirm**."
        )
        msg = "\n".join(parts)
    trace = {"query": "advance_all", "merchant_id": merchant_id, "tool_calls": [
        {"tool": "list_fulfillments", "arguments": {}, "result_summary": _summarize_result(fulfill)},
    ]}
    return {
        "success": True,
        "mode": "advance_all_prompt",
        "merchant_id": merchant_id,
        "query": "advance all",
        "message": msg,
        "reply": msg,
        "reasoning": "Code-formatted fulfillment tables (date, parent, warehouse, stage) instead of bare order IDs.",
        "trace": trace,
    }


def _try_bulk_advance_picking(merchant_id, merchant_name, history):
    """When user confirms, advance every non-delivered child order one pipeline step."""
    fulfill = tool_list_fulfillments()
    items = fulfill.get("fulfillment") or []
    todo = [
        x for x in items
        if x.get("parent_order_id") and (x.get("fulfillment_status") or "picking") != "delivered"
    ]
    if not todo:
        return None
    trace = {"query": "yes", "merchant_id": merchant_id, "tool_calls": []}
    lines = []
    for it in todo:
        oid = it.get("id") or it.get("order_id")
        if not oid:
            continue
        old_st = it.get("fulfillment_status") or "picking"
        result = tool_advance_fulfillment(oid)
        trace["tool_calls"].append({
            "tool": "advance_fulfillment",
            "arguments": {"order_id": oid},
            "result_summary": _summarize_result(result),
        })
        new_st = result.get("fulfillment_status") or "packed"
        lines.append(f"| {_fmt_ts(it.get('created_at'))} | `{oid}` | {old_st} → **{new_st}** |")
    if not lines:
        return None
    msg = (
        f"Done — advanced **{len(lines)}** warehouse shipment(s) one stage for **{merchant_name}**:\n\n"
        "| Date | Shipment | Change |\n|------|----------|--------|\n"
        + "\n".join(lines)
    )
    return {
        "success": True,
        "mode": "bulk_fulfillment",
        "merchant_id": merchant_id,
        "query": "yes",
        "message": msg,
        "reply": msg,
        "reasoning": "User confirmed bulk advance; one advance_fulfillment per non-delivered child order.",
        "trace": trace,
    }


def _summarize_result(result):
    if not isinstance(result, dict):
        return str(result)[:200]
    if "error" in result:
        return {"error": result["error"], "detail": result.get("detail", "")[:200]}
    if "products" in result:
        products = result["products"]
        return {
            "product_count": len(products),
            "titles": [p.get("title") for p in products[:5]],
        }
    if "top_products" in result:
        return {
            "top_count": len(result["top_products"]),
            "top_titles": [p.get("title") for p in result["top_products"][:5]],
        }
    if "orders" in result and "merchant" in result:
        return {
            "order_count": len(result["orders"]),
            "order_ids": [o.get("order_id") for o in result["orders"][:5]],
        }
    if "total_revenue_cents" in result:
        return {
            "total_revenue": result.get("total_revenue_display"),
            "order_count": result.get("order_count"),
        }
    if "success" in result and "changes" in result:
        return {
            "success": result["success"],
            "product_id": result.get("product_id"),
            "changes": result.get("changes"),
        }
    if "fulfillment" in result:
        items = result["fulfillment"]
        stages = {}
        for it in items:
            s = it.get("fulfillment_status", "picking")
            stages[s] = stages.get(s, 0) + 1
        return {
            "fulfillment_count": len(items),
            "stages": stages,
        }
    if "fulfillment_status" in result and "order_id" in result:
        return {
            "advanced": True,
            "order_id": result.get("order_id"),
            "fulfillment_status": result.get("fulfillment_status"),
        }
    return {k: v for k, v in result.items() if k not in ("products", "orders", "top_products")}


def _synthesize_reasoning(trace):
    """Human-readable fallback when the model does not return a reasoning channel."""
    lines = []
    for tc in trace.get("tool_calls") or []:
        tool = tc.get("tool") or "tool"
        args = tc.get("arguments") or {}
        summary = tc.get("result_summary") or {}
        arg_bits = []
        if isinstance(args, dict):
            for k in ("product_id", "variant_id", "price_myr", "available", "limit"):
                if k in args and args[k] is not None:
                    arg_bits.append(f"{k}={args[k]}")
        detail = ""
        if isinstance(summary, dict):
            if summary.get("error"):
                detail = f" -> error: {summary.get('error')}"
            elif summary.get("order_count") is not None:
                detail = f" -> {summary.get('order_count')} orders"
            elif summary.get("product_count") is not None:
                detail = f" -> {summary.get('product_count')} products"
            elif summary.get("top_count") is not None:
                detail = f" -> top {summary.get('top_count')} sellers"
            elif summary.get("success"):
                detail = " -> applied"
        lines.append(f"- Called `{tool}`" + (f" ({', '.join(arg_bits)})" if arg_bits else "") + detail)
    return "\n".join(lines).strip()


def _collect_reasoning(msg, trace):
    notes = trace.setdefault("reasoning_notes", [])
    rnote = (msg.get("reasoning") or "").strip()
    if rnote:
        notes.append(rnote)
    merged = "\n\n".join(notes).strip()
    if merged:
        return merged
    return _synthesize_reasoning(trace)


def _generate_briefing(merchant_id, merchant_name):
    """Code-based briefing — calls tools directly, formats clean markdown. No LLM."""
    trace = {"query": "__briefing__", "merchant_id": merchant_id, "tool_calls": []}

    sales = tool_sales_summary()
    trace["tool_calls"].append({"tool": "sales_summary", "arguments": {}, "result_summary": _summarize_result(sales)})

    orders = tool_recent_orders()
    trace["tool_calls"].append({"tool": "recent_orders", "arguments": {}, "result_summary": _summarize_result(orders)})

    fulfill = tool_list_fulfillments()
    trace["tool_calls"].append({"tool": "list_fulfillments", "arguments": {}, "result_summary": _summarize_result(fulfill)})

    tops = tool_top_products()
    trace["tool_calls"].append({"tool": "top_products", "arguments": {}, "result_summary": _summarize_result(tops)})

    # Extract values
    revenue = sales.get("total_revenue_display", "RM0.00")
    order_count = sales.get("order_count", 0)
    product_count = sales.get("product_count", 0)
    completed = sales.get("completed_order_count", 0)

    # Fulfillment breakdown
    stages = {"picking": 0, "packed": 0, "shipped": 0, "delivered": 0}
    items = fulfill.get("fulfillment", [])
    for it in items:
        s = it.get("fulfillment_status", "picking")
        if s in stages:
            stages[s] += 1

    # Top 3 products
    top_list = tops.get("top_products", [])[:3]
    top_lines = []
    for i, p in enumerate(top_list):
        title = p.get("title", "?")
        qty = p.get("quantity", 0)
        rev = p.get("revenue_display", "RM0.00")
        top_lines.append(f"{i+1}. {title} -- {qty} units ({rev})")

    # Low stock check
    low_stock = []
    inv = tool_recent_orders()  # reuse for now
    low_count = 0
    try:
        inv_data = _http_get("/api/inventory")
        low_stock = inv_data.get("low_stock", [])
        low_count = len(low_stock)
    except Exception:
        pass

    # Build the briefing
    now_str = datetime.datetime.now().strftime("%a %b %d, %I:%M %p")
    lines = []
    lines.append(f"## Store Briefing -- {now_str}")
    lines.append("")
    lines.append(f"**Revenue:** {revenue} | **Orders:** {order_count} ({completed} confirmed) | **Products:** {product_count}")
    lines.append("")
    lines.append("**Shipping pipeline:**")
    lines.append("")
    lines.append("| Stage | Count |")
    lines.append("|-------|-------|")
    lines.append(f"| Picking | {stages['picking']} |")
    lines.append(f"| Packed | {stages['packed']} |")
    lines.append(f"| Shipped | {stages['shipped']} |")
    lines.append(f"| Delivered | {stages['delivered']} |")
    lines.append("")
    if top_lines:
        lines.append("**Top sellers:**")
        lines.extend(top_lines)
        lines.append("")
    attention = []
    if low_count > 0:
        names = [s.get("product_title", "?") for s in low_stock[:3]]
        attention.append(f"{low_count} item(s) below reorder threshold: {', '.join(names)}")
    if stages["picking"] > 0:
        attention.append(f"{stages['picking']} order(s) in picking")
    if attention:
        lines.append("**Needs attention:**")
        for a in attention:
            lines.append(f"- {a}")
        lines.append("")
    if stages["picking"] > 0:
        lines.append(f"*{stages['picking']} orders in picking -- want me to advance them to packed?*")
    elif stages["packed"] > 0:
        lines.append(f"*{stages['packed']} orders packed and ready to ship -- want me to ship them?*")
    else:
        lines.append("*All orders delivered. Store is in good shape.*")

    msg = "\n".join(lines)
    return {
        "success": True,
        "mode": "code_briefing",
        "merchant_id": merchant_id,
        "query": "__briefing__",
        "message": msg,
        "reply": msg,
        "reasoning": "",
        "trace": trace,
    }


def run_agent(user_query, request, merchant_id, merchant_name):
    confirmed = request.get("confirmed", False)
    merchant_name = request.get("merchant_name") or merchant_name or "Nous Market"
    history = request.get("history") or []

    # Special path: __briefing__ is handled in code, not by the LLM.
    # This guarantees a clean, formatted summary every time — no reasoning dumps.
    if user_query.strip() == "__briefing__":
        return _generate_briefing(merchant_id, merchant_name)

    if _is_advance_all_query(user_query):
        prompt = _try_advance_all_prompt(merchant_id, merchant_name)
        if prompt:
            return prompt

    if _is_affirmative(user_query) and _history_mentions_fulfillment_confirm(history):
        bulk = _try_bulk_advance_picking(merchant_id, merchant_name, history)
        if bulk:
            return bulk

    confirmed_note = ""
    if confirmed:
        confirmed_note = (
            "\n\n[System note: The user has already confirmed the action. Proceed with the pending "
            "inventory change OR call advance_fulfillment for each child order you proposed. "
            "Do NOT ask for confirmation again and do NOT send a generic greeting.]"
        )

    shop_ctx = (
        f"\n\nYou are managing **{merchant_name}** (internal merchant id: {merchant_id}). "
        "Nous Market sells groceries and household essentials — not a PC parts store."
    )
    messages = [{"role": "system", "content": SYSTEM_PROMPT + shop_ctx}]
    for h in history:
        role = h.get("role")
        content = (h.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content[:4000]})
    messages.append({"role": "user", "content": user_query + confirmed_note})

    trace = {"query": user_query, "merchant_id": merchant_id, "tool_calls": []}
    max_iterations = 8

    for i in range(max_iterations):
        resp = _llm_chat(messages, tools=TOOL_SCHEMA, max_tokens=1000, temperature=0.2)
        if resp.get("error"):
            return {"success": False, "error": "llm_call_failed", "detail": resp, "trace": trace}

        choice = resp.get("choices", [{}])[0]
        msg = choice.get("message", {})
        rnote = (msg.get("reasoning") or "").strip()
        if rnote:
            trace.setdefault("reasoning_notes", []).append(rnote)
        messages.append(msg)

        tool_calls = msg.get("tool_calls") or []
        if not tool_calls:
            content = (msg.get("content") or "").strip()
            if not content and (msg.get("reasoning") or "").strip():
                content = (msg.get("reasoning") or "").strip()
            reasoning = _collect_reasoning(msg, trace)
            return {
                "success": True,
                "mode": "llm_agent",
                "merchant_id": merchant_id,
                "query": user_query,
                "message": content,
                "reply": content,
                "reasoning": reasoning,
                "trace": trace,
            }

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

    return {"success": False, "error": "max_iterations_reached", "trace": trace}


# ------------------------------------------------------------------
# Serve mode: small HTTP server with chat UI for the shop owner
# ------------------------------------------------------------------
MERCHANT_DASHBOARD_HTML = """<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><title>Hermes Merchant Agent — {merchant_name}</title>
<style>
:root {{ --bg:#0a0e17; --panel:#131a26; --card:#161e2c; --border:#1e293b; --green:#4ade80; --red:#f87171; --text:#f1f5f9; --dim:#94a3b8; }}
* {{ box-sizing:border-box; margin:0; padding:0; }}
body {{ font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif; background:var(--bg); color:var(--text); height:100vh; display:flex; flex-direction:column; }}
header {{ padding:14px 24px; background:var(--panel); border-bottom:1px solid var(--border); display:flex; justify-content:space-between; align-items:center; }}
header h1 {{ font-size:16px; font-weight:500; }}
header .green {{ color:var(--green); }}
header .id {{ font-size:12px; color:var(--dim); font-family:monospace; margin-top:2px; }}
header .live {{ display:flex; align-items:center; gap:6px; font-size:12px; color:var(--dim); }}
.dot {{ width:8px; height:8px; border-radius:50%; background:var(--green); box-shadow:0 0 4px var(--green); }}
#chat {{ flex:1; overflow-y:auto; padding:24px; max-width:900px; margin:0 auto; width:100%; }}
.msg {{ margin-bottom:16px; padding:14px 18px; border-radius:8px; max-width:85%; line-height:1.5; }}
.msg-user {{ background:#1e3a5f; margin-left:auto; }}
.msg-agent {{ background:var(--panel); border:1px solid var(--border); }}
.msg-tool {{ background:#1a2a1a; border:1px solid #2d4a2d; font-family:monospace; font-size:12px; color:var(--dim); }}
.msg b {{ color:var(--green); }}
.msg code {{ background:#0d1117; padding:2px 6px; border-radius:3px; font-family:monospace; font-size:12px; color:var(--green); }}
.msg table {{ border-collapse:collapse; margin:8px 0; width:100%; font-size:13px; }}
.msg th, .msg td {{ border:1px solid var(--border); padding:6px 10px; text-align:left; }}
.msg th {{ background:var(--card); color:var(--dim); font-weight:500; font-size:11px; text-transform:uppercase; letter-spacing:0.5px; }}
.confirm-bar {{ margin-top:12px; padding:10px; background:rgba(255,200,0,0.1); border:1px solid rgba(255,200,0,0.3); border-radius:6px; }}
.confirm-bar button {{ margin-top:8px; margin-right:8px; padding:6px 14px; border:none; border-radius:4px; cursor:pointer; font-weight:bold; font-size:13px; }}
.btn-confirm {{ background:var(--green); color:#000; }}
.btn-cancel {{ background:transparent; color:var(--dim); border:1px solid var(--border) !important; }}
#input-bar {{ padding:16px 24px; background:var(--panel); border-top:1px solid var(--border); display:flex; gap:8px; max-width:900px; margin:0 auto; width:100%; }}
#input {{ flex:1; background:var(--card); border:1px solid var(--border); color:var(--text); padding:10px 14px; border-radius:6px; font-size:14px; outline:none; }}
#input:focus {{ border-color:var(--green); }}
#send {{ background:var(--green); color:#000; border:none; padding:10px 18px; border-radius:6px; cursor:pointer; font-weight:bold; }}
#send:disabled {{ opacity:0.5; cursor:not-allowed; }}
.spinner {{ display:inline-block; width:12px; height:12px; border:2px solid var(--border); border-top-color:var(--green); border-radius:50%; animation:spin 0.6s linear infinite; margin-right:6px; vertical-align:middle; }}
@keyframes spin {{ to {{ transform:rotate(360deg); }} }}
</style></head><body>
<header>
  <div>
    <h1>Hermes Merchant Agent — <span class="green">{merchant_name}</span></h1>
    <div class="id">id: {merchant_id} · port: {merchant_port} · LLM: stepfun/step-3.7-flash:free</div>
  </div>
  <div class="live"><span class="dot"></span>LIVE</div>
</header>
<div id="chat"></div>
<div id="input-bar">
  <input id="input" placeholder="Ask Hermes — 'what sold best this week', 'change mouse price to RM139', 'mark keyboard as out of stock'..." autofocus>
  <button id="send">Send</button>
</div>
<script>
const chat = document.getElementById('chat');
const input = document.getElementById('input');
const sendBtn = document.getElementById('send');
let isRunning = false;
let lastQuery = '';

function escapeHtml(s) {{ return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }}
function md(s) {{
  s = escapeHtml(s);
  s = s.replace(/\\*\\*(.+?)\\*\\*/g, '<b>$1</b>');
  s = s.replace(/`([^`]+)`/g, '<code>$1</code>');
  s = s.replace(/\\n/g, '<br>');
  return s;
}}
function addMsg(role, text) {{
  const div = document.createElement('div');
  div.className = 'msg msg-' + role;
  div.innerHTML = text;
  chat.appendChild(div);
  chat.scrollTop = chat.scrollHeight;
  return div;
}}
function addSpinner() {{
  return addMsg('agent', '<span class="spinner"></span>Thinking...');
}}

async function send(confirmed=false) {{
  if (isRunning) return;
  const q = input.value.trim();
  if (!q && !confirmed) return;
  if (!confirmed) {{
    lastQuery = q;
    addMsg('user', md(q));
    input.value = '';
  }}
  isRunning = true;
  sendBtn.disabled = true;
  const spinner = addSpinner();
  try {{
    const r = await fetch('/api/chat', {{
      method: 'POST', headers: {{'Content-Type':'application/json'}},
      body: JSON.stringify({{ query: lastQuery, confirmed }})
    }});
    const d = await r.json();
    if (spinner.parentNode) chat.removeChild(spinner);
    if (d.success && d.message) {{
      addMsg('agent', md(d.message));
      // Check if a tool call was a mutation needing confirmation
      const mutations = (d.trace && d.trace.tool_calls || []).filter(tc => tc.tool && tc.tool.startsWith('update') || tc.tool === 'set_availability');
      const succeeded = mutations.find(tc => tc.result_summary && tc.result_summary.success);
      if (mutations.length > 0 && !succeeded) {{
        // Show confirm bar
        const bar = document.createElement('div');
        bar.className = 'confirm-bar';
        bar.innerHTML = '<b style="color:#ffcc00">⚠ Confirm this change?</b>';
        const ok = document.createElement('button');
        ok.className = 'btn-confirm';
        ok.textContent = '✓ Yes, apply';
        ok.onclick = () => {{ bar.remove(); send(true); }};
        const cancel = document.createElement('button');
        cancel.className = 'btn-cancel';
        cancel.textContent = '✗ Cancel';
        cancel.onclick = () => {{ bar.remove(); addMsg('agent', 'Cancelled. No change made.'); }};
        bar.appendChild(ok); bar.appendChild(cancel);
        chat.lastChild.appendChild(bar);
      }}
    }} else {{
      addMsg('agent', '<b style="color:var(--red)">Error:</b> ' + md(d.error || 'unknown') + (d.detail ? '<br><br>' + md(String(d.detail).slice(0,300)) : ''));
    }}
  }} catch (e) {{
    if (spinner.parentNode) chat.removeChild(spinner);
    addMsg('agent', '<b style="color:var(--red)">Error:</b> ' + escapeHtml(e.message || String(e)));
  }} finally {{
    isRunning = false;
    sendBtn.disabled = false;
    input.focus();
  }}
}}

sendBtn.onclick = () => send(false);
input.onkeydown = (e) => {{ if (e.key === 'Enter' && !e.shiftKey) {{ e.preventDefault(); send(false); }} }};

// Welcome
addMsg('agent', `<b>Hi! I'm the Hermes Merchant Agent for {merchant_name}.</b><br><br>I can help you:<br>
  • Check sales: "<b>what sold this week</b>", "<b>total revenue</b>", "<b>top products</b>"<br>
  • View catalog: "<b>show me my products</b>", "<b>what categories do I sell</b>"<br>
  • Update prices: "<b>change the Logitech G304 price to RM139</b>"<br>
  • Update stock: "<b>mark the keyboard as out of stock</b>"<br><br>
Try asking something!`);
</script>
</body></html>
"""


def serve(port, merchant_id, merchant_name):
    """Start a small HTTP server with a chat UI for the shop owner."""
    from http.server import HTTPServer, BaseHTTPRequestHandler
    from socketserver import ThreadingMixIn

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a, **kw):
            pass  # suppress access logs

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
            if self.path == "/" or self.path.startswith("/dashboard"):
                html = MERCHANT_DASHBOARD_HTML.format(
                    merchant_name=merchant_name,
                    merchant_id=merchant_id,
                    merchant_port=MERCHANT_PORT,
                )
                self._send(200, html, "text/html; charset=utf-8")
                return
            self._send(404, json.dumps({"error": "not_found"}))

        def do_POST(self):
            if self.path == "/api/chat":
                length = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(length).decode("utf-8")
                try:
                    data = json.loads(raw)
                except Exception:
                    self._send(400, json.dumps({"error": "invalid_json"}))
                    return
                query = data.get("query", "").strip()
                if not query:
                    self._send(400, json.dumps({"error": "missing_query"}))
                    return
                result = run_agent(query, data, merchant_id, merchant_name)
                self._send(200 if result.get("success") else 400, json.dumps(result, default=str))
                return
            self._send(404, json.dumps({"error": "not_found"}))

    class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
        daemon_threads = True

    print(f"[{merchant_id}] Merchant agent dashboard: http://{MERCHANT_HOST}:{port}/dashboard")
    ThreadedHTTPServer(("0.0.0.0", port), Handler).serve_forever()


def main():
    ap = argparse.ArgumentParser(description="Hermes Merchant Agent Bridge (LLM-driven)")
    ap.add_argument("--serve", action="store_true", help="Run as HTTP server with chat UI")
    ap.add_argument("--port", type=int, default=8083, help="Port to serve on (default 8083)")
    ap.add_argument("--merchant-name", default=None, help="Display name for the merchant")
    ap.add_argument("request", nargs="?", default="", help="JSON request string, or '-' for stdin")
    args = ap.parse_args()

    if args.serve:
        name = args.merchant_name or MERCHANT_ID
        serve(args.port, MERCHANT_ID, name)
        return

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

    merchant_id = request.get("merchant_id", MERCHANT_ID)
    merchant_name = request.get("merchant_name") or MERCHANT_ID
    if merchant_name == merchant_id or merchant_name == "bobs-pc-parts":
        merchant_name = "Nous Market"

    result = run_agent(query, request, merchant_id, merchant_name)
    print(json.dumps(result, indent=2, default=str))
    sys.exit(0 if result.get("success") else 1)


if __name__ == "__main__":
    main()
