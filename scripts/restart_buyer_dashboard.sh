#!/usr/bin/env bash
# Restart buyer dashboard (:8095). Use this from Hermes terminal (git-bash).
# Do NOT run restart_buyer_dashboard.ps1 via powershell.exe from MSYS — it can hang the agent session.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
PORT=8095
for pid in $(netstat -ano 2>/dev/null | grep ":${PORT}" | grep LISTENING | awk '{print $5}' | sort -u); do
  taskkill //F //PID "$pid" 2>/dev/null || true
done
sleep 2
if [[ -f .env ]]; then
  set -a
  # shellcheck disable=SC1091
  source <(grep -v '^#' .env | sed 's/\r$//')
  set +a
fi
python src/hermes-skills/shopper/scripts/buyer_dashboard.py --port "$PORT" &
for _ in $(seq 1 30); do
  if curl -sf "http://127.0.0.1:${PORT}/" >/dev/null 2>&1; then
    echo "Buyer dashboard OK http://127.0.0.1:${PORT}"
    exit 0
  fi
  sleep 1
done
echo "Buyer dashboard did not respond on :${PORT} within 30s" >&2
exit 1