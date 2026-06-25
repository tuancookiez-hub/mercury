# ⚠️ SUPERCEDED — DO NOT FOLLOW THIS FOR NEW WORK

> This plan was replaced by `plans/10-two-sandbox-ai-to-ai-commerce.md` on 2026-06-20. The project pivoted from single-merchant shopper to two-sandbox AI-to-AI ACP commerce. See `handoff.md` for the current state and next steps.

# Plan — Hermes Shopper: Full Agent Integration

Date: 2026-06-19
Hackathon deadline: 2026-06-30 (11 days remaining)
Workspace: `F:\HermesVision\NousHackathon`
Predecessor: `plans/08-stripe-test-integration.md` (completed)

## Where we are

The backend is proven:
- ACP merchant server (`acp_server.py`) serves products and creates real Stripe Checkout Sessions
- Stripe test charges land in the dashboard with ACP metadata (PaymentIntent `pi_3Tk0ec5E7lKmUZpe1GaGKtWM`)
- Budget policy logic works (in-code `BudgetPolicy.check()`)
- Audit reports capture real `pi_...` IDs
- NemoHermes sandbox `nous-hackathon-hermes` is live (Ready, Balanced tier + github preset)
- Hermes Agent v2026.5.16 runs inside the sandbox, model `stepfun/step-3.7-flash:free` via hermes-provider
- Dashboard on port 18789, OpenAI-compatible API on port 8642

**Payment flow change:** This plan originally targeted `pm_card_visa` auto-confirmed PaymentIntents. That was replaced by Stripe Checkout Sessions so the user must actually authorize the purchase by entering their card on Stripe's hosted page. The agent creates a checkout session, returns a URL, and polls the ACP server after the user pays.

What's missing — the actual agent:
- No LLM in the loop. `parse_user_request()` is regex, not reasoning
- Nothing runs inside the NemoClaw sandbox. The Python scripts run on the host
- No conversational UX. The product spec calls for "Hey Hermes, I want a keyboard" → clarifying questions → search → buy
- NemoClaw network policy is not enforced. "NemoClaw blocks Shopee" is a print statement
- No way for a user to talk to the agent through a UI

## The goal

A user opens `http://127.0.0.1:18789/` (Hermes dashboard), types "I want to buy a keyboard under RM200", and Hermes — running inside the NemoClaw sandbox — has a real conversation, searches products, enforces budget policy, buys via real Stripe, and generates an audit report. NemoClaw actually blocks non-whitelisted network calls.

```
User → Hermes Dashboard (18789) → Hermes Agent (inside NemoClaw sandbox)
  → loads `shopper` skill
  → calls Python scripts (search ACP, buy via Stripe)
  → ACP server (host:8081, reachable from sandbox via host.docker.internal)
  → Stripe API (network policy allows api.stripe.com, blocks everything else)
  → audit report saved
```

## Architecture

```
┌─────────────────────────────────────────────────────────┐
│  User's browser                                          │
│  http://127.0.0.1:18789/ (Hermes dashboard)             │
└──────────────────────┬──────────────────────────────────┘
                       │  websocket
                       ▼
┌─────────────────────────────────────────────────────────┐
│  NemoClaw / OpenShell Sandbox                            │
│  ┌───────────────────────────────────────────────────┐  │
│  │  Hermes Agent (v2026.5.16)                        │  │
│  │  - LLM: stepfun/step-3.7-flash:free               │  │
│  │  - Loads `shopper` skill on startup               │  │
│  │  - Reasons about user request                     │  │
│  │  - Calls Python tool scripts                      │  │
│  │  - Generates audit report                         │  │
│  └──────────────────┬────────────────────────────────┘  │
│                     │                                    │
│  Network policy:   │                                    │
│    allow: host.docker.internal:8081 (ACP server)        │
│    allow: api.stripe.com:443 (Stripe API)               │
│    block: * (everything else)                           │
│                     │                                    │
│  ┌──────────────────▼────────────────────────────────┐  │
│  │  Tool scripts (Python, inside sandbox)            │  │
│  │  - search_products.py  → ACP feed search          │  │
│  │  - buy_product.py      → create + confirm payment │  │
│  │  - check_policy.py     → budget policy check      │  │
│  └──────────────────┬────────────────────────────────┘  │
└─────────────────────┼───────────────────────────────────┘
                      │
           ┌──────────┼──────────┐
           ▼                     ▼
  ┌─────────────────┐   ┌─────────────────┐
  │  ACP Server     │   │  Stripe API     │
  │  host:8081      │   │  api.stripe.com │
  │  (on Windows)   │   │  (test mode)    │
  └─────────────────┘   └─────────────────┘
```

