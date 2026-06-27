"""
End-to-end ACP loop integration test for the NemoHermes merchant server.

Walks the full Agentic Commerce Protocol flow:
  1. GET  /acp/feed/products               -> discover real product IDs
  2. POST /acp/checkout_sessions (auto_pay) -> creates parent + child orders
  3. GET  /acp/orders/<parent_id>          -> parent with child_orders
  4. GET  /acp/fulfillment                 -> new orders in fulfillment list
  5. GET  /acp/audit/<parent_id>           -> non-empty audit string
  6. GET  /acp/warehouses                  -> >= 3 warehouses
  7. POST /api/order/<child_id>/fulfillment_status -> advance child

Each step prints PASS/FAIL with a one-line summary. Exit code is 0 only
if every step passed.
"""

import json
import sys
import time
import urllib.request
import urllib.error

BASE = "http://127.0.0.1:8081"
TIMEOUT = 30

results = []  # list of (step, passed, detail)


def http(method, path, body=None):
    """Thin JSON HTTP client. Returns (status_code, parsed_json_or_text)."""
    url = f"{BASE}{path}"
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read().decode("utf-8")
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError:
                return resp.status, raw
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8")
        try:
            return e.code, json.loads(raw)
        except json.JSONDecodeError:
            return e.code, raw


def record(step, passed, detail=""):
    results.append((step, passed, detail))
    tag = "PASS" if passed else "FAIL"
    print(f"  [{tag}] {step} :: {detail}")


def pick_two_items(products):
    """Pick one in_stock product from each of two different warehouses."""
    want_warehouses = ["fresh-produce", "frozen-foods"]
    chosen = {}
    for p in products:
        wh = p.get("warehouse")
        if wh not in want_warehouses:
            continue
        if wh in chosen:
            continue
        # need a variant with stock
        for v in p.get("variants", []):
            avail = v.get("availability", {})
            stock = avail.get("stock", 0)
            if avail.get("available") and stock > 0:
                chosen[wh] = {
                    "id": p["id"],
                    "variant_id": v["id"],
                    "title": p["title"],
                    "warehouse": wh,
                    "price": v["price"],
                }
                break
    if len(chosen) < 2:
        return None
    return [chosen[want_warehouses[0]], chosen[want_warehouses[1]]]


