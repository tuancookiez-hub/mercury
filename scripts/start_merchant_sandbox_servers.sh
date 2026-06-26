#!/bin/bash
# Start registry + Nous Market ACP merchant inside the merchant sandbox.
# Run via: wsl.exe -d Ubuntu -- docker exec -d <container> bash /sandbox/project/scripts/start_merchant_sandbox_servers.sh

cd /sandbox/project || exit 1
set -a
source .env
set +a

IP=$(hostname -I | awk '{print $1}')

echo "Merchant sandbox IP: $IP"

# Kill previous instances cleanly
pkill -9 -f "src/registry/main.py" 2>/dev/null || true
pkill -9 -f "src/hermes-skills/merchant/scripts/acp_server.py" 2>/dev/null || true
pkill -9 -f "src/hermes-skills/merchant/scripts/merchant_agent_bridge.py" 2>/dev/null || true
sleep 2

# Start registry
REGISTRY_HOST="$IP" MERCHANT_HOST="$IP" nohup python3 src/registry/main.py > /tmp/registry.log 2>&1 &
sleep 2

# Start Nous Market ACP server
STRIPE_SECRET_KEY="$STRIPE_SECRET_KEY_BOB" \
MERCHANT_ID=bobs-pc-parts \
MERCHANT_NAME="Nous Market" \
MERCHANT_PORT=8081 \
MERCHANT_PRODUCTS="src/hermes-skills/merchants/bobs-pc-parts/products.json" \
ACP_PUBLIC_URL="http://$IP:8081" \
ACP_HOST="0.0.0.0" \
nohup python3 src/hermes-skills/merchant/scripts/acp_server.py > /tmp/bob.log 2>&1 &
sleep 2

# Start Nous Market merchant agent
MERCHANT_ID=bobs-pc-parts MERCHANT_NAME="Nous Market" MERCHANT_PORT=8081 \
nohup python3 src/hermes-skills/merchant/scripts/merchant_agent_bridge.py --serve --port 8083 > /tmp/bob_agent.log 2>&1 &
sleep 2

echo "Registry: http://$IP:8090"
echo "Nous Market: http://$IP:8081 (ACP) | http://$IP:8083 (Merchant Agent)"
echo "Servers running."

# Keep script alive
tail -f /dev/null
