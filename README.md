# Mercury — AI-to-AI Commerce with NemoHermes

> **Mercury** is the platform. **NemoHermes** is the buyer agent. An autonomous AI shopper plans a real shopping cart from a multi-warehouse supermarket catalog, completes Stripe test-mode payment, and watches the merchant fulfill split warehouse shipments — no human in the payment loop.

## Why Mercury?

In Greek mythology, **Hermes** (Mercury to the Romans) is the god of the crossroads — where commerce meets communication. He is both messenger and merchant: the one who carries the deal and closes the deal. Two faces, one function.

This project splits that role into two agents:

- **NemoHermes** — the buyer. "Nemo" (Latin: *nobody*) evokes the unseen shopper — an agent that acts on your behalf without you needing to be in the loop. It speaks the language of commerce but never touches the keys.
- **Hermes Merchant** — the seller. The one who holds the keys, processes payment, and fulfills the order. Mercury at the counter.

Between them runs the **Agentic Commerce Protocol (ACP)** — the open road where agents negotiate, compare, and transact. The protocol is the crossroads. The sandboxes are the walls that keep each side honest.

**Hackathon:** NousResearch Agent Accelerated Business Hackathon (Jun 17–30, 2026)  
**Theme:** Agents that earn, spend, and run real operations  
**Sponsors:** NVIDIA, Stripe, Nous Research

---

## What it does

A **buyer agent** (NemoHermes) discovers a **merchant agent** (Nous Market) via the Agentic Commerce Protocol (ACP), searches a 200+ item supermarket catalog, plans a multi-category cart, and completes a Stripe test purchase autonomously.

```
User: "I'm hosting a small housewarming party for 6 people. Budget RM150."

NemoHermes Buyer Agent:
  1. Discovers Nous Market via ACP registry
  2. Browses 203 real products across 10 categories and 5 warehouses
  3. Plans a diverse cart: snacks, drinks, household, personal care, bakery, produce, frozen, pantry
  4. Validates the cart fits the RM150 budget
  5. Presents the cart for one-click confirmation
  6. Calls ACP checkout with auto-pay
  7. Stripe PaymentIntent confirmed with test card (pm_card_visa)
  8. Order is split into child orders per warehouse
  9. Merchant dashboard shows fulfillment pipeline: picking → packed → shipped → delivered
```

## Live demo

![Merchant Console in action](demoassets/demo-merchant-console.gif)

The merchant console auto-briefs the shop owner, tracks revenue and orders in real time, surfaces top sellers, and flags low-stock items. The shop owner agent can advance fulfillment stages, restock inventory, and answer questions about sales — all from the chat input.

## Screenshots

| Overview | User Journey | Live Demo |
|:---:|:---:|:---:|
| ![System Overview](demoassets/system-overview.png) | ![User Journey](demoassets/user-journey.png) | ![Full Stack Demo](demoassets/demo-full-stack.png) |

| Safety & Trust | Security Zones | Technical Topology |
|:---:|:---:|:---:|
| ![Safety Architecture](demoassets/safety-trust-architecture.png) | ![Security Zones](demoassets/security-zones.png) | ![Technical Topology](demoassets/technical-topology.png) |
## Demo scenarios

Open the buyer dashboard and click a demo chip to watch the agent plan and buy in real time:

| Scenario | Description | Budget |
|---|---|---|
| 🎉 Housewarming party | 6 people, snacks, drinks, household, produce, frozen, pantry, fun | RM150 |
| 🥖 Weekly pantry restock | Staples for 2 people: rice, eggs, bread, milk, vegetables | RM80 |

Both scenarios are **genuinely LLM-driven**. The model picks real products from the live catalog; the host only validates the cart and enforces the budget. There is no hidden pre-selected cart fallback.

## Architecture