def main():
    print("=" * 70)
    print(f"ACP end-to-end loop test against {BASE}")
    print("=" * 70)

    # ---- Step 0: catalog discovery --------------------------------------
    print("\n[0] Discovering catalog")
    status, body = http("GET", "/acp/feed/products")
    if status != 200 or not isinstance(body, dict) or "products" not in body:
        record("catalog_discovery", False, f"status={status} body={str(body)[:200]}")
        return finalize()
    products = body["products"]
    warehouse_set = sorted({p.get("warehouse") for p in products})
    print(f"  found {len(products)} products across {len(warehouse_set)} warehouses: {warehouse_set}")
    items = pick_two_items(products)
    if not items:
        record("catalog_discovery", False, f"could not find one item in each of {warehouse_set[:2]}")
        return finalize()
    print(f"  picked: {items[0]['title']} ({items[0]['warehouse']})")
    print(f"        + {items[1]['title']} ({items[1]['warehouse']})")
    record("catalog_discovery", True, f"{len(products)} products, picked 2 from different warehouses")

    # ---- Step 1: create checkout session with auto_pay ------------------
    print("\n[1] Creating checkout session (auto_pay=true)")
    payload = {
        "auto_pay": True,
        "currency": "MYR",
        "line_items": [
            {"id": items[0]["id"], "variant_id": items[0]["variant_id"], "quantity": 1},
            {"id": items[1]["id"], "variant_id": items[1]["variant_id"], "quantity": 1},
        ],
        "buyer": {"name": "Hermes Test", "email": "[email protected]"},
        "fulfillment_details": {
            "name": "Hermes Test",
            "email": "[email protected]",
            "address": "1 Test Lane, Kuala Lumpur, Malaysia",
        },
    }
    status, session = http("POST", "/acp/checkout_sessions", body=payload)
    if status not in (200, 201) or not isinstance(session, dict):
        record("create_checkout_session", False, f"status={status} body={str(session)[:300]}")
        return finalize()
    if "error" in session:
        record("create_checkout_session", False, f"server returned error: {session}")
        return finalize()
    parent_id = session.get("order_id")
    session_id = session.get("id")
    child_orders = session.get("child_orders", [])
    if not parent_id:
        record("create_checkout_session", False, f"no order_id in response: keys={list(session.keys())}")
        return finalize()
    if not child_orders:
        record("create_checkout_session", False, "response missing child_orders array")
        return finalize()
    record("create_checkout_session", True,
           f"parent={parent_id} session={session_id} children={len(child_orders)}")
    time.sleep(0.3)

    # ---- Step 2: verify child_orders have different warehouse values -----
    print("\n[2] Verifying child_orders have different warehouse values")
    warehouses_on_children = [c.get("warehouse") for c in child_orders]
    distinct_warehouses = set(warehouses_on_children)
    child_ids = [c.get("order_id") for c in child_orders]
    if len(distinct_warehouses) >= 2:
        record("child_orders_warehouses", True,
               f"distinct warehouses={sorted(distinct_warehouses)} across {len(child_orders)} children")
    else:
        record("child_orders_warehouses", False,
               f"only {len(distinct_warehouses)} warehouse(s) across children: {warehouses_on_children}")

    # ---- Step 3: fetch parent order and confirm child_orders are listed -
    print("\n[3] Fetching parent order via GET /acp/orders/<parent_id>")
    status, parent = http("GET", f"/acp/orders/{parent_id}")
    if status != 200 or not isinstance(parent, dict):
        record("fetch_parent_order", False, f"status={status} body={str(parent)[:300]}")
        return finalize()
    parent_child_orders = parent.get("child_orders", [])
    if not parent_child_orders:
        record("fetch_parent_order", False, f"parent missing child_orders: keys={list(parent.keys())}")
        return finalize()
    parent_child_ids = [c.get("id") for c in parent_child_orders if isinstance(c, dict)]
    # confirm each child is present
    missing = [cid for cid in child_ids if cid not in parent_child_ids]
    if missing:
        record("fetch_parent_order", False, f"parent missing children: {missing}")
    else:
        record("fetch_parent_order", True,
               f"parent has {len(parent_child_orders)} child_orders matching checkout response")

    # ---- Step 4: fulfillment list contains the new orders ---------------
    print("\n[4] Fetching fulfillment list via GET /acp/fulfillment")
    status, fulfill = http("GET", "/acp/fulfillment")
    if status != 200 or not isinstance(fulfill, dict) or "fulfillment" not in fulfill:
        record("fulfillment_list", False, f"status={status} body={str(fulfill)[:200]}")
        return finalize()
    fulfill_items = fulfill["fulfillment"]
    fulfill_ids = {it.get("id") for it in fulfill_items if isinstance(it, dict)}
    found_parent = parent_id in fulfill_ids
    found_children = [cid for cid in child_ids if cid in fulfill_ids]
    if found_children:
        record("fulfillment_list", True,
               f"found {len(found_children)}/{len(child_ids)} child orders (parent_listed={found_parent})")
    else:
        record("fulfillment_list", False,
               f"no new child orders in fulfillment list (parent_listed={found_parent}, "
               f"checked={child_ids})")

    # ---- Step 5: audit string for the parent order ----------------------
    print("\n[5] Fetching audit via GET /acp/audit/<parent_id>")
    status, audit_resp = http("GET", f"/acp/audit/{parent_id}")
    if status != 200 or not isinstance(audit_resp, dict):
        record("audit_string", False, f"status={status} body={str(audit_resp)[:200]}")
    else:
        audit_str = audit_resp.get("audit", "")
        if not audit_str or not isinstance(audit_str, str):
            record("audit_string", False, f"audit not a non-empty string: {audit_resp!r}")
        else:
            record("audit_string", True, f"audit length={len(audit_str)} chars (head='{audit_str[:60]}...')")

    # ---- Step 6: warehouses endpoint, >= 3 warehouses -------------------
    print("\n[6] Fetching warehouses via GET /acp/warehouses")
    status, wh_resp = http("GET", "/acp/warehouses")
    if status != 200 or not isinstance(wh_resp, dict) or "warehouses" not in wh_resp:
        record("warehouses_list", False, f"status={status} body={str(wh_resp)[:200]}")
    else:
        whs = wh_resp["warehouses"]
        if len(whs) >= 3:
            ids = [w.get("id") for w in whs]
            record("warehouses_list", True, f"{len(whs)} warehouses: {ids}")
        else:
            record("warehouses_list", False, f"only {len(whs)} warehouses (need >= 3): {whs}")

    # ---- Step 7: advance fulfillment status on a child order ------------
    print("\n[7] Advancing fulfillment status on a child order")
    target_child = child_ids[0]
    # capture initial status from fulfillment list
    initial_status = None
    for it in fulfill_items:
        if it.get("id") == target_child:
            initial_status = it.get("fulfillment_status")
            break
    status, adv_resp = http("POST", f"/api/order/{target_child}/fulfillment_status",
                            body={"status": "advance"})
    if status != 200 or not isinstance(adv_resp, dict):
        record("advance_fulfillment", False, f"status={status} body={str(adv_resp)[:200]}")
    else:
        new_status = adv_resp.get("fulfillment_status")
        if not new_status:
            record("advance_fulfillment", False, f"no fulfillment_status in response: {adv_resp}")
        elif initial_status and new_status == initial_status:
            record("advance_fulfillment", False,
                   f"status did not change (was {initial_status}, now {new_status})")
        else:
            record("advance_fulfillment", True,
                   f"child {target_child}: {initial_status} -> {new_status}")

    return finalize()


def finalize():
    print("\n" + "=" * 70)
    print("SUMMARY")
    print("=" * 70)
    passed = sum(1 for _, p, _ in results if p)
    total = len(results)
    for step, p, detail in results:
        tag = "PASS" if p else "FAIL"
        print(f"  [{tag}] {step}")
    print(f"\n  {passed}/{total} steps passed")
    print("=" * 70)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
