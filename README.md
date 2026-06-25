# NemoHermes ACP Exchange — AI-to-AI Commerce Demo

> Two AI agents discover each other via the Agentic Commerce Protocol (ACP), compare products across multiple merchants, and complete real Stripe test-mode purchases — fully autonomous, no human in the payment loop.

**Hackathon:** NousResearch Agent Accelerated Business Hackathon (Jun 17–30, 2026)
**Theme:** Agents that earn, spend, and run real operations
**Sponsors:** NVIDIA, Stripe, Nous Research

## What it does

A **buyer agent** (Hermes Shopper) discovers **merchant agents** via an ACP registry, searches their product feeds, compares prices across merchants, enforces budget policy, and completes purchases through Stripe — all in test mode, all autonomous.

```
User: "Buy 2 gel pen sets from Alice"

Hermes Shopper Agent:
  1. Discovers merchants via ACP registry (Bob's Fresh Market, Bob's Fresh Market (formerly multi-shop))
  2. Searches product feeds across all merchants
  3. Compares prices — finds Premium Gel Pen Set (12 pcs) at RM25 from Alice's
  4. Checks budget policy — auto-approved (qty 2 = RM50, under RM200)
  5. Creates ACP checkout session with auto-pay
  6. Stripe PaymentIntent confirmed with test card (pm_card_visa)
  7. Order confirmed, audit report generated
  8. Alice's merchant dashboard shows the order
```

## Architecture

### Sandboxes (2) — fully isolated, direct inter-sandbox communication

```
┌──────────────────────────────────────┐      ┌──────────────────────────────────────┐
│  Sandbox: nous-hackathon-hermes        │      │  Sandbox: nous-hackathon-merchant    │
│  IP: 172.18.0.2                        │      │  IP: 172.18.0.3                      │
│  (Buyer Agent)                         │      │  (Merchant Agent)                    │
│                                        │      │                                      │
│  ┌──────────────────────────────────┐  │      │  ┌──────────────────────────────────┐│
│  │ /sandbox/shopper/scripts/        │  │      │  │ /sandbox/project/                ││
│  │ - buyer_agent_bridge.py          │  │      │  │ - src/registry/main.py    :8090  ││
│  │ - discover_merchants.py          │  │      │  │ - acp_server.py (Bob)     :8081  ││
│  │ - compare_products.py            │  │      │  │ - acp_server.py (Alice)   :8082  ││
│  │ - buy_product.py                 │  │      │  │ - Stripe SDK (per merchant)      ││
│  │ - confirm_order.py               │  │      │  │ - SQLite order DB (per merchant) ││
│  │ - get_audit.py                   │  │      │  └──────────────────────────────────┘│
│  └──────────────────────────────────┘  │      └────────────────┬─────────────────────┘
└──────────────────────┬─────────────────┘                       │
                       │                                          │
                       │  direct HTTP (Docker network)           │
                       │  buyer → merchant sandbox               │
                       │  172.18.0.2 → 172.18.0.3                 │
                       │                                          │
                       └──────────────────────────────────────────┘

        ┌──────────────────────────────┐
        │   Host: Windows machine      │
        │   ┌────────────────────────┐ │
        │   │ Buyer Dashboard        │ │   ← ONLY thing exposed to the user
        │   │ http://127.0.0.1:8095  │ │     (port 8095)
        │   │ - file bridge → buyer  │ │
        │   │   sandbox              │ │
        │   │ - docker exec →        │ │
        │   │   merchant sandbox     │ │
        │   │   (for status/orders   │ │
        │   │    display only)       │ │
        │   └────────────────────────┘ │
        │                              │
        │   NO ports 8081/8082/8090    │   ← nothing else exposed
        └──────────────────────────────┘
```

### Why this architecture

- **Buyer and merchant sandboxes communicate directly** over the shared Docker network (`openshell-docker`). The buyer sandbox resolves the merchant sandbox at `172.18.0.3` and calls the registry (`8090`), Bob's ACP server (`8081`), and Bob's ACP server (`8082`) directly.
- **No host port-forwarding.** The merchant servers bind only to the merchant sandbox's Docker IP (`172.18.0.3`), so `0.0.0.0:8081` on the host is empty. The host is not in the buyer↔merchant data path.
- **Only the buyer dashboard is exposed to the user** (port `8095`). The dashboard is a thin relay: it writes a request file to the buyer sandbox, reads the response file, and uses `docker exec` to fetch display-only status/orders from the merchant sandbox.
- **Stripe keys never leave the merchant sandbox.** The buyer creates ACP checkout sessions; merchants process payments with their own keys.

