#!/usr/bin/env python3
"""Catalog manager — list, search, and inspect products for this merchant."""

import argparse
import json
import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent.parent.parent.parent
MERCHANT_ID = os.environ.get("MERCHANT_ID", "bobs-pc-parts")
MERCHANT_PRODUCTS = os.environ.get("MERCHANT_PRODUCTS", "")

if MERCHANT_PRODUCTS:
    CATALOG_PATH = Path(MERCHANT_PRODUCTS)
    if not CATALOG_PATH.is_absolute():
        CATALOG_PATH = BASE_DIR / MERCHANT_PRODUCTS
else:
    CATALOG_PATH = BASE_DIR / "src" / "hermes-skills" / "merchants" / MERCHANT_ID / "products.json"


def load_catalog():
    with open(CATALOG_PATH, "r") as f:
        return json.load(f)


def list_products():
    catalog = load_catalog()
    out = []
    for p in catalog:
        # Sentinel audit 2026-06-21: skip products with no buyable variants
        # instead of crashing on min(empty)
        variant_amounts = [
            v["price"]["amount"]
            for v in p.get("variants", [])
            if isinstance(v.get("price", {}).get("amount"), int)
        ]
        if not variant_amounts:
            out.append({
                "id": p["id"],
                "title": p["title"],
                "category": p.get("category", ""),
                "cheapest_price_myr_cents": None,
                "cheapest_price_display": "—",
                "variant_count": 0,
                "buyable": False,
            })
            continue
        cheapest = min(variant_amounts)
        out.append({
            "id": p["id"],
            "title": p["title"],
            "category": p.get("category", ""),
            "cheapest_price_myr_cents": cheapest,
            "cheapest_price_display": f"RM{cheapest / 100:.2f}",
            "variant_count": len(p.get("variants", [])),
            "buyable": True,
        })
    print(json.dumps({"merchant": MERCHANT_ID, "products": out}, indent=2))


def search(query):
    catalog = load_catalog()
    q = query.lower()
    results = [
        p for p in catalog
        if q in p["title"].lower() or q in p.get("description", "").lower()
    ]
    print(json.dumps({"merchant": MERCHANT_ID, "query": query, "results": len(results), "products": results}, indent=2))


def show(product_id):
    """Return product JSON, or None if not found. Never calls sys.exit (Sentinel audit 2026-06-21)."""
    catalog = load_catalog()
    for p in catalog:
        if p["id"] == product_id:
            return {"merchant": MERCHANT_ID, "product": p}
    return {"error": "product_not_found", "product_id": product_id}


def main():
    ap = argparse.ArgumentParser(description="Merchant catalog manager")
    sub = ap.add_subparsers(dest="command")

    sub.add_parser("list", help="List all products")
    sub_search = sub.add_parser("search", help="Search products by keyword")
    sub_search.add_argument("query")
    sub_show = sub.add_parser("show", help="Show a single product")
    sub_show.add_argument("product_id")

    args = ap.parse_args()

    exit_code = 0
    if args.command == "list":
        list_products()
    elif args.command == "search":
        search(args.query)
    elif args.command == "show":
        result = show(args.product_id)
        print(json.dumps(result, indent=2))
        if "error" in result:
            exit_code = 1
    else:
        ap.print_help()
        exit_code = 1

    sys.exit(exit_code)


if __name__ == "__main__":
    main()