```
┌────────────────────────────────────────┐      ┌────────────────────────────────────────┐
│  Host: Windows machine                 │      │  Sandbox: openshell-nous-hackathon-merchant│
│                                        │      │  IP: 172.18.0.3                        │
│  ┌──────────────────────────────────┐  │      │                                        │
│  │ Buyer Dashboard                │  │      │  ┌──────────────────────────────────┐  │
│  │ http://127.0.0.1:8095          │  │      │  │ Registry (main.py)        :8090  │  │
│  │ - file bridge → buyer sandbox    │  │      │  │ Nous Market ACP server    :8081  │  │
│  │ - docker exec → merchant status  │  │      │  │ SQLite orders + inventory        │  │
│  └──────────────────────────────────┘  │      │  │ Stripe SDK (test mode)             │  │
│                                        │      │  └──────────────────────────────────┘  │
└────────────────────────────────────────┘      └────────────────┬───────────────────────┘
                                                                  │
┌────────────────────────────────────────┐                        │
│  Sandbox: openshell-nous-hackathon-hermes│                        │  direct HTTP on Docker network
│  IP: 172.18.0.2                        │────────────────────────┘  (buyer sandbox → merchant sandbox)
│                                        │
│  ┌──────────────────────────────────┐  │
│  │ Buyer Agent Bridge               │  │
│  │ - buyer_agent_bridge.py          │  │
│  │ - LLM tool loop (discover/search/│  │
│  │   compare/check_policy/buy/audit) │  │
│  └──────────────────────────────────┘  │
└────────────────────────────────────────┘
```

### Key design decisions

1. **Buyer never calls Stripe.** Only the merchant holds Stripe keys. The buyer creates ACP checkout sessions; the merchant processes payments.
2. **Auto-pay mode.** AI-to-AI checkout sends `auto_pay: true`. The merchant creates a PaymentIntent and confirms it with `pm_card_visa` — no browser or human interaction.
3. **Sandbox networking.** Buyer and merchant containers share the `openshell-docker` bridge. The buyer resolves merchants at `172.18.0.3`. The host only exposes the buyer dashboard on port 8095.
4. **Multi-warehouse fulfillment.** The merchant splits orders by warehouse, assigns child orders a `fulfillment_status`, and exposes an API to advance `picking → packed → shipped → delivered`.
5. **No fake fallback.** Demo scenarios ask the LLM to plan a real cart. If the LLM fails or picks invalid products, the UI surfaces the error instead of substituting a hidden cart.

## Security model

Three isolated zones, connected **only** by ACP/HTTP:

| Zone | What lives here | What's forbidden |
|---|---|---|
| **Buyer sandbox** | LLM agent, tool loop, cart logic | No Stripe keys, no card data, no direct payment calls |
| **Host + trust boundary** | Dashboards (read-only), file bridge | No payment credentials stored or transited |
| **Merchant sandbox** | Stripe SDK, order DB, fulfillment logic | No outbound traffic except Stripe HTTPS (443) |

**Core guarantee:** Payment keys never enter the buyer sandbox.

## Quick start

```bash
# 1. Copy environment template
cp .env.example .env
# Edit .env — add your Stripe test secret key (sk_test_...)

# 2. One-command startup
python scripts/orchestrator_start.py

# 3. Open the dashboards:
#   Buyer:    http://127.0.0.1:8095  (link payment card in sidebar before cart checkout)
#   Merchant: http://127.0.0.1:8096
#   Theater:  http://127.0.0.1:8097
```

## Dashboards

| App | URL | Notes |
|---|---|---|
| Buyer Dashboard | http://127.0.0.1:8095 | Chat, intent cart, daily limit, **one-time Stripe card link**, orders |
| Merchant Dashboard | http://127.0.0.1:8096 | Fulfillment, inventory, auto-briefing |
| Exchange Theater | http://127.0.0.1:8097 | Live ACP trace feed |
| Registry | http://127.0.0.1:8090/merchants | Merchant registry (host) |
| Nous Market ACP | http://127.0.0.1:8081 | Catalog, checkout, audit API |

## Project structure

