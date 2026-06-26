# NousHackathon NOW — Nous Market / NemoClaw ACP Exchange

## Current State

**Single-command startup works.** After a PC reboot, run:

```bash
cd F:/HermesVision/NousHackathon
python scripts/orchestrator_start.py
```

Or double-click `scripts/Start Nous Market.bat`.

## Verified Working

- Merchant: `Nous Market` (bobs-pc-parts), 122 products, 3 warehouses.
- Buyer dashboard: `http://127.0.0.1:8095`.
- Merchant dashboard: `http://127.0.0.1:8096`.
- End-to-end LLM purchase: quote → confirm → Stripe test-card auto-pay → order confirmed.
- **Multi-warehouse order splitting**: a parent order is split into child orders by warehouse.
- **Family dinner demo test passed**: cart with items from `fresh-produce`, `pantry-dry-goods`, and `frozen-foods` produced parent `ord_a01f720ea670` + 3 child orders.

## Recent Achievements

1. **Reliable startup**: `scripts/orchestrator_start.py` + `Start Nous Market.bat`.
2. **Merchant ACP bound to 0.0.0.0** so it is reachable from the buyer sandbox.
3. **Buyer bridge runs inside the buyer sandbox** to reach the NemoClaw LLM proxy at `inference.local`.
4. **Buyer dashboard passes the Nous API key** into the sandbox via `docker cp`.
5. **Multi-warehouse order model**: added `parent_order_id` and `warehouse` columns to `orders`.
6. **Checkout auto-split**: `ACPCheckout.create_session` groups line items by warehouse and creates one child order per warehouse.
7. **Dashboards updated**: order cards/tables show warehouse badges, detail pages show child shipments.
8. **Stats no longer double-count**: `order_count`, `revenue`, and `top_products` only count parent orders.

## Last Good Test

```bash
curl http://127.0.0.1:8095/api/status
python scripts/orchestrator_start.py

# Family dinner cart (one item per warehouse)
curl -s -X POST http://127.0.0.1:8081/acp/checkout_sessions \
  -H "Content-Type: application/json" \
  -d '{"currency":"MYR","auto_pay":true,"line_items":[{"id":"prod_001","variant_id":"sku_001","quantity":1},{"id":"prod_053","variant_id":"sku_053","quantity":1},{"id":"prod_061","variant_id":"sku_061","quantity":1}]}'
```

## Next Steps

- Polish UI/UX (better styling, loading states, error toasts).
- Add per-warehouse inventory management features.
- Build a real family-dinner conversational demo via the buyer dashboard chat.
