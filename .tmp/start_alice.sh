#!/bin/bash
# Start Alice merchant ACP server inside the merchant sandbox
cd /sandbox/project

# Load .env
set -a
source .env
set +a

# Start Alice on port 8082
KEY_NAME="STRIPE_SECRET_KEY_ALICE"
export STRIPE_SECRET_KEY="${!KEY_NAME}"
export MERCHANT_ID=alices-office-supplies
export MERCHANT_NAME="Alice Office Supplies"
export MERCHANT_PORT=8082
export MERCHANT_PRODUCTS=src/hermes-skills/merchants/alices-office-supplies/products.json
export ACP_PUBLIC_URL=http://172.18.0.3:8082
export ACP_HOST=0.0.0.0

echo "Starting Alice on port 8082"
exec python3 src/hermes-skills/merchant/scripts/acp_server.py