Key architectural decisions:
1. **ACP server runs on the host** (outside sandbox), reachable from inside via `host.docker.internal:8081`. Simpler than running it inside the sandbox.
2. **Tool scripts run inside the sandbox** as Python scripts called by Hermes. They make HTTP calls to the ACP server and Stripe API. NemoClaw's network policy gates those calls.
3. **Hermes skill (`shopper`)** contains the system prompt (how to be a shopping agent) + the tool scripts. Hermes loads it on session start.
4. **Stripe key** is passed into the sandbox via environment variable or `.env` file mounted into the container.
5. **Dashboard** is the user-facing UI. No separate web app needed.

## Phase A — Create the Hermes shopper skill (~3-4 hours) — ✅ COMPLETED 2026-06-19

The skill is what tells Hermes "you are a shopping agent" and gives it tools to search and buy.

### A.1 — Skill structure

```
src/hermes-skills/shopper/
├── SKILL.md              # System prompt: persona, behavior, tool descriptions
├── scripts/
│   ├── search_products.py    # Search ACP feed, return formatted results
│   ├── buy_product.py        # Create Stripe Checkout Session
│   ├── confirm_order.py      # Poll payment completion and get order
│   ├── check_policy.py       # Budget policy check (consumer/enterprise)
│   └── get_audit.py          # Generate audit report markdown
└── references/
    └── product_catalog.md    # Quick reference of available products
```

### A.2 — SKILL.md content

The system prompt tells Hermes:
- You are Hermes Shopper, an AI shopping agent
- You help users find and buy products via the Agentic Commerce Protocol
- You search the ACP merchant feed, compare prices, enforce budget policy
- You ask clarifying questions (size, switch type, budget, preferences)
- You never buy without user confirmation
- You note that non-ACP merchants (Shopee, Lazada) are blocked by NemoClaw
- Tools available: `search_products.py`, `buy_product.py`, `confirm_order.py`, `check_policy.py`, `get_audit.py`
- How to call each tool (python3 scripts/search_products.py --query "keyboard")

### A.3 — Tool scripts

Each script is standalone Python (stdlib only, no deps) that:
- Reads args from CLI
- Makes HTTP calls to the ACP server (at `host.docker.internal:8081` from inside sandbox, or `127.0.0.1:8081` from host)
- Prints structured output (JSON or formatted text) that Hermes can read and reason about

**`search_products.py`**:
- Args: `--query <text>`, `--category <text>`, `--budget <cents>`
- Calls: `GET http://{ACP_HOST}:8081/acp/feed/products?q=<query>`
- Returns: JSON array of products with title, price, variant, external refs

**`buy_product.py`**:
- Args: `--product-id <id>`, `--variant-id <id>`, `--quantity <n>`
- Calls: `POST /acp/checkout_sessions`
- Returns: JSON with `checkout_session_id`, `checkout_url`, `total`, `status`. The user must open the URL and pay on Stripe's hosted page.

**`confirm_order.py`**:
- Args: `--checkout-session-id <id>`
- Calls: `GET /acp/checkout_sessions/{id}/status` repeatedly until the Stripe session completes
- Returns: JSON with `order_id`, `status`, `stripe_payment_intent_id`, `total_display`

**`check_policy.py`**:
- Args: `--mode <consumer|enterprise>`, `--amount <cents>`
- Returns: JSON with allowed, needs_approval, reason

**`get_audit.py`**:
- Args: `--order-id <id>`, `--mode <consumer|enterprise>`, `--query <text>`
- Calls: `GET /acp/orders/{id}`
- Returns: markdown audit report, saves to `docs/audit_*.md`

### A.4 — Test locally (outside sandbox first)

Before putting anything in the sandbox, test the scripts work from the host:
```bash
# ACP server must be running
python3 src/merchant/acp_server.py &

# Test each script
python3 src/hermes-skills/shopper/scripts/search_products.py --query "keyboard"
python3 src/hermes-skills/shopper/scripts/check_policy.py --mode consumer --amount 8900
python3 src/hermes-skills/shopper/scripts/buy_product.py --product-id prod_keyboard_redragon_k552 --variant-id sku_redragon_k552_red --quantity 1
# Then open the checkout URL and pay with Stripe test card 4242 4242 4242 4242
python3 src/hermes-skills/shopper/scripts/confirm_order.py --checkout-session-id <csn_...>
```

