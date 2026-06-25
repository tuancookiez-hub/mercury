# NemoClaw ACP Exchange — QOL & UX Improvement Plan

**Date:** 2026-06-21
**Status:** Draft — pending research profile findings
**Sources:** User testing feedback, codebase audit, industry research (pending)

---

## THE CRITICAL BUG (fix first, before any QOL work)

### The LLM is stateless — no conversation history

**What you experienced:** After quoting a gel pen set, you said "confirm" and the LLM had no idea what you were confirming. It asked "What product would you like to purchase?" despite having just quoted one.

**Root cause:** `buyer_agent_bridge.py` line 459-462:
```python
messages = [
    {"role": "system", "content": SYSTEM_PROMPT},
    {"role": "user", "content": user_query + confirmed_note},
]
```
Every `/api/chat` call creates a **brand new conversation** with only the latest query. The LLM has zero context from previous turns. Same issue in `merchant_agent_bridge.py` line 399-402.

**Why "Accept Offer" works but "confirm" in chat doesn't:** The Accept Offer button sends `confirmed: true` which injects a system note telling the LLM to proceed — but the LLM still doesn't know WHAT to buy because it has no memory of the search it just did. The current code works only because the LLM re-runs the search in the same call when `confirmed=true`.

**Fix:** Maintain a conversation history array on the server side (in-memory per session). Each `/api/chat` call appends to the history and sends the full thread to the LLM. This is the #1 priority — without it, the chat is a fancy single-shot query box, not a conversation.

**Impact:** This single fix would resolve most of the "LLM is stupid" perception. It's not stupid — it has amnesia.

---

## CATEGORY A: User-Reported Issues (from your testing)

### A1. Expanded chat can't scroll
**Problem:** When chat is expanded to fill the viewport, the user can't scroll through the conversation history.
**Fix:** CSS — `.center.expanded .conversation #chat { overflow-y: auto; }` is likely missing or overridden. The `#chat` element has `overflow-y: auto` but the expanded `.conversation` may be capping its height without allowing the inner scroll.
**Effort:** 5 min CSS fix.

### A2. Order details should be a page, not a popup
**Problem:** The order details modal is cramped for the amount of data (summary + payment + audit report).
**Fix:** Create a dedicated `/orders/<id>` route in `buyer_dashboard.py` that renders a full-page order detail view. The Order Book cards link to this page. Keep the modal as a "quick peek" option (click card = modal, click "View full details" = page).
**Industry pattern:** Shopify, Amazon, Stripe — order details are always a full page, not a modal. Modals are for quick status checks.
**Effort:** 2-3 hours (new HTML template + route).

### A3. Order Book should be a page, not a section
**Problem:** The Order Book is crammed below the route stepper. With 18+ orders it needs its own page.
**Fix:** Create `/orders` route — a full Order Book page with search, filter (by merchant, by status, by date range), and sortable columns. The main dashboard shows the 3 most recent orders as a preview, with a "View all orders →" link.
**Industry pattern:** Every B2B procurement platform (Coupa, Ariba) has a dedicated orders page. The dashboard shows counts + recent items, the orders page shows the full table.
**Effort:** 3-4 hours (new page + table component + filter UI).

### A4. History nav item should be session history
**Problem:** "History" in the left sidebar is decorative. The user wants it to show past chat sessions.
**Fix:** Implement session management:
- Each conversation gets a `session_id` (UUID)
- `POST /api/chat` accepts an optional `session_id` — if provided, appends to that session; if not, creates a new one
- `GET /api/sessions` returns a list of past sessions with first message, timestamp, order count
- `GET /api/sessions/<id>` returns the full conversation
- The "History" nav item opens a sessions list page; clicking one loads that conversation
- "New Session" button in the sidebar starts fresh
**Industry pattern:** ChatGPT, Claude, Perplexity — all have session history in the sidebar. AI commerce assistants need this because a purchase is a multi-turn conversation.
**Effort:** 4-6 hours (backend session store + frontend sessions page + chat history loading). Depends on A0 (conversation history) being done first.

