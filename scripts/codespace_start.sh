#!/usr/bin/env bash
# Fantasy Bags — Codespaces stack starter (deployment kit).
#
# Brings the FULL stack up unattended inside a GitHub Codespace:
# the Node Solana sidecar (pot signer, 127.0.0.1:$SIDECAR_PORT) and the
# Python app server (0.0.0.0:$PORT, default 8080, forwarded publicly).
#
# Idempotent: pidfile-guarded, so re-running it (every codespace start
# runs it via the devcontainer postStartCommand) never duplicates
# processes, wallets, or secrets. Wallets/mint/secrets are owned by
# solana-sidecar/codespace-setup.js and live in the gitignored
# .codespace-secrets/ directory — fresh devnet wallets are generated
# there on first run; real keypairs are never copied in.
#
# Inputs (env, all optional):
#   CG_API_KEY    Codespaces secret holding the CoinGecko Analyst key;
#                 mapped to COINGECKO_API_KEY for the app. Without it
#                 the app runs degraded (pages render, catalogue empty).
#   PRIVY_APP_ID  public Privy identifier (defaults to the project's).
#   PORT / SIDECAR_PORT / DEMO_MODE / DEMO_ROUND_MINUTES — overrides.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
SECRETS_DIR="$ROOT/.codespace-secrets"
RUN_DIR="$ROOT/.codespace-run"
LOG_DIR="$RUN_DIR/logs"
mkdir -p "$SECRETS_DIR" "$LOG_DIR"
chmod 700 "$SECRETS_DIR" 2>/dev/null || true

echo "=== Fantasy Bags — codespace stack start ======================"

# --- 1. Sidecar dependencies -------------------------------------------
if [ ! -d "$ROOT/solana-sidecar/node_modules" ]; then
  echo "==> Installing sidecar dependencies (first run only)…"
  (cd "$ROOT/solana-sidecar" && (npm ci --no-audit --no-fund || npm install --no-audit --no-fund)) \
    || { echo "ERROR: sidecar dependency install failed — see output above."; exit 1; }
fi

# --- 2. Privy app id (public identifier) --------------------------------
# Precedence: environment > the project's local record (dev machines)
# > the known project default. The app id is public — it ships in the
# frontend code — so a default here is not a secret leak.
if [ -z "${PRIVY_APP_ID:-}" ] && [ -f "$HOME/workspace/longtail/privy_app_id.txt" ]; then
  PRIVY_APP_ID="$(sed -n '1s/.*: \([A-Za-z0-9]*\)[[:space:]]*$/\1/p' "$HOME/workspace/longtail/privy_app_id.txt")"
fi
export PRIVY_APP_ID="${PRIVY_APP_ID:-cmx9gzuz200yk0gi6tiqy1593}"

# --- 3. CoinGecko key: map the Codespaces secret name -------------------
if [ -n "${CG_API_KEY:-}" ] && [ -z "${COINGECKO_API_KEY:-}" ]; then
  export COINGECKO_API_KEY="$CG_API_KEY"
fi

# --- 4. Wallets, mint, env.sh (owned by the Node helper) ----------------
node "$ROOT/solana-sidecar/codespace-setup.js" "$SECRETS_DIR" \
  || { echo "ERROR: chain setup failed — see output above."; exit 1; }

set -a
# shellcheck disable=SC1091
. "$SECRETS_DIR/env.sh"
set +a

# --- 5. Privy JWKS cache (best effort; sign-in verification only) -------
if [ ! -s "$SECRETS_DIR/privy_jwks.json" ]; then
  curl -fsS --max-time 15 \
    "https://auth.privy.io/api/v1/apps/$PRIVY_APP_ID/jwks.json" \
    -o "$SECRETS_DIR/privy_jwks.json" 2>/dev/null \
    && echo "==> Cached the Privy JWKS for sign-in verification." \
    || echo "note: Privy JWKS not cached (network) — sign-in verification retries at first login."
fi

