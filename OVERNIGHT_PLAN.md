# Nous Market Roadmap

**Goal:** Transform the NemoClaw ACP Exchange demo into **Nous Market**, an autonomous AI-driven supermarket with multi-warehouse fulfillment and automated business features.

**Status:** Phase 1 complete (rebrand, 100+ SKUs, multi-warehouse splitting, reliable startup).

## Completed

- Rebranded merchant to **Nous Market**.
- Expanded catalog to **122 products** across 3 warehouses.
- Implemented **multi-warehouse order splitting**: parent + child orders by warehouse.
- Built **single-command startup** (`python scripts/orchestrator_start.py` or `scripts/Start Nous Market.bat`).
- Fixed buyer bridge to run **inside the buyer NemoClaw sandbox**.
- Updated buyer and merchant dashboards for parent/child orders and warehouse badges.
- Verified end-to-end LLM purchase and family dinner demo.

## Next Steps

- **UI/UX polish**: loading states, error toasts, cleaner styling.
- **Per-warehouse fulfillment status**: add a fulfillment tab/status to the merchant dashboard.
- **B2B subscription demo** (office lunch): subscription cart, recurring billing.
- **Auto markdowns / low-stock alerts / dynamic pricing**: merchant-agent automation.
- **Automation feed**: dashboard log of agent actions (price changes, restock alerts).
- **README update**: refresh project overview for the Nous Market story.

**Safety:** Preserve existing single-warehouse flow; multi-warehouse split only when line items span warehouses. All changes tested with live `curl` calls before marking done.