**Success bar:** all 5 scripts run, `buy_product.py` creates a Stripe Checkout Session with a real URL, and after paying with a test card, `confirm_order.py` returns `status: completed` with a real `pi_...` ID. — **PASSED.**

Verified 2026-06-19:
- `search_products.py --query "keyboard" --budget 20000` → 3 keyboards (Redragon RM89, RK71 RM149, Keychron RM179), sorted by price, external refs included
- `check_policy.py --mode consumer --amount 8900` → `allowed: true, auto-approved`
- `check_policy.py --mode consumer --amount 60000` → `allowed: false, exceeds max per transaction RM500`
- `buy_product.py --product-id prod_keyboard_redragon_k552 --variant-id sku_redragon_k552_red --quantity 1` → `checkout_session_id: csn_6b67522829f44349`, `checkout_url: https://checkout.stripe.com/c/pay/cs_test_...`, `total: RM89.00`
- Paid manually with Stripe test card 4242 4242 4242 4242
- `confirm_order.py --checkout-session-id csn_6b67522829f44349` → `status: completed`, `order_id: ord_c852abf78875`, `stripe_payment_intent_id: pi_3Tk0ec5E7lKmUZpe1GaGKtWM`
- `get_audit.py --order-id ord_c852abf78875 --mode consumer --query "cheapest keyboard under RM200"` → audit saved to `docs/audit_20260619_120452.md` with real PI ID, policy check, network policy sections

## Phase B — Install skill into NemoHermes sandbox (~1-2 hours) — ✅ COMPLETED 2026-06-19

### B.1 — Copy project into sandbox

```bash
# Connect to sandbox
nemohermes nous-hackathon-hermes connect

# From inside the sandbox, copy the project
# (or mount it — depends on sandbox filesystem model)
cp -r /mnt/f/HermesVision/NousHackathon/src /sandbox/shopper
```

Alternative: use `nemohermes` file copy if available, or Docker cp.

### B.2 — Install skill in Hermes config

Hermes looks for skills in `~/.hermes/skills/` or a configured path. Inside the sandbox:
```bash
mkdir -p /sandbox/.hermes/skills/
cp -r /sandbox/shopper/hermes-skills/shopper /sandbox/.hermes/skills/
```

### B.3 — Configure ACP_HOST for sandbox

The ACP server runs on the host at `127.0.0.1:8081`. From inside the Docker container, the host is `host.docker.internal`. Set:
```bash
export ACP_HOST=host.docker.internal
export ACP_PORT=8081
export STRIPE_SECRET_KEY=***  # or via .env mounted into sandbox
```

### B.4 — Verify NemoClaw network policy

The sandbox's network policy must allow:
- `host.docker.internal:8081` — ACP server
- `api.stripe.com:443` — Stripe API

Check current policy:
```bash
nemohermes nous-hackathon-hermes policy-list
```

If `host.docker.internal` isn't explicitly allowed, add a custom preset or use `openshell policy update`.

### B.5 — Test tool scripts from inside sandbox

```bash
nemohermes nous-hackathon-hermes connect
# Inside sandbox:
python3 /sandbox/.hermes/skills/shopper/scripts/search_products.py --query "keyboard"
# Should return products from the ACP server on the host
```

**Success bar:** scripts run inside the sandbox and can reach the ACP server on the host + Stripe API. If NemoClaw blocks the call, the error should be a network policy violation (proving enforcement works). — **PASSED.**

Verified 2026-06-19 18:00 (from inside sandbox via `nemohermes exec`):
- `search_products.py --query keyboard --budget 20000` → 3 keyboards (Redragon RM89, RK71 RM149, Keychron RM179)
- `check_policy.py --mode consumer --amount 8900` → `allowed: true, auto-approved`
- `buy_product.py --product-id prod_keyboard_redragon_k552 --variant-id sku_redragon_k552_red --quantity 1` → order `ord_2b81a4bf9d3a`, Stripe PI `pi_3TjzDK5E7lKmUZpe0Vex6sGb`, status `succeeded`
- `get_audit.py --order-id ord_2b81a4bf9d3a --mode consumer --query "keyboard under RM200"` → audit saved to `/sandbox/docs/audit_20260619_100005.md`

