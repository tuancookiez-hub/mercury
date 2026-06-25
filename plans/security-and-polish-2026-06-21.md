# Security & Polish Plan — 2026-06-21

Source: Sentinel audit of 6 files (see prior message). Verification rules: every fix followed by a syntax check + (where possible) a curl smoke test. No LLM agent loop refactors. No new host ports. No auth (per handoff).

## Phase 0 — Re-dispatch Sentinel on the files it didn't get through

Last attempt timed out on the shell script. Re-dispatch with shorter timeout + dispatch the larger files that Sentinel only saw headers of:

- `scripts/start_bob_sandbox.sh`, `scripts/start_alice_sandbox.sh`, `scripts/start_merchant_sandbox_servers.sh` (separate calls, not directory)
- `src/hermes-skills/shopper/scripts/buy_product.py`, `confirm_order.py`, `discover_merchants.py`, `get_audit.py` (buyer tool scripts)
- `src/hermes-skills/merchant/scripts/catalog_manager.py`, `order_handler.py` (merchant helpers)

Use the `mixture-review-lite` wrapper when possible, fall back to direct `sentinel <file>`.

## Phase 1 — Tier 1 security fixes (must ship)

Each fix lands in the running services without changing the LLM agent or the wire format.

### 1.1 — Shell injection: shlex.quote() in all `bash -c` f-strings
- `src/hermes-skills/shopper/scripts/buyer_dashboard.py`
  - `_run_in_merchant_sandbox()` line ~92 — quote `{cmd}`
  - `execute_bridge()` line ~165, 185, 203, 213 — quote `{container_id}`, `{wsl_*_path}`, `{req_id}`
  - `_run_in_buyer_sandbox()` line ~63 — quote `{container_id}`
  - `_find_merchant_sandbox_container()` line ~67 — already in list form, OK
  - `_find_buyer_sandbox_container()` line ~46 — already in list form, OK
- `src/hermes-skills/merchant/scripts/combined_merchant_dashboard.py`
  - `find_buyer_sandbox()` line ~45
  - `fetch_merchant_status()` line ~135
  - `fetch_top_products()` line ~148
  - `fetch_recent_orders()` line ~158
- Verification: rerun the diagnostic + the buyer purchase flow.

### 1.2 — SSRF allowlist in `buyer_agent_bridge.py:tool_list_merchant_catalog`
- Add `ALLOWED_MERCHANT_HOSTS = {"172.18.0.3", "127.0.0.1"}` constant.
- Parse `acp_url`, reject if host not in allowlist.
- Reject schemes other than `http`/`https`.
- Verification: run a curl purchase.

### 1.3 — Bind `merchant_agent_bridge.py --serve` to 127.0.0.1 by default
- Currently: `ThreadedHTTPServer(("0.0.0.0", port), Handler)`.
- Change to read `--host` with default `"127.0.0.1"`.
- Verification: the merchant agent bridge inside the sandbox is reachable on `127.0.0.1:8083` (Bob) / `127.0.0.1:8084` (Alice) per the handoff — host flag defaults to sandbox loopback, no behavior change.

### 1.4 — Path traversal: use `Path.resolve().is_relative_to()`
- `buyer_dashboard.py:328-344` (assets route).
- `combined_merchant_dashboard.py:743-756` (assets route).
- Verification: hit `/assets/logo.png` (200) and `/assets/../.env` (404).

### 1.5 — Tool arg validation in `buyer_agent_bridge.py:_execute_tool`
- Replace `args["product_id"]` etc. with `args.get("product_id", "")` + return error dict on missing/empty.
- Range check: `quantity` int >= 1, `budget_myr_cents` int >= 0.
- Verification: curl `/api/chat` with a query that triggers `buy` — should still work.

### 1.6 — Dedup container discovery
- `buyer_dashboard.py` has 3 near-identical `_find_*_container()` functions.
- Replace with one `_find_container(name: str) -> str` that does the docker ps query and returns the container id.
- Update callers.
- Verification: buyer + merchant dashboards both still respond to `/api/status`.

### 1.7 — JSON parse try/except in `registry/main.py:_read_body`
- Wrap `json.loads(...)` in try/except → return 400.
- Verification: `curl -X POST http://172.18.0.3:8090/merchants -d 'not json'` → 400.

## Phase 2 — Tier 2 operational hardening

### 2.1 — Idempotency key on `/api/confirm`
- Buyer sends `Idempotency-Key` header (uuid4).
- Server tracks seen keys in a TTL dict (e.g. 5 min).
- Replay returns the original response, doesn't double-charge.
- Verification: click Accept Offer twice quickly → only 1 order row, 1 PaymentIntent.

### 2.2 — Restrict CORS on registry
- Replace `Access-Control-Allow-Origin: *` with `Access-Control-Allow-Origin: http://127.0.0.1:8095` (or env-configurable list).
- Skip — `Access-Control-Allow-Origin: *` is actually fine for a localhost-only service. Document instead.
- Action: add a comment in `registry/main.py` explaining why `*` is acceptable here.

