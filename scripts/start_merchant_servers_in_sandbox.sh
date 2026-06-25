#!/bin/bash
# Start registry + both ACP merchants inside the merchant sandbox
# Bind only to the Docker network IP (172.18.0.3) so nothing is exposed to the host

cd /sandbox/project || exit 1
set -a
source .env
set +a

# Determine merchant sandbox IP on openshell-docker network
IP=$(hostname -I | awk '{print $1}')

pkill -f "src/registry/main.py" 2>/dev/null
pkill -f "src/hermes-skills/merchant/scripts/acp_server.py" 2>/dev/null
sleep 1

MERCHANT_HOST="$IP" python3 src/registry/main.py > /tmp/registry.log 2>&1 &
sleep 1

STRIPE_SECRET_KEY="$STRIPE_SECRET_KEY_BOB" \
MERCHANT_ID=bobs-pc-parts \
MERCHANT_NAME="Bob's PC Parts" \
MERCHANT_PORT=8081 \
MERCHANT_PRODUCTS="src/hermes-skills/merchants/bobs-pc-parts/products.json" \
ACP_PUBLIC_URL="http://$IP:8081" \
ACP_HOST="$IP" \
python3 src/hermes-skills/merchant/scripts/acp_server.py > /tmp/bob.log 2>&1 &
sleep 1

STRIPE_SECRET_KEY="$STRIPE_SECRET_KEY_ALICE" \
MERCHANT_ID=alices-office-supplies \
MERCHANT_NAME="Alice's Office Supplies" \
MERCHANT_PORT=8082 \
MERCHANT_PRODUCTS="src/hermes-skills/merchants/alices-office-supplies/products.json" \
ACP_PUBLIC_URL="http://$IP:8082" \
ACP_HOST="$IP" \
python3 src/hermes-skills/merchant/scripts/acp_server.py > /tmp/alice.log 2>&1 &
sleep 1

echo "Registry: http://$IP:8090"
echo "Bob:      http://$IP:8081"
echo "Alice:    http://$IP:8082"

sleep 1
curl -s http://$IP:8090/health
curl -s http://$IP:8081/health
curl -s http://$IP:8082/health
