#!/usr/bin/env python3
"""Check NemoClaw budget policy. Pure local computation, no server call."""

import argparse
import json

# Consumer: max RM500/txn, RM1000/day, auto-approve < RM200, approval > RM200
CONSUMER = {
    "max_per_transaction": 50000,
    "max_daily": 100000,
    "auto_approve_below": 20000,
    "require_approval_above": 20000,
    "require_dual_approval_above": 0,
}

# Enterprise: max RM50k/txn, RM100k/day, auto-approve < RM1k, approval > RM5k, dual > RM20k
ENTERPRISE = {
    "max_per_transaction": 5000000,
    "max_daily": 10000000,
    "auto_approve_below": 100000,
    "require_approval_above": 500000,
    "require_dual_approval_above": 2000000,
}


def check(mode, amount):
    p = ENTERPRISE if mode == "enterprise" else CONSUMER

    if amount > p["max_per_transaction"]:
        return {"allowed": False, "needs_approval": False, "reason": f"Exceeds max per transaction (RM{p['max_per_transaction'] / 100:.2f})"}
    if amount > p["max_daily"]:
        return {"allowed": False, "needs_approval": False, "reason": f"Exceeds daily limit (RM{p['max_daily'] / 100:.2f})"}
    if amount > p["require_dual_approval_above"] and p["require_dual_approval_above"] > 0:
        return {"allowed": True, "needs_approval": True, "needs_dual_approval": True, "reason": f"Requires dual approval (above RM{p['require_dual_approval_above'] / 100:.2f})"}
    if amount > p["require_approval_above"]:
        return {"allowed": True, "needs_approval": True, "reason": f"Requires approval (above RM{p['require_approval_above'] / 100:.2f})"}
    return {"allowed": True, "needs_approval": False, "reason": "Auto-approved"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["consumer", "enterprise"], required=True)
    ap.add_argument("--amount", type=int, required=True, help="Amount in MYR cents (e.g. 8900 = RM89)")
    args = ap.parse_args()

    result = check(args.mode, args.amount)
    result["mode"] = args.mode
    result["amount_myr_cents"] = args.amount
    result["amount_display"] = f"RM{args.amount / 100:.2f}"
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
