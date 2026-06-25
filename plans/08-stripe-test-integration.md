# Plan — Stripe Test-Mode Integration and RM200 End-to-End Test

Date: 2026-06-19
Workspace: `F:\HermesVision\NousHackathon`
Depends on: NemoHermes sandbox `nous-hackathon-hermes` (live, Balanced tier + github preset)
Hackathon deadline: 2026-06-30

## Goal

Replace the simulated Stripe path in `src/merchant/acp_server.py` with real Stripe test-mode API calls, and run one real RM200 end-to-end test transaction to verify the full shopping flow charges correctly under budget policy.

## Current state (recap from prior session, verified at plan time 2026-06-19)

- **NemoHermes sandbox `nous-hackathon-hermes` is live, default, Ready.** Verified via `nemohermes list` and `nemohermes nous-hackathon-hermes status`:
  - Agent: Hermes Agent v2026.5.16
  - Model: `stepfun/step-3.7-flash:free` (free tier via hermes-provider)
  - Provider: hermes-provider
  - OpenShell: 0.0.44 (docker)
  - Host GPU: yes, Sandbox GPU: enabled
  - Policies: npm, pypi, huggingface, brew, github (github added post-onboard)
  - Sandbox Id: `26f49c29-b225-4b5b-8f5f-235f60517257`, Revision: 5, Phase: Ready
  - **Permissions: not configured (default mutable state)** — flag for Phase 2 review (should this be locked down?)
  - Connected: no (not actively connected, just registered)
- **WSL Ubuntu has Python 3.14.4 at `/usr/bin/python3`.** Newer than the Windows host's Python 3.11.15. Agent code should work fine — no `f-string` syntax issues, no 3.10+ pattern matching used in the code.
- **NemoClaw policy tier: Balanced**, with `github` preset added post-onboard via `nemohermes nous-hackathon-hermes policy-add github --yes`.
- **Agent code (`src/core/agent.py`, `src/consumer/shopper.py`, `src/enterprise/procurement.py`):** deterministic Python with stdlib only (`urllib.request`, dataclasses, `BudgetPolicy`). No LLM call. No real Stripe. The README's "Inference: nvidia/nemotron-3-ultra:free (via Hermes Provider)" claim is currently aspirational — no consumer of `http://127.0.0.1:8642/v1` exists in the code.
- **Merchant server (`src/merchant/acp_server.py`):** simulates Stripe. `psp: "stripe"` appears in 3 places (lines 61, 160, 195) but no `sk_test_*` key, no `stripe.checkout.Session.create`, no `payment_intent.create`. The complete handler returns a synthetic `ord_*` ID.
- **Existing demo (deterministic) matches the README's example output verbatim.** It is reliable, no inference latency, no API failures during recording.

## Why this plan

The deterministic version works for the demo recording but does not satisfy the README's "Tech stack" claim that Stripe is real, nor the user's intent to verify the project end-to-end with a real test charge of RM200. Wiring real Stripe test mode is a 1-2 hour integration with several decision points (Checkout Sessions vs Payment Intents, redirect handling, refund flow). Doing it without a written plan risks mid-flight decisions and scope creep.

## Phase 0 — Pre-flight (current session, ~10 min)

Write this plan, confirm the runtime is healthy, and end the session so the model can be switched.

```bash
# From this Windows Hermes session — already executed 2026-06-19
wsl.exe -d Ubuntu -- bash -lc 'nemohermes list && nemohermes nous-hackathon-hermes status && python3 --version'
# Result: sandbox Ready, agent=hermes, model=stepfun/step-3.7-flash:free, policies include github, Python 3.14.4
```

**Success bar:** sandbox listed + status healthy + WSL Python 3.11+ available. If any check fails, fix before ending the session. — **PASSED.**

**End-of-session actions:**
1. Save this plan (done as part of writing it).
2. Optionally switch model: `hermes -p default setup` (or edit `~/.hermes/profiles/default/config.yaml` directly to change `model:` line). Pick GLM 5.2 or Kimi 2.7 if available and within budget.
3. End session. New session reads this plan from `plans/08`.