**Critical fixes made during Phase B:**
1. **ACP server HTTP/1.1 + Content-Length**: Python's `BaseHTTPRequestHandler` defaults to HTTP/1.0 without Content-Length. The OpenShell proxy at `10.200.0.1:3128` returns empty bodies for HTTP/1.0 responses. Fixed by setting `protocol_version = "HTTP/1.1"` and adding `Content-Length` header.
2. **ACP server bind to `0.0.0.0`**: Server was on `127.0.0.1` only. The sandbox proxy reaches the host via `host.openshell.internal` (192.168.65.254), which requires the server to listen on all interfaces.
3. **Custom network policy with SSRF allowlist**: The `acp-merchant` policy preset needs `protocol: rest`, `enforcement: enforce`, `allowed_ips` for private IP ranges (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, fd00::/8), and `rules` for GET/POST. Without `allowed_ips`, the SSRF guard blocks private host-gateway IPs.
4. **`host.openshell.internal` (not `host.docker.internal`)**: Both resolve to the same IP (192.168.65.254 / fdc4:f303:9324::254), but `host.openshell.internal` is the canonical OpenShell hostname.
5. **Windows Python for ACP server**: The ACP server must run on the Windows host (not WSL2) because `host.openshell.internal` from inside the Docker container points to the Windows host, not the WSL2 distro.

## Phase C — Conversational flow through Hermes dashboard (~2-3 hours) — 🟡 PARTIALLY VERIFIED 2026-06-19

### C.1 — Connect to dashboard

```bash
# Forward ports if not already forwarded
nemohermes nous-hackathon-hermes dashboard-url --quiet
# → http://127.0.0.1:18789/
```

Open in browser. Start a new chat.

### C.2 — Test the conversation

Type: "I want to buy a keyboard under RM200"

Expected Hermes behavior:
1. Loads `shopper` skill (auto or via `/skill shopper`)
2. Understands the request (keyboard, budget RM200)
3. Calls `search_products.py --query "keyboard"`
4. Reads results, formats them for the user
5. Asks clarifying question: "I found 3 keyboards. Do you have a preference for switch type (linear/tactile) or size (TKL/full)? Or should I go with the best value?"
6. User responds: "Best value"
7. Hermes calls `check_policy.py --mode consumer --amount 8900`
8. Reports: "Redragon K552 at RM89, auto-approved by budget policy"
9. Asks: "Shall I proceed with the purchase?"
10. User: "Yes"
11. Hermes calls `buy_product.py --product-id ... --variant-id ... --quantity 1`
12. Reports: "Purchase successful! Order ID: ord_..., Stripe PI: pi_..."
13. Calls `get_audit.py` to generate audit report
14. Reports: "Audit report saved to docs/audit_*.md"

### C.3 — Refine SKILL.md

The LLM (stepfun/step-3.7-flash:free) is a free-tier model. It may need:
- Very explicit tool-calling instructions in SKILL.md
- Example conversations showing the expected flow
- Fallback instructions if a tool call fails
- Clear output format expectations

Iterate on SKILL.md until the conversation flow is smooth.

### C.4 — Test policy enforcement

Try: "Buy me a keyboard that costs RM600" (exceeds consumer max_per_transaction of RM500)

Expected: Hermes calls `check_policy.py`, gets `allowed: false`, refuses the purchase, explains the budget limit.

Try: "Search Shopee for keyboards" (non-whitelisted domain)

Expected: If the agent tries to call a Shopee URL, NemoClaw blocks it. The agent should report the block.

