#!/bin/bash
# Start Bob's merchant ACP server inside the merchant sandbox.
# Strict mode: any failure aborts. Pre-flight check on the Stripe key prevents
# the python child from erroring with a confusing FATAL after a 30s startup.
set -euo pipefail

cd /sandbox/project || { echo "[start_bob] cannot cd to /sandbox/project"; exit 1; }

# Load .env (set -a exports everything sourced; set +a reverts)
set -a
source .env
set +a

# Pre-flight: Bob's Stripe key must exist and look like a Stripe test secret.
if [[ -z "${STRIPE_SECRET_KEY_BOB:-}" ]]; then
  echo "[start_bob] FATAL: STRIPE_SECRET_KEY_BOB is not set in .env" >&2
  exit 1
fi
if [[ "${STRIPE_SECRET_KEY_BOB}" != sk_test_* ]]; then
  echo "[start_bob] FATAL: STRIPE_SECRET_KEY_BOB must start with sk_test_ (got: ${STRIPE_SECRET_KEY_BOB:0:10}...)" >&2
  exit 1
fi

# Start Bob on port 8081
export STRIPE_SECRET_KEY="${STRIPE_SECRET_KEY_BOB}"
export MERCHANT_ID="bobs-pc-parts"
export MERCHANT_NAME="Bob's PC Parts"
export MERCHANT_PORT="8081"
export MERCHANT_PRODUCTS="src/hermes-skills/merchants/bobs-pc-parts/products.json"
export ACP_PUBLIC_URL="http://127.0.0.1:8081"
export ACP_HOST="0.0.0.0"

echo "[start_bob] Starting Bob's PC Parts on port ${MERCHANT_PORT}..."
exec python3 src/hermes-skills/merchant/scripts/acp_server.py