### A5. Merchant "Extracted Intent" has no options
**Problem:** The merchant dashboard doesn't have an equivalent of the buyer's Extracted Intent card.
**Fix:** The merchant dashboard's right sidebar shows Shop Overview (revenue/orders/products) + Top Products + Recent Orders. No "intent" concept applies to merchants. Instead, add a **"Buyer Activity"** section showing what buyer agents have searched for, what quotes were requested, and what offers are pending. This requires the merchant ACP server to log search/quote requests.
**Effort:** 3-4 hours (backend logging + frontend section).

### A6. Catalogs are too small (3 items each)
**Problem:** With only 3 products per merchant, the "compare across sellers" demo doesn't work. The LLM correctly reports "no alternatives" because there ARE no alternatives.
**Fix:** Expand both catalogs to 10+ items each, with overlapping categories so price comparison works:
- **Bob's PC Parts** (electronics): add USB-C cables (RM15-45), HDMI cables (RM12-35), webcam (RM89), headset (RM159), mousepad (RM19), laptop stand (RM79), USB hub 4-port (RM35), Bluetooth speaker (RM99)
- **Alice's Office Supplies** (office): add A4 paper ream (RM18), stapler (RM12), clipboard (RM8), whiteboard markers (RM15), file organizer (RM35), desk lamp (RM45), calculator (RM29), scissors (RM7), sticky notes (RM5)
- Add 2-3 products that BOTH merchants sell at different prices (e.g., USB-C cable at Bob for RM25, at Alice for RM32 — same product, Bob is cheaper)
**Effort:** 1-2 hours (JSON editing + verifying the LLM finds them).

### A7. Quick Settings all lead to the same modal
**Problem:** All 4 Quick Settings rows (Spending Rules, Preferred Sellers, Auto-Negotiate, Security) open the same settings modal.
**Fix:** Two options:
- **Option A (simpler):** Remove "Security" and "Spending Rules" as separate rows. Keep just "Auto-Negotiate" (with inline toggle) and "Preferred Seller" (with inline dropdown). No modal needed — everything is inline in the sidebar.
- **Option B (richer):** Make each row open a different section of the modal: Spending Rules = budget cap + per-transaction limit, Preferred Sellers = merchant checklist, Auto-Negotiate = toggle + aggressiveness slider, Security = session timeout + API key status (display only).
**Recommendation:** Option A — simpler is better for a demo. The modal is overkill for 3 settings.
**Effort:** 1 hour (Option A) or 3 hours (Option B).

### A8. Subtitle under "Buy with NemoHermes" is too long
**Problem:** "Hermes turns your natural-language requests into purchase intents and finds the best ACP offers." wraps to 2 lines.
**Fix:** Shorten to: "Tell me what you need. I'll find the best ACP offer." or just "Your autonomous buying agent."
**Effort:** 2 min CSS/text fix.

### A9. Notification bell should show counter-offers
**Problem:** The bell icon is decorative. When a buyer negotiates, the merchant's counter-offer should appear as a notification.
**Fix:** 
- Backend: when the merchant LLM responds with a different price than the original quote, flag it as a "counter-offer" in the response
- Frontend: the bell icon shows a red badge with the count of unread counter-offers
- Clicking the bell opens a dropdown listing all counter-offers with accept/reject buttons
**Industry pattern:** P2P marketplaces (eBay, Poshmark) have offer/counter-offer notifications. B2B platforms have approval workflows.
**Effort:** 3-4 hours (backend flag + frontend dropdown + state management).

### A10. Accept Offer should have a "Pay Now" confirmation step
**Problem:** Currently Accept Offer immediately charges. The user wants a 2-step flow: Accept Offer (gets quote) → Pay Now (actually charges).
**Fix:** Redesign the flow:
1. User types request → LLM searches → shows offer in Best Offer card
2. User clicks **"Accept Offer"** → LLM runs `check_policy` → shows the final price + payment terms → button changes to **"Pay Now"**
3. User clicks **"Pay Now"** → LLM calls `buy` → Stripe charges → order confirmed
4. The Best Offer card shows the payment status: "Auto-charged" or "Waiting for merchant confirmation"
**This is the correct industry pattern** — every e-commerce checkout has a "review order" step before "place order."
**Effort:** 2-3 hours (UI flow redesign + API changes to split quote → accept → pay into 3 calls).

