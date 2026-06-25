#!/bin/bash
TOKEN_FILE="/tmp/nous_token.txt"
if [ ! -f "$TOKEN_FILE" ]; then
    echo '{"success": false, "error": "nous_token_missing"}'
    exit 1
fi
TOKEN=$(cat "$TOKEN_FILE")
export NEMOCLAW_INFERENCE_BASE_URL="https://inference-api.nousresearch.com/v1"
export NEMOCLAW_PROVIDER_KEY="$TOKEN"
export NEMOCLAW_MODEL="nvidia/nemotron-3-super-120b-a12b"
cd /sandbox/shopper/scripts
exec python3 buyer_agent_bridge.py "$@"
