#!/bin/bash
# Start both merchant servers + registry
# Usage: bash scripts/start_servers.sh

cd "$(dirname "$0")/.."

# Load .env
set -a
source .env
set +a

# Kill any existing servers on these ports
for port in 8081 8082 8090; do
    pids=$(netstat -ano 2>/dev/null | grep ":${port}.*LISTENING" | awk '{print $5}' | sort -u)
    for pid in $pids; do
        taskkill //F //PID $pid 2>/dev/null
    done
done

sleep 1

echo "Starting registry on 8090..."
MERCHANT_HOST=host.openshell.internal python src/registry/main.py &
REG_PID=$!
sleep 1

echo "Starting Bob's PC Parts on 8081..."
STRIPE_SECRET_KEY="$STRIPE_SECRET_KEY_BOB" \
MERCHANT_ID=bobs-pc-parts \
MERCHANT_NAME="Bob's PC Parts" \
MERCHANT_PORT=8081 \
MERCHANT_PRODUCTS="src/hermes-skills/merchants/bobs-pc-parts/products.json" \
ACP_PUBLIC_URL="http://127.0.0.1:8081" \
ACP_HOST="0.0.0.0" \
python src/hermes-skills/merchant/scripts/acp_server.py &
BOB_PID=$!
sleep 1

echo "Starting Alice's Office Supplies on 8082..."
STRIPE_SECRET_KEY="$STRIPE_SECRET_KEY_ALICE" \
MERCHANT_ID=alices-office-supplies \
MERCHANT_NAME="Alice's Office Supplies" \
MERCHANT_PORT=8082 \
MERCHANT_PRODUCTS="src/hermes-skills/merchants/alices-office-supplies/products.json" \
ACP_PUBLIC_URL="http://127.0.0.1:8082" \
ACP_HOST="0.0.0.0" \
python src/hermes-skills/merchant/scripts/acp_server.py &
ALICE_PID=$!
sleep 1

echo ""
echo "=== Server Status ==="
echo "Registry:  http://127.0.0.1:8090  (PID $REG_PID)"
echo "Bob:       http://127.0.0.1:8081  (PID $BOB_PID)"
echo "Alice:     http://127.0.0.1:8082  (PID $ALICE_PID)"
echo ""

# Health checks
curl -s http://127.0.0.1:8090/health && echo
curl -s http://127.0.0.1:8081/health && echo
curl -s http://127.0.0.1:8082/health && echo

echo ""
echo "Dashboards:"
echo "  Bob:   http://127.0.0.1:8081/dashboard"
echo "  Alice: http://127.0.0.1:8082/dashboard"

# Wait for all
wait
