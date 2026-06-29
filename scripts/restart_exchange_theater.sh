#!/usr/bin/env bash
# Restart exchange theater (:8097). Mirror of restart_buyer_dashboard.sh.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
PORT="${EXCHANGE_THEATER_PORT:-8097}"
for pid in $(netstat -ano 2>/dev/null | grep ":${PORT}\b" | grep LISTENING | awk '{print $5}' | sort -u); do
  taskkill //F //PID "$pid" 2>/dev/null || true
done
sleep 2
if [[ -f .env ]]; then
  set -a
  # shellcheck disable=SC1091
  source <(grep -v '^#' .env | sed 's/\r$//')
  set +a
fi
python src/hermes-skills/merchant/scripts/exchange_theater.py --port "$PORT" >> data/exchange_theater.log 2>&1 &
for _ in $(seq 1 30); do
  if curl -sf "http://127.0.0.1:${PORT}/" >/dev/null 2>&1; then
    echo "Exchange theater OK http://127.0.0.1:${PORT}"
    exit 0
  fi
  sleep 1
done
echo "Exchange theater did not respond on :${PORT} within 30s" >&2
exit 1
