#!/usr/bin/env python3
"""Discover ACP merchants via the registry. Returns JSON list of merchants + their ACP discovery docs."""

import argparse
import json
import os
import sys
import urllib.request

REGISTRY_HOST = os.environ.get("REGISTRY_HOST", "172.18.0.3")
REGISTRY_PORT = os.environ.get("REGISTRY_PORT", "8090")
REGISTRY_BASE = f"http://{REGISTRY_HOST}:{REGISTRY_PORT}"


def get(path):
    url = f"{REGISTRY_BASE}{path}"
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read())


def discover():
    """Query registry for all merchants, then fetch each merchant's ACP discovery doc."""
    try:
        data = get("/merchants")
    except Exception as e:
        print(json.dumps({"error": "registry_unreachable", "detail": str(e), "registry_url": REGISTRY_BASE}))
        sys.exit(1)

    merchants = data.get("merchants", [])
    results = []

    for m in merchants:
        entry = {
            "id": m.get("id"),
            "name": m.get("name"),
            "category": m.get("category"),
            "acp_url": m.get("acp_url"),
            "status": m.get("status"),
            "discovery": None,
            "online": False,
        }
        try:
            # Fetch ACP discovery doc
            discovery_url = m["acp_url"].rstrip("/") + "/.well-known/acp.json"
            req = urllib.request.Request(discovery_url, method="GET")
            with urllib.request.urlopen(req, timeout=5) as resp:
                entry["discovery"] = json.loads(resp.read())
                entry["online"] = True
        except Exception as e:
            entry["discovery_error"] = str(e)
            entry["online"] = False

        results.append(entry)

    print(json.dumps({
        "registry": REGISTRY_BASE,
        "total_merchants": len(results),
        "online_merchants": len([r for r in results if r["online"]]),
        "merchants": results,
    }, indent=2))


def main():
    ap = argparse.ArgumentParser(description="Discover ACP merchants from the registry")
    ap.add_argument("--verbose", action="store_true", help="Include full discovery docs")
    args = ap.parse_args()

    discover()


if __name__ == "__main__":
    main()