### Key design decisions

1. **Buyer never calls Stripe.** Only merchants hold Stripe keys. The buyer creates ACP checkout sessions; merchants process payments.
2. **Auto-pay mode.** For AI-to-AI commerce, the buyer sends `auto_pay: true` in the checkout request. The merchant creates a PaymentIntent and confirms it with `pm_card_visa` (Stripe test card) — no browser or human interaction needed.
3. **Per-merchant Stripe keys.** Each merchant uses its own separate Stripe test account. Keys are loaded from `.env` inside the merchant sandbox.
4. **ACP protocol compliance.** Both merchants serve `/.well-known/acp.json` discovery docs, product feeds at `/acp/feed/products`, and checkout at `/acp/checkout_sessions`.
5. **Sandbox networking.** Both containers share the `openshell-docker` bridge network. Static IPs are assigned by Docker in the order the containers were created (buyer first → `172.18.0.2`, merchant second → `172.18.0.3`).

## Quick start

```bash
# 1. Copy the project into the merchant sandbox (one-time)
#    The merchant sandbox should have:
#      /sandbox/project/src/registry/main.py
#      /sandbox/project/src/hermes-skills/merchant/scripts/acp_server.py
#      /sandbox/project/src/hermes-skills/merchants/bobs-pc-parts/products.json
#      /sandbox/project/src/hermes-skills/merchants/bobs-pc-parts/products.json
#      /sandbox/project/.env
#      /sandbox/project/scripts/start_merchant_sandbox_servers.sh

# 2. Start registry + both merchants INSIDE the merchant sandbox
#    (the script binds everything to the merchant sandbox's Docker IP)
wsl.exe -d Ubuntu -- bash -lc \
  "docker exec -d openshell-nous-hackathon-merchant-... \
   bash /sandbox/project/scripts/start_merchant_sandbox_servers.sh"

# 3. Start the buyer dashboard on the host (port 8095)
cd F:/HermesVision/NousHackathon
python src/hermes-skills/shopper/scripts/buyer_dashboard.py

# 4. Open http://127.0.0.1:8095/dashboard and try a purchase
```

## Dashboards

| App | URL | Notes |
|---|---|---|
| Buyer Terminal | http://127.0.0.1:8095/dashboard | **Only user-facing UI** — runs on the host |
| Registry | http://172.18.0.3:8090/merchants | Inside merchant sandbox |
| Bob's Fresh Market | http://172.18.0.3:8081/dashboard | Inside merchant sandbox |
| Bob's Fresh Market (formerly multi-shop) | http://172.18.0.3:8082/dashboard | Inside merchant sandbox |

> The merchant dashboards are reachable from the host because the host can route to the Docker network. They are **not** exposed on host ports (no `-p` flags). Only the buyer dashboard is published.

The buyer terminal accepts natural-language requests like "Buy 2 gel pen sets from Alice" or "I need a keyboard under RM200" and routes the purchase through the ACP sandbox-to-sandbox bridge.

## Project structure

