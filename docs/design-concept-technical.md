# Mercury ACP Exchange — Project Brief (Technical)

> **Purpose:** Engineering facts for technical appendix slides/diagrams. **Not** a visual style guide — feed your image generator separately. Pair with `design-concept-summary.md` for pitch copy.
>
> **Catchline:** *Mercury with NemoHermes*

---

## System identity

| Item | Value |
|------|--------|
| Repo | `NousHackathon` |
| Public name | **Mercury** ACP Exchange |
| Buyer agent | **NemoHermes** (`shopper` Hermes skill) |
| Merchant agent | **Hermes Merchant** (`merchant` / `acp-merchant` skill) |
| Protocol | ACP — checkout sessions, orders, fulfillment, exchange trace |
| Isolation | NemoClaw / OpenShell Docker sandboxes + `config/nemoclaw-policy-*.yaml` |
| Payments | Stripe test per merchant (`STRIPE_SECRET_KEY_BOB` / `_ALICE`) in `acp_server.py` only |
| LLM | OpenAI-compatible `https://inference.local/v1` via buyer sandbox proxy `10.200.0.1:3128` |

---

## Port map (demo)

| Port | Service | Notes |
|------|---------|--------|
| **8095** | `buyer_dashboard.py` | Host — chat, intent API, cart, confirm |
| **8096** | `combined_merchant_dashboard.py` | Host — Merchant Console, Bob/Alice |
| **8097** | `exchange_theater.py` | Host — proxies `GET /api/exchange/recent` from ACP |
| **8090** | `registry/main.py` | Merchant sandbox — in-memory merchant directory |
| **8081** | `acp_server.py` (Bob) | ACP + Stripe + SQLite + exchange trace |
| **8082** | `acp_server.py` (Alice) | Second tenant |
| **8083** / **8084** | `merchant_agent_bridge.py --serve` | Per-merchant shop-owner LLM HTTP |

**Sandbox IPs (demo):** buyer `172.18.0.2`, merchant `172.18.0.3`.

**Process management:** `scripts/supervisor.py` · `scripts/start_demo.ps1` · `scripts/sync_merchant_acp.ps1` · `scripts/reset_demo_state.py`.

---

## Frontend vs backend

### Host (thin UI — no LLM, no Stripe in browser)

| File | Role |
|------|------|
| `src/hermes-skills/shopper/scripts/buyer_dashboard.py` | Relay to buyer sandbox via WSL `docker exec` + `.tmp/` JSON bridge |
| `src/hermes-skills/merchant/scripts/combined_merchant_dashboard.py` | HTTP to merchant sandbox ACP + agent |
| `src/hermes-skills/merchant/scripts/exchange_theater.py` | Poll ACP exchange feed for UI |

### Buyer sandbox (`172.18.0.2`)

| Component | Role |
|-----------|------|
| `buyer_agent_bridge.py` | LLM tool loop when used; honors `confirmed` in request JSON |
| Tool scripts | `discover_merchants`, `search_products`, `compare_products`, `check_policy`, `buy_product`, `confirm_order`, `get_audit` |
| Dashboard-only paths | **Hybrid buyer:** pre-LLM handlers (instant catalog FAQ) + `POST /api/intent` LLM cart parser on host dashboard |

### Merchant sandbox (`172.18.0.3`)

| Component | Role |
|-----------|------|
| `acp_server.py` | ACP HTTP, Stripe SDK, SQLite orders, `products.json` hot-reload, fulfillment, `/api/exchange/recent` |
| `merchant_agent_bridge.py` | Tools: catalog, analytics, `list_fulfillments`, `advance_fulfillment`, inventory mutations (confirm-gated) |

---

## Data stores

| Store | Location |
|-------|----------|
| Catalog | `src/hermes-skills/merchants/{id}/products.json` |
| Orders + fulfillment | `data/acp_orders_{merchant_id}.db` |
| Registry | RAM (`registry/main.py`) |
| Bridge / audit temp | `.tmp/`, container `/tmp` — `buyer_request_*.json`, `audit_*.md` |

**Demo scale (typical):** 203 products, 152+ historical orders; reset script clears for clean recording.

---

## End-to-end purchase (happy path — auto-pay)

1. Browser `POST :8095/api/chat` or intent flow → dashboard writes bridge JSON → `docker exec` → `buyer_agent_bridge.py` and/or dashboard-side intent/checkout code.
2. Discover: `GET :8090/merchants` → `GET :8081|:8082` catalog/search.
3. `check_policy` (local) → offer shown → user confirms.
4. `POST :808x/acp/checkout_sessions` with `auto_pay: true` → Stripe `PaymentIntent` + `pm_card_visa` → order row + exchange events.
5. `get_audit` / buyer UI tool trace → theater rows (`SHOPPER_AGENT`, `MERCHANT_ACP`, `STRIPE`, `TRUST`) with shared `trace_id`.
6. Merchant dashboard sees order + fulfillment queue; optional `advance_fulfillment` via merchant agent.

**Trust (demo):** signed offers / HMAC-SHA256 verification surfaced in buyer UI and `TRUST` theater rows.

