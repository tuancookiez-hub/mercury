# NousHackathon NOW — Nous Market / NemoClaw ACP Exchange

## Current State

**Single-command startup works.** After a PC reboot, run:

```bash
cd F:/HermesVision/NousHackathon
python scripts/orchestrator_start.py
```

Or double-click `scripts/Start Nous Market.bat`.

## Verified Working

- Merchant: `Nous Market` (bobs-pc-parts), 203 products, 5 warehouses, 10 categories.
- Buyer dashboard: `http://127.0.0.1:8095`.
- Merchant dashboard: `http://127.0.0.1:8096`.
- End-to-end LLM purchase: quote → confirm → Stripe test-card auto-pay → order confirmed.
- **Multi-warehouse order splitting**: a parent order is split into child orders by warehouse.
- **Demo scenario buttons**: Housewarming RM150 and Pantry RM80 one-click carts, LLM-planned from the live catalog, confirmed through the bridge.
- **Fulfillment status pipeline**: orders show `confirmed`/`packing`/`shipped`/`delivered` with warehouse badges and low-stock alerts.

## Recent Achievements

1. **Expanded supermarket catalog**: 203 products across 10 categories (snacks, beverages, household, personal-care, bakery, fresh-produce, frozen-foods, pantry-dry-goods, dairy, condiments).
2. **Fulfillment status pipeline**: `status` transitions and `fulfillment_status` tracking per order.
3. **Demo scenarios in buyer dashboard**: LLM selects a diverse category mix, host enforces budget, user clicks Pay Now, bridge executes each buy.
4. **Reasoning quirk fixed**: `reasoning: {enabled: false}` added to bridge LLM calls so Nemotron returns content instead of consuming all tokens on reasoning.
5. **README refreshed**: AI-to-AI Supermarket Commerce narrative, architecture diagrams, budget policy table preserved.
6. **End-to-end smoke test passed**: Housewarming scenario produced 8 parent orders totaling RM147.10; all orders visible in merchant dashboard.

## Last Good Test

```bash
cd F:/HermesVision/NousHackathon
python scripts/orchestrator_start.py

# In another terminal, run the smoke test:
python -c "
import urllib.request, json
# Housewarming demo
req = urllib.request.Request('http://127.0.0.1:8095/api/scenario', method='POST',
  data=json.dumps({'scenario': 'housewarming'}).encode(),
  headers={'Content-Type': 'application/json'})
s = json.loads(urllib.request.urlopen(req, timeout=240).read())
req2 = urllib.request.Request('http://127.0.0.1:8095/api/confirm_cart', method='POST',
  data=json.dumps({'cart': s['cart'], 'session_id': s['session_id']}).encode(),
  headers={'Content-Type': 'application/json'})
c = json.loads(urllib.request.urlopen(req2, timeout=240).read())
print(c['success'], c['order_count'], c['order_ids'])
"
```

## Next Steps

- Stabilize pantry scenario under the same iteration budget (occasionally still calls `check_policy` per item).
- Reduce demo scenario latency by making the LLM emit parallel `buy` calls or by batching policy checks.
- UI polish: loading spinners, per-item progress, and clearer error messages.
- Optional: B2B subscription demo, auto markdowns, dynamic pricing.