```
mercury/
├── src/
│   ├── registry/
│   │   └── main.py                      # Merchant registry (port 8090)
│   ├── hermes-skills/
│   │   ├── merchant/
│   │   │   ├── SKILL.md                 # Merchant skill definition
│   │   │   ├── scripts/
│   │   │   │   ├── acp_server.py        # Parameterized merchant ACP server
│   │   │   │   ├── combined_merchant_dashboard.py  # Merchant console (:8096)
│   │   │   │   ├── exchange_theater.py   # Live ACP event trace (:8097)
│   │   │   │   ├── merchant_agent_bridge.py  # Merchant LLM bridge
│   │   │   │   ├── catalog_manager.py    # Product catalog management
│   │   │   │   └── order_handler.py      # Order processing logic
│   │   │   └── static/
│   │   │       ├── merchant_dashboard.html
│   │   │       └── new_autoloop.js       # Auto-agent loop client
│   │   └── shopper/
│   │       ├── SKILL.md                 # Shopper skill definition
│   │       ├── scripts/
│   │       │   ├── buyer_dashboard.py       # Buyer web UI (host, :8095)
│   │       │   ├── buyer_agent_bridge.py    # LLM agent bridge (sandbox)
│   │       │   ├── discover_merchants.py
│   │       │   ├── search_products.py
│   │       │   ├── compare_products.py
│   │       │   ├── check_policy.py         # Budget & approval enforcement
│   │       │   ├── buy_product.py
│   │       │   ├── confirm_order.py
│   │       │   └── get_audit.py
│   │       └── static/
│   │           └── buyer_dashboard.html
│   ├── consumer/shopper.py              # CLI consumer mode
│   ├── enterprise/procurement.py        # CLI enterprise/bulk mode
│   ├── core/agent.py                    # Shared agent logic
│   └── merchant/acp_server.py           # Original standalone ACP server
├── buyer-dashboard-react/               # React/Vite buyer UI (TypeScript)
├── scripts/
│   ├── orchestrator_start.py            # One-command startup
│   ├── start_demo.ps1                   # Full demo (PowerShell)
│   ├── bring_up_demo.ps1                # Demo environment setup
│   ├── supervisor.py                    # Process supervisor
│   ├── sync_merchant_acp.ps1            # Sync .env + restart ACP in sandbox
│   ├── reset_demo_state.py              # Reset buyer chat + demo state
│   ├── restart_buyer_dashboard.sh       # Buyer :8095 (git-bash)
│   ├── restart_buyer_dashboard.ps1      # Buyer :8095 (PowerShell)
│   ├── restart_merchant_dashboard.sh    # Merchant :8096
│   ├── restart_merchant_dashboard.ps1   # Merchant :8096 (PowerShell)
│   ├── restart_exchange_theater.sh      # Theater :8097
│   ├── restart_merchant_acp_in_sandbox.sh
│   ├── start_alice_sandbox.sh           # Alice merchant sandbox
│   ├── start_bob_sandbox.sh             # Bob merchant sandbox
│   └── ...
├── config/
│   ├── merchants.json                   # Merchant registry config
│   ├── products.json                    # 203-SKU supermarket catalog
│   ├── nemoclaw-policy-*.yaml           # Sandbox network policies
│   └── policy-*.yaml                    # Budget & approval policies
├── sandboxes/
│   ├── community/Dockerfile             # Community tier container
│   └── enterprise/Dockerfile            # Enterprise tier container
├── tests/
│   └── test_acp_loop.py                 # ACP integration test
├── docs/
│   ├── ACP_COMMERCE_FLOW.md             # Full ACP flow documentation
│   ├── design-concept-summary.md
│   └── design-concept-technical.md
├── research/                            # Hackathon research packs
├── plans/                               # Architecture & integration plans
├── demoassets/                          # Screenshots
├── .env.example                         # Environment template
├── docker-compose.yml
├── pyproject.toml
├── HERMES_TIER.md                       # Tier architecture docs
├── LICENSE
└── README.md
```

## How auto-pay works

