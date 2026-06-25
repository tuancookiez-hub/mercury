# Handoff — NemoClaw ACP Exchange / NemoHermes buyer & merchant dashboards

**Date:** 2026-06-21
**Session:** Final stretch of the "make the UI match the design reference" thread. LLM agent loop, merchant LLM, hot-reload inventory, and end-to-end purchase are all working. The remaining work is making the UI itself fully functional (wiring dead buttons, adding the order book, real-time stats, polish).

## Goal

Build a polished, fully functional buyer dashboard at `http://127.0.0.1:8095` and a combined merchant dashboard at `http://127.0.0.1:8096` for the NemoClaw ACP Exchange AI-to-AI commerce demo. The visual aesthetic is **dark navy + NVIDIA green (`#76B900`) + Times New Roman bold serif for "Hermes"** — see the design reference and the on-screen feedback. The LLM agent, ACP tool loop, hot-reload catalog, and Stripe test-mode purchases are all working. The remaining gap is **the UI itself**: several buttons are dead, KPIs are hardcoded, and there's no order book view.

## Current State

### What's working (don't re-build)

- **Architecture**: two NemoClaw sandboxes. Buyer (`172.18.0.2`) runs the LLM-driven buyer bridge. Merchant (`172.18.0.3`) runs registry `:8090`, Bob ACP `:8081`, Alice ACP `:8082`, all bound only to that Docker IP — no host exposure. Host exposes only `8095` (buyer dashboard) and `8096` (combined merchant dashboard).
- **LLM agent loop**: `stepfun/step-3.7-flash:free` via the OpenShell L7 proxy at `10.200.0.1:3128` inside the buyer sandbox. Function-calling tool set covers discover, search, list, get, check_policy, buy, confirm, get_audit. The merchant LLM has list/get/update for products plus analytics (summary, top_products, recent_orders).
- **Hot-reload catalog**: `acp_server.py` watches `products.json` mtime; merchant LLM mutations write to disk atomically and the next request picks up the change.
- **End-to-end purchase**: "Buy a mouse from Bob" → LLM finds the Anker 555 USB-C Hub (or Logitech mouse) → asks confirmation → LLM calls `buy` tool → Stripe `pm_card_visa` auto-pay → order stored in SQLite, audit report written. Verified: `ord_a575d6639c83` (RM129 mouse) and `ord_7060addf823f` (RM50 gel pens) are in the DB.
- **NEMOHERMES branding** in both sidebars: "NEMO" in `#76b900` NVIDIA green, "HERMES" in `#EAF1FF` Soft White, Times New Roman bold serif.
- **Color palette locked in**: `--bg-deep #08111F`, `--bg-surface #0D1B2E`, `--bg-card #10233A`, `--border #243D63`, `--text #EAF1FF`, `--text-dim #9FB0C8`, `--text-muted #6F829D`, `--green #76B900`, `--green-soft #9FD356`.
- **NemoClaw logo** served at `/assets/logo.png` in both dashboards (the vintage manga-style illustration from the design reference).

### What's broken or missing (this is the new session's job)

1. **Accept Offer button is dead.** The `<button class="btn-accept" id="acceptBtn">` exists in the HTML but has **no click handler** wired up. Same for "Negotiate" and "Find Alternatives". The whole purchase currently relies on the user typing "confirm" in chat — the button is a dead prop.
2. **KPIs are hardcoded.** `kpi-offers` and `kpi-purchases` show `0` on load. `refreshPurchaseKpis()` exists but only runs after a purchase. No initial fetch. "Recent Activity" has 5 fake static items, not real events.
3. **No Order Book section in the new design.** The old version had a full table; the rewrite removed it. After a purchase the order exists in the DB and `/api/orders` returns it, but there's no UI to view it.
4. **Merchant dashboard's confirm flow is text-only.** The chat asks "should I proceed?" but there's no actual Accept Offer button in the merchant UI.
5. **No order details / audit report viewer.** The `/tmp/audit_*.md` is written in the buyer sandbox but never read by the UI.
6. **No error toasts or retry.** Failures just show "Error: <msg>" in the chat.
7. **No periodic refresh.** Stats go stale until the next user action.

## Files in Flight

Active files (new session should touch these):

- `F:\HermesVision\NousHackathon\src\hermes-skills\shopper\scripts\buyer_dashboard.py` — buyer HTTP server + embedded HTML/CSS/JS. The `DASHBOARD_TEMPLATE = r'''...'''` is the big block to edit. Function `_dashboard_html(self)` at line ~426 just returns the template now (no placeholder substitution needed).
- `F:\HermesVision\NousHackathon\src\hermes-skills\merchant\scripts\combined_merchant_dashboard.py` — same pattern. `DASHBOARD_HTML = """..."""` is the block to edit.