# --- 6. Start the services (pidfile-guarded) -----------------------------
# Services launch directly from this shell (no subshell, no cd): both
# resolve their files from their own locations (the app from __file__,
# the sidecar's modules from its script dir; keypair paths in env.sh
# are absolute), and the app expects the repo root as cwd, which is
# where this script runs. A `cd && cmd &` list would record the list's
# pid instead of the service's and leave the launching subshell
# waiting on the service at exit — so: plain nohup + disown, and $!
# is exactly the service pid.
start_service() {
  local name="$1" pidfile="$2" logfile="$3" expect="$4"
  shift 4
  if [ -f "$pidfile" ]; then
    local old_pid
    old_pid="$(cat "$pidfile")"
    if kill -0 "$old_pid" 2>/dev/null; then
      if tr '\0' ' ' <"/proc/$old_pid/cmdline" 2>/dev/null | grep -qF -- "$expect"; then
        echo "==> $name already running (pid $old_pid)."
        return 0
      fi
      echo "==> $name pidfile is stale: pid $old_pid is a different process, removing it."
      rm -f "$pidfile"
    fi
  fi
  nohup "$@" >>"$logfile" 2>&1 </dev/null &
  echo $! >"$pidfile"
  disown 2>/dev/null || true
  echo "==> $name started (pid $(cat "$pidfile"), log: $logfile)."
}

start_service "sidecar" "$RUN_DIR/sidecar.pid" "$LOG_DIR/sidecar.log" \
  "solana-sidecar/index.js" \
  node "$ROOT/solana-sidecar/index.js"
start_service "app server" "$RUN_DIR/app.pid" "$LOG_DIR/app.log" \
  "app.server" \
  python3 -m app.server

# --- 7. Wait for health ---------------------------------------------------
wait_for() {
  local label="$1" url="$2" token="${3:-}" tries=45 i
  for i in $(seq 1 "$tries"); do
    if [ -n "$token" ]; then
      curl -fsS --max-time 3 -H "x-sidecar-token: $token" "$url" >/dev/null 2>&1 && return 0
    else
      curl -fsS --max-time 3 "$url" >/dev/null 2>&1 && return 0
    fi
    sleep 2
  done
  echo "ERROR: $label did not become healthy at $url — check its log."
  return 1
}

SIDECAR_OK=1
APP_OK=1
wait_for "sidecar" "http://127.0.0.1:$SIDECAR_PORT/health" "$SIDECAR_TOKEN" || SIDECAR_OK=0
wait_for "app server" "http://127.0.0.1:$PORT/healthz" || APP_OK=0

POT_SOL="$(curl -fsS --max-time 5 -H "x-sidecar-token: $SIDECAR_TOKEN" \
  "http://127.0.0.1:$SIDECAR_PORT/health" 2>/dev/null \
  | grep -o '"sol":[0-9.]*' | head -1 | cut -d: -f2 || true)"

# --- 8. Status --------------------------------------------------------------
echo ""
echo "================================================================"
if [ "$APP_OK" = 1 ] && [ "$SIDECAR_OK" = 1 ]; then
  echo "  FANTASY BAGS STACK IS UP"
else
  echo "  FANTASY BAGS STACK STARTED WITH ERRORS (see logs below)"
fi
echo "================================================================"
echo "  App server : http://127.0.0.1:$PORT  (forward port $PORT and set"
echo "               its visibility to Public to share the site)"
echo "  Sidecar    : http://127.0.0.1:$SIDECAR_PORT (localhost only)"
echo "  Logs       : $LOG_DIR"
echo ""
echo "  **************************************************************"
echo "  *  DEVNET POT WALLET (fund this before paid games can run):"
echo "  *  $POT_WALLET_ADDRESS"
echo "  *  Balance: ${POT_SOL:-unknown} SOL"
echo "  *  Claim devnet SOL at https://faucet.solana.com to the"
echo "  *  address above, then RE-RUN this script — the house USDC"
echo "  *  mint is created automatically once the pot is funded."
echo "  **************************************************************"
echo ""
if [ -z "$USDC_MINT" ]; then
  echo "  USDC mint  : (none yet — created automatically after funding)"
else
  echo "  USDC mint  : $USDC_MINT"
fi
if [ -z "$COINGECKO_API_KEY" ]; then
  echo "  CoinGecko  : NO KEY — degraded mode (pages render, catalogue"
  echo "               empty). Add the CG_API_KEY Codespaces secret and"
  echo "               re-run to enable live prices."
fi
echo "================================================================"

[ "$APP_OK" = 1 ] && [ "$SIDECAR_OK" = 1 ]
