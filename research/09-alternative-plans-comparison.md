# Alternative Project Plans — Honest Comparison

Date: 2026-06-17
Status: brainstorming

## Goal

Find the strongest possible project that:
- Is **zero human contact** (user constraint)
- Maximizes **NemoClaw + Hermes + Stripe** visibility
- Has clear **"earn, spend, run operations"** theme alignment
- Is feasible in **13 days**
- Can produce a **60-90 second demo video**
- Has a **profit/efficiency story** without requiring sales

## Alternative 1 — Price Watcher + Auto-Buyer

The shopping agent, but with persistence.

```text
User: "Watch this wishlist, auto-buy when price hits target"

Wishlist:
  - Logitech MX Master 3S, target: RM250 (currently RM380)
  - Sony WH-1000XM5, target: RM800 (currently RM1100)
  - Anker 737 Power Bank, target: RM150 (currently RM220)

Hermes:
  - monitors prices daily
  - compares across sources
  - when target hit, triggers NemoClaw policy check
  - if budget allows, purchases via Stripe
  - logs decision and reasoning

NemoClaw:
  - enforces "buy only if target price met"
  - enforces daily/weekly spend cap
  - blocks unauthorized stores
  - injected Stripe credentials

Stripe:
  - customer pre-loaded with RM2000 budget
  - agent uses Link / PaymentIntent to purchase
  - receipts + audit trail
```

Why this could be better:
- More **autonomous** (runs without user intervention)
- More **agentic** (decision-making, patience, timing)
- More **demo-friendly** (can show "watching for 3 days, then bought")
- **Higher profit angle** (RM130 savings per item, multiple items)

Why this could be worse:
- Harder to demo in real-time
- Price scraping complexity
- Need 1-3 day wait to show real action

## Alternative 2 — Subscription/Tool Optimizer

The agent audits and optimizes your recurring spend.

```text
User: "Here's my current subscription list + bills"

User provides:
  - Spotify RM25/mo
  - Netflix RM55/mo
  - Adobe CC RM240/mo
  - Internet RM99/mo
  - Phone RM50/mo

Hermes:
  - analyzes usage
  - finds cheaper alternatives
  - identifies unused subscriptions
  - proposes changes
  - executes cancellations + new signups via Stripe

NemoClaw:
  - allows Stripe only
  - blocks other sites
  - enforces "no more than RM300/mo total" cap
  - requires user approval for cancellations

Stripe:
  - manages all subscriptions
  - tracks savings
  - bills/exports
```

Why this could be better:
- Real **automation** story
- Clear **savings** metric
- Uses Stripe's subscription/portal features heavily
- NemoClaw policy very visible (block overspend)

Why this could be worse:
- Less visually exciting
- User needs to share subscription data
- May need real accounts to demo
- Fewer "wow" moments in video

## Alternative 3 — AI Procurement Agent (Digital Tools/SaaS)

The agent finds and buys the best digital tools for a specific use case.

```text
User: "I need a CRM, project management tool, and email marketing platform.
       Total budget: RM500/mo"

Hermes:
  - researches options
  - compares features/prices
  - selects best fit
  - sets up Stripe subscriptions
  - generates report

NemoClaw:
  - enforces RM500/mo cap
  - allows only Stripe + specific SaaS sites
  - blocks random network access

Stripe:
  - subscription billing
  - tracks total spend
  - manages multiple vendors
```

Why this could be better:
- **B2B framing** scores well with judges
- Clear **"real operations"** theme
- NemoClaw budget enforcement very visible
- Multi-step decision-making

Why this could be worse:
- Feels too "B2B"
- Demo requires explaining use case
- Less "AI for me personally" angle
- Could feel like service-selling (which user dislikes)

## Alternative 4 — Bill/Utility Optimizer

The agent finds cheaper phone, internet, insurance, energy plans.

```text
User: "Optimize my phone + internet + insurance"

Hermes:
  - reads current bills
  - compares providers
  - finds better plans
  - initiates switches
  - tracks savings over time

NemoClaw:
  - allows only telco/utility sites
  - blocks random access
  - enforces no auto-commitment above RM100/mo
  - requires user approval for switches

Stripe:
  - handles new billing setup
  - cancels old subscriptions
  - tracks net savings
```

Why this could be better:
- **Real monthly savings** story
- Practical, relatable
- Uses Stripe subscription features

Why this could be worse:
- Switching providers is hard to automate
- Region-specific (Malaysia)
- Hard to demo in 90 seconds
- Complex verification

## Alternative 5 — Refund/Dispute Agent

The agent monitors your charges and auto-files for refunds when appropriate.

```text
User: "Here's my last 30 days of charges"

Charges:
  - Flight cancelled — should be refundable
  - Duplicate subscription — refundable
  - Item not received — refundable
  - Damaged product — refundable

Hermes:
  - reads charges
  - identifies refund candidates
  - drafts dispute messages
  - files via merchant/Stripe
  - tracks refund status

NemoClaw:
  - allows merchant support + Stripe disputes
  - blocks other actions
  - enforces "max 5 disputes per session"
  - requires user approval per dispute

Stripe:
  - processes refunds
  - tracks dispute status
  - updates customer balance
```

Why this could be better:
- **Recover lost money** = real profit
- Highly practical
- Clear ROI

Why this could be worse:
- Requires user's actual purchase history
- Hard to verify refund eligibility
- Real money = real risk if wrong
- Not as "agentic" feel

## My honest ranking

| Rank | Idea | Strength | Risk |
|---|---|---|---|
| 1 | **Price Watcher + Auto-Buyer** | Most autonomous, most "wow" | Demo timing |
| 2 | **Shopping Concierge (multi-item)** | Strong improvements over single-item shopping | Catalog depth |
| 3 | **Subscription Optimizer** | Real automation, clear savings | Less visual |
| 4 | **Shopping Agent (original)** | Solid, feasible, demo-friendly | Simpler than alt 1 |
| 5 | **Bill Optimizer** | Real savings | Region-specific, slow demo |
| 6 | **Refund Agent** | Money recovery | Real-money risk |
| 7 | **Procurement Agent (B2B)** | Business-flavored | Boring |

## My recommendation

**Top pick: Alternative 1 — Price Watcher + Auto-Buyer**

Why:
- It is the **most autonomous** version of the shopping agent
- It shows Hermes making **decisions over time** (not just one search)
- It has the strongest **"agent acts on my behalf"** narrative
- It is genuinely **useful post-hackathon**
- The savings math is dramatic (RM130+ per item is real money)
- NemoClaw policy is highly visible (price target, budget cap, network whitelist)
- Stripe is highly visible (auto-purchase, receipt, subscription funding)
- Demo can show: "Agent watched for 3 days, then bought when target hit"

**Fallback: Original shopping agent** — if time pressure is too high, the one-shot search-and-buy version is more demo-safe.

## Why I don't recommend the others

- **Subscription Optimizer**: Too dry, hard to make visually exciting
- **Bill Optimizer**: Region-locked, slow demo, complex verification
- **Refund Agent**: Real money risk, hard to verify cases
- **Procurement Agent**: B2B-flavored, less "AI for me" feel

## Compromise: Best of both

Combine **Alternative 1 (Price Watcher)** with the **original shopping agent** as a sub-mode.

```text
Mode A: One-shot shop
  "Find me the cheapest keyboard under RM150, buy it"
  → Search, compare, buy immediately

Mode B: Watch + Auto-buy
  "Watch this wishlist, buy when prices hit target"
  → Monitor, decide, buy when criteria met

Both modes use:
  - Same Hermes agent
  - Same NemoClaw policy framework
  - Same Stripe integration
  - Same audit report format
```

This gives:
- Demo safety (one-shot mode is reliable)
- Wow factor (watcher mode is impressive)
- Same codebase
- Same architecture

## Final recommendation

Build **Price Watcher + Auto-Buyer**, with a **one-shot shopping mode** as a fallback/demo-safe path.

It is strictly better than the original one-shot shopping agent because:
1. More autonomous
2. More agentic
3. Same code, just add a polling/scheduler
4. Better demo story (patience + decision)
5. Stronger profit narrative