## Phase 1 — Smoke test current deterministic state (foreground, ~15 min)

Goal: confirm the existing code path runs end-to-end before any code changes. Catches Python env, port bindings, and path issues early.

**Why before Phase 2:** if the base is broken, the Stripe work is wasted. Stripe integration compounds on top of the agent+merchant flow, so the flow must work first.

```bash
# In WSL Ubuntu, Terminal 1
cd /mnt/f/HermesVision/NousHackathon
python3 src/merchant/acp_server.py
# Expect: "Running on http://127.0.0.1:8081" (Python 3.14.4 confirmed at /usr/bin/python3)

# In WSL Ubuntu, Terminal 2
curl -s http://127.0.0.1:8081/.well-known/acp.json | python3 -m json.tool | head -20
curl -s "http://127.0.0.1:8081/acp/feed/products?search=keyboard" | python3 -m json.tool | head -30

# Consumer mode (deterministic)
python3 src/consumer/shopper.py "I want to buy a keyboard under RM200"
# Expect: 3 products, Redragon K552 at RM89 selected, "Stripe payment: ✅ succeeded" (simulated)

# Enterprise mode
python3 src/enterprise/procurement.py "Procure 50 keyboards, budget RM8000" --budget 8000 --qty 50
# Expect: 2 suppliers, GadgetsMY at RM4,450 for 50 units, auto-approved

# Audit reports
ls -la docs/audit_*.md
cat docs/audit_*.md | head -25
# Expect: 2 audit files, both with NemoClaw policy check results
```

**Success bar:**
- Consumer returns Redragon K552 at RM89.00 with `✅ Approved` and `Order ID: ord_*`
- Enterprise returns 50-unit quote at RM4,450.00 with auto-approval and `Order ID: ord_*`
- 2 audit files in `docs/`, each timestamped, with policy check results
- No unhandled exceptions in any of the 4 commands