```
NousHackathon/
├── .env                              # Stripe test keys (per-merchant) — also lives in the merchant sandbox
├── scripts/
│   ├── start_servers.sh              # Legacy host-based startup (deprecated for production)
│   ├── start_buyer_dashboard.sh      # Start buyer terminal (host, port 8095)
│   ├── start_merchant_sandbox_servers.sh  # Start registry + Bob + Alice inside the merchant sandbox
│   └── demo.sh                       # End-to-end demo script
├── src/
│   ├── registry/
│   │   └── main.py                   # Merchant registry (port 8090)
│   ├── merchant/
│   │   └── acp_server.py             # Original ACP server (reference)
│   └── hermes-skills/
│       ├── merchant/
│       │   ├── SKILL.md              # Merchant skill definition
│       │   └── scripts/
│       │       ├── acp_server.py     # Parameterized merchant ACP server
│       │       ├── catalog_manager.py
│       │       └── order_handler.py
│       ├── shopper/
│       │   ├── SKILL.md              # Buyer skill definition
│       │   └── scripts/
│       │       ├── buyer_dashboard.py    # Web UI for the buyer agent (host)
│       │       ├── buyer_agent_bridge.py # File-based bridge into the buyer sandbox
│       │       ├── discover_merchants.py
│       │       ├── search_products.py
│       │       ├── compare_products.py
│       │       ├── check_policy.py
│       │       ├── buy_product.py
│       │       ├── confirm_order.py
│       │       └── get_audit.py
│       └── merchants/
│           ├── bobs-pc-parts/
│           │   └── products.json     # Bob's catalog (keyboard, mouse, hub)
│           └── bobs-pc-parts/
│               └── products.json     # Alice's catalog (chair, desk, pens)
├── config/
│   ├── nemoclaw-policy-merchant.yaml
│   ├── nemoclaw-policy-consumer.yaml
│   └── products.json                 # Legacy catalog
├── data/                             # SQLite databases (per-merchant)
├── docs/                             # Audit reports
└── plans/                            # Planning documents
```

## How auto-pay works

The key innovation for AI-to-AI commerce: **no browser or human interaction needed for payment**.

```
Buyer sends POST /acp/checkout_sessions with {"auto_pay": true}
  → Merchant creates Stripe PaymentIntent
  → Merchant confirms with pm_card_visa (Stripe test card)
  → Stripe returns "succeeded"
  → Merchant creates order in SQLite
  → Returns completed session with order_id + stripe_payment_intent_id
```

This enables true AI-to-AI commerce: one agent buys from another, payment settles instantly via Stripe test mode, both sides have audit trails.

## Budget policy

Enforced by `check_policy.py` at the skill layer (not by NemoClaw):

| Mode | Max per transaction | Daily limit | Auto-approve below | Approval above |
|---|---|---|---|---|
| Consumer | RM500.00 | RM1,000.00 | RM200.00 | RM200.00 |
| Enterprise | RM5,000.00 | RM10,000.00 | RM1,000.00 | RM5,000.00 |

## ACP endpoints

Each merchant implements:

| Endpoint | Method | Purpose |
|---|---|---|
| `/.well-known/acp.json` | GET | ACP discovery document |
| `/acp/feed/products` | GET | Product feed (supports `?q=` and `?category=`) |
| `/acp/feed/products/{id}` | GET | Single product details |
| `/acp/checkout_sessions` | POST | Create checkout session (supports `auto_pay: true`) |
| `/acp/checkout_sessions/{id}` | GET | Get session details |
| `/acp/checkout_sessions/{id}/status` | GET | Sync status with Stripe |
| `/acp/checkout_sessions/{id}/complete` | POST | Complete session |
| `/acp/checkout_sessions/{id}/cancel` | POST | Cancel session |
| `/acp/orders/{id}` | GET | Get order details |
| `/acp/orders` | GET | List all orders |
| `/api/orders` | GET | Orders + sessions (dashboard API) |
| `/dashboard` | GET | Merchant dashboard (HTML) |
| `/health` | GET | Health check |

## What's verified

- ✅ Two merchants with separate Stripe test accounts
- ✅ ACP discovery and product feeds
- ✅ Cross-merchant product comparison
- ✅ Budget policy enforcement
- ✅ Auto-pay purchases (Stripe PaymentIntents with pm_card_visa)
- ✅ Real Stripe PaymentIntent IDs in orders
- ✅ Merchant dashboards with live order data
- ✅ Audit reports with full transaction trail
- ✅ Demo script runs end-to-end in <10 seconds
- ✅ **Direct sandbox-to-sandbox buyer↔merchant communication** (no host relay)
- ✅ **Only the buyer dashboard exposed to the user** (port 8095)
- ✅ **No host ports for merchant services** (8081/8082/8090 are not published)

## Limitations (hackathon scope)

