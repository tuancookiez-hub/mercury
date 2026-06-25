#!/usr/bin/env python3
"""Buy a product from a specific merchant: create ACP checkout session and return the Stripe Checkout URL.

Environment variables (all optional, with sensible defaults for the hackathon sandbox):
  REGISTRY_HOST   default "172.18.0.3"  — merchant registry host (sandbox Docker IP)
  REGISTRY_PORT   default "8090"        — merchant registry port
  ACP_HOST        default "172.18.0.3"  — fallback single-merchant ACP host
  ACP_PORT        default "8081"        — fallback single-merchant ACP port
  CURL_TIMEOUT_S  default 15           — per-request HTTP timeout

The script is invoked by buyer_agent_bridge.py with --product-id, --variant-id,
--quantity, --merchant, --auto-pay, --wait, --timeout. On auto-pay, the merchant
charges a Stripe test card (pm_card_visa) and returns a completed session with
order_id. On wait, we poll /status until completed/expired/cancelled/timeout.
"""

import argparse
import json
import logging
import os
import sys
import time
import urllib.error
import urllib.request

REGISTRY_HOST = os.environ.get("REGISTRY_HOST", "172.18.0.3")
REGISTRY_PORT = os.environ.get("REGISTRY_PORT", "8090")
REGISTRY_BASE = f"http://{REGISTRY_HOST}:{REGISTRY_PORT}"

# Fallback single-merchant (used only when --merchant is empty or registry lookup fails)
ACP_HOST = os.environ.get("ACP_HOST", "172.18.0.3")
ACP_PORT = os.environ.get("ACP_PORT", "8081")
ACP_BASE = f"http://{ACP_HOST}:{ACP_PORT}"
CURL_TIMEOUT_S = int(os.environ.get("CURL_TIMEOUT_S", "15"))

logging.basicConfig(
    level=os.environ.get("BUY_PRODUCT_LOG_LEVEL", "WARNING"),
    format="%(asctime)s [%(levelname)s] buy_product: %(message)s",
    stream=sys.stderr,
)
log = logging.getLogger("buy_product")


def get(url):
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=CURL_TIMEOUT_S) as resp:
        return json.loads(resp.read())


def post(url, body=None):
    data = json.dumps(body or {}).encode()
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=CURL_TIMEOUT_S) as resp:
        return json.loads(resp.read())


def resolve_merchant_base(merchant_id):
    """Resolve a merchant's ACP base URL from the registry.

    Returns the merchant's acp_url (stripped) on success, or ACP_BASE as the
    fallback. The previous implementation silently swallowed every exception;
    we now log at WARNING level so registry outages are visible.
    """
    if not merchant_id:
        return ACP_BASE
    try:
        data = get(f"{REGISTRY_BASE}/merchants")
    except (urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError) as e:
        log.warning("registry lookup failed for %r: %s — falling back to ACP_BASE=%s", merchant_id, e, ACP_BASE)
        return ACP_BASE
    except Exception as e:
        log.warning("registry lookup unexpected error: %s — falling back to ACP_BASE=%s", e, ACP_BASE)
        return ACP_BASE
    merchants = data.get("merchants", [])
    target = next((m for m in merchants if isinstance(m, dict) and m.get("id") == merchant_id), None)
    if not target:
        log.warning("merchant_id %r not in registry (got %d merchants) — falling back to ACP_BASE", merchant_id, len(merchants))
        return ACP_BASE
    acp_url = target.get("acp_url", "")
    if not acp_url:
        log.warning("merchant %r has no acp_url in registry — falling back to ACP_BASE", merchant_id)
        return ACP_BASE
    return acp_url.rstrip("/")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--product-id", required=True)
    ap.add_argument("--variant-id", default="")
    ap.add_argument("--quantity", type=int, default=1)
    ap.add_argument("--merchant", default="", help="Merchant ID to buy from (default: single-merchant ACP_BASE)")
    ap.add_argument("--auto-pay", action="store_true", help="Auto-pay with Stripe test card (AI-to-AI mode, no browser needed)")
    ap.add_argument("--wait", action="store_true", help="Poll for payment completion")
    ap.add_argument("--timeout", type=int, default=120, help="Seconds to wait for payment")
    args = ap.parse_args()

    acp_base = resolve_merchant_base(args.merchant)

    line_item = {"id": args.product_id, "quantity": args.quantity}
    if args.variant_id:
        line_item["variant_id"] = args.variant_id

    checkout_body = {
        "currency": "MYR",
        "line_items": [line_item],
        "fulfillment_details": {},
    }
    if args.auto_pay:
        checkout_body["auto_pay"] = True

    try:
        session = post(f"{acp_base}/acp/checkout_sessions", checkout_body)
    except Exception as e:
        print(json.dumps({"error": "checkout_create_failed", "detail": str(e), "acp_url": acp_base}))
        sys.exit(1)

    if "error" in session:
        print(json.dumps(session))
        sys.exit(1)

    # Sentinel audit 2026-06-21: defensively extract required fields from the
    # ACP response so a malformed body doesn't crash the script.
    sid = session.get("id")
    if not sid:
        log.error("ACP checkout response missing required 'id' field: %s", session)
        print(json.dumps({"error": "invalid_acp_response", "detail": "missing 'id'", "session": session}))
        sys.exit(1)
    total = session.get("total_amount", 0) or 0
    checkout_url = session.get("checkout_url", "")
    merchant_info = session.get("merchant", {}) or {}

    # Auto-pay mode: session is already completed with an order
    if session.get("status") == "completed" or session.get("payment_mode") == "auto_pay":
        result = {
            "checkout_session_id": sid,
            "status": "completed",
            "total_amount_myr_cents": total,
            "total_display": f"RM{total / 100:.2f}",
            "currency": session.get("currency", "MYR"),
            "merchant": merchant_info,
            "order_id": session.get("order_id"),
            "stripe_payment_intent_id": session.get("stripe_payment_intent_id", ""),
            "line_items": [
                {"name": li.get("name", ""), "quantity": li.get("quantity", 0)}
                for li in session.get("line_items", [])
            ],
            "payment_mode": "auto_pay",
            "instructions": "Payment completed automatically via Stripe test card. Order confirmed.",
        }
        print(json.dumps(result, indent=2))
        return

    result = {
        "checkout_session_id": sid,
        "status": "ready_for_payment",
        "total_amount_myr_cents": total,
        "total_display": f"RM{total / 100:.2f}",
        "currency": session.get("currency", "MYR"),
        "checkout_url": checkout_url,
        "merchant": merchant_info,
        "line_items": [
            {"name": li.get("name", ""), "quantity": li.get("quantity", 0)}
            for li in session.get("line_items", [])
        ],
        "instructions": "Open checkout_url and complete payment. Then use confirm_order.py or poll for status.",
    }

    if args.wait and checkout_url:
        deadline = time.time() + args.timeout
        while time.time() < deadline:
            try:
                status = get(f"{acp_base}/acp/checkout_sessions/{sid}/status")
            except Exception:
                time.sleep(3)
                continue
            if status.get("status") == "completed":
                result["status"] = "completed"
                result["order_id"] = status.get("order_id")
                result["stripe_payment_intent_id"] = status.get("stripe_payment_intent_id", "")
                result["instructions"] = "Payment complete. Order confirmed."
                break
            if status.get("status") in ("expired", "cancelled"):
                result["status"] = status["status"]
                result["instructions"] = f"Checkout {status['status']}. No payment was made."
                break
            time.sleep(3)
        else:
            result["status"] = "timeout"
            result["instructions"] = "Payment not completed within timeout."

    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
