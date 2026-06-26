# Nous Market Build Report

Updated at 2026-06-26.

## What Got Built

- Rebranded merchant from "Bob's Fresh Market" to **Nous Market**.
- Expanded catalog to **122 products** across 3 warehouses.
- Implemented **multi-warehouse order splitting**: parent order + child orders per warehouse.
- Built a **single-command startup** for Windows:
  - `python scripts/orchestrator_start.py`
  - or double-click `scripts/Start Nous Market.bat`
- Fixed buyer bridge to run **inside the buyer NemoClaw sandbox** so it can reach the LLM proxy.
- Updated buyer and merchant dashboards to show parent/child orders and warehouse badges.

## Verified Working

- Buyer dashboard: `http://127.0.0.1:8095`
- Merchant dashboard: `http://127.0.0.1:8096`
- Registry: `http://127.0.0.1:8090`
- Nous Market ACP: `http://127.0.0.1:8081`
- End-to-end LLM purchase: quote → confirm → Stripe test-card auto-pay → order confirmed.
- Family dinner demo test passed: cart with items from `fresh-produce`, `pantry-dry-goods`, and `frozen-foods` produced parent + 3 child orders.

## Next Steps

- UI/UX polish (loading states, error toasts, cleaner styling).
- Add per-warehouse fulfillment status to merchant dashboard.
- Optional: B2B subscription demo (office lunch), auto markdowns, dynamic pricing.