Other relevant files (read-only context):

- `F:\HermesVision\NousHackathon\src\hermes-skills\shopper\scripts\buyer_agent_bridge.py` — LLM agent loop for buyer. Has the `confirmed` field that already injects a "user already confirmed" system note into the LLM prompt.
- `F:\HermesVision\NousHackathon\src\hermes-skills\merchant\scripts\merchant_agent_bridge.py` — LLM agent loop for merchant.
- `F:\HermesVision\NousHackathon\src\hermes-skills\merchant\scripts\acp_server.py` — Bob/Alice ACP server. Has the analytics + inventory mutation endpoints.
- `F:\HermesVision\NousHackathon\src\registry\main.py` — merchant registry on `:8090`.
- `F:\HermesVision\NousHackathon\scripts\start_merchant_sandbox_servers.sh` — starts registry + 2 ACP servers + 2 merchant agents inside the merchant sandbox (container `openshell-nous-hackathon-merchant-3db6c3a3-3f5d-4ef9-9491-453569b082c1`, IP `172.18.0.3`).

## Changed

This session (mostly cosmetic / structural — the functionality was built in earlier sessions):

- `buyer_dashboard.py` — full DASHBOARD_TEMPLATE rewrite: new layout (260/center/360), Times New Roman bold for "Hermes", NEMOHERMES branding in sidebar, example welcome message with the Graphene Sheets 10:31 AM scenario, Restrained palette with #76B900 only on the word "Nemo", primary actions, verified states, online dots, route progress. Rounded corners reduced from 10-12px to 4-6px. "Hermes" in welcome message now uses binoculars icon. User message has delivered ✓✓ checkmarks. Removed giant top KPI cards, full-width "ACP Conversation" label bar, route status numbers 1-5, "Stripe test mode" text. Added `/assets/` route to serve the logo.
- `combined_merchant_dashboard.py` — same NEMOHERMES branding swap. Kept the old layout (still has the old aesthetic, not yet updated to the new premium layout).
- `acp_server.py` — added `get_catalog(refresh=False)` with mtime-based hot reload; added `GET /api/inventory/{summary,top_products,recent_orders}`; added `POST /api/inventory/{update,add}` for hot mutation; replaced all `CATALOG` references with `get_catalog()`.
- `buyer_dashboard.py` HTTP server — added `/assets/<name>` route that serves files from `src/hermes-skills/shopper/scripts/assets/` with path-traversal protection.
- `assets/logo.png` and `assets/` directories copied to both dashboard scripts' folders.
- `scripts/start_merchant_sandbox_servers.sh` — now also starts the two merchant agent bridges (Bob on `:8083`, Alice on `:8084`).
- `src/hermes-skills/merchant/scripts/merchant_agent_bridge.py` — full LLM-driven shop owner agent with `--serve` mode.
- `src/hermes-skills/shopper/scripts/buyer_agent_bridge.py` — full LLM-driven buyer agent with `confirmed` support.
- `src/hermes-skills/merchant/scripts/combined_merchant_dashboard.py` — combines both merchants with a shop selector.

## Failed Attempts

