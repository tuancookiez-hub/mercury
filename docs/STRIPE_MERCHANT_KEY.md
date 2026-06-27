# Stripe: merchant dashboard must match STRIPE_SECRET_KEY_BOB

Checkout uses **`STRIPE_SECRET_KEY_BOB`** in `.env` (exported as `STRIPE_SECRET_KEY` in the merchant sandbox).

## Symptom

- ACP Theater shows `PaymentIntent succeeded`
- **Tuan Merchant** Stripe → **Today** stays RM0.00
- **TuanDev** Stripe → **Today** goes up

## Cause

`STRIPE_SECRET_KEY_BOB` is the **TuanDev** secret (`sk_test_51TJ…`, account `acct_…E7lKmUZpe`), not **Tuan Merchant** (`sk_test_51TK…`, account `acct_…VhbE1HUG`).

PaymentIntent IDs embed the account (e.g. `pi_…E7lKmUZpe…` → TuanDev).

Editing **host** `.env` alone is not enough until it is copied into the container at `/sandbox/project/.env`.

## Fix (one time)

1. Open **Tuan Merchant** sandbox → **Developers → API keys** → copy **Secret key** (`sk_test_51TK…`).
2. In `F:\HermesVision\NousHackathon\.env` set:
   ```env
   STRIPE_SECRET_KEY_BOB=sk_test_51TK...your_merchant_secret
   ```
3. Sync + restart ACP (copies `.env` into the merchant sandbox — **do not** use container name `merchant`):

   ```powershell
   .\scripts\sync_merchant_acp.ps1
   ```

   Or manually (name from `docker ps`):

   ```powershell
   docker exec openshell-nous-hackathon-merchant-.... bash /sandbox/project/scripts/restart_merchant_acp_in_sandbox.sh
   ```

4. Verify:
   ```powershell
   curl http://127.0.0.1:8081/health
   ```
   Expect `stripe_account_id` containing **`VhbE1HUG`** (Tuan Merchant), not `E7lKmUZpe` (TuanDev).

5. Run one checkout → **Tuan Merchant** → **Transactions** and **Today** gross volume should increase.

## Optional

Set `STRIPE_MERCHANT_ACCOUNT_ID=acct_1T4sLg9VhbE1HUG` in `.env` for future UI warnings (merchant dashboard reads `/health`).