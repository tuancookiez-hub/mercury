# Mercury ACP Exchange — Project Brief (Summary)

> **Purpose:** Factual copy for pitch slides, infographics, and judges. **Not** a visual style guide — visuals are produced separately. Pair with `design-concept-technical.md` for engineering facts.
>
> **Catchline:** *Mercury with NemoHermes*

---

## Names & roles

| Name | What it is |
|------|------------|
| **Mercury** | Public product — the exchange surface (demo UI, hackathon story). |
| **NemoHermes** | Buyer-side shopper agent (chat persona on `:8095`). |
| **Hermes Merchant** | Shop-owner agent on merchant dashboard (catalog, orders, shipping). |
| **NemoClaw** | Sandbox runtime + egress policy — payment keys stay in merchant vault. |
| **ACP** | Agent Commerce Protocol — HTTP API for discover, checkout, orders, fulfillment. |
| **Repo** | `NousHackathon` (Nous Market / NemoClaw ACP Exchange implementation). |

**One-liner:** AI agents shop for people and sell for merchants — safely, in isolated sandboxes, over an open commerce protocol.

**Taglines (pick one):**
- *Mercury is the surface. NemoHermes shops. The theater is proof the protocol actually ran.*
- *Your Hermes finds the deal. NemoClaw keeps the keys.*
- *ACP is the USB-C of commerce agents. Mercury is the exchange. NemoClaw is the trust layer.*

---

## Problem (plain language)

- Humans still click, compare, and hand payment details to every app.
- “Let an agent shop for you” is scary: one bug could leak cards or overspend.
- Every store integration is custom; screen-scraping does not scale.

**What Mercury demonstrates:**
1. **Delegated shopping** — user talks to NemoHermes; it discovers merchants, compares, enforces budget rules, buys only after confirm.
2. **Delegated selling** — merchant Hermes briefs the owner, manages catalog/orders/shipping; **Stripe runs only on the merchant side**.
3. **Agent-to-agent commerce** — buyer and seller talk **ACP**, not brittle scrapers.
4. **Isolation** — buyer and merchant workloads in **separate NemoClaw sandboxes**; buyer never holds `STRIPE_SECRET_KEY`.

---

## Live demo (3-pane layout)

| Pane | URL | What happens |
|------|-----|----------------|
| **Buyer** | `http://127.0.0.1:8095` | NemoHermes chat, natural-language cart (`POST /api/intent`), checkout lock, order + tool trace in thread. |
| **Exchange Theater** | `http://127.0.0.1:8097` | **Live ACP trace** — polls merchant `GET /api/exchange/recent`; **newest events at top**; not a mocked animation. |
| **Merchant** | `http://127.0.0.1:8096` | Merchant Console — **auto-briefing on load** (sales, recent orders, fulfillments, top products) with expandable tool trace. |

**ACP + Stripe (backend):** merchant ACP on `:8081` (Docker); health shows **203 products**, Stripe test connected, **152+ orders** in demo history (reset script clears for a clean take).

**Start / reset:** `scripts/start_demo.ps1` · `python scripts/reset_demo_state.py` (clears buyer sessions, orders, exchange trace).

---

## Cast (who does what)

| Actor | Role |
|--------|------|
| Human buyer | Sets intent, approves checkout |
| **NemoHermes** | Shopper agent — search, compare, policy, checkout over ACP |
| Human merchant | Owns catalog and Stripe payouts |
| **Hermes Merchant** | Briefing, analytics, inventory edits (confirmed), shipping advance |
| **Registry** | Directory of merchants exposing ACP (`:8090`, in-memory in demo) |
| **Merchant ACP servers** | Catalog, checkout sessions, orders, fulfillment APIs |
| **Stripe** | PaymentIntent / test card — **merchant sandbox only** |
| **Exchange Theater** | Human-visible audit of cross-agent + Stripe + trust events |

**Seeded merchants (demo):** Bob's PC Parts, Alice's Office Supplies (multi-tenant ACP ports in sandbox).

---

## User journey (6 steps)

1. Buyer agent searches registry — who exposes ACP?
2. Discover & compare across merchants (or instant catalog browse for FAQs).
3. Policies checked; offer selected (budget / approval rules).
4. **User confirms** purchase (checkout buttons lock on click).
5. Order placed via **ACP** (`POST /acp/checkout_sessions`); merchant charges **Stripe test**.
6. Audit receipt + buyer **“How Hermes worked”** tool trace; theater shows matching **trace_id** rows.

**Merchant mirror:** On `:8096` load, merchant agent runs **store briefing** via real tools (`sales_summary`, `recent_orders`, `list_fulfillments`, `top_products`) — not a free-form essay.

**Buyer UX notes (current build):**
- **Instant** paths: e.g. `what do you sell?` → category pills from real catalog (~1s, no long “thinking…”).
- **Intent path:** e.g. `2 apples and 1 milk` → LLM maps to **203-SKU** catalog → editable cart → checkout (~5–15s typical with warm catalog).
- Cart stays in chat after checkout; journey visible in thread.

---

## Theater — what proves “real protocol”

During checkout, center pane shows rows such as:
- `SHOPPER_AGENT` — intent / checkout steps
- `MERCHANT_ACP` — search, `checkout_sessions`, parent/child orders if multi-warehouse
- `STRIPE` — payment intent
- `TRUST` — signed offer / **HMAC-SHA256** verification (buyer may show “Offer signature verified”)

Related rows share a **trace_id**. Feed prepends new rows → **newest at top**.

---

## Safety story (three pillars)

| Pillar | Fact |
|--------|------|
| **Separate sandboxes** | Buyer `172.18.0.2` vs merchant `172.18.0.3`; buyer code cannot read merchant Stripe secrets. |
| **Human confirmation** | Purchase requires confirm; UI locks checkout/cancel on submit. |
| **Payments merchant-only** | Stripe SDK only in merchant `acp_server.py`; buyer uses HTTP ACP only. |

**Elevator:** *Hermes negotiates. NemoClaw enforces the walls. Stripe only hears from the store.*

---

## What’s live today (product checklist)

**Buyer `:8095`:** chat, intent → cart, qty controls, **daily spending limit** (sidebar), **payment card** (one-time Stripe link, Card linked / Unlink card), checkout/cancel lock, cart greyed after success, tool trace on confirm, order history, order modal (audit, merchant Stripe link, refund/issue).

**Merchant `:8096`:** shop selector, stats, auto-briefing, shipping (`list_fulfillments`, `advance_fulfillment`: picking → packed → shipped → delivered), inventory hot-reload.

**Theater `:8097`:** contained scroll, live poll of exchange API.

**ACP `:8081`:** catalog hot-reload, fulfillment endpoints, exchange recent feed for theater.

---

## Roadmap (honest)

| Phase | Focus |
|-------|--------|
| **Demo (now)** | Local registry, seeded merchants, 3-pane UI, E2E Stripe test, live theater |
| **Phase 2** | Persistent registry, merchant onboarding API, health checks |
| **Phase 3** | Many merchants, policy-aware routing, Stripe Connect |
| **Phase 4** | Federated registries, enterprise procurement agents |

---

## Gaps & honest limits (say in technical video, don’t oversell in product video)

- Registry **in-memory** — restarts re-seed merchants.
- **Localhost HTTP**, no API auth on ACP for demo.
- Buyer is **hybrid**: pre-LLM intercepts for common queries + LLM intent parser for carts — not always full tool-loop agent on every message.
- Sandbox trust is **demo-grade** (documented in recording script; answer judge questions plainly).
- No Stripe webhooks — auto-pay or polling.
- Hardcoded Docker IPs (`172.18.0.2` / `172.18.0.3`) — service discovery later.

---

## Caption bank (slides / social)

- *Shopping agents are coming. This is how you let them in without handing them your wallet.*
- *Merchants publish ACP once. Buyer agents discover forever.*
- *Confirm-to-buy is the contract with the human.*
- *Theater is the proof — not a canned animation.*

---

## Related docs

- `design-concept-technical.md` — ports, files, sequences, APIs
- `docs/ACP_COMMERCE_FLOW.md` — full flow catalogue
- `plans/mercury-demo-recording-script.md` — demo script & cheat sheet
- `NOW.md` — current engineering state
- `docs/HOUSEKEEPING.md` — stale narrative corrections + ops

---

*Version 3.1 — 2026-06-28. Sidebar payment card + daily limit; no buyer wallet. Mercury public brand; NemoHermes buyer agent.*