#!/usr/bin/env python3
"""Compare products across multiple ACP merchants. Searches each merchant's feed and ranks by price."""

import argparse
import json
import os
import sys
import urllib.request
import urllib.parse

REGISTRY_HOST = os.environ.get("REGISTRY_HOST", "172.18.0.3")
REGISTRY_PORT = os.environ.get("REGISTRY_PORT", "8090")
REGISTRY_BASE = f"http://{REGISTRY_HOST}:{REGISTRY_PORT}"


def get(url):
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read())


def fetch_merchants():
    data = get(f"{REGISTRY_BASE}/merchants")
    return data.get("merchants", [])


def search_merchant(merchant, query, category=None):
    """Search a single merchant's product feed."""
    acp_url = merchant["acp_url"].rstrip("/")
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
        return {
            "merchant_id": merchant["id"],
            "merchant_name": merchant["name"],
            "acp_url": acp_url,
            "product_count": len(products),
            "products": products,
            "error": None,
        }
    except Exception as e:
        return {
            "merchant_id": merchant["id"],
            "merchant_name": merchant["name"],
            "acp_url": acp_url,
            "product_count": 0,
            "products": [],
            "error": str(e),
        }


def flatten_and_rank(results, budget=0):
    """Take search results from all merchants and produce a ranked list."""
    all_offers = []
    for r in results:
        if r["error"]:
            continue
        for p in r["products"]:
            variants = p.get("variants", [])
            if not variants:
                continue
            cheapest_variant = min(variants, key=lambda v: v["price"]["amount"])
            cheapest = cheapest_variant["price"]["amount"]
            offer = {
                "product_id": p["id"],
                "title": p["title"],
                "description": p.get("description", ""),
                "category": p.get("category", ""),
                "merchant_id": r["merchant_id"],
                "merchant_name": r["merchant_name"],
                "acp_url": r["acp_url"],
                "cheapest_price_myr_cents": cheapest,
                "cheapest_price_display": f"RM{cheapest / 100:.2f}",
                "variant_count": len(variants),
                "variant_id": cheapest_variant.get("id"),
                "variant_title": cheapest_variant.get("title", ""),
                "variant_available": cheapest_variant.get("availability", {}).get("available", True),
            }
            if budget <= 0 or cheapest <= budget:
                all_offers.append(offer)

    all_offers.sort(key=lambda x: x["cheapest_price_myr_cents"])
    return all_offers


def main():
    ap = argparse.ArgumentParser(description="Compare products across ACP merchants")
    ap.add_argument("--query", required=True, help="Search query")
    ap.add_argument("--category", default="")
    ap.add_argument("--budget", type=int, default=0, help="Max price in MYR cents")
    args = ap.parse_args()

    try:
        merchants = fetch_merchants()
    except Exception as e:
        print(json.dumps({"error": "registry_unreachable", "detail": str(e)}))
        sys.exit(1)

    results = [search_merchant(m, args.query, args.category) for m in merchants]
    ranked = flatten_and_rank(results, args.budget)

    print(json.dumps({
        "query": args.query,
        "category": args.category or None,
        "budget_myr_cents": args.budget if args.budget > 0 else None,
        "merchants_searched": len(merchants),
        "merchants_online": len([r for r in results if not r["error"]]),
        "total_matches": len(ranked),
        "best_offer": ranked[0] if ranked else None,
        "all_offers": ranked,
    }, indent=2))


if __name__ == "__main__":
    main()