**If smoke fails:** the most common issues are (a) WSL Python not on PATH, (b) port 8081 already in use, (c) path mapping (`/mnt/f` vs `F:\` not matching). Diagnose each by running the failing command with `python3 -X dev` for a traceback, or `lsof -i :8081` for port conflicts.

## Phase 2 — Wire real Stripe test mode (foreground, ~1-2 hours)

Goal: replace the simulated Stripe responses in `acp_server.py` with real `stripe.checkout.Session` / `stripe.PaymentIntent` calls, and have the audit log capture the real Stripe session ID.

**Why this is Phase 2 and not Phase 1:** Phase 2 introduces external API dependencies, env-var loading, error handling, and a Stripe account requirement. Phase 1 must be green so we know the base is sound.

### 2.1 — Stripe test account and keys (10 min)

1. Free Stripe account (if not already): https://dashboard.stripe.com/register
2. Dashboard → Developers → API keys → ensure **test mode** toggle is on (top right)
3. Copy `sk_test_...` (secret) and `pk_test_...` (publishable, not needed for server-side only)
4. Add to WSL shell env (do NOT commit):

```bash
# In WSL, add to ~/.bashrc for persistence across sessions
echo 'export STRIPE_SECRET_KEY=sk_test_***' >> ~/.bashrc
source ~/.bashrc
```

5. Verify:
```bash
python3 -c "import stripe; stripe.api_key='${STRIPE_SECRET_KEY}'; print(stripe.Account.retrieve().id)"
```

### 2.2 — Add `stripe` Python package (2 min)

```bash
# Use the venv if one exists, otherwise system python
python3 -m pip install --user 'stripe>=8.0,<10.0'
# Or with uv:
# uv pip install 'stripe>=8.0,<10.0'
```

Verify:
```bash
python3 -c "import stripe; print(stripe.VERSION)"
```

### 2.3 — Modify `src/merchant/acp_server.py` (45-60 min)

**Top of file, after imports:**
- Import `stripe`
- Load `STRIPE_SECRET_KEY` from env; refuse to boot if missing or doesn't start with `sk_test_`
- `stripe.api_key = STRIPE_SECRET_KEY`

**`POST /acp/checkout_sessions` handler:**
- After building the line_items list (already there), call:
  ```python
  session = stripe.checkout.Session.create(
      payment_method_types=['card'],
      line_items=[...],  # in Stripe's format (price_data with currency='myr', unit_amount in cents)
      mode='payment',
      success_url='http://127.0.0.1:8081/acp/checkout_sessions/{CHECKOUT_SESSION_ID}/complete',
      cancel_url='http://127.0.0.1:8081/acp/checkout_sessions/{CHECKOUT_SESSION_ID}/cancel',
      metadata={'acp_session_id': internal_session_id},
  )
  ```
- Return the Stripe session URL + session ID in the response

**`POST /acp/checkout_sessions/{id}/complete` handler:**
- `stripe.checkout.Session.retrieve(id)` to fetch the session
- Verify `session.payment_status == 'paid'`
- If paid, create the order with `session.id` as the PSP reference

**`POST /acp/checkout_sessions/{id}/cancel` handler:**
- `stripe.checkout.Session.expire(id)` to mark the session cancelled

**`GET /acp/orders/{id}` handler:**
- Add the Stripe session ID to the order response so the audit log can capture it

### 2.4 — Update `src/core/agent.py` (15-20 min)

- The `complete` endpoint response now contains the real Stripe session ID — log it in the audit
- `PurchaseResult` dataclass gets a new field `stripe_session_id: Optional[str] = None`
- Audit report markdown includes a new section: `## Stripe` with session ID and amount

### 2.5 — Test in test mode without UI (15-20 min)

```bash
# Terminal 1
cd /mnt/f/HermesVision/NousHackathon
export STRIPE_SECRET_KEY=sk_test_***
python3 src/merchant/acp_server.py

# Terminal 2 — run consumer mode
python3 src/consumer/shopper.py "I want to buy a keyboard under RM200"
# Expect: a real Stripe Checkout Session URL is printed
# (since the agent code doesn't follow URLs, we'll programmatically complete it)
```

For headless completion:
```python
# In a separate Python REPL or test script
import stripe
stripe.api_key = "sk_test_***"
# Find the most recent test-mode session
sessions = stripe.checkout.Session.list(limit=1)
s = sessions.data[0]
# Confirm with a test card
s = stripe.checkout.Session.confirm(s.id, payment_method='pm_card_visa')
print(s.payment_status)  # Expect: 'paid'
```

Then re-run the complete handler via curl:
```bash
curl -X POST http://127.0.0.1:8081/acp/checkout_sessions/<session_id>/complete
# Expect: 200 OK, order created with real Stripe session ID
```

**Success bar:**
- A real Stripe Checkout Session is created in test mode (visible in Stripe Dashboard → Payments)
- `stripe.checkout.Session.confirm` with `pm_card_visa` returns `payment_status='paid'`
- The order endpoint returns the order with the real Stripe session ID
- Audit report markdown contains a `## Stripe` section with the session ID

**If integration fails:** most common issues are (a) wrong amount unit (Stripe expects cents for MYR, agent code already uses cents), (b) missing `mode='payment'`, (c) redirect URL placeholders not formatted correctly, (d) `STRIPE_SECRET_KEY` not loaded in the agent process (env var scope). Diagnose from Stripe Dashboard → Logs and `acp_server.py` stdout.

## Phase 3 — RM200 real test transaction (foreground, ~5 min)

Goal: run the actual end-to-end demo with a real RM200 test charge, verify it lands in Stripe Dashboard, and capture the audit report.

**Why Phase 3 last:** this is the actual proof. Phase 1 verified the base; Phase 2 wired real Stripe; Phase 3 runs the real flow the user intends to demonstrate.

```bash
# Terminal 1 — start merchant (with real STRIPE_SECRET_KEY)
cd /mnt/f/HermesVision/NousHackathon
export STRIPE_SECRET_KEY=sk_test_***
python3 src/merchant/acp_server.py

# Terminal 2 — RM200 consumer test
python3 src/consumer/shopper.py "I want to buy a keyboard under RM200"
# Expect: agent recommends a keyboard (RM89 by default), creates real Stripe session
# Programmatic confirm as in Phase 2.5
```

**Verification (in Stripe Dashboard → Payments, test mode):**
- One RM200 test charge in MYR (or whatever amount the test was for)
- `payment_status = paid`
- `metadata.acp_session_id` matches the order ID

**Verification (in `docs/audit_*.md`):**
- Audit file has the real `stripe_session_id` (e.g., `cs_test_...`)
- `## Stripe` section populated
- `Order ID: ord_*` matches `metadata.acp_session_id` in Stripe

**Cleanup:**
- Stripe Dashboard → Payments → click the test charge → Refund (or Expire if not yet paid)
- Verify refund appears in Dashboard

**Success bar:**
- Real test charge visible in Stripe Dashboard with correct MYR amount
- `metadata.acp_session_id` matches the order ID returned by the agent
- Audit markdown has the real Stripe session ID
- Refund processed cleanly

## Stop conditions

- **Phase 1 fails** (Python env, port, paths): fix and re-run smoke. Do not start Phase 2 on broken base.
- **Phase 2 fails** (Stripe auth, API mismatch, key not loaded): diagnose from `stripe.error.AuthenticationError`, `stripe.error.InvalidRequestError`, and merchant server logs. Do not move to Phase 3 with a half-wired integration.
- **Phase 3 fails** (no charge appears in Dashboard, audit missing Stripe ID): likely a webhook/polling race or policy gate. Check `BudgetPolicy.check()` for the consumer mode RM89 (should be auto-approved) and confirm the agent's `complete` call actually executed.

## Open decisions

- **Stripe Checkout Sessions (hosted page) vs Payment Intents (API-only)?** Plan 2.3 uses Checkout Sessions because they handle the test card UI without us writing a payment form. If you want zero-UI (e.g., for the demo Part 2 showing bulk procurement), Payment Intents with `pm_card_visa` confirm is the alternative.
- **Currency:** plan uses `myr` (Malaysian Ringgit) per the existing products.json. Stripe supports MYR but you may want to confirm your test account is enabled for it (Dashboard → Settings → Payment methods).
- **Where the audit Stripe section lives:** plan puts it in `src/core/agent.py` `PurchaseResult` and renders it in the audit markdown generator (wherever that lives — likely `src/shared/audit.py` or inline in the agent). Confirm the file structure before editing.
- **Sandbox permissions are "default mutable state"** (per `nemohermes status` output). Before demo recording, decide whether to lock down with `nemohermes nous-hackathon-hermes policy-add` of a stricter preset, or leave mutable for live demo flexibility. Not blocking Phase 1/2.
- **Sandbox model is `stepfun/step-3.7-flash:free` (free tier).** If you want a smarter model in production (post-hackathon), change via `nemohermes inference set --model <model> --provider hermes-provider`. Not needed for Phase 1-3 since the agent code is deterministic.

## Why this order

- **Phase 0 before model switch** keeps the planning step on the current (working) session.
- **Phase 1 before Phase 2** is the standard "test the base before adding dependencies" rule. If the deterministic path is broken, no point integrating Stripe.
- **Phase 2 before Phase 3** is just "build the thing, then use the thing".
- **`/goal` is partially applicable:** the phases have clear success bars, but Phase 2 is interactive coding that doesn't fit nap-mode execution. We'll work Phase 2 in real time and use /goal-style discipline (announce → run → check success bar → next phase) without formally pasting a `/goal` block.

## What to do today vs later

- **Today:** Phase 0 (now) + Phase 1 (smoke test). Should take 20-30 min total. If Phase 1 passes, you can record the deterministic demo this weekend.
- **This weekend (or early next week):** Phase 2 (Stripe integration). 1-2 hours of focused coding. Consider scheduling when you can do real-time problem-solving.
- **Before demo recording (latest by Jun 28):** Phase 3 (real test transaction). 5 min, but needs Stripe Dashboard access and willingness to do a real test charge.