- **Adding `merchant-dashboard` network alias to the merchant container** — failed because the container was already connected to the `openshell-docker` network. Worked around by using the container's IP `172.18.0.3` directly.
- **Trying to reach `inference.local` from the Windows host** — fails with `getaddrinfo` error. The LLM proxy is only resolvable from inside the NemoClaw sandbox. Workaround: route LLM calls through the buyer sandbox, which can reach the proxy.
- **`docker cp` from a Windows host path to a container** — fails with "copying between containers is not supported" because the `cp` command is running with the Windows path syntax. Workaround: use a heredoc inside `docker exec bash -c` to write the request file directly into the sandbox.
- **The merchant sandbox's LLM call initially failed** because that sandbox doesn't have the OpenShell L7 proxy at `10.200.0.1:3128` (only the buyer sandbox does). Fixed by routing all LLM calls through the buyer sandbox.
- **Inline bash commands with embedded quotes** — repeatedly hit bash EOF errors. Workaround: write dedicated scripts to `C:\Users\tuanc\AppData\Local\Temp\` then `docker cp` them into the sandbox.

## Next Step (single thing to do first)

**Wire up the dead Accept Offer button.** That's P0 from the priority list below — without it, the most visible interactive element on the page does nothing. The fix:
1. In `buyer_dashboard.py`, after the `sendMessage()` function returns and a `buyCall` is detected, store the offer details and the last user query in module-level variables (e.g. `window._lastOffer`, `window._lastQuery`).
2. Add a click handler for `acceptBtn` that calls `POST /api/chat` with `{ query: window._lastQuery, confirmed: true }`. The LLM bridge already injects "user already confirmed" into the system prompt and proceeds to call the `buy` tool.
3. Same pattern for `negotiateBtn` and `alternativesBtn` — wrap the original query with a follow-up message ("negotiate a better price for …", "show me alternative options for …").
4. Wire the success path: when the LLM returns a `buy` tool result, show the order ID, add a "View order" link, and update the right-rail KPIs.

## Prioritized task list (P0 first)

- **P0** — Wire up Accept Offer / Negotiate / Find Alternatives buttons (see "Next Step" above).
- **P1** — Real-time stats: `refreshKpis()` + `refreshPurchaseKpis()` should run on initial load AND on a 10s interval. Populate "Recent Activity" from real order events (timestamp from `order.created_at`, title from `order.product_title`).
- **P2** — Add an **Order Book** section to the center body (below the route status). Fetch from `/api/orders`, render as compact cards (not the old giant table). On purchase, refresh the order book.
- **P3** — Merchant dashboard: show real recent orders in the right sidebar or a new section. Currently the dashboard's chat asks "should I proceed?" but there's no UI feedback when a buyer actually buys. The merchant LLM gets notified via its own `recent_orders` tool, but the UI doesn't show it.
- **P4** — Order details panel: click an order in the order book → see full details (Stripe PI, audit report path, order ID, merchant, product, quantity, total, status). The audit report (`/tmp/audit_*.md` in the buyer sandbox) should be readable in the UI.
- **P5** — Error handling: toast/notification system for non-chat errors, loading skeletons, retry buttons.
- **P6** — Settings page (or modal): Auto-Negotiate toggle (persisted to localStorage, changes what the LLM sees in its system prompt), spending limits, preferred sellers.
- **P7** — Polish: keyboard shortcuts (Enter to send, Esc to cancel), mobile responsive check, accessibility (focus traps, ARIA labels).

## Restart pattern

```bash
# Kill old dashboard processes
netstat -ano | grep ':8095\|:8096' | grep LISTENING | awk '{print $5}' | xargs -I {} taskkill //F //PID {}

# Restart both (use terminal background=true, no notify_on_complete)
cd F:/HermesVision/NousHackathon
python src/hermes-skills/shopper/scripts/buyer_dashboard.py
python src/hermes-skills/merchant/scripts/combined_merchant_dashboard.py

# For merchant servers inside the sandbox (if they died)
wsl.exe -d Ubuntu -- bash -lc 'docker exec openshell-nous-hackathon-merchant-3db6c3a3-3f5d-4ef9-9491-453569b082c1 bash /tmp/kill_merchant_servers.sh'
wsl.exe -d Ubuntu -- bash -lc 'docker exec -d openshell-nous-hackathon-merchant-3db6c3a3-3f5d-4ef9-9491-453569b082c1 bash /sandbox/project/scripts/start_merchant_sandbox_servers.sh'
```

## Test commands

```bash
# Health
curl http://127.0.0.1:8095/api/status
curl http://127.0.0.1:8096/api/status?merchant=bobs-pc-parts&port=8081

# Purchase (should work today, returns LLM message)
python -c "import urllib.request, json; r = urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:8095/api/chat', data=json.dumps({'query': 'Buy a mouse from Bob'}).encode(), headers={'Content-Type':'application/json'}), timeout=60); print(json.loads(r.read())['message'][:300])"

# Orders list
curl http://127.0.0.1:8095/api/orders | python -c "import sys, json; d = json.load(sys.stdin); print(len(d['orders']), 'orders')"

