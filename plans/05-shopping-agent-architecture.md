# Architecture Plan — Hermes Shopper

Date: 2026-06-17
Status: DRAFT
Project: Autonomous Shopping Agent (NemoClaw + Hermes + Stripe)

## Overview

```text
┌─────────────────────────────────────────────────┐
│  User (you)                                      │
│  "Budget RM200, buy me a keyboard under RM150"   │
└──────────────────┬──────────────────────────────┘
                   │
                   ▼
┌─────────────────────────────────────────────────┐
│  NemoClaw/OpenShell Sandbox                      │
│  ┌────────────────────────────────────────────┐  │
│  │  Hermes Agent                              │  │
│  │  - parses request                          │  │
│  │  - searches products                       │  │
│  │  - compares prices                         │  │
│  │  - makes purchase decision                 │  │
│  │  - calls Stripe API                        │  │
│  │  - generates audit report                  │  │
│  └────────────────────────────────────────────┘  │
│                                                   │
│  Policy: budget ≤ RM200, network whitelist       │
│  Credentials: Stripe API key (injected runtime)  │
└─────────────────────────────────────────────────┘
                   │
        ┌──────────┼──────────┐
        ▼          ▼          ▼
   ┌────────┐ ┌────────┐ ┌─────────┐
   │ Shopee │ │ Lazada │ │ Stripe  │
   │ search │ │ search │ │ payment │
   └────────┘ └────────┘ └─────────┘
```

## Components

### 1. User Interface

How you interact with the agent.

Options:

| Option | Pros | Cons |
|---|---|---|
| Web UI (Stripe Checkout page) | Easy, self-serve | Needs hosting |
| Telegram bot | Conversational, free | Needs bot token |
| Terminal CLI | Simple, no hosting | Less visual |
| Hermes dashboard (`127.0.0.1:18789`) | Already built | Local only |

**Recommended:** Web UI hosted on NemoClaw sandbox, linked from demo.

### 2. NemoClaw Sandbox

The trust boundary. This is where NemoClaw becomes visible.

```yaml
# nemoclaw-policy.yaml
network:
  allowed:
    - "*.shopee.com.my"
    - "*.lazada.com.my"
    - "*.amazon.com"
    - "api.stripe.com"
    - "mcp.stripe.com"
  blocked:
    - "*"
  
spend_policy:
  max_per_transaction: RM200
  max_daily: RM500
  require_approval_above: RM150
  
credentials:
  - stripe_api_key        # injected at runtime, never stored
  - shopee_session_token  # optional
  - lazada_session_token  # optional
```

What NemoClaw enforces:
- Hermes can only reach whitelisted domains
- Stripe credentials are injected, never written to disk
- Budget limits block overspend
- All network calls are logged for audit

### 3. Hermes Agent (the brain)

The agent logic, runs inside the sandbox.

Responsibilities:
- Parse user request (budget, item, constraints)
- Search products across multiple sources
- Compare prices, filter by budget
- Select best option
- Execute purchase via Stripe
- Generate audit report

Implementation:
- Python or TypeScript
- Uses LLM (Nemotron, Nous Portal, or whichever provider is configured)
- Tools: web search, product search, Stripe API, file write (for audit log)
- Skills: `nemoclaw`, `stripe-projects` or `stripe-link-cli`

### 4. Product Search Layer

How Hermes finds products.

Options ranked by feasibility:

| Method | Pros | Cons |
|---|---|---|
| Pre-loaded catalog | Fast, reliable, no scraping | Limited products |
| Google Shopping search | Broad coverage | API costs |
| Shopee/Lazada search scrape | Real prices | ToS risk, fragile |
| Affiliate APIs (Amazon, etc.) | Legal, stable | Region-limited |
| Brave Search API | Already in Hermes | Need to parse results |

**Recommended:** Pre-loaded catalog for MVP, add Brave Search for price comparison in Phase 2.

### 5. Stripe Integration

The payment rail.

Approach: **Stripe-backed product catalog with optional external price comparison.**

```text
Catalog products (have Stripe Price IDs):
  - Royal Kludge RK68 — RM89 (Stripe test mode)
  - Redragon K552 — RM89
  - Tecware Phantom — RM110

External reference prices (for savings calculation):
  - Shopee average: RM150
  - Lazada average: RM145
  - Amazon: RM160
```

Why this approach:
- Avoids Shopee/Lazada ToS issues
- Uses real Stripe test-mode purchases
- Shows price comparison without needing to scrape
- Easy to extend to real stores later

Stripe tools to use:

