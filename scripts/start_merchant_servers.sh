#!/bin/bash
# Start registry + both merchant ACP servers INSIDE the merchant sandbox.
# The host port-forwards 8090/8081/8082 to the merchant container
# (see scripts/create_merchant_sandbox.sh), so the buyer sandbox reaches
# them via host.openshell.internal.
#
# Usage: bash scripts/start_merchant_servers.sh

set -e

CONTAINER=$(wsl.exe -d Ubuntu -- bash -c "docker ps -q --filter 'name=openshell-nous-hackathon-merchant'")
if [ -z "$CONTAINER" ]; then
  echo "ERROR: merchant sandbox not running. Start it with:"
  echo "  bash scripts/create_merchant_sandbox.sh"
  exit 1
fi

echo "Starting registry on 8090 (inside merchant sandbox)..."
wsl.exe -d Ubuntu -- docker exec -d "$CONTAINER" bash -c \
  "cd /sandbox/project && set -a && source .env && set +a && export MERCHANT_HOST=host.openshell.internal && nohup python3 src/registry/main.py > /tmp/registry.log 2>&1 &"

echo "Starting Bob on 8081..."
wsl.exe -d Ubuntu -- docker exec -d "$CONTAINER" bash -c \
  "nohup bash /sandbox/project/start_bob.sh > /tmp/bob.log 2>&1 &"

echo "Starting Alice on 8082..."
wsl.exe -d Ubuntu -- docker exec -d "$CONTAINER" bash -c \
  "nohup bash /sandbox/project/start_alice.sh > /tmp/alice.log 2>&1 &"

sleep 3
echo ""
echo "=== Health checks (via host port-forward) ==="
curl -s --max-time 5 http://127.0.0.1:8090/health && echo
curl -s --max-time 5 http://127.0.0.1:8081/health && echo
curl -s --max-time 5 http://127.0.0.1:8082/health && echo
