#!/bin/bash
# Start registry + both ACP merchants inside the merchant sandbox.
# Binds only to the sandbox's Docker network IP so nothing is exposed on the host.
# Run via: wsl.exe -d Ubuntu -- docker exec -d <container> bash /sandbox/project/scripts/start_merchant_sandbox_servers.sh

cd /sandbox/project || exit 1
set -a
source .env
set +a

IP=$(hostname -I | awk '{print $1}')

echo "Merchant sandbox IP: $IP"

pkill -f "src/registry/main.py" 2>/dev/null
pkill -f "src/hermes-skills/merchant/scripts/acp_server.py" 2>/dev/null
sleep 1

REGISTRY_HOST="$IP" MERCHANT_HOST="$IP" nohup python3 src/registry/main.py > /tmp/registry.log 2>&1 &
sleep 1

STRIPE_SECRET_KEY="$STRIPE_SECRET_KEY_BOB" \
MERCHANT_ID=bobs-pc-parts \
MERCHANT_NAME="Bob's PC Parts" \
MERCHANT_PORT=8081 \
MERCHANT_PRODUCTS="src/hermes-skills/merchants/bobs-pc-parts/products.json" \
ACP_PUBLIC_URL="http://$IP:8081" \
ACP_HOST="$IP" \
nohup python3 src/hermes-skills/merchant/scripts/acp_server.py > /tmp/bob.log 2>&1 &
sleep 1

STRIPE_SECRET_KEY="$STRIPE_SECRET_KEY_ALICE" \
MERCHANT_ID=alices-office-supplies \
MERCHANT_NAME="Alice's Office Supplies" \
MERCHANT_PORT=8082 \
MERCHANT_PRODUCTS="src/hermes-skills/merchants/alices-office-supplies/products.json" \
ACP_PUBLIC_URL="http://$IP:8082" \
ACP_HOST="$IP" \
nohup python3 src/hermes-skills/merchant/scripts/acp_server.py > /tmp/alice.log 2>&1 &
sleep 1

# Bob's merchant agent (LLM-driven shop owner assistant) — port 8083
MERCHANT_ID=bobs-pc-parts MERCHANT_NAME="Bob's PC Parts" MERCHANT_PORT=8081 \
nohup python3 src/hermes-skills/merchant/scripts/merchant_agent_bridge.py --serve --port 8083 > /tmp/bob_agent.log 2>&1 &
sleep 1

# Alice's merchant agent — port 8084
MERCHANT_ID=alices-office-supplies MERCHANT_NAME="Alice's Office Supplies" MERCHANT_PORT=8082 \
nohup python3 src/hermes-skills/merchant/scripts/merchant_agent_bridge.py --serve --port 8084 > /tmp/alice_agent.log 2>&1 &
sleep 1

echo "Registry: http://$IP:8090"
echo "Bob:      http://$IP:8081 (ACP) | http://$IP:8083 (Merchant Agent)"
echo "Alice:    http://$IP:8082 (ACP) | http://$IP:8084 (Merchant Agent)"
echo "Servers running. Container will keep them alive while docker exec session is open."

# Keep the script alive so the background servers stay attached to this session
tail -f /dev/null