### A11. Show whether payment is auto-charged or pending
**Problem:** The user doesn't know if the merchant auto-accepts payments or requires manual confirmation.
**Fix:** 
- The merchant ACP server already has `auto_pay` mode. Add a `requires_manual_confirmation` field to the merchant's `/.well-known/acp.json` discovery doc.
- The buyer dashboard shows a badge on the Best Offer card: "⚡ Instant Payment" or "⏳ Requires Merchant Approval"
- If manual, the order status shows "pending" until the merchant approves (merchant dashboard gets an "Approve Order" button)
**Effort:** 2 hours (backend field + frontend badge).

---

## CATEGORY B: Backend features the UI doesn't surface

### B1. Budget policy check results
The backend runs `check_policy` and returns `{"allowed": true, "reason": "Auto-approved", "mode": "consumer", "amount_myr_cents": 12900}`. The UI doesn't show this. **Add a "Policy Check" row in the Best Offer card** showing: ✅ Auto-approved (Consumer mode, RM129.00 under RM200.00 auto-approve threshold).

### B2. Full trace of tool calls
The backend returns `trace.tool_calls[]` with every tool the LLM called (search_products, check_policy, buy, get_audit). The UI doesn't show this. **Add a "How Hermes worked" expandable section** below each NemoHermes message showing the tool call chain: "Searched 'mouse' → Found 1 match → Checked policy (auto-approved) → Purchased → Generated audit report." This is a killer demo feature — it shows the AI's reasoning process.

### B3. Merchant revenue/analytics
The merchant ACP server has `/api/inventory/summary` returning `total_revenue_cents`, `completed_order_count`, `product_count`, `session_count`. The merchant dashboard shows these as static numbers but doesn't chart them. **Add a simple revenue-over-time chart** (last 7 days, bar chart) using the order timestamps.

### B4. Product search with budget filter
The `search_products` tool accepts `budget_myr_cents` and `category` filters. The UI doesn't expose these. **Add a budget slider and category dropdown** in the chat input area or as a filter on the search.

### B5. Multiple variants per product
Products support multiple variants (e.g., Redragon K552 has "Red Switch" and "Blue Switch" variants at different prices). The UI only shows the cheapest. **Add variant selection** in the Best Offer card when multiple variants exist.

### B6. Audit report is already generated
The `get_audit` tool writes a full markdown audit report to `/tmp/audit_*.md` in the buyer sandbox. The order details modal shows it as raw text. **Render the audit report as styled HTML** (using the same markdown renderer as chat) and add a "Download audit report" button.

### B7. Hot-reload catalog mutations
The merchant LLM can mutate prices/availability via `update_product_price` and `set_availability`. The merchant dashboard shows the mutation in chat but doesn't show the before/after diff. **Add a "Recent Changes" section** in the merchant dashboard showing: "Redragon K552 price changed from RM89.00 to RM79.00 (2 min ago)".

---

## CATEGORY C: Industry-standard UX patterns to adopt

*(Pending research profile findings — will fill in after the dispatch returns)*

### C1. Quote → Review → Pay flow (confirmed by user request A10)
Standard in every e-commerce platform. Current flow (chat → Accept Offer → instant charge) skips the review step.

### C2. Order status pipeline
Standard: `pending → confirmed → processing → shipped → delivered`. Current: `confirmed` only. Add at least `pending → confirmed → completed` so the user sees the lifecycle.

### C3. Price comparison table
When searching across merchants, show a side-by-side comparison table (merchant, product, price, availability, shipping time). The LLM already does this in markdown — the UI should render it as a styled comparison card, not just chat text.

### C4. Empty states
Every list/grid should have a proper empty state: "No orders yet — your purchases will appear here." "No sessions found — start a new conversation." Currently shows "—" or nothing.

### C5. Loading states
Replace "Loading..." with skeleton screens (already partially done, needs to be consistent across all data-fetching sections).

### C6. Responsive/mobile
Current 3-column grid (260/center/360) breaks below 1100px. For the demo this is fine (demo is on desktop), but for real use it needs a responsive breakpoint.