# Inventory mutation (via buyer sandbox proxy)
python -c "
import subprocess
container = 'openshell-nous-hackathon-hermes-26f49c29-b225-4b5b-8f5f-235f60517257'
out = subprocess.run(['wsl.exe', '-d', 'Ubuntu', '--', 'bash', '-lc', f'docker exec {container} curl -s --max-time 5 -X POST http://172.18.0.3:8081/api/inventory/update -H \"Content-Type: application/json\" -d \"{{\\\"product_id\\\":\\\"prod_mouse_logitech_g304\\\",\\\"variant_id\\\":\\\"sku_g304_black\\\",\\\"price_myr\\\":139.00}}\"'], capture_output=True, text=True, timeout=15)
print(out.stdout[:300])
"
```

## What NOT to do

- **Don't re-do the styling, colors, or branding** — they're locked in (NEMOHERMES, Times New Roman bold for Hermes, the 8-color palette, the new layout with conversation-as-hero + lower intent/offer cards + quiet route stepper). If you think something needs to change visually, confirm with the user first.
- **Don't refactor the LLM agent loops in `buyer_agent_bridge.py` or `merchant_agent_bridge.py`** — they work. The merchant LLM already supports inventory mutation, analytics queries, and the "ask the shop owner" pattern.
- **Don't add new features outside the P0–P7 list** unless the user asks. The brief is "fully functional" — meaning wire up the existing pieces, not build new ones.
- **Don't add authentication or rate limiting** — the demo is on localhost.
- **Don't expose new ports on the host** — only 8095 and 8096 are allowed. Everything else stays inside the sandboxes.

## Diagnostic command (run at session start)

```bash
# Verify both dashboards are up and the merchant servers are running
curl -s --max-time 5 http://127.0.0.1:8095/api/status | python -c "import sys, json; d = json.load(sys.stdin); print('buyer ok:', d.get('status'))"
curl -s --max-time 5 http://127.0.0.1:8096/api/status?merchant=bobs-pc-parts\&port=8081 | python -c "import sys, json; d = json.load(sys.stdin); print('merchant ok:', d.get('merchant_id'), 'revenue:', d.get('total_revenue_display'))"
wsl.exe -d Ubuntu -- bash -lc 'docker exec openshell-nous-hackathon-merchant-3db6c3a3-3f5d-4ef9-9491-453569b082c1 ss -tlnp 2>/dev/null | grep -E ":8090|:8081|:8082"'
```

Expected: `buyer ok: ok`, `merchant ok: bobs-pc-parts revenue: RM703.00`, and the `ss` command shows registry, Bob, and Alice listening on 172.18.0.3.

---

## New-session prompt (copy-paste this into the new session)

```
Read the handoff at F:\HermesVision\NousHackathon\handoff.md and continue from where we left off.

Context: We're polishing the NemoClaw ACP Exchange buyer & merchant dashboards. The LLM agent, ACP tool loop, hot-reload catalog, and end-to-end Stripe purchase are all working. The remaining gap is the UI itself — Accept Offer button is dead, KPIs are hardcoded, no order book view, no real-time updates.

What to do FIRST:
1. Read the handoff file in full
2. Run the diagnostic command at the bottom of the handoff to verify both dashboards and the merchant sandbox are up
3. P0: Wire up the Accept Offer / Negotiate / Find Alternatives buttons in `F:\HermesVision\NousHackathon\src\hermes-skills\shopper\scripts\buyer_dashboard.py` — the buttons exist in HTML but have no click handlers
4. Work through the P0→P7 priority list in the handoff

What NOT to do:
- Don't re-do the styling, colors, or NEMOHERMES branding — they're locked in
- Don't refactor the LLM agent loops in buyer_agent_bridge.py or merchant_agent_bridge.py — they work
- Don't add features outside the P0–P7 list
- Don't expose new host ports — only 8095 (buyer) and 8096 (merchant) are allowed
- Don't add authentication

