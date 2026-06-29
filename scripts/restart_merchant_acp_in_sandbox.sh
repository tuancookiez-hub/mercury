#!/bin/bash
# Force-restart merchant ACP when port 8081 is stuck (Address already in use).
set -e
cd /sandbox/project
set -a
source .env
set +a
pkill -9 -f "src/hermes-skills/merchant/scripts/acp_server.py" 2>/dev/null || true
sleep 2
export STRIPE_SECRET_KEY="${STRIPE_SECRET_KEY_BOB}"
export MERCHANT_ID=bobs-pc-parts
export MERCHANT_NAME="Nous Market"
export MERCHANT_PORT=8081
export MERCHANT_PRODUCTS=src/hermes-skills/merchants/bobs-pc-parts/products.json
export ACP_HOST=0.0.0.0
nohup python3 src/hermes-skills/merchant/scripts/acp_server.py >>/tmp/bob.log 2>&1 &
sleep 3
curl -sf -m 5 "http://127.0.0.1:8081/health" && echo acp_ok
curl -sf -m 5 "http://127.0.0.1:8081/api/exchange/recent?tail=1" && echo exchange_ok || echo exchange_missing