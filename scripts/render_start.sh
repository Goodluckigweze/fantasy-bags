#!/usr/bin/env bash
set -uo pipefail
python3 scripts/seed_catalog.py || true
bash scripts/codespace_start.sh || true
tail -F .codespace-run/logs/app.log .codespace-run/logs/sidecar.log 2>/dev/null &
if [ "${STAGE_DEMO_GAMES:-0}" = "1" ]; then
  echo "staging demo games in background"
  ( sleep 5
    . .codespace-secrets/env.sh 2>/dev/null || true
    export FB_BASE_URL="http://127.0.0.1:${PORT:-8080}"
    if [ -n "${HOUSE_KEYPAIR_JSON:-}" ]; then
      printf '%s' "$HOUSE_KEYPAIR_JSON" > .codespace-secrets/house-keypair.json
      chmod 600 .codespace-secrets/house-keypair.json
      export HOUSE_KEYPAIR_PATH="$PWD/.codespace-secrets/house-keypair.json"
    fi
    python3 scripts/stage_demo_games.py --round-seconds "${STAGE_ROUND_SECONDS:-60}" 2>&1 | tee .codespace-run/logs/stage-demo.log
    echo "stage demo exit $?" >> .codespace-run/logs/stage-demo.log
    cat .codespace-run/logs/stage-demo.log
  ) &
fi
# Keep container foreground while app runs. Restart container if app dies.
while kill -0 "$(cat .codespace-run/app.pid 2>/dev/null)" 2>/dev/null; do
  sleep 10
done
echo "app server exited"
exit 1
