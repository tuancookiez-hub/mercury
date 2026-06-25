# Nous Market Overnight Build Plan

**Goal:** Transform the NemoClaw ACP Exchange demo from "Bob's Fresh Market" (31 grocery SKUs) into **Nous Market**, an autonomous AI-driven supermarket with 100+ SKUs, multi-warehouse fulfillment, and automated business features.

**Theme:** Automated business — AI buyer, AI merchant, AI fulfillment, AI pricing.

**Deliverable by morning:**
- Rebranded merchant
- 100+ SKU catalog across 8 departments
- Multi-warehouse order splitting (fresh / frozen / pantry / etc.)
- B2B subscription demo (office lunch)
- Auto markdowns, low-stock alerts, dynamic pricing
- Updated dashboards showing parent/child orders and automation feed
- Live multi-warehouse purchase test passing
- `MORNING_REPORT.md` with curl outputs and next steps

**Files to touch:**
- `src/hermes-skills/merchants/bobs-pc-parts/products.json` → expanded catalog
- `src/hermes-skills/merchant/scripts/acp_server.py` → warehouse-aware orders, multi-warehouse split, pricing rules
- `src/hermes-skills/shopper/scripts/buyer_agent_bridge.py` → multi-warehouse intent, B2B subscription support
- `src/hermes-skills/merchant/scripts/merchant_agent_bridge.py` → autonomous pricing, low-stock alerts
- `src/hermes-skills/shopper/scripts/buyer_dashboard.py` → UI for parent/child orders, automation feed
- `src/hermes-skills/merchant/scripts/combined_merchant_dashboard.py` → warehouse KPIs, automation log
- `src/registry/main.py` → rebrand seed
- `config/merchants.json` → rebrand
- `src/hermes-skills/shopper/SKILL.md` and `src/hermes-skills/merchant/SKILL.md` → rebrand + expanded examples
- `README.md` → overview update

**Safety:** Preserve existing single-warehouse flow; multi-warehouse split only when line items span warehouses. All changes tested with live `curl` calls before marking done.

**Run mode:** Background terminal process with `notify_on_complete=true`. Started at 2026-06-26.