### 2.3 — Cap `ORDER_HISTORY` at 200
- `buyer_dashboard.py:ORDER_HISTORY.append(...)` → also `.pop(0)` if `len > 200`.
- Verification: trigger 5+ purchases, check `len(ORDER_HISTORY) <= 200`.

### 2.4 — `try/finally` for temp file cleanup in `combined_merchant_dashboard.py`
- The file-bridge helpers leak temp files on exception paths.
- Wrap each `docker exec + docker cp` in try/finally.
- Verification: check `.tmp/` size after a few requests.

### 2.5 — Replace bare `except: pass` with logged handling
- `buyer_dashboard.py` line ~262 (fetch_all_orders) and the bridge cleanup paths.
- `combined_merchant_dashboard.py` line ~125 etc.
- Action: `import logging`; `logging.getLogger(__name__)`; replace `pass` with `logging.warning("…", exc_info=False)`.

## Phase 3 — Dashboard polish (P5, P6, P7 from the handoff)

### 3.1 — P5: error toasts + loading skeletons + retry buttons
- Add `.toast` component (top-right, 4s auto-dismiss, 4 variants: error / success / info / warning).
- Add skeleton placeholders inside `#chat`, `#orderbookGrid`, `#recent-orders-feed` while data is loading.
- Add "Retry" button in the error chat message.
- Hook to `addHermesMessage('…', {error: true})` for the error path.

### 3.2 — P6: settings modal with working localStorage persistence
- Replace the 4 decorative `Quick Settings` rows in the right sidebar with clickable items that open a `<SettingsModal>`.
- Settings fields:
  - Auto-Negotiate toggle (off by default, persisted)
  - Daily spending cap (numeric, persisted, applied by the LLM via system prompt injection)
  - Preferred seller (dropdown of known merchants, persisted)
- Persist via `localStorage` under a single `nemohermes:settings` key.
- Inject the settings into the LLM system prompt via a hidden request field.

### 3.3 — P7: keyboard + ARIA + responsive
- Already have Esc-to-close modal. Add:
  - `Enter` to send (done), `Shift+Enter` for newline in future (skip — single-line input).
  - Tab focus traps in the order details modal.
  - ARIA: `aria-live="polite"` on `#chat`, `aria-label` on all icon-only buttons.
  - Responsive: at < 1100px viewport, collapse the right sidebar into a slide-out.

### 3.4 — Polish: working "view order" link from chat
- The chat's "View order details →" link from P0 currently has `href="#"` and no click handler.
- Wire it to call `showOrderDetails(orderId)`.

## Phase 4 — Verify everything

After all phases, run the full smoke test:
1. `curl http://127.0.0.1:8095/api/status` → ok
2. `curl http://127.0.0.1:8096/api/status?merchant=bobs-pc-parts&port=8081` → ok
3. `wsl.exe -d Ubuntu -- bash -lc 'docker exec <merchant> ss -tlnp | grep 8081\|8082\|8090'` → all listening
4. `python -c "import urllib.request, json; …"` purchase flow → real order created
5. Click Accept Offer in browser → idempotent (1 order, 1 PI)
6. Open settings modal, toggle Auto-Negotiate → reload page → still toggled
7. Click an order card → modal opens with full details + audit
8. `curl -X POST http://172.18.0.3:8090/merchants -d 'not json'` → 400 (not 500)

## Execution strategy

Use `delegate_task` with subagents for parallelizable work. Sentinel re-dispatch runs concurrently. Tier 1 fixes are independent — can fan out across 3-4 agents. Tier 2 fixes mostly touch buyer_dashboard.py — do sequentially in main session. Phase 3 (dashboard) is one agent's work, no LLM-agent-loop risk.

Order:
1. Re-dispatch remaining Sentinel calls (background)
2. Tier 1 fixes (delegate, parallel where possible)
3. Tier 2 fixes (main session, sequential — touches many parts of buyer_dashboard.py)
4. Phase 3 dashboard polish (delegate)
5. Final smoke test

## What I will NOT do

- Refactor LLM agent loops in either bridge (per handoff)
- Add authentication (per handoff)
- Open new host ports (per handoff)
- Touch `products.json` files or other user data
- Touch the color palette / branding (per handoff)
- Modify the existing 3-column 260/center/360 grid (would need redoing the whole design language)

## Files I will modify

- `src/hermes-skills/shopper/scripts/buyer_dashboard.py` — most fixes land here
- `src/hermes-skills/merchant/scripts/combined_merchant_dashboard.py` — shlex, dedup, logging
- `src/hermes-skills/merchant/scripts/acp_server.py` — Phase 1.1 already done; add idempotency hook
- `src/hermes-skills/shopper/scripts/buyer_agent_bridge.py` — SSRF, tool arg validation
- `src/hermes-skills/merchant/scripts/merchant_agent_bridge.py` — bind 127.0.0.1, arg validation
- `src/registry/main.py` — JSON parse try/except, 409 on duplicate, CORS comment

That's the plan. Executing.
