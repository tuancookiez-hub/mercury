#!/bin/bash
# Start Alice's merchant ACP server inside the merchant sandbox.
# Strict mode: any failure aborts. Pre-flight check on the Stripe key prevents
# the python child from erroring with a confusing FATAL after a 30s startup.
set -euo pipefail

cd /sandbox/project || { echo "[start_alice] cannot cd to /sandbox/project"; exit 1; }

# Load .env (set -a exports everything sourced; set +a reverts)
set -a
source .env
set +a

# Pre-flight: Alice's Stripe key must exist and look like a Stripe test secret.
if [[ -z "${STRIPE_SECRET_KEY_ALICE:-}" ]]; then
  echo "[start_alice] FATAL: STRIPE_SECRET_KEY_ALICE is not set in .env" >&2
  exit 1
fi
if [[ "${STRIPE_SECRET_KEY_ALICE}" != sk_test_* ]]; then
  echo "[start_alice] FATAL: STRIPE_SECRET_KEY_ALICE must start with sk_test_ (got: ${STRIPE_SECRET_KEY_ALICE:0:10}...)" >&2
  exit 1
fi

# Start Alice on port 8082
export STRIPE_SECRET_KEY="${STRIPE_SECRET_KEY_ALICE}"
export MERCHANT_ID="alices-office-supplies"
export MERCHANT_NAME="Alice's Office Supplies"
export MERCHANT_PORT="8082"
export MERCHANT_PRODUCTS="src/hermes-skills/merchants/alices-office-supplies/products.json"
export ACP_PUBLIC_URL="http://127.0.0.1:8082"
export ACP_HOST="0.0.0.0"

echo "[start_alice] Starting ${MERCHANT_NAME} on port ${MERCHANT_PORT}..."
exec python3 src/hermes-skills/merchant/scripts/acp_server.py
