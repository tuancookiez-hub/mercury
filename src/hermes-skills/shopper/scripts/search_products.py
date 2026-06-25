#!/usr/bin/env python3
"""Search ACP product feeds. Can search a single merchant or all merchants via registry."""

import argparse
import json
import os
import sys
import urllib.request
import urllib.parse

REGISTRY_HOST = os.environ.get("REGISTRY_HOST", "172.18.0.3")
REGISTRY_PORT = os.environ.get("REGISTRY_PORT", "8090")
REGISTRY_BASE = f"http://{REGISTRY_HOST}:{REGISTRY_PORT}"

# Fallback to single-merchant mode if registry is unavailable
ACP_HOST = os.environ.get("ACP_HOST", "172.18.0.3")
ACP_PORT = os.environ.get("ACP_PORT", "8081")
ACP_BASE = f"http://{ACP_HOST}:{ACP_PORT}"


def get(url):
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read())


def fmt(products, merchant_info=None):
    out = []
    for p in products:
        variants = []
        for v in p.get("variants", []):
            price = v.get("price", {})
            avail = v.get("availability", {})
            variants.append({
                "id": v["id"],
                "title": v.get("title", ""),
                "price_myr_cents": price.get("amount", 0),
                "price_display": f"RM{price.get('amount', 0) / 100:.2f}",
                "available": avail.get("available", False),
                "options": {o["name"]: o["value"] for o in v.get("variant_options", [])},
            })
        cheapest = min((v["price_myr_cents"] for v in variants if v["available"]), default=0)
        entry = {
            "id": p["id"],
            "title": p["title"],
            "description": p.get("description", ""),
            "category": p.get("category", ""),
            "cheapest_price_myr_cents": cheapest,
            "cheapest_price_display": f"RM{cheapest / 100:.2f}",
            "variants": variants,
        }
        if merchant_info:
            entry["merchant"] = merchant_info
        out.append(entry)
    return out


def search_single(query, category):
    """Search a single merchant (fallback mode)."""
    params = {}
    if query:
        params["q"] = query
    if category:
        params["category"] = category
    qs = urllib.parse.urlencode(params)
    path = f"/acp/feed/products{'?' + qs if qs else ''}"
    try:
        data = get(f"{ACP_BASE}{path}")
    except Exception as e:
        print(json.dumps({"error": "fetch_failed", "detail": str(e), "url": f"{ACP_BASE}{path}"}))
        sys.exit(1)

    products = data.get("products", [])
    formatted = fmt(products)
    formatted.sort(key=lambda p: p["cheapest_price_myr_cents"])
    print(json.dumps({"merchant": data.get("merchant", {"id": "unknown"}), "products": formatted}, indent=2))


def search_all(query, category):
    """Search all merchants via the registry."""
    try:
        merchants_data = get(f"{REGISTRY_BASE}/merchants")
        merchants = merchants_data.get("merchants", [])
    except Exception as e:
        # Fallback to single-merchant mode
        return search_single(query, category)

    all_products = []
    for m in merchants:
        acp_url = m["acp_url"].rstrip("/")
        params = {}
        if query:
            params["q"] = query
        if category:
            params["category"] = category
        qs = urllib.parse.urlencode(params)
        url = f"{acp_url}/acp/feed/products{'?' + qs if qs else ''}"
        try:
            data = get(url)
            products = data.get("products", [])
            merchant_info = {"id": m["id"], "name": m["name"]}
            formatted = fmt(products, merchant_info)
            all_products.extend(formatted)
        except Exception:
            pass  # Skip unreachable merchants

    if args_budget > 0:
        all_products = [p for p in all_products if p["cheapest_price_myr_cents"] <= args_budget]

    all_products.sort(key=lambda p: p["cheapest_price_myr_cents"])
    print(json.dumps({"merchants_searched": len(merchants), "products": all_products}, indent=2))


args_budget = 0  # Module-level for closure access


def main():
    global args_budget
    ap = argparse.ArgumentParser()
    ap.add_argument("--query", default="")
    ap.add_argument("--category", default="")
    ap.add_argument("--budget", type=int, default=0, help="Max price in MYR cents (e.g. 20000 = RM200)")
    ap.add_argument("--merchant", default="", help="Search only this merchant ID (default: all via registry)")
    args = ap.parse_args()
    args_budget = args.budget

    if args.merchant:
        # Search a specific merchant
        try:
            merchants_data = get(f"{REGISTRY_BASE}/merchants")
            merchants = merchants_data.get("merchants", [])
            target = next((m for m in merchants if m["id"] == args.merchant), None)
            if not target:
                print(json.dumps({"error": "merchant_not_found", "merchant_id": args.merchant}))
                sys.exit(1)
            acp_url = target["acp_url"].rstrip("/")
        except Exception:
            # Fallback: use ACP_BASE
            acp_url = ACP_BASE

        params = {}
        if args.query:
            params["q"] = args.query
        if args.category:
            params["category"] = args.category
        qs = urllib.parse.urlencode(params)
        url = f"{acp_url}/acp/feed/products{'?' + qs if qs else ''}"
        try:
            data = get(url)
        except Exception as e:
            print(json.dumps({"error": "fetch_failed", "detail": str(e)}))
            sys.exit(1)

        products = data.get("products", [])
        merchant_info = data.get("merchant", {"id": args.merchant})
        formatted = fmt(products, merchant_info)

        if args.budget > 0:
            formatted = [p for p in formatted if p["cheapest_price_myr_cents"] <= args.budget]

        formatted.sort(key=lambda p: p["cheapest_price_myr_cents"])
        print(json.dumps({"merchant": merchant_info, "products": formatted}, indent=2))
    else:
        search_all(args.query, args.category)


if __name__ == "__main__":
    main()