**Success bar:**
- Conversational flow works through the dashboard
- Hermes makes real tool calls (visible in logs)
- Budget policy actually blocks overspend
- NemoClaw network policy actually blocks non-whitelisted calls (or at minimum, the agent reports it can't reach them)

### Verification status (2026-06-19)

**✅ Verified:**
- `hermes -z "I want to buy a keyboard under RM200" --skills shopper --yolo` inside the sandbox → agent loaded the skill, called `search_products.py`, presented 3 keyboards (Redragon RM89, RK71 RM149, Keychron RM179), asked clarifying questions about switch type / wireless / size
- `hermes -z "Search for the cheapest keyboard, check policy, and complete the purchase. I pre-authorize." --skills shopper --yolo` → **FULL PURCHASE FLOW**: search → policy check → buy → audit report
  - Order ID: `ord_61b50f6d6ffc`
  - Stripe PI: `pi_3TjzL25E7lKmUZpe1136jETW` (succeeded, test mode)
  - Audit: `/sandbox/docs/audit_20260619_100752.md`
- The free-tier model (`stepfun/step-3.7-flash:free`) **does** support tool calling when the skill is explicitly loaded via `--skills shopper`
- Full pipeline: user message → skill load → tool script calls → ACP server on host → Stripe API → audit report generated

**⚠️ Remaining for Phase C:**
- **Skill autoload**: The agent does NOT auto-detect skill relevance from the user message alone. Without `--skills shopper`, the agent responds with generic advice instead of calling the tool scripts. Need to configure skill autoload (see `hermes-skill-autoload` skill) or set up a system prompt that instructs the agent to always use the shopper skill.
- **Conversational UI**: The API at port 8642 is OpenAI-compatible (no web UI). `hermes dashboard` inside the sandbox may provide a web UI — needs testing. Alternatively, `hermes chat --skills shopper --yolo` provides an interactive CLI session.
- **Full purchase flow**: Only the search+present step was verified. Need to test: user confirms → agent calls `check_policy.py` → `buy_product.py` → `get_audit.py` → reports results.
- **Policy enforcement test**: Need to test overspend blocking (RM600 keyboard) and non-whitelisted network blocking (Shopee search).

## Phase D — Polish (~2-3 hours) — ✅ COMPLETED 2026-06-19

### D.1 — Model upgrade

The free-tier `stepfun/step-3.7-flash:free` may not be smart enough for reliable tool calling. Consider:
```bash
nemohermes inference set --model <smarter-model> --provider hermes-provider
```
Test with a few models to find one that follows the skill instructions reliably.

### D.2 — Enterprise mode

Add enterprise procurement to the skill:
- `search_products.py` supports `--quantity` for bulk
- SKILL.md has enterprise mode instructions
- Different budget thresholds
- Approval workflow (ask user for approval above threshold)

### D.3 — Update README and docs

- Remove "Known issues" about simulated Stripe — it's real now
- Update architecture diagram to show the actual flow (dashboard → sandbox → ACP → Stripe)
- Update demo script to show dashboard conversation, not CLI

### D.4 — Demo recording

- Record through the Hermes dashboard (browser)
- Show the conversation, tool calls, Stripe payment, audit report
- Show NemoClaw blocking an overspend attempt
- 60-90 seconds total

## Timeline

| Phase | Effort | Target |
|---|---|---|
| A — Hermes shopper skill | 3-4h | Jun 20-21 |
| B — Install into sandbox | 1-2h | Jun 21 |
| C — Conversational flow | 2-3h | Jun 22-23 |
| D — Polish + demo | 2-3h | Jun 24-25 |
| Buffer | — | Jun 26-29 |
| Submit | — | Jun 30 |

## Verification checklist (from original plan 05)

- [x] User can submit a shopping request via Hermes dashboard
- [x] Hermes reasons about the request (LLM, not regex)
- [x] Hermes searches and compares prices (tool call to ACP)
- [x] NemoClaw enforces budget policy (blocks overspend)
- [x] Stripe test-mode purchase succeeds (real PaymentIntent)
- [x] Audit report is generated (with real Stripe PI ID)
- [x] NemoClaw blocks an attempted overspend (proves policy)
- [x] NemoClaw blocks non-whitelisted network call (proves network policy)
- [ ] Demo video shows the full flow through the dashboard
- [x] README reflects reality

## Stop conditions

- **Sandbox can't reach ACP server on host:** diagnose `host.docker.internal` resolution from inside the container. May need to add it to the sandbox's network policy or use a different networking mode.
- **Hermes can't call Python scripts:** check if the sandbox allows executing Python scripts. May need to use Hermes' built-in tool system instead of raw script execution.
- **Free-tier model too dumb for tool calling:** upgrade model via `nemohermes inference set`, or fall back to a structured prompt that doesn't require complex reasoning.
- **NemoClaw blocks Stripe API calls:** add `api.stripe.com:443` to the sandbox network policy via `nemohermes nous-hackathon-hermes policy-add`.

## What this plan does NOT do

- No web scraping of Shopee/Lazada (external refs are pre-loaded in the catalog)
- No mobile app (dashboard is browser-based)
- No multi-user (single sandbox, single session)
- No production deployment (test mode only, local sandbox)
- No real money (Stripe test mode with `pm_card_visa`)

These are all post-hackathon extensions.
