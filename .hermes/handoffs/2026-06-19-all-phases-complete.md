# Handoff — Stripe Checkout Sessions Integration Complete

Date: 2026-06-19
Session: Replaced deprecated `stripe-link-cli` with real Stripe Checkout Sessions

## What changed

- Deprecated `stripe-link-cli` (U.S.-only agent auth) and pivoted to Stripe Checkout Sessions.
- Rewrote `src/merchant/acp_server.py` to create Stripe Checkout Sessions instead of auto-confirming PaymentIntents with `pm_card_visa`.
- Added `confirm_order.py` to poll for payment completion.
- Updated `buy_product.py` to return a `checkout_url` instead of auto-confirming.
- Fixed `get_audit.py` to handle JSON-serialized SQLite columns for `payment` and `line_items`.
- Updated `README.md` and `plans/09-full-agent-integration.md` to reflect the new flow.

## Verified end-to-end (real test payment)

- Agent (inside `nous-hackathon-hermes` sandbox) searched products, found Redragon K552 at RM89.00.
- `check_policy.py` auto-approved under RM200 consumer budget.
- `buy_product.py` created Stripe Checkout Session `csn_6b67522829f44349` with URL `https://checkout.stripe.com/c/pay/cs_test_...`
- User paid manually with Stripe test card `4242 4242 4242 4242`.
- `confirm_order.py` returned `status: completed`, `order_id: ord_c852abf78875`, `stripe_payment_intent_id: pi_3Tk0ec5E7lKmUZpe1GaGKtWM`.
- `get_audit.py` generated `docs/audit_20260619_120452.md`.

## What's left

- Update `SKILL.md` to explicitly describe the Stripe Checkout URL + confirm flow (already partially updated, but could be tightened).
- Record a demo video of the new flow (user chat → checkout URL → payment → audit).

## Quick start for next session

```bash
# 1. Start ACP server on Windows host
cd F:/HermesVision/NousHackathon
ACP_HOST=0.0.0.0 ACP_PUBLIC_URL=http://127.0.0.1:8081 python src/merchant/acp_server.py

# 2. Connect to sandbox
wsl.exe -d Ubuntu -- bash -lc 'nemohermes nous-hackathon-hermes connect'

# 3. Inside sandbox, start interactive chat (shopper skill auto-loads)
hermes chat --yolo
```