### C7. Keyboard shortcuts
- `Cmd/Ctrl+K` — focus chat input
- `Cmd/Ctrl+Enter` — send message
- `Esc` — close any modal / collapse expanded chat
- `↑` / `↓` — navigate through past messages (like terminal history)

---

## CATEGORY D: Things to REMOVE (simplification)

### D1. Route Status stepper
The 4-step route stepper (Message received → Intent extracted → Seller ACP queried → Offer ready) adds visual noise without value. The user doesn't need to see the internal pipeline. **Remove it or collapse it to a single "Hermes is working..." → "Done" indicator.**

### D2. Message reactions (👍 👎 Copy)
The thumbs up/down and copy buttons on NemoHermes messages are decorative. They don't feed back into anything. **Remove them** unless we wire them to actual feedback collection.

### D3. "Security" Quick Settings row
There's no security feature behind it. **Remove it.**

### D4. Buyer dropdown ("B Buyer ▾")
The dropdown in the top-right does nothing. **Remove it or replace with a "New Session" button.**

### D5. Left sidebar nav items (Deals, Seller ACPs, Logs)
These are decorative — they don't navigate anywhere. **Either wire them up or remove them.** Keep only: Overview, Buy, History, Settings.

---

## PRIORITY ORDER

### Phase 1 — Fix the conversation (blocks everything)
1. **A0** — Conversation history in buyer_agent_bridge.py (the amnesia bug)
2. **A0b** — Same fix in merchant_agent_bridge.py
3. **A8** — Shorten subtitle (2 min)
4. **A1** — Fix expanded chat scroll (5 min)

### Phase 2 — The purchase flow
5. **A10** — Accept Offer → Pay Now 2-step flow
6. **A11** — Show auto-charge vs pending status
7. **A6** — Expand catalogs to 10+ items each with overlapping products
8. **B2** — Show tool call trace ("How Hermes worked")
9. **B1** — Show policy check result in the Best Offer card

### Phase 3 — Navigation & pages
10. **A2** — Order details as a page (not modal)
11. **A3** — Order Book as a page
12. **A4** — Session history (requires A0 done first)
13. **D1** — Remove route status stepper
14. **D4/D5** — Remove dead nav items

### Phase 4 — Polish
15. **A7** — Simplify Quick Settings (inline, no modal)
16. **A9** — Notification bell with counter-offers
17. **B3** — Revenue chart on merchant dashboard
18. **B6** — Styled audit report + download button
19. **B5** — Variant selection
20. **D2/D3** — Remove decorative elements
21. **C4/C5** — Empty states + loading skeletons everywhere

---

## WHAT THE RESEARCH PROFILE IS INVESTIGATING

The dispatch I sent is researching:
1. How B2B procurement platforms (Coupa, Ariba, SAP Concur) handle quote-to-order
2. How AI shopping assistants (Perplexity, Google, Amazon Rufus) present offers
3. Order history vs order book standard patterns
4. Negotiation/counter-offer UI patterns
5. Session/conversation management in AI commerce
6. Standard buyer vs seller dashboard KPIs
7. Auto-pay vs manual confirmation UI cues

When it returns, I'll merge its findings into Category C and update the priority list.

---

## THINGS I HAVEN'T RESEARCHED YET (honest gaps)

- **Stripe Connect onboarding flow** — how real platforms let new sellers connect their Stripe account (we discussed this but haven't researched the actual UI)
- **Webhook-based real-time updates** — how real platforms push order status changes instead of polling every 10s
- **Multi-currency support** — the impact of adding USD/EUR alongside MYR
- **Search relevance/scoring** — the current `search_products` does naive keyword matching; real platforms use ML ranking
- **Cart/multi-item checkout** — currently 1 product per purchase; real procurement has carts
- **Approval workflows** — for enterprise mode, purchases above RM200 should require manager approval (the policy exists in the backend but no UI for it)
- **Receipt/invoice generation** — real B2B platforms generate PDF invoices; we have audit reports but no invoice
- **Shipping/fulfillment tracking** — not in scope but users will ask about it
