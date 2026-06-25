# Direction Lock v2 — Autonomous Shopping Agent

Date: 2026-06-17
Status: **LOCKED**

## Project

**Hermes Shopper** — an autonomous agent that finds the lowest price and buys things for you using Stripe, running inside a NemoClaw/OpenShell sandbox with enforced budget policies.

## Why this direction

| Factor | Score |
|---|---|
| Theme alignment | 10/10 — agent SPENDS MONEY autonomously |
| NemoClaw | 10/10 — budget policy, network whitelist, credential injection |
| Hermes | 10/10 — search, compare, decide, execute |
| Stripe | 10/10 — actual payment, receipt, audit trail |
| Human contact needed | 0 — fully self-serve |
| User comfort | high — no sales calls, no pitching, no service selling |

## Core loop

```text
User: "Budget RM200, buy me the cheapest keyboard"
→ Hermes searches multiple sources
→ compares prices
→ NemoClaw enforces budget + network policy
→ Hermes buys via Stripe
→ audit report generated
```

## Sponsor visibility

| Tool | Visible role |
|---|---|
| Hermes | Agent that reasons about prices, selects options, executes purchase |
| NemoClaw/OpenShell | Sandbox enforces budget limits, blocks unauthorized spend, injects Stripe credentials at runtime |
| Stripe | Collects payment, issues receipt, provides audit trail |

## Revenue model

No service to sell. The "profit" is demonstrated through:

1. Price savings (found item at RM89 vs retail RM150 = saved RM61)
2. Budget efficiency (RM200 buys RM305 worth of items)
3. Automation value (2 minutes vs hours of manual comparison)

For hackathon purposes, the "earn" part of the theme can be demonstrated by:

- The agent operating within a budget and generating measurable savings
- A future extension where the agent finds arbitrage opportunities
- Showing the agent can be given a budget, execute purchases, and report P&L

## MVP scope (13 days)

### Phase 1 — Foundation (days 1-4)

- NemoHermes sandbox running on WSL2
- Hermes config with network policy for allowed domains
- Product catalog with Stripe Price IDs
- Basic search + comparison logic
- Stripe test-mode purchase flow
- Audit report generation

### Phase 2 — Real search (days 5-9)

- Add web search/scraping for external price comparison
- Multiple item support
- Budget tracking across sessions
- Savings calculation
- NemoClaw policy refinement

### Phase 3 — Polish (days 10-13)

- Demo video (60-90 seconds)
- Documentation
- Submission materials (tweet, Discord post, Typeform)

## Demo video outline

```text
[0:00] Title: "Hermes Shopper — Your AI Shopping Agent"
[0:05] User gives budget + shopping list
[0:10] Hermes searches multiple stores
[0:20] Compares prices, finds best deal
[0:25] NemoClaw budget check passes
[0:30] Stripe checkout — payment processed
[0:40] Receipt + savings report
[0:50] "RM115 saved. Zero violations. Two minutes."
[0:55] Credits: Hermes + NemoClaw + Stripe
```
