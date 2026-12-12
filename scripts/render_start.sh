#!/usr/bin/env bash
set -uo pipefail
python3 scripts/seed_catalog.py || true
bash scripts/codespace_start.sh || true
# Keep container foreground while app runs. Restart container if app dies.
while kill -0 "$(cat .codespace-run/app.pid 2>/dev/null)" 2>/dev/null; do
  sleep 10
done
echo "app server exited"
exit 1