**Multi-warehouse:** checkout may create parent + child orders — visible in theater and merchant shipping UI.

---

## Security boundaries (facts for diagrams)

| Zone | Holds secrets? | Stripe? |
|------|----------------|---------|
| Buyer sandbox | No `STRIPE_SECRET_KEY` | No direct `api.stripe.com` from buyer scripts |
| Host dashboards | No payment keys | Relay only |
| Merchant sandbox | `STRIPE_SECRET_KEY_*` | Yes — egress policy allows Stripe :443 |

Enforcement: SKILL.md rules, subprocess tools only, `confirmed` gate before buy, SSRF allow-list on buyer bridge URLs, idempotency on confirm (5 min TTL).

---

## Feature matrix (shipping)

### Buyer `:8095`

| Feature | Status |
|---------|--------|
| Chat + NemoHermes persona | Live |
| Instant catalog FAQ (pre-LLM) | Live |
| `POST /api/intent` → editable cart | Live |
| Checkout/cancel button lock | Live |
| Post-checkout cart greyed + order card in thread | Live |
| Tool trace on confirm | Live |
| Daily spending limit (sidebar) | Live |
| Payment card: link / unlink + one-time Stripe setup | Live |
| Orders / audit / order modal (Stripe + refund/issue) | Live |

### Merchant `:8096`

| Feature | Status |
|---------|--------|
| Auto-briefing on load (4 tools) | Live |
| Stats, orders, shipping drawers | Live |
| `list_fulfillments` / `advance_fulfillment` | Live |
| Inventory update (hot-reload catalog) | Live |

### Theater `:8097`

| Feature | Status |
|---------|--------|
| Live feed, newest at top | Live |
| Polls ACP `/api/exchange/recent` | Live |

### ACP `:8081`

| Feature | Status |
|---------|--------|
| Stripe test connected | Live |
| Exchange trace for theater | Live |
| Fulfillment APIs | Live |

---

## API surface (condensed)

**Registry `:8090`:** `GET /merchants`, `GET /merchants/{id}`, `POST /merchants`, `GET /health`.

**Merchant ACP:** `GET /.well-known/acp.json`, `GET /acp/feed/products`, `POST /acp/checkout_sessions`, `GET /acp/orders/{id}`, `GET /api/inventory/*`, `POST /api/inventory/update`, fulfillment advance/list, `GET /api/exchange/recent`, `GET /health`.

**Buyer dashboard:** `POST /api/chat`, `POST /api/confirm`, `POST /api/intent`, `GET /api/orders`, audit routes.

---

## Topology (ASCII)

```text
[supervisor.py]
  Host :8095 buyer_dashboard  ──docker exec/file──► Buyer sandbox 172.18.0.2
  Host :8096 merchant_dash    ──HTTP──────────────► Merchant 172.18.0.3
  Host :8097 exchange_theater ──HTTP poll────────► ACP :8081 /api/exchange/recent

Merchant sandbox:
  registry :8090
  acp_server Bob :8081, Alice :8082 ──► Stripe api.stripe.com
  merchant_agent :8083 / :8084
```

---

## Technical debt / gaps

1. Registry not persisted.
2. Hardcoded sandbox IPs and container name hashes in some dashboard paths.
3. Merchant LLM inference path depends on buyer-side proxy (documented workaround).
4. No ACP auth / TLS on localhost demo.
5. No Stripe webhooks — sync auto-pay or polling.
6. Buyer hybrid (pre-LLM + intent) vs full agent loop on every turn — production would unify.
7. Legacy CLI stack under `src/consumer/`, `src/core/agent.py` — not the primary demo path.

---

## Scale direction (engineering)

- Persistent registry + onboarding API (`merchant_id`, `acp_url`, categories, `acp_version`).
- Hosted NemoClaw merchant cell per shop; federated registries.
- Stripe Connect; DNS/service discovery instead of static IPs.

---

## Related docs

- `design-concept-summary.md` — pitch facts, 3-pane story, theater narrative
- `docs/ACP_COMMERCE_FLOW.md` — sequences + full endpoint list
- `docs/STRIPE_MERCHANT_KEY.md` — key sync
- `plans/mercury-demo-recording-script.md` — recording beats + honest limits
- `NOW.md`, `handoff.md`, `docs/HOUSEKEEPING.md`

---

## Env var names (for diagram labels only)

`STRIPE_SECRET_KEY_BOB`, `STRIPE_SECRET_KEY_ALICE`, `REGISTRY_HOST`, `REGISTRY_PORT`, `MERCHANT_HOST`, `MERCHANT_ID`, `MERCHANT_PORT`, `ACP_HOST`, `ACP_PORT`, `NEMOCLAW_INFERENCE_BASE_URL`, `NEMOCLAW_MODEL`, `BUYER_DASHBOARD_PORT`, `MERCHANT_DASHBOARD_PORT`, `EXCHANGE_THEATER_PORT`, `EXCHANGE_ACP_BASE`

---

*Version 3.1 — 2026-06-28. Buyer sidebar payment card + audit fast path; see `docs/HOUSEKEEPING.md`.*