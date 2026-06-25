#!/usr/bin/env bash
# Start the cross-merchant AI buyer dashboard on port 8095.
# The dashboard routes every purchase workflow through the NemoClaw buyer sandbox
# via the file-based bridge in buyer_agent_bridge.py.

cd "$(dirname "$0")/.." || exit 1

echo "Starting buyer dashboard on http://127.0.0.1:8095 ..."
python src/hermes-skills/shopper/scripts/buyer_dashboard.py
