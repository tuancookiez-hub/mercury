#!/bin/bash
cd /sandbox/project || exit 1
set -a
source .env
set +a

IP=$(hostname -I | awk '{print $1}')
echo "Merchant sandbox IP: $IP"

pkill -f "src/registry/main.py" 2>/dev/null
pkill -f "src/hermes-skills/merchant/scripts/acp_server.py" 2>/dev/null
pkill -f "merchant_agent_bridge" 2>/dev/null
sleep 1

# Registry - bind to 0.0.0.0, but report 127.0.0.1 as ACP URLs for host-side bridge
REGISTRY_HOST="0.0.0.0" MERCHANT_HOST="127.0.0.1" nohup python3 src/registry/main.py > /tmp/registry.log 2>&1 &
sleep 1

# Bob's ACP - ACP_PUBLIC_URL uses 127.0.0.1 so the bridge on the host can reach it
STRIPE_SECRET_KEY="${STRIPE_SECRET_KEY_BOB}" \
MERCHANT_ID=bobs-pc-parts \
MERCHANT_NAME="Bob's PC Parts" \
MERCHANT_PORT=8081 \
MERCHANT_PRODUCTS="src/hermes-skills/merchants/bobs-pc-parts/products.json" \
ACP_PUBLIC_URL="http://127.0.0.1:8081" \
ACP_HOST="$IP" \
nohup python3 src/hermes-skills/merchant/scripts/acp_server.py > /tmp/bob.log 2>&1 &
sleep 1

# Alice's ACP
STRIPE_SECRET_KEY="${STRIPE_SECRET_KEY_ALICE}" \
MERCHANT_ID=alices-office-supplies \
MERCHANT_NAME="Alice's Office Supplies" \
MERCHANT_PORT=8082 \
MERCHANT_PRODUCTS="src/hermes-skills/merchants/alices-office-supplies/products.json" \
ACP_PUBLIC_URL="http://127.0.0.1:8082" \
ACP_HOST="$IP" \
nohup python3 src/hermes-skills/merchant/scripts/acp_server.py > /tmp/alice.log 2>&1 &
sleep 1

# Bob's merchant agent
MERCHANT_ID=bobs-pc-parts MERCHANT_NAME="Bob's PC Parts" MERCHANT_PORT=8081 \
nohup python3 src/hermes-skills/merchant/scripts/merchant_agent_bridge.py --serve --port 8083 > /tmp/bob_agent.log 2>&1 &
sleep 1

# Alice's merchant agent
MERCHANT_ID=alices-office-supplies MERCHANT_NAME="Alice's Office Supplies" MERCHANT_PORT=8082 \
nohup python3 src/hermes-skills/merchant/scripts/merchant_agent_bridge.py --serve --port 8084 > /tmp/alice_agent.log 2>&1 &
sleep 1

echo "Registry: http://$IP:8090"
echo "Bob:      http://127.0.0.1:8081 (ACP public) | http://$IP:8081 (internal)"
echo "Alice:    http://127.0.0.1:8082 (ACP public) | http://$IP:8082 (internal)"
echo "Servers running."
tail -f /dev/null
