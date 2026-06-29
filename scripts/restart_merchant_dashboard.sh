#!/usr/bin/env bash
# Restart merchant dashboard (:8096). Use from Hermes git-bash (not powershell.exe from MSYS).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
PORT=8096
for pid in $(netstat -ano 2>/dev/null | grep ":${PORT}" | grep LISTENING | awk '{print $5}' | sort -u); do
  taskkill //F //PID "$pid" 2>/dev/null || true
done
sleep 2
python src/hermes-skills/merchant/scripts/combined_merchant_dashboard.py --port "$PORT" &
for _ in $(seq 1 30); do
  if curl -sf "http://127.0.0.1:${PORT}/" >/dev/null 2>&1; then
    echo "Merchant dashboard OK http://127.0.0.1:${PORT}"
    exit 0
  fi
  sleep 1
done
echo "Merchant dashboard did not respond on :${PORT} within 30s" >&2
exit 1