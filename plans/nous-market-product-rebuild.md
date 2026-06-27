# Nous Market — Product Rebuild Plan

**Status:** DRAFT — awaiting Tuna's review before any code changes.
**Branch:** `overnight/nous-market` (current)
**Last commit:** `aef7fc1`
**Created:** 2026-06-27

---

## Executive Summary

We're rebuilding Nous Market from hackathon demo → real product. The ACP protocol underneath
(cart → auto-pay → warehouse splitting → fulfillment) is genuinely innovative and already works.
The fragility, the "weird AI replies," the scenario buttons — those are surface layer problems.

**Goal:** Build a commerce platform buyers actually want to shop on and merchants actually
want to operate — with AI as an optional enhancement layer, not the primary interface.

---

## What We Have Today

**Code footprint:**
- `buyer_dashboard.py` — 4,204 LOC (Python http.server + embedded HTML/CSS/JS)
- `combined_merchant_dashboard.py` — 4,358 LOC (same pattern)
- `acp_server.py` — 1,854 LOC (the actual commerce engine, solid)
- `buyer_agent_bridge.py` — 689 LOC (LLM-driven agent, runs in NemoClaw sandbox)

**What works:**
- ACP protocol: cart → one Stripe PaymentIntent → parent order → N child orders by warehouse, ~1.5s end-to-end
- 203 products across 10 categories (real catalog from bobs-pc-parts)
- Multi-warehouse splitting (parent + 5 children per order)
- HMAC-signed offer chain (registry → merchant → buyer)
- LLM agent that can search, compare, buy, audit
- B2B tier system (admin/buyer/approver roles, spend caps)

**What's broken:**
- Chat-first UX (nobody shops groceries by typing "housewarming party for 6")
- Scenario buttons = hackathon theater (no real user scenario)
- 4200-line monoliths with triple-quoted JS inside Python
- No persistence beyond session-scoped SQLite (carts and orders vanish on page refresh)
- No user identity, no auth, no "your order history"
- Manual process babysitting (netstat | grep → taskkill → restart)
- No shared schema between backend and frontend (JS hardcodes field names)
- Silent exit code 1 crashes from port conflicts

---

## Product Vision

### Buyer Side (Nous Market buyer portal)

**Primary UX — like GrabMart / Shopee Food / Instacart:**
- **Browse:** Product grid with images, categories, search, filters (price, category, in-stock)
- **Cart:** Tap to add, adjust quantities, remove items, persistent across sessions
- **Checkout:** Stripe Checkout redirect with proper confirmation page
- **Order History:** "Your Orders" — status tracking (New → Picking → Packed → Shipped → Delivered)
- **AI Assistant (optional):** "Ask Hermes" floating button for:
  - "What should I buy for a housewarming dinner for 8?"
  - "Compare these two olive oils"
  - "Build me a meal plan for the week under RM200"

**NOT the primary interface.** The agent is a smart shopping assistant, not the only way to shop.

### Merchant Side (Store admin dashboard)

**Primary UX — like Shopify admin / Toast / Square Retail:**
- **Orders queue:** New orders with fulfillment states, click to advance status
- **Inventory:** Stock levels, low-stock alerts, quick edit
- **Revenue overview:** Today / week / month, top products, AOV
- **ACP restocking:** One-click restock button when low-stock → triggers supplier ACP flow
- **AI agent (optional):** "What should I reorder this week?" recommendations

### Underneath (the actual innovation)

- **ACP protocol** handles all agent-to-agent commerce (already works)
- **Shared ledger:** HMAC-signed offers, audit chain from registry → merchant → buyer
- **Buyer agent** (Hermes) can browse, negotiate, transact on behalf of the human
- **Merchant agent** can auto-restock from suppliers via the same protocol
- **Same system, two directions:** buyer→merchant for purchases, merchant→supplier for restocking

---

## Architecture

### Stack Decisions

**Frontend:**
- React 18 + Vite + TypeScript (Tuna's familiar, matches TUI app tech)
- Tailwind CSS for styling (fast to build, looks good out of box)
- Shadcn/ui components (pre-built accessible primitives: cards, buttons, dialogs, forms)
- TanStack Query for data fetching and caching
- Zustand for cart state (lightweight, persistent)

**Backend:**
- **Keep Python** but migrate from `http.server.BaseHTTPRequestHandler` → **FastAPI**
  - Proper async support, Pydantic schema validation, auto-generated OpenAPI docs
  - Same codebase, just restructured. Migration is mechanical, not rewriting from scratch.
- **Pydantic models** = source of truth for API shapes. Frontend TypeScript types can be generated from OpenAPI.
- **SQLite** for persistence (already there, just formalize the schema and migrations)
- **Supervisor pattern** for process management: one `start.py` that orchestrates all services with PID files and health checks

**Database:**
- Current: ad-hoc SQLite tables scattered across `_db_insert_session`, `_b2b_*`, etc.
- Target: central `data/nous_market.db` with proper migrations (e.g., via `alembic` or simple versioned SQL files)
- Tables: `users`, `carts`, `cart_items`, `orders`, `order_items`, `products` (cached catalog), `sessions`, `audit_events`

**Static Files:**
- Each dashboard has its own `static/` folder (HTML, CSS, JS, images)
- Built from React source via Vite → `dist/` served by FastAPI as static mount
- Python no longer generates HTML strings

### Service Topology

```
[Buyer React App]        ← Vite build, served by FastAPI as static files
        ↓ API calls
[Buyer API: FastAPI]     ← :8095  (replaces buyer_dashboard.py)
        ↓
   ┌────┴─────────────────┬─────────────────┐
   ↓                      ↓                 ↓
[Bridge/Sandbox]    [SQLite DB]      [Stripe]
   ↓
[Merchant ACP: FastAPI]  ← :8081  (acp_server.py, keep as-is)
        ↓
[Merchant React App]     ← Vite build, served by FastAPI as static files
        ↓ API calls
[Merchant Admin API]     ← :8096  (replaces combined_merchant_dashboard.py)
```

Three FastAPI services, each with their own React frontend. Shared Pydantic schemas.
All started by one `start.py` with health probes.

---

## Phased Roadmap

### Phase 1: Split the Monolith (Foundation)

**Goal:** Kill the fragility. Make the codebase maintainable, testable, lintable.

**Work:**
1. Set up `web/buyer/` (Vite + React + TS) project
2. Set up `web/merchant/` (same)
3. Set up `api/buyer/` (FastAPI project) and migrate `buyer_dashboard.py` handlers piece by piece
4. Set up `api/merchant/` (FastAPI) and migrate `combined_merchant_dashboard.py`
5. Define Pydantic models for the shared API shapes (cart, order, product, user)
6. Extract all embedded HTML/CSS/JS from Python files into frontend `static/` trees
7. `acp_server.py` stays as-is initially (it's the cleanest piece; convert to FastAPI in its own pass)
8. Write `start.py` that launches all services with PID files + health checks
9. Add structured JSON logging throughout
10. Add a `Makefile` / `package.json` scripts for common operations

**Done when:**
- `python start.py` brings up everything, `python stop.py` tears it down cleanly
- Buyer UI at `:8095` is React, calling FastAPI
- Merchant admin at `:8096` is React, calling FastAPI
- All existing functionality (buying, orders, audit) works through the new stack
- No triple-quoted HTML strings in any Python file
- `ruff check` and `tsc --noEmit` both pass clean

**Out of scope:** Any new UX features. This is pure infrastructure work.

---

### Phase 2: Buyer Marketplace (Main Product)

**Goal:** Build the UX buyers actually want.

**Pages:**
1. **Home / Browse**
   - Category sidebar (10 categories from the existing catalog)
   - Product grid with cards (image, name, price, stock, "Add to cart")
   - Search bar (searches the 203-product live catalog)
   - Filters: price range, category, availability

2. **Product Detail**
   - Multiple images (if available), full description
   - Price, stock indicator, quantity selector
   - Related products ("Customers also bought")
   - "Ask Hermes" inline: "Is this gluten-free?" / "What pairs with this?"

3. **Cart Drawer / Page**
   - Line items with images, qty +/- buttons, remove
   - Subtotal by category
   - Persistent across sessions (DB-backed, keyed by user)
   - "Checkout" → Stripe Checkout redirect
   - "Ask Hermes: build me a meal plan" — agent enriches the cart

4. **Checkout**
   - Stripe-hosted checkout page (already wired in `acp_server.py`)
   - Confirmation page: "Order #XYZ confirmed — 20 items from Nous Market — RM147.10"
   - Link to order detail

5. **Your Orders**
   - List of past orders with date, total, status
   - Click through to order detail: items, per-warehouse breakdown, status timeline
   - Audit trail link ("see signed offers")

6. **AI Assistant (floating)**
   - "Ask Hermes" button always visible
   - Opens a chat drawer (not the whole app)
   - Can search catalog, build bundles, answer questions about products
   - NOT required for shopping — it's an enhancement layer

**Done when:**
- A new user can browse → add to cart → checkout → see order history without typing a single word
- Cart survives page refresh and tab close
- AI assistant helps when asked, stays out of the way otherwise
- Scenario buttons are **gone**

**Out of scope:** Merchant admin improvements, multi-merchant (one "Nous Market" store), B2B flows.

---

### Phase 3: Merchant Admin (Seller Tooling)

**Goal:** Something a store owner would actually use.

**Pages:**
1. **Orders Queue**
   - New orders with buyer name, total, item count, status
   - Click to advance: New → Picking → Packed → Shipped → Delivered
   - Bulk actions ("mark all picking")
   - Notifications for new orders

2. **Inventory Dashboard**
   - All 203 products with current stock
   - Low-stock alerts (configurable threshold)
   - Inline stock adjustment
   - Category filter

3. **Revenue Overview**
   - Today / this week / this month
   - Top products by revenue and units
   - Average order value
   - Order count chart

4. **AI Restocking**
   - "What should I reorder?" → agent analyzes stock levels + sell-through → proposes replenishment orders
   - One-click "Place restock order" triggers ACP buy from supplier
   - Same protocol as buyer purchases, just reversed direction

**Done when:**
- Merchant can process 50 orders/day without friction
- Low-stock items surface proactively
- Restocking takes one confirmation, not five steps
- Revenue numbers reconcile with Stripe

---

### Phase 4: Hardening & Polish

**Goal:** A product you'd deploy to real users.

**Work:**
- User auth (email + password or magic link; no OAuth complexity initially)
- Sessions tied to users, not browser tabs
- Proper error taxonomy (not generic "failed to connect")
- Rate limiting on public endpoints
- Audit log viewer in UI (not just DB queries)
- Deployment script (single command → working instance on a Linux box)
- Admin docs: "How to set up Nous Market for your store"
- Buyer docs: "How to shop and use the Hermes assistant"
- Structured JSON logging for production (ELK-compatible)
- Monitoring hooks (Prometheus endpoints)
- Tests: backend API tests (pytest), frontend component tests (Vitest), E2E smoke test (Playwright)

---

## Scope Boundaries

### In Scope (for v1)

- Single merchant (Nous Market / Bob's Parts) with 203 products, 5 warehouses
- One buyer identity system
- Stripe payments
- ACP between buyer ↔ merchant ↔ supplier
- Hermes AI as optional shopping assistant
- Local dev / single-machine deployment

### Out of Scope (for now)

- Multi-merchant public marketplace (depth over breadth)
- Buyer-to-buyer resale
- Mobile apps (web-first, mobile apps later if traction)
- Subscription / SaaS billing tiers for merchants
- Native mobile UI
- Multi-language support
- Payment providers other than Stripe

---

## Open Questions for Tuna

1. **Product name & brand:** Is "Nous Market" the final name, or placeholder? Do you want to keep the existing visual brand (the Antón/Playfair/Inter font stack + dark navy palette), or redesign?

2. **AI identity:** Keep "NemoHermes" and "Bob" as the agent names visible to users, or give them friendlier display names?

3. **Scenario buttons:** You and I agree they go. Just confirming — no demo scenarios at all in v1, right? Or do we keep one "Demo mode" toggle for hackathon/judge presentations that's clearly labeled as such?

4. **Phase order:** My recommendation is 1 → 2 → 3 → 4. Would you prefer to skip Phase 1's "split the monolith" and just build the new UI from scratch, letting the old dashboards rot? (I'd advise against that because we'd lose the battle-tested ACP logic — better to extract first.)

5. **Auth:** Email+password? Magic link? SSO? Just anonymous sessions with a "name me" first-visit prompt?

6. **Deployment target:** Single-machine Linux box (easiest)? Docker Compose? Kubernetes (overkill)? This affects the Phase 4 deployment script.

7. **Catalog:** 203 products from bobs-pc-parts is a weird supermarket. Do we want to replace the catalog with actual grocery data, or keep the PC parts theme (maybe rebrand as "Nous Hardware Store")? This affects every screenshot and demo.

---

## Risks & Mitigations

| Risk | Mitigation |
|------|-----------|
| Phase 1 feels like wasted work (no new features) | Strict 1-2 day timebox; we keep the old dashboards running until new stack is green |
| Scope creep (add more merchants, B2B, subscriptions...) | Hard "out of scope" list above — we revisit after Phase 3 is done |
| Frontend build takes forever | Shadcn/ui + Tailwind = fast; resist custom component temptation |
| Migration bugs (lose existing ACP logic) | Keep all Python logic as-is initially; only restructure into FastAPI routes. Tests lock behavior first. |
| Tuna gets bored / distracted | No time pressure per his own words; phase gates mean he can stop and ship any completed phase |

---

## Success Criteria (v1)

A fresh user can:
1. Visit the buyer site
2. Browse 203 products by category
3. Build a cart over 10 minutes
4. Close the tab and come back the next day — cart is still there
5. Check out via Stripe
6. See their order in "Your Orders" with live status updates
7. Ask the Hermes assistant "what should I cook for breakfast?" and get useful suggestions

A merchant can:
1. Log into their admin
2. See new orders as they come in
3. Move them through fulfillment in 3 clicks
4. See today's revenue at a glance
5. One-click restock low-inventory items via ACP

None of that should feel fragile, weird, or like a hackathon demo.
