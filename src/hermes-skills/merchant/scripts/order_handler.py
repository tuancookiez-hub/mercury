#!/usr/bin/env python3
"""Order handler — look up and list orders for this merchant."""

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent.parent.parent.parent
MERCHANT_ID = os.environ.get("MERCHANT_ID", "bobs-pc-parts")
DB_PATH = BASE_DIR / "data" / f"acp_orders_{MERCHANT_ID}.db"


def db():
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def _parse_json_fields(row):
    d = dict(row)
    for k in ("line_items", "fulfillment_details", "payment"):
        if k in d and isinstance(d[k], str):
            try:
                d[k] = json.loads(d[k])
            except Exception:
                pass
    return d


def list_orders():
    if not DB_PATH.exists():
        print(json.dumps({"merchant": MERCHANT_ID, "orders": [], "note": "No database yet"}))
        return
    with db() as conn:
        orders = conn.execute("SELECT * FROM orders ORDER BY created_at DESC").fetchall()
    print(json.dumps({"merchant": MERCHANT_ID, "orders": [_parse_json_fields(o) for o in orders]}, indent=2))


def show_order(order_id):
    if not DB_PATH.exists():
        print(json.dumps({"error": "no_database"}))
        sys.exit(1)
    with db() as conn:
        order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if not order:
        print(json.dumps({"error": "order_not_found", "order_id": order_id}))
        sys.exit(1)
    print(json.dumps({"merchant": MERCHANT_ID, "order": _parse_json_fields(order)}, indent=2))


def list_sessions():
    if not DB_PATH.exists():
        print(json.dumps({"merchant": MERCHANT_ID, "sessions": [], "note": "No database yet"}))
        return
    with db() as conn:
        sessions = conn.execute("SELECT * FROM checkout_sessions ORDER BY created_at DESC").fetchall()
    print(json.dumps({"merchant": MERCHANT_ID, "sessions": [_parse_json_fields(s) for s in sessions]}, indent=2))


def main():
    ap = argparse.ArgumentParser(description="Merchant order handler")
    sub = ap.add_subparsers(dest="command")

    sub.add_parser("list", help="List all orders")
    sub_show = sub.add_parser("show", help="Show a single order")
    sub_show.add_argument("order_id")
    sub.add_parser("sessions", help="List all checkout sessions")

    args = ap.parse_args()

    if args.command == "list":
        list_orders()
    elif args.command == "show":
        show_order(args.order_id)
    elif args.command == "sessions":
        list_sessions()
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
