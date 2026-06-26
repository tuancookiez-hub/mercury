# NemoHermes ACP Exchange — AI-to-AI Supermarket Commerce

> An autonomous buyer agent plans a real shopping cart from a multi-warehouse supermarket catalog, completes Stripe test-mode payment, and watches the merchant fulfill split warehouse shipments — no human in the payment loop.

**Hackathon:** NousResearch Agent Accelerated Business Hackathon (Jun 17–30, 2026)  
**Theme:** Agents that earn, spend, and run real operations  
**Sponsors:** NVIDIA, Stripe, Nous Research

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

## Quick start

```bash
# One-command startup from the project root
python scripts/orchestrator_start.py

# Then open the dashboards:
#   Buyer:   http://127.0.0.1:8095
#   Merchant: http://127.0.0.1:8096
```

## Dashboards

| App | URL | Notes |
|---|---|---|
| Buyer Dashboard | http://127.0.0.1:8095 | Only user-facing UI — runs on the host |
| Merchant Dashboard | http://127.0.0.1:8096 | Merchant operations, order fulfillment, inventory |
| Registry | http://127.0.0.1:8090/merchants | Merchant registry (reachable from host) |
| Nous Market ACP | http://127.0.0.1:8081 | ACP server (health, feed, checkout) |

## Project structure

```
NousHackathon/
├── scripts/
│   ├── orchestrator_start.py            # One-command startup
│   ├── start_merchant_sandbox_servers.sh
│   └── start_buyer_dashboard.sh
├── src/
│   ├── registry/
│   │   └── main.py                      # Merchant registry (port 8090)
│   ├── hermes-skills/
│   │   ├── merchant/
│   │   │   ├── scripts/
│   │   │   │   ├── acp_server.py        # Parameterized merchant ACP server
│   │   │   │   ├── combined_merchant_dashboard.py
│   │   │   │   └── order_handler.py
│   │   │   └── assets/
│   │   └── shopper/
│   │       ├── scripts/
│   │       │   ├── buyer_dashboard.py       # Buyer web UI (host)
│   │       │   ├── buyer_agent_bridge.py    # LLM agent bridge (sandbox)
│   │       │   ├── discover_merchants.py
│   │       │   ├── compare_products.py
│   │       │   ├── buy_product.py
│   │       │   └── get_audit.py
│   │       └── assets/
│   └── registry/
├── config/
│   └── nemoclaw-policy-*.yaml
├── .env                                  # Stripe test keys (merchant sandbox)
├── .tmp/                                 # Runtime files (db, tokens, audit reports)
└── docs/                                 # Audit reports and planning docs
```

## How auto-pay works

The key innovation for AI-to-AI commerce: **no browser or human interaction needed for payment**.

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
- Stripe test keys in `.env` inside the merchant sandbox

## License

Hackathon demo — provided as-is for educational and demonstration purposes.