| Tool | Use |
|---|---|
| `stripe-projects` | Provision Stripe resources |
| Stripe MCP | Manage products, prices, payment intents |
| Stripe Checkout | Customer-facing payment page |
| Stripe PaymentIntent | Direct API purchase |
| `stripe-link-cli` | (Optional) Link wallet integration |

### 6. Audit Report

What Hermes produces at the end.

```text
=== Hermes Shopper Report ===
Date: 2026-06-17
Session: shopping-001

Request:
  Budget: RM200
  Item: mechanical keyboard
  Max price: RM150

Search results: 8 options found across 3 sources

Selected:
  Product: Redragon K552 TKL
  Price: RM89
  Source: Stripe catalog
  Reference: Shopee avg RM150, Lazada avg RM145

Policy checks:
  ✓ Budget OK (RM89 < RM200)
  ✓ Network OK (Stripe API)
  ✓ Daily spend OK (RM89 < RM500)
  
Purchase:
  PaymentIntent: pi_3xyz123abc
  Amount: RM89.00
  Status: succeeded
  Receipt: emailed

Result:
  Spent: RM89
  Saved vs retail: RM56
  Budget remaining: RM111
  Time elapsed: 2m 34s
  Policy violations: 0
```

## Tech Stack

| Component | Tech |
|---|---|
| Sandbox | NemoClaw + OpenShell + k3s |
| Agent runtime | NemoHermes (`NEMOCLAW_AGENT=hermes`) |
| Agent code | Python or TypeScript |
| Inference | Nous Portal / NVIDIA Endpoints / OpenRouter |
| Payment | Stripe (test mode for MVP) |
| Web UI | Simple HTML + Stripe Checkout |
| Search | Pre-loaded catalog (Phase 1), Brave Search (Phase 2) |
| Audit | Markdown report generated by Hermes |

## Data Flow

```text
1. User opens web UI
2. Enters: budget, item, max price
3. Submits form
4. Stripe Checkout opens
5. User completes payment
6. Webhook fires to Hermes
7. NemoClaw receives webhook
8. Policy check passes
9. Hermes searches catalog
10. Compares with external reference prices
11. Selects best option
12. Creates Stripe PaymentIntent
13. Confirms payment
14. Generates audit report
15. Reports back to user
```

Wait — that's wrong. The user is paying Hermes, not Hermes paying. Let me reconsider.

### Corrected flow

The user provides the budget. The agent then purchases items on the user's behalf, charging to a Stripe-backed wallet or virtual card.

```text
1. User funds a Stripe-backed wallet (e.g. RM200)
2. User gives Hermes a shopping list
3. Hermes searches, compares, selects
4. NemoClaw policy check (budget, network, credentials)
5. Hermes purchases via Stripe
6. User gets receipt + audit report
```

**Or simpler:** User pre-loads Stripe customer with RM200, agent spends against it.

For hackathon demo: use **Stripe test mode**, pre-load customer with test credit, agent spends from that balance.

## MVP Scope

### Day 1-2: Sandbox

- WSL2 Docker working
- NemoHermes onboarded
- Basic Hermes prompt working
- Network policy configured

### Day 3-4: Stripe + Catalog

- Stripe test account
- 10-20 products with Stripe Price IDs
- Catalog file/database
- Stripe MCP working inside sandbox

### Day 5-7: Shopping Agent

- Hermes parses shopping requests
- Searches catalog
- Compares with reference prices
- Executes purchase via Stripe
- Generates audit report

### Day 8-9: NemoClaw Policy

- Budget enforcement tested
- Network whitelist tested
- Credential injection verified
- Audit log captured

### Day 10-11: Demo

- Web UI for user input
- End-to-end test
- Record demo video

### Day 12-13: Submit

- README
- Demo video
- Discord post
- Typeform

## What can go wrong

| Risk | Mitigation |
|---|---|
| WSL2 Docker still broken | Use Linux VM or fall back to non-NemoClaw Hermes |
| Stripe MCP not in NemoClaw | Use Stripe Node SDK directly |
| Catalog too small | Add Google Shopping search |
| Demo too short | Record 90s version with multiple items |
| Sandbox crashes | Have fallback demo video |

## Verification

The project is done when:

- [ ] User can submit a shopping request via web UI
- [ ] Hermes searches and compares prices
- [ ] NemoClaw enforces budget policy
- [ ] Stripe test-mode purchase succeeds
- [ ] Audit report is generated
- [ ] NemoClaw blocks an attempted overspend (proves policy)
- [ ] Demo video is 60-90 seconds
- [ ] Submission materials are ready
