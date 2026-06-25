# Phase 1 — Expanded: Sessions, Conversation History, Order Lifecycle

## Scope (user-confirmed)

### 1A. Fix LLM conversation history (the amnesia bug)
- Modify `buyer_agent_bridge.py` to accept `conversation_history` in the request
- The bridge prepends system prompt + history + new user message
- Dashboard maintains per-session message array

### 1B. Session management (visual, resumable)
- In-memory session store in `buyer_dashboard.py`: `SESSIONS = {id: {messages, created_at, title, order_ids}}`
- `GET /api/sessions` — list all sessions (id, title, timestamp, order count)
- `GET /api/sessions/<id>` — full conversation for a session
- `POST /api/chat` accepts `session_id` — creates new if absent
- "History" nav item opens sessions list in the center area
- "New Session" button in sidebar starts fresh chat
- Clicking a session loads its conversation into the chat panel
- Resuming a session lets the user ask about past orders, file complaints, request refunds

### 1C. Order status pipeline + cancellation
- Order statuses: `pending` → `confirmed` → `processing` → `shipped` → `delivered`
- Merchant config gets `auto_accept` field:
  - `auto_accept=true` (default for demo): payment confirms immediately, order goes to `processing` — CANNOT cancel
  - `auto_accept=false`: order stays `pending` until merchant confirms — CAN cancel
- `POST /acp/orders/<id>/cancel` endpoint in acp_server.py (only works if status is `pending`)
- `POST /api/cancel_order` proxy in buyer_dashboard.py
- Cancel button in order details modal/page (only shown if status is `pending`)
- Visual indicator: "⚡ Instant — cannot cancel" vs "⏳ Pending merchant confirmation — Cancel order"

### 1D. Quick CSS fixes
- Fix expanded chat scroll (`.center.expanded #chat` needs `overflow-y: auto`)
- Shorten subtitle to 1 line

### 1E. Refund/complaint flow
- Not a separate feature — just conversation context
- When a user resumes a session that has orders, the LLM can see the order history
- User can type "I want a refund for order X" and the LLM has context
- The LLM's system prompt gets updated to handle refund/complaint queries