- Stripe test mode only — no real money
- Auto-pay uses `pm_card_visa` (Stripe's test payment method token)
- No ACP authentication (known gap — documented for production)
- Single host deployment (not sandboxed for this demo)
- No webhook handling (polling instead)
- Sandbox IPs are hardcoded to `172.18.0.2` / `172.18.0.3` (would need Docker DNS or a service discovery layer for production)

## Tech stack

- **Python 3.11** (stdlib only for buyer scripts)
- **Stripe Python SDK 9.x** (merchant servers only)
- **SQLite** (per-merchant order storage)
- **ACP spec v2026-04-17** (Agentic Commerce Protocol)
- **NemoClaw / OpenShell** (sandbox isolation)
- **Docker bridge networking** (`openshell-docker` network, static IPs for inter-sandbox communication)

## Tier Architecture

Hermes ships in three editions, all built from the same codebase. The active edition is selected at startup by the `HERMES_TIER` environment variable (default `enterprise` for demo convenience). See [`HERMES_TIER.md`](HERMES_TIER.md) for the full reference.

### The three tiers

| Tier            | Audience              | Highlights                                                                                                  |
|-----------------|-----------------------|-------------------------------------------------------------------------------------------------------------|
| **Community**   | Consumers / hobbyists | Buyer chat · base Merchant chat · product discovery · Stripe test-mode purchases                            |
| **Pro**         | SMBs, power merchants | Adds: audit log · role pill · saved filter views · CSV export · chat history                                |
| **Enterprise**  | Mid-market / B2B      | Adds on top of Pro: B2B companies · Net 30 terms · refund flow · trust layer (signed offers) · audit chain  |

### Selecting a tier

Three ways, lowest precedence first:

```bash
# 1. Env var (recommended for local dev)
HERMES_TIER=community python src/hermes-skills/merchant/scripts/combined_merchant_dashboard.py
HERMES_TIER=pro       python src/hermes-skills/merchant/scripts/combined_merchant_dashboard.py
HERMES_TIER=enterprise python src/hermes-skills/merchant/scripts/combined_merchant_dashboard.py

# 2. docker-compose — see docker-compose.yml at the repo root.
#    The `buyer` service runs `community`; `merchant` and `acp-server` run `enterprise`.

# 3. Default — if HERMES_TIER is unset, the dashboard defaults to `enterprise`.
```

### Where the tier gates live in code

- `src/hermes-skills/merchant/scripts/combined_merchant_dashboard.py`
  - **`get_active_tier()`** — reads `HERMES_TIER` from the env, defaults to `enterprise`, normalises to lowercase.
  - **`do_GET` / `do_POST`** — every gated handler calls `_tier_blocks(tier, allowed)` and returns `403 {"error": "tier_required", "tier": "...", "feature": "..."}` when the active tier is too low.
  - **`GET /api/tier`** — returns `{tier, features: [...]}` so the UI sidebar badge can be hydrated.
- `config/merchants.json` — the merchant registry. The dashboard loads it at startup and falls back to a hardcoded list if the file is missing or unparseable, so the demo never breaks on a missing config file.

### Tier-comparison table

| Feature                         | Community | Pro | Enterprise |
|---------------------------------|:---------:|:---:|:----------:|
| Buyer chat (Hermes Shopper)     |    ✅     | ✅  |     ✅     |
| Base merchant chat              |    ✅     | ✅  |     ✅     |
| Product feed / cross-merchant compare | ✅ | ✅  |     ✅     |
| Stripe test-mode purchases      |    ✅     | ✅  |     ✅     |
| Audit log                       |           | ✅  |     ✅     |
| Role pill (Owner/Admin/Staff/Auditor) |     | ✅  |     ✅     |
| Saved filter views              |           | ✅  |     ✅     |
| CSV export of orders            |           | ✅  |     ✅     |
| Chat history / session replay   |           | ✅  |     ✅     |
| B2B companies (multi-org buyers) |          |     |     ✅     |
| Net 30 terms                    |           |     |     ✅     |
| Refund flow                     |           |     |     ✅     |
| Trust layer (signed offers)     |           |     |     ✅     |
| Tamper-evident audit chain      |           |     |     ✅     |

### Console scripts

After `pip install -e .` the project exposes three console scripts (see `pyproject.toml`):

```
hermes-buyer-dashboard     # → buyer_dashboard:main
hermes-merchant-dashboard  # → combined_merchant_dashboard:main
hermes-acp-server         # → acp_server:main
```

