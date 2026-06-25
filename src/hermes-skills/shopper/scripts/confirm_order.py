#!/usr/bin/env python3
"""Poll ACP checkout status for a merchant's session and confirm when paid."""

import argparse
import json
import os
import sys
import time
import urllib.request

REGISTRY_HOST = os.environ.get("REGISTRY_HOST", "172.18.0.3")
REGISTRY_PORT = os.environ.get("REGISTRY_PORT", "8090")
REGISTRY_BASE = f"http://{REGISTRY_HOST}:{REGISTRY_PORT}"

ACP_HOST = os.environ.get("ACP_HOST", "172.18.0.3")
ACP_PORT = os.environ.get("ACP_PORT", "8081")
ACP_BASE = f"http://{ACP_HOST}:{ACP_PORT}"


def get(url):
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read())


def resolve_merchant_base(merchant_id):
    if not merchant_id:
        return ACP_BASE
    try:
        data = get(f"{REGISTRY_BASE}/merchants")
        merchants = data.get("merchants", [])
        target = next((m for m in merchants if m["id"] == merchant_id), None)
        if target:
            return target["acp_url"].rstrip("/")
    except Exception:
        pass
    return ACP_BASE


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--checkout-session-id", required=True)
    ap.add_argument("--merchant", default="", help="Merchant ID (to resolve ACP base URL)")
    ap.add_argument("--timeout", type=int, default=120)
    ap.add_argument("--poll", type=int, default=3)
    args = ap.parse_args()

    acp_base = resolve_merchant_base(args.merchant)
    sid = args.checkout_session_id
    deadline = time.time() + args.timeout
    final = None

    while time.time() < deadline:
        try:
            status = get(f"{acp_base}/acp/checkout_sessions/{sid}/status")
        except Exception as e:
            print(json.dumps({"error": "poll_failed", "detail": str(e)}))
            time.sleep(args.poll)
            continue

        if status.get("status") == "completed":
            final = status
            break
        if status.get("status") in ("expired", "cancelled"):
            final = status
            break
        time.sleep(args.poll)

    if not final:
        print(json.dumps({"error": "timeout", "checkout_session_id": sid, "instructions": "User can still complete payment using the checkout_url."}))
        sys.exit(1)

    if final.get("status") != "completed":
        print(json.dumps({"checkout_session_id": sid, "status": final["status"], "instructions": "Payment was not completed."}))
        sys.exit(1)

    result = {
        "checkout_session_id": sid,
        "status": "completed",
        "order_id": final.get("order_id"),
        "stripe_payment_intent_id": final.get("stripe_payment_intent_id", ""),
        "total_amount_myr_cents": final.get("total_amount", 0),
        "total_display": f"RM{final.get('total_amount', 0) / 100:.2f}",
        "merchant": final.get("merchant", {}),
        "instructions": "Payment confirmed. Order complete.",
    }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