Working directory: F:\HermesVision\NousHackathon
Sandbox: buyer = 172.18.0.2, merchant = 172.18.0.3 (container openshell-nous-hackathon-merchant-3db6c3a3-3f5d-4ef9-9491-453569b082c1)
LLM model: stepfun/step-3.7-flash:free via OpenShell proxy at 10.200.0.1:3128 (buyer sandbox only)
```


---

## Grocery Rebuild Update — 2026-06-24 (post-handoff)

The next session should read this section first if it finds the handoff is stale (Alice still mentioned, PC-part catalog still referenced).

### What changed

- **Single-shop focus**: Alice (`alices-office-supplies`) was **removed**. Only `bobs-pc-parts` remains. Tab selector in `combined_merchant_dashboard.py:1507` was reduced to a single tab. `MERCHANTS` (in `combined_merchant_dashboard.py:300-302`) and `MERCHANTS = _load_merchants_from_config() or MERCHANTS` (line 338) are single-element lists.
- **Renamed "Bob's PC Parts" to "Bob's Fresh Market"** in:
  - `combined_merchant_dashboard.py:301` (the `MERCHANTS` literal)
  - `combined_merchant_dashboard.py:1555` (tab `data-name` attribute)
  - `acp_server.py:38` (`MERCHANT_NAME` default)
  - `buyer_agent_bridge.py:45-46, 459-463` (system-prompt examples and tool list)
  - `buyer_dashboard.py:3084-3089, 3175-3176, 3361-3362, 3641` (parseIntentFromQuery, parseMerchantFromMessage, sellerNames, all the regex/option-fallbacks)
  - `src/registry/main.py:25-33` (seed entry)
  - `config/merchants.json` (full file)
  - `restart_bob.sh:9`
- **B2B seed removed**: the "Acme / Globex / Initech" demo companies are no longer auto-seeded in `_b2b_init()`. The function still creates the tables but does not insert sample rows. Users can create companies via `POST /api/companies`.
- **Grocery catalog**: `src/hermes-skills/merchants/bobs-pc-parts/products.json` rewritten with **31 SKUs** across 3 warehouses (fresh-produce, frozen-foods, pantry-dry-goods) and 6 categories (fresh-produce, dairy-eggs, bakery, pantry-dry-goods, frozen-foods, beverages). All items now have a `warehouse` field and (where applicable) a `perishable` flag + `shelf_life_days`. The merchant catalog container must be refreshed by re-copying the file into the merchant container:
  ```bash
  docker cp F:/HermesVision/NousHackathon/src/hermes-skills/merchants/bobs-pc-parts/products.json     openshell-nous-hackathon-merchant-XXX:/sandbox/project/src/hermes-skills/merchants/bobs-pc-parts/products.json
  # then restart Bob
  docker exec openshell-...-merchant bash /tmp/restart_bob.sh
  ```
- **Old orders cleared**: the 20 PC-part test orders were deleted from `acp_orders_bobs-pc-parts.db`. The DB is now clean and will accumulate new grocery orders from live traffic.

### What's still old (will confuse the next session)

- All the old "20 orders" / "$1800 revenue" / "Alice's Office Supplies" / "1 LLM agent" screenshots and descriptions in the **Current State** section above are **stale**. They reflect the pre-grocery-build state.
- The merchant dashboard has the `registry_merchants` widget hardcoded to 2 entries; that's a render-time lookup so it auto-updates.
- Several `bob's pc parts` strings remain in less-trafficked places (e.g. comments in `acp_server.py` line 1694+ for the refund endpoint documentation, README files, plan files). These are cosmetic.

### Key file:line references for resuming

- `F:/HermesVision/NousHackathon/src/hermes-skills/merchant/scripts/combined_merchant_dashboard.py:300-302, 338, 1507, 1555`
- `F:/HermesVision/NousHackathon/src/hermes-skills/merchants/bobs-pc-parts/products.json` (31 SKUs)
- `F:/HermesVision/NousHackathon/src/hermes-skills/merchant/scripts/acp_server.py:38, 1694+` (refund endpoint lives here, not in the dashboard)
- `F:/HermesVision/NousHackathon/src/hermes-skills/merchant/scripts/acp_server.py:803+` (refund endpoint + the `refund_id`/`refunded_at` schema columns)
- `F:/HermesVision/NousHackathon/src/registry/main.py:25-33` (single-merchant seed)
- `F:/HermesVision/NousHackathon/config/merchants.json` (full file, 1 merchant)

### Next steps if the user wants to continue building

- Multi-warehouse fulfillment: when an order is placed, the system should auto-split by warehouse (each warehouse ships separately). This is the main "real Enterprise" angle for a grocery chain.
- B2B company lunch subscriptions: re-introduce a B2B user with a Net 30 order for a workplace lunch.
- Inventory low-stock alerts: dashboard badge when any item's stock falls below 5 units.
- Per-item perishable/expiry tracking in the order pipeline.
- Pricing rules: bulk discount, B2B vs consumer pricing.

### Why this is here (and not the HyAtlas-Memory plan)

The persistent memory profile for this user is in **planning mode** for the HyAtlas-Memory L5/L6/L7 dashboard fix (see `F:/MemorySystem/.hermes/plans/hy-memory-dashboard-data-visibility.md`). The user explicitly said "do not act yet, root-cause first." This handoff update is for the **NousHackathon demo build**, which is a separate workstream the user chose to run in parallel. If the next session session-earches this and finds the memory profile, it should be aware of the active intent distinction.

The user explicitly said: "this current session is for the nous hackathon." So the HyAtlas plan is paused, and the grocery rebuild is the active thread.