**Human demo flow:** link the payment card once in the buyer sidebar (hosted Stripe checkout on the merchant). After that, cart **Checkout** sends `auto_pay: true` only — no per-cart Stripe page.

The key innovation for AI-to-AI commerce: **no browser interaction needed for each cart payment** once the card is linked.

```
Buyer sends POST /acp/checkout_sessions with {"auto_pay": true}
  → Merchant creates Stripe PaymentIntent
  → Merchant confirms with pm_card_visa (Stripe test card)
  → Stripe returns "succeeded"
  → Merchant creates order in SQLite and decrements inventory
  → Returns completed session with order_id + stripe_payment_intent_id
```

## Fulfillment pipeline

After payment, the merchant splits the order into child orders per warehouse. Each child order moves through:

```
picking → packed → shipped → delivered
```

The merchant dashboard shows the status for each warehouse shipment and provides **Advance** buttons to move the order forward.

## Inventory and low-stock alerts

The merchant tracks inventory per product/variant:

- Stock is decremented when an order is completed.
- `/api/inventory` returns current stock levels and a `low_stock` list.
- The merchant dashboard shows a yellow banner when items fall below their reorder threshold.

## Budget policy

Enforced by `check_policy.py` at the skill layer:

| Mode | Max per transaction | Daily limit | Auto-approve below | Approval above |
|---|---|---|---|---|
| Consumer | RM500.00 | RM1,000.00 | RM200.00 | RM200.00 |
| Enterprise | RM5,000.00 | RM10,000.00 | RM1,000.00 | RM5,000.00 |

## Tier architecture

Three editions from one codebase, selected by `HERMES_TIER` env var:

| Tier | Audience | Highlights |
|---|---|---|
| **Community** | Consumers / hobbyists | Buyer chat, product discovery, Stripe test-mode purchases |
| **Pro** | SMBs | + Audit log, role pills, saved filters, CSV export, chat history |
| **Enterprise** | Mid-market / B2B | + B2B companies, Net 30 terms, refund flow, signed offers, audit chain |

Demo defaults to `enterprise` so reviewers see the full surface area. See [HERMES_TIER.md](HERMES_TIER.md) for details.

## ACP endpoints

Each merchant implements:

| Endpoint | Method | Purpose |
|---|---|---|
| `/.well-known/acp.json` | GET | ACP discovery document |
| `/acp/feed/products` | GET | Product catalog feed |
| `/acp/products/{id}` | GET | Single product details |
| `/acp/checkout_sessions` | POST | Create checkout session (auto-pay) |
| `/acp/orders/{id}` | GET | Order status |
| `/acp/orders/{id}/cancel` | POST | Cancel pending order |
| `/health` | GET | Health check |

## Requirements

- Python 3.11+ on the host
- Docker with the NemoClaw/OpenShell sandboxes (`openshell-nous-hackathon-hermes` and `openshell-nous-hackathon-merchant`)
- A Nous Research API key in `.tmp/nous_api_key.txt` for the LLM bridge
- Stripe test keys in `.env` (see `.env.example` for template)

## Tech stack

- **Agent framework:** Hermes Agent (Nous Research)
- **Sandboxing:** NemoClaw / OpenShell (NVIDIA)
- **Payments:** Stripe (test mode)
- **LLM:** NVIDIA Nemotron-3-Super-120B (via Nous Research inference API)
- **Protocol:** Agentic Commerce Protocol (ACP)
- **Frontend:** Python HTTP server + vanilla HTML/CSS/JS (buyer & merchant dashboards), React/Vite/TypeScript (buyer dashboard React variant)
- **Data:** SQLite (orders, inventory), JSON (catalog, config)

## License

[MIT](LICENSE) — provided as-is for educational and demonstration purposes.

## Support

<a href="https://ko-fi.com/tuandev"><img src="https://raw.githubusercontent.com/tuancookiez-hub/.github/main/assets/kofi.png" width="640" alt="Buy me a coffee: scan the code or click to open ko-fi.com/tuandev"></a>
