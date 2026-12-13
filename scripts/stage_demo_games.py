#!/usr/bin/env python3
"""Stage demo games on a RUNNING Fantasy Bags stack (deployment
staging, Directive 5): four persona players play a complete paid
league and a duel end to end against a server that is already up
— the codespace deployment — so the live site carries a real,
verifiable game for the demo video and the judges.

Run it from the repo root inside the codespace:

    cd /workspaces/fantasy-bags
    python3 scripts/stage_demo_games.py [--round-seconds N]
    python3 scripts/stage_demo_games.py --clock-advance   (emergency)

--round-seconds N (default 120) is the round length of the
real-time short-rounds mode described below; the codespace run
should pass a larger value (for example 900 for 15-minute
rounds). --clock-advance selects the emergency flat-pricing
mode, also described below.

Configuration comes from the environment the start script writes:
the script first honours its own process env, then loads any
missing values from .codespace-secrets/env.sh (the file
scripts/codespace_start.sh generates). Relevant values: PORT /
FB_BASE_URL (app base, default http://localhost:8080),
SIDECAR_PORT + SIDECAR_TOKEN (sidecar), USDC_MINT,
POT_WALLET_ADDRESS, HOUSE_KEYPAIR_PATH, SOLANA_RPC_URL,
COINGECKO_API_KEY, FB_DB_PATH.

How the staging works, stated plainly (the DEMO.md honesty rule):

- Every GAME action goes through the app's real HTTP API with a
  real session cookie per persona: create, join (payment
  instructions), verify-entry, draft picks, captains, duel
  create/accept, feed posts, and the prize claim (GET the claim,
  sign its canonical message, POST the request — the server
  verifies the signature and executes the payout itself).
- Entry payments are real on-chain transfers signed by each
  persona's own key (scripts/persona_tx.js — the sidecar signs
  only as the pot, §7.3), carrying the league memo + reference
  key, and a seat exists only after the server's own on-chain
  verification (POST .../verify-entry). Nothing is taken on
  trust, and nothing in the database is edited directly.
- Persona SESSIONS are the one step that cannot go through the
  public HTTP sign-in: /api/auth/session requires a Privy-issued
  JWT and personas have no Privy accounts. So each persona's
  session is established through the app's own auth module —
  upsert_user + issue_bind_nonce + bind_wallet, the exact
  functions the /api/auth/bind endpoints call, with the real
  Ed25519 sign-to-bind verification — and the resulting session
  cookie is what every HTTP call above carries. (The Day-8
  rehearsal established persona sessions the same way.)
- RPC PATIENCE: the public devnet RPC rate-limits shared egress
  IPs (the codespace run died at the funding stage with "RPC
  getSignatureStatuses failed after 3 tries: HTTP Error 429").
  This script wraps the solana_client entry points IN ITS OWN
  PROCESS with a patient, 429-aware retry layer (exponential
  backoff 5s→60s capped, generous per-call and per-confirmation
  budgets, every ride-out logged) and the Node helpers it shells
  out to poll the same way. Success criteria are unchanged —
  only transient transport failures are ridden out. See
  install_patient_rpc below.
- FUNDING: personas are funded from the pot wallet through the
  sidecar's /transfer endpoint (the sidecar's only signer is the
  pot, §7.3 — there is no mint endpoint). The codespace setup
  creates the house USDC mint with supply ZERO, so if the pot's
  USDC balance cannot cover the staging, the shortfall is minted
  to the pot first, signed by the HOUSE keypair (the mint
  authority) through a small Node helper using the sidecar's own
  installed @solana/spl-token — the same pattern
  solana-sidecar/codespace-setup.js uses to create the mint.
- ROUNDS — the default mode is REAL-TIME SHORT ROUNDS. A
  normal-mode season is 4 rounds of 7 days (§2.4), a duel runs
  3 or 7 days, and the running server's clock cannot be
  changed (and must not be). But round length is read through
  one config function — draft.round_seconds(), the §12 demo
  clock — by whichever process runs the lifecycle code. This
  script drives settlement from its OWN process (the job
  runner's entry points: app.jobs.settle, the functions
  `python3 -m app.jobs --run settle` calls), so with
  --round-seconds N it sets DEMO_MODE for its own process and
  points that one config function at N seconds, then WAITS
  REAL TIME until each round's scheduled close (lock + k x N)
  and only then calls the settle entry point with the real
  current time. Every close prices through the §5.3 ladder at
  a boundary that has genuinely passed: real CoinGecko
  prices, real movement, standings that can differ — the same
  mechanism the Day-5 proofs used (60-second and 15-minute
  rounds, +0.2257% winning round) and the Day-7 decisive duel
  (lg-53ea2e23, winner claimed exactly 3.6 USDC). The
  server's own processes keep the production clock; Verify
  and the standings pages re-derive everything from the
  stored snapshot rows, which carry their own timestamps, so
  a settled game reads identically from either view. A §5.3
  dispute pauses a round exactly as in production and is
  resolved through the §8.3 admin path (crosscheck first,
  repull as the fallback) before the next round's wait.
- ROUNDS — EMERGENCY ONLY (--clock-advance): the settle entry
  point is called with the clock advanced past every boundary
  at the production round length, so the game completes
  instantly. Stated honestly: CoinGecko has no prices for
  future boundary timestamps (probed 2026-12-05: a future
  range returns zero points, a future /coins/history date
  returns HTTP 400), so each close falls back to the §5.4
  dead-pick rule at the round's open prices and the staged
  season settles at 0.00% per round — a complete, claimable,
  fully verifiable game whose standings are a tie, and a
  staged duel at a 0.00pp margin is a DRAW (both stakes
  refunded in full, §2.7). Use this mode only when a complete
  game is needed NOW and flat content is acceptable. In
  either mode, if a game comes out decisive the winner's
  claim is executed the same way as the league's.

Re-running is safe: personas are loaded from (or created in)
.staging-personas/ and topped up, and each run creates a FRESH
league and duel; existing games are never touched.

Exit code 0 = the full lifecycle completed. Any stage failure
exits 1 with the stage named and the underlying error.
"""
import argparse
import base64
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from app import solana_client  # noqa: E402  (pure helpers + env-lazy config)

PERSONA_NAMES = ["Nova", "Kite", "Orbit", "Vega"]
STAGING_DIR = REPO / ".staging-personas"
LEAGUE_NAME = os.environ.get("STAGE_LEAGUE_NAME", "Staging Cup")
LEAGUE_ENTRY_USDC = float(os.environ.get("STAGE_LEAGUE_ENTRY_USDC", "10"))
DUEL_STAKE_USDC = float(os.environ.get("STAGE_DUEL_STAKE_USDC", "5"))
DUEL_DURATION_DAYS = 3
FUND_USDC = float(os.environ.get("STAGE_FUND_USDC", "20"))
FUND_SOL = 0.005          # per persona: their own entry-tx fees
POT_USDC_RESERVE = float(os.environ.get("STAGE_POT_RESERVE_USDC", "140"))
ROUND_SECONDS_NORMAL = 7 * 24 * 3600  # §2.4, mirrors draft.round_seconds()
DEFAULT_ROUND_SECONDS = 120   # real-time mode default (--round-seconds)
CLOSE_BUFFER_SECONDS = 10     # real-time mode: close this long after the
                              # boundary, so the boundary is genuinely
                              # past and its price point exists
SETTLE_POLL_SECONDS = 5       # real-time mode: wait-loop poll interval


class StageError(Exception):
    def __init__(self, stage, message):
        super().__init__(f"[{stage}] {message}")
        self.stage = stage


def log(stage, message):
    print(f"[{stage}] {message}", flush=True)


# --- configuration -----------------------------------------------------------

def load_codespace_env():
    """Fill missing env values from .codespace-secrets/env.sh
    (the start script's generated file). Process env always wins."""
    env_file = REPO / ".codespace-secrets" / "env.sh"
    if not env_file.exists():
        return
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if not line.startswith("export ") or "=" not in line:
            continue
        key, _, value = line[len("export "):].partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] == "'":
            value = value[1:-1].replace("'\\''", "'")
        os.environ.setdefault(key.strip(), value)


def base_url():
    if os.environ.get("FB_BASE_URL"):
        return os.environ["FB_BASE_URL"].rstrip("/")
    return f"http://localhost:{os.environ.get('PORT', '8080')}"


# --- patient RPC (public-devnet rate-limit hardening) --------------------------
#
# solana_client.rpc_call gives up after 3 quick tries (1.5s/3s
# sleeps), which the public devnet RPC's rate limiting defeats
# easily: the codespace run died at the funding stage with "RPC
# getSignatureStatuses failed after 3 tries: HTTP Error 429",
# because the codespace's shared egress IP is rate-limited and a
# full staging run polls confirmations constantly (4 persona
# fundings, 4+2 entry payments, rake, claims, trophy, refunds).
# The wrappers below are installed on the solana_client module
# for THIS PROCESS ONLY (the same containment as
# install_short_round_clock further down): every in-process
# caller — this script, and the app.jobs / app.claims /
# app.settlement code it drives — reaches the RPC through the
# module attribute, so one install covers them all. The server
# process is not patched.
#
# Policy: on a transient transport failure (HTTP 429, 5xx,
# timeout, connection drop) back off exponentially — 5s, 10s,
# 20s, 40s, then 60s capped — and keep retrying inside a
# generous budget (600s per logical rpc_call, 900s per
# confirmation). Every ride-out is logged, so the run log shows
# the script waiting out a limit instead of dying on it. The
# success criteria are IDENTICAL to the app's own: the wrapped
# functions are the app's, called with the same arguments;
# confirmed/finalized still returns the status, an on-chain
# failure still raises, and a JSON-RPC-level error (a definitive
# answer from the cluster) is still raised immediately — only
# transport failures are retried. The normal poll cadence inside
# wait_for_confirmation is also floored at 2s between status
# polls (its own default), never faster.

RPC_BACKOFF_STEPS = (5, 10, 20, 40, 60)   # seconds; last value repeats
RPC_CALL_BUDGET_SECONDS = 600            # per logical rpc_call
CONFIRM_ATTEMPT_SECONDS = 300           # per wait_for_confirmation pass
CONFIRM_BUDGET_SECONDS = 900             # total across passes

_TRANSIENT_TOKENS = (
    "429", "too many requests", "http error 5", "timed out",
    "timeout", "connection", "eof occurred", "remote end closed",
    "urlopen error", "name or service not known",
    "temporary failure in name resolution", "broken pipe",
    "bad gateway", "service unavailable", "gateway time",
)


def _transient_rpc_reason(message):
    """Classify an RPCError message raised by solana_client.

    Returns a short reason string when the failure is a transient
    transport failure worth riding out, else None.

    solana_client.rpc_call raises two shapes: a JSON-RPC-level
    error as "RPC <method> error: {...}" — a definitive answer
    from the cluster, never retried — and transport exhaustion as
    "RPC <method> failed after N tries: <urllib error>", the
    retryable shape. Inside that shape, a non-429 4xx tail (for
    example 403) is a configuration problem, not a rate limit,
    and is not retried either."""
    if "failed after" not in message:
        return None
    tail = message.rsplit("tries:", 1)[-1].strip().lower()
    if "http error 4" in tail and "429" not in tail \
            and "408" not in tail:
        return None
    for token in _TRANSIENT_TOKENS:
        if token in tail:
            return token
    return "transport failure"


def _backoff_delay(step_index):
    return RPC_BACKOFF_STEPS[min(step_index, len(RPC_BACKOFF_STEPS) - 1)]


def install_patient_rpc():
    """Wrap solana_client.rpc_call and solana_client.
    wait_for_confirmation in this process with the patient retry
    layer described above. Idempotent — a second install would
    double the budgets, so it is a no-op."""
    if getattr(solana_client, "_staging_patient_rpc", False):
        return
    orig_call = solana_client.rpc_call
    orig_wait = solana_client.wait_for_confirmation

    def patient_call(method, params, url=None, timeout=30, retries=3):
        started = time.time()
        step = 0
        while True:
            try:
                return orig_call(method, params, url=url,
                                 timeout=timeout, retries=retries)
            except solana_client.RPCError as e:
                reason = _transient_rpc_reason(str(e))
                if reason is None:
                    raise
                elapsed = time.time() - started
                delay = _backoff_delay(step)
                step += 1
                if elapsed + delay > RPC_CALL_BUDGET_SECONDS:
                    raise
                log("rpc", f"{method}: transient RPC failure"
                           f" ({reason}) — backing off {delay}s,"
                           f" retry {step} ({elapsed:.0f}s of"
                           f" {RPC_CALL_BUDGET_SECONDS}s budget used)")
                time.sleep(delay)

    def patient_wait(signature, url=None, timeout=None, interval=2.0):
        started = time.time()
        step = 0
        attempt_timeout = (CONFIRM_ATTEMPT_SECONDS if timeout is None
                           else timeout)
        while True:
            try:
                return orig_wait(signature, url=url,
                                 timeout=attempt_timeout,
                                 interval=max(float(interval), 2.0))
            except solana_client.RPCError as e:
                if "failed on chain" in str(e):
                    raise
                elapsed = time.time() - started
                delay = _backoff_delay(step)
                step += 1
                if elapsed + delay > CONFIRM_BUDGET_SECONDS:
                    raise
                log("rpc", f"confirmation of {signature[:12]}… not"
                           f" established after {elapsed:.0f}s"
                           f" ({str(e)[:100]}) — waiting {delay}s and"
                           " polling again"
                           f" ({CONFIRM_BUDGET_SECONDS}s total budget)")
                time.sleep(delay)

    solana_client.rpc_call = patient_call
    solana_client.wait_for_confirmation = patient_wait
    solana_client._staging_patient_rpc = True
    log("rpc", "patient RPC layer installed: transient failures"
               " (429 / 5xx / timeouts) back off"
               f" {RPC_BACKOFF_STEPS[0]}s→{RPC_BACKOFF_STEPS[-1]}s"
               f" capped, {RPC_CALL_BUDGET_SECONDS}s per call,"
               f" {CONFIRM_BUDGET_SECONDS}s per confirmation")


# --- HTTP client (the rehearsal's shape) -------------------------------------

class Client:
    def __init__(self, base):
        self.base = base
        self.cookie = None

    def call(self, method, path, payload=None, raw=False, timeout=60):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(self.base + path, data=data,
                                     method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if self.cookie:
            req.add_header("Cookie", self.cookie)
        if method == "POST":
            req.add_header("Origin", self.base)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read().decode()
                return resp.status, (body if raw else json.loads(body))
        except urllib.error.HTTPError as e:
            body = e.read().decode()
            if raw:
                return e.code, body
            try:
                return e.code, json.loads(body)
            except Exception:
                return e.code, {}


# --- personas ------------------------------------------------------------------

class Persona:
    def __init__(self, name, keypair, keypair_path):
        self.name = name
        self.kp = keypair                # tests.ed25519_testutil.Ed25519Keypair
        self.address = keypair.address
        self.keypair_path = str(keypair_path)
        self.client = None               # Client, set at session setup


def load_or_create_personas():
    from tests.ed25519_testutil import Ed25519Keypair
    STAGING_DIR.mkdir(parents=True, exist_ok=True)
    personas = []
    for name in PERSONA_NAMES:
        path = STAGING_DIR / f"{name.lower()}-keypair.json"
        if path.exists():
            raw = json.loads(path.read_text())
            kp = Ed25519Keypair(bytes(raw[:32]))
            if kp.address != solana_client.b58encode(bytes(raw[32:64])):
                raise StageError("personas",
                                 f"{path} is corrupt: stored public key"
                                 " does not match its seed")
            log("personas", f"{name}: loaded {kp.address}")
        else:
            kp = Ed25519Keypair(os.urandom(32))
            secret = list(kp.seed + kp.public_bytes)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(secret, f)
            log("personas", f"{name}: created {kp.address}")
        personas.append(Persona(name, kp, path))
    return personas


def establish_sessions(personas, base):
    """Sign-to-bind each persona through the app's own auth module
    (see the module docstring for why this one step is not an HTTP
    call) and arm each persona's HTTP client with its session
    cookie."""
    from app import auth
    for p in personas:
        sub = f"did:privy:staging-{p.name.lower()}"
        auth.upsert_user(sub)
        issued = auth.issue_bind_nonce(sub, p.address)
        auth.bind_wallet(sub, p.address, issued["nonce"],
                         p.kp.sign(issued["message"].encode("utf-8")))
        client = Client(base)
        client.cookie = "fb_session=" + auth.make_session_cookie(
            sub, p.address)
        status, me = client.call("GET", "/api/me")
        if status != 200 or me["user"]["wallet"] != p.address:
            raise StageError("sessions",
                             f"{p.name}: /api/me did not return the bound"
                             f" wallet (status {status})")
        p.client = client
    log("sessions", "4 personas signed in (sign-to-bind) and bound")


# --- chain helpers ---------------------------------------------------------------

MINT_HELPER_JS = r"""
const fs = require("fs");

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const BACKOFF_STEPS = [5000, 10000, 20000, 40000, 60000];

function isTransient(e) {
  const m = String((e && e.message) || e).toLowerCase();
  return m.includes("429") || m.includes("too many requests") ||
    m.includes("timed out") || m.includes("timeout") ||
    m.includes("fetch failed") || m.includes("econnreset") ||
    m.includes("socket hang up") || m.includes("502") ||
    m.includes("503") || m.includes("504");
}

// Patient RPC wrapper — the same policy as the staging script's
// Python layer: the public devnet RPC rate-limits shared egress
// IPs (HTTP 429), so transient failures are ridden out with
// exponential backoff (5s, 10s, 20s, 40s, 60s cap) inside a
// generous total budget instead of dying on the first 429.
// Progress lines go to stdout; the caller echoes every line
// before the final JSON result line into the run log.
async function retryRpc(label, fn, budgetMs = 600000) {
  const started = Date.now();
  let step = 0;
  while (true) {
    try {
      return await fn();
    } catch (e) {
      if (!isTransient(e)) throw e;
      const delay = BACKOFF_STEPS[Math.min(step, BACKOFF_STEPS.length - 1)];
      step += 1;
      if (Date.now() - started + delay > budgetMs) throw e;
      console.log(`[rpc] ${label}: transient RPC failure ` +
        `(${String((e && e.message) || e).slice(0, 80)}) — backing ` +
        `off ${delay / 1000}s, retry ${step}`);
      await sleep(delay);
    }
  }
}

async function main() {
  const [housePath, mintAddr, toWallet, amountUsdc] = process.argv.slice(2);
  const web3 = require("@solana/web3.js");
  const spl = require("@solana/spl-token");
  const rpc = process.env.SOLANA_RPC_URL || "https://api.devnet.solana.com";
  const connection = new web3.Connection(rpc, "confirmed");
  const house = web3.Keypair.fromSecretKey(
    Uint8Array.from(JSON.parse(fs.readFileSync(housePath, "utf8"))));
  const mint = new web3.PublicKey(mintAddr);
  const owner = new web3.PublicKey(toWallet);
  const ata = await retryRpc("getOrCreateAssociatedTokenAccount",
    () => spl.getOrCreateAssociatedTokenAccount(
      connection, house, mint, owner));
  const amount = BigInt(Math.round(Number(amountUsdc) * 1_000_000));
  // If a mintTo attempt lands but its response is lost to a 429,
  // a retry mints the shortfall twice. The caller
  // (ensure_pot_usdc) only requires the pot to hold AT LEAST the
  // staging reserve, so an over-mint on this devnet staging path
  // is tolerated by design; dying on the 429 is not.
  const signature = await retryRpc("mintTo",
    () => spl.mintTo(
      connection, house, mint, ata.address, house.publicKey, amount));
  const deadline = Date.now() + 600000;
  let step = 0;
  while (Date.now() < deadline) {
    let st = null;
    try {
      const resp = await connection.getSignatureStatuses([signature], {
        searchTransactionHistory: true });
      st = resp && resp.value && resp.value[0];
    } catch (e) {
      if (!isTransient(e)) throw e;
      const delay = BACKOFF_STEPS[Math.min(step, BACKOFF_STEPS.length - 1)];
      step += 1;
      console.log(`[rpc] mint confirmation poll: transient RPC ` +
        `failure (${String((e && e.message) || e).slice(0, 80)}) — ` +
        `backing off ${delay / 1000}s`);
      await sleep(delay);
      continue;
    }
    if (st) {
      if (st.err) throw new Error("mint tx failed: " + JSON.stringify(st.err));
      if (st.confirmationStatus === "confirmed" ||
          st.confirmationStatus === "finalized") {
        console.log(JSON.stringify({ signature,
          status: st.confirmationStatus }));
        return;
      }
    }
    await sleep(2000);
  }
  throw new Error("mint tx " + signature + " not confirmed in 600s");
}
main().catch((e) => { console.error(e.message || String(e)); process.exit(1); });
"""


def node_env():
    env = dict(os.environ)
    env["NODE_PATH"] = str(REPO / "solana-sidecar" / "node_modules")
    return env


def run_node(script_args, stage, timeout=300):
    out = subprocess.run(["node"] + script_args, capture_output=True,
                         text=True, env=node_env(), timeout=timeout)
    if out.returncode != 0:
        raise StageError(stage, f"node {' '.join(script_args[:2])} failed:"
                                f" {out.stderr.strip()[:300]}")
    lines = out.stdout.strip().splitlines()
    # The helpers print progress lines (RPC backoff notes) before
    # their one JSON result line; surface them in this run's log.
    for line in lines[:-1]:
        print(line, flush=True)
    return json.loads(lines[-1])


def persona_pay_entry(persona, league_id, reference_key, amount_usdc):
    return run_node(
        [str(REPO / "scripts" / "persona_tx.js"), "pay-entry",
         persona.keypair_path, league_id, reference_key, str(amount_usdc)],
        "pay-entry")


def ensure_pot_usdc(sidecar):
    """The pot must be able to fund the personas and pay every
    prize. Mint the shortfall to the pot with the house keypair
    (mint authority) when it cannot — the codespace pot starts
    with zero USDC because the setup only creates the mint."""
    health = sidecar.health()
    pot = health["pot_wallet"]
    have = int(health.get("usdc_raw") or 0)
    need = POT_USDC_RESERVE * 1_000_000
    if have >= need:
        log("funding", f"pot holds {have / 1e6:.2f} USDC — no mint needed")
        return
    house_path = os.environ.get("HOUSE_KEYPAIR_PATH", "")
    mint = solana_client.usdc_mint()
    if not house_path or not mint:
        raise StageError(
            "funding",
            f"pot holds only {have / 1e6:.2f} USDC and HOUSE_KEYPAIR_PATH"
            " / USDC_MINT are not both configured, so the shortfall"
            " cannot be minted")
    shortfall = (need - have + 999_999) // 1_000_000
    log("funding", "WARNING: pot USDC top-up path triggered — the pot"
                   f" holds {have / 1e6:.2f} USDC, below the"
                   f" {POT_USDC_RESERVE} USDC staging reserve, so"
                   f" {shortfall} USDC will be MINTED to the pot with"
                   " the HOUSE keypair (the mint authority). This path"
                   " only runs on a stack whose pot starts unfunded"
                   " (the codespace case); watch the mint transaction"
                   " in the log line that follows.")
    helper = STAGING_DIR / "mint-to-pot.js"
    helper.write_text(MINT_HELPER_JS)
    result = run_node([str(helper), house_path, mint, pot,
                       str(shortfall)], "funding")
    log("funding", f"minted {shortfall} USDC to the pot"
                   f" (tx {result['signature'][:12]}…)")
    health = sidecar.health()
    if int(health.get("usdc_raw") or 0) < need:
        raise StageError("funding", "pot USDC still below the staging"
                                    " reserve after minting")


def fund_personas(personas, sidecar):
    for p in personas:
        for amount, asset in ((FUND_USDC, "USDC"), (FUND_SOL, "SOL")):
            sent = sidecar.transfer(p.address, amount, asset,
                                    kind="STAGE_FUND")
            solana_client.wait_for_confirmation(sent["signature"])
        balance = solana_client.get_token_balance(
            p.address, solana_client.usdc_mint())
        if balance < LEAGUE_ENTRY_USDC * 1_000_000:
            raise StageError("funding",
                             f"{p.name}: USDC balance {balance} after"
                             " funding transfers")
    log("funding", f"each persona funded {FUND_USDC} USDC + {FUND_SOL} SOL"
                   " from the pot (sidecar transfers, confirmed)")


# --- board pre-flight -----------------------------------------------------------

def clean_board(client, want=56, scan=200):
    """The Day-5 pre-flight, reused: draft only assets that price
    cleanly through the §5.3 ladder RIGHT NOW (ladder step 1, inside
    the 2% cross-check gate), so the draft can lock and price."""
    from app import db as dbmod
    from app import draft as draft_mod
    from app import snapshots as snap_mod
    conn = dbmod.connect()
    now = int(time.time())
    clean, skipped = [], 0
    for key in draft_mod.board_order()[:scan]:
        row = conn.execute(
            "SELECT kind, cg_id FROM assets WHERE asset_key=?",
            (key,)).fetchone()
        if row is None or row["kind"] not in ("cg", "rwa"):
            skipped += 1
            continue
        price, _step, _cross, disputed, _raw = snap_mod._cg_price_at(
            client, row["cg_id"], now)
        if price is None or disputed:
            skipped += 1
            continue
        clean.append(key)
        if len(clean) >= want:
            break
    if len(clean) < 50:
        raise StageError("board",
                         f"only {len(clean)} clean assets found"
                         f" ({skipped} skipped) — not enough for a"
                         " 40-pick draft plus a duel")
    log("board", f"{len(clean)} clean assets pre-flighted"
                 f" ({skipped} skipped by the ladder gate)")
    return clean


# --- HTTP game flows -------------------------------------------------------------

def join_and_pay(persona, league_id, amount_usdc, stage):
    """Join over HTTP (payment instructions), pay on chain from the
    persona's own wallet, then have the server verify and record
    the seat over HTTP."""
    client = persona.client
    status, body = client.call("POST", f"/api/leagues/{league_id}/join", {})
    if status != 200 or "instructions" not in body:
        raise StageError(stage, f"{persona.name}: join returned {status}:"
                                f" {str(body)[:160]}")
    reference = body["instructions"]["reference_key"]
    persona_pay_entry(persona, league_id, reference, amount_usdc)
    # The server verifies the payment against the cluster RPC;
    # under a public-RPC rate-limit storm that can take minutes,
    # so this wait is patient too (the check itself is unchanged).
    started = time.time()
    deadline = started + 600
    noted = False
    while time.time() < deadline:
        status, body = client.call(
            "POST", f"/api/leagues/{league_id}/verify-entry", {})
        if status == 200:
            return body["entry"]
        if not noted and time.time() - started > 180:
            noted = True
            log(stage, f"{persona.name}: entry still unverified after"
                       " 180s — the server's on-chain verification may"
                       " be riding out RPC rate limits; continuing to"
                       " wait (600s budget)")
        time.sleep(5)
    raise StageError(stage, f"{persona.name}: entry payment never verified"
                            " by the server")


def wait_state(client, league_id, want, stage, timeout=240):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        status, state = client.call("GET", f"/api/leagues/{league_id}/draft")
        if status == 200:
            last = state
            if state.get("league_state") == want:
                return state
        time.sleep(2)
    raise StageError(stage, f"league {league_id} never reached state"
                            f" {want} (last: {str(last)[:160]})")


def play_draft(host_client, clients, league_id, queues, stage):
    """Drive a draft to completion over HTTP: poll the draft state,
    pick the turn player's next planned untaken asset."""
    taken = set()
    total = sum(len(q) for q in queues.values())
    picked = 0
    deadline = time.time() + 1800
    while time.time() < deadline:
        status, state = host_client.call(
            "GET", f"/api/leagues/{league_id}/draft")
        if status != 200:
            raise StageError(stage, f"draft state returned {status}")
        turn = state.get("turn")
        if not turn:
            return state
        wallet = turn["wallet"]
        queue = queues[wallet]
        while queue and queue[0] in taken:
            queue.pop(0)
        if not queue:
            raise StageError(stage, "a persona's pick plan ran out of"
                                    " assets")
        asset = queue.pop(0)
        status, body = clients[wallet].call(
            "POST", f"/api/leagues/{league_id}/draft/pick",
            {"asset_key": asset})
        if status != 200:
            raise StageError(stage, f"pick {asset} returned {status}:"
                                    f" {str(body)[:160]}")
        taken.add(asset)
        picked += 1
        if picked >= 200:  # far beyond any real draft; loop guard
            raise StageError(stage, "draft did not terminate")
    raise StageError(stage, "draft timed out")


def execute_claim_http(persona, claim_id, stage):
    """The Directive-7 claim flow over HTTP: fetch the claim + its
    canonical message, sign with the persona's own key, POST the
    request — the server verifies and executes the payout."""
    client = persona.client
    status, body = client.call("GET", f"/api/claims/{claim_id}")
    if status != 200:
        raise StageError(stage, f"GET claim {claim_id} returned {status}")
    signature = base64.b64encode(
        persona.kp.sign(body["message"].encode("utf-8"))).decode()
    status, body = client.call(
        "POST", f"/api/claims/{claim_id}/request",
        {"signature": signature}, timeout=300)
    if status != 200:
        raise StageError(stage, f"claim request returned {status}:"
                                f" {str(body)[:200]}")
    claim = body["claim"]
    if claim["state"] != "CONFIRMED":
        # Resumable by design (never re-requestable): drive the
        # execute endpoint until the payout confirms.
        deadline = time.time() + 300
        while time.time() < deadline and claim["state"] != "CONFIRMED":
            status, body = client.call(
                "POST", f"/api/claims/{claim_id}/execute", {}, timeout=300)
            if status == 200:
                claim = body["claim"]
                break
            time.sleep(5)
    if claim["state"] != "CONFIRMED":
        raise StageError(stage, f"claim {claim_id} ended in state"
                                f" {claim['state']}, not CONFIRMED")
    return claim


# --- round driving (job runner entry points) ---------------------------------------

def drive_settlement(league_id, settle_now, stage):
    """Close every round and settle, through app.jobs.settle — the
    job runner's own entry point — with the clock advanced to past
    the final boundary. §5.3 dispute pauses are resolved through
    the §8.3 admin path (crosscheck), as in the Day-6 proof."""
    from app import jobs, leagues as leagues_mod, lifecycle
    from app.cg_client import CoinGeckoClient
    from app.solana_client import SidecarClient
    client = CoinGeckoClient()
    sidecar = SidecarClient()
    result = None
    for _ in range(8):
        res = jobs.settle(client, league_id=league_id, sidecar=sidecar,
                          now=settle_now)
        for action in res["boundary"]:
            if action.get("status") == "paused_dispute":
                lifecycle.resolve_dispute(
                    league_id, action["round_no"], client,
                    choice="crosscheck", now=settle_now)
        for s in res["settled"]:
            if "error" not in s:
                result = s
        if leagues_mod.get_league(league_id)["state"] == "SETTLED":
            return result
        time.sleep(3)
    raise StageError(stage, f"league {league_id} did not settle"
                            " after repeated settle passes")


def install_short_round_clock(round_seconds):
    """Point THIS process's view of the round clock at
    round_seconds (see the module docstring's ROUNDS section).
    Round length reaches the lifecycle through exactly one
    config function — draft.round_seconds(), the §12 demo
    clock — and DEMO_MODE is what makes round_length_seconds
    use it for duels as well as leagues ("duel durations
    likewise", §12). Setting both here changes nothing in the
    server process: the deployment keeps the production clock,
    and every artifact this process writes (snapshot rows with
    their own timestamps, frozen scores) is what the server's
    pages and Verify re-derive from."""
    os.environ["DEMO_MODE"] = "1"
    from app import draft as draft_mod
    draft_mod.round_seconds = lambda: int(round_seconds)


def drive_settlement_realtime(league_id, round_seconds, stage):
    """Real-time short-rounds driver (the default mode): wait
    for each round's scheduled close to genuinely pass, then
    run the job runner's settle entry point with the real
    current time, so every close snapshot prices through the
    §5.3 ladder at a real, just-passed boundary. A §5.3 dispute
    pause is resolved through the §8.3 admin path (crosscheck,
    repull as fallback) before the next round's wait begins."""
    from app import jobs, leagues as leagues_mod, lifecycle
    from app.cg_client import CoinGeckoClient
    from app.solana_client import SidecarClient
    install_short_round_clock(round_seconds)
    client = CoinGeckoClient()
    sidecar = SidecarClient()
    league = leagues_mod.get_league(league_id)
    total = lifecycle.rounds_total(league)
    lock_time = league["lock_time"]
    deadline = lock_time + total * round_seconds + 1800
    result = None
    announced = set()
    while time.time() < deadline:
        league = leagues_mod.get_league(league_id)
        if league["state"] == "SETTLED":
            return result
        states = {r["round_no"]: r["state"]
                  for r in lifecycle.round_states(league_id)}
        paused = [n for n, s in states.items() if s == "PAUSED_DISPUTE"]
        if paused:
            round_no = min(paused)
            try:
                lifecycle.resolve_dispute(
                    league_id, round_no, client, choice="crosscheck",
                    now=int(time.time()))
                log(stage, f"round {round_no} dispute resolved through"
                           " the §8.3 admin path (crosscheck)")
            except lifecycle.LifecycleError:
                lifecycle.resolve_dispute(
                    league_id, round_no, client, choice="repull",
                    now=int(time.time()))
                log(stage, f"round {round_no} dispute resolved through"
                           " the §8.3 admin path (repull)")
            continue
        pending = [n for n in range(1, total + 1)
                   if states.get(n) != "CLOSED"]
        if not pending:
            # Every round is closed but settlement has not landed
            # yet — one settle pass finishes it.
            res = jobs.settle(client, league_id=league_id,
                              sidecar=sidecar, now=int(time.time()))
            for s in res["settled"]:
                if "error" not in s:
                    result = s
            time.sleep(3)
            continue
        round_no = pending[0]
        _open_ts, close_ts = lifecycle.round_window(league, round_no)
        wait = close_ts + CLOSE_BUFFER_SECONDS - time.time()
        if wait > 0:
            if round_no not in announced:
                announced.add(round_no)
                log(stage, f"round {round_no} of {total} closes at"
                           f" {close_ts} — waiting {wait:.0f}s of real"
                           " time (no clock is advanced)")
            time.sleep(min(wait, SETTLE_POLL_SECONDS))
            continue
        res = jobs.settle(client, league_id=league_id, sidecar=sidecar,
                          now=int(time.time()))
        for action in res["boundary"]:
            if action.get("status") == "closed":
                log(stage, f"round {action['round_no']} closed on real"
                           " prices at its scheduled boundary")
            elif action.get("status") == "season_closed":
                log(stage, f"round {action['round_no']} closed on real"
                           " prices — season over, settling")
        for s in res["settled"]:
            if "error" not in s:
                result = s
        time.sleep(2)
    raise StageError(stage, f"league {league_id} did not settle within"
                            " the real-time deadline")


# --- the games ---------------------------------------------------------------------

def stage_league(personas, board, round_seconds, clock_advance):
    host = personas[0]
    clients = {p.address: p.client for p in personas}
    status, body = host.client.call("POST", "/api/leagues", {
        "name": LEAGUE_NAME, "entry_asset": "USDC",
        "entry_amount": LEAGUE_ENTRY_USDC, "max_players": 4})
    if status != 201:
        raise StageError("league", f"create returned {status}:"
                                   f" {str(body)[:160]}")
    league = body["league"]
    lid = league["id"]
    log("league", f"created {lid} — {LEAGUE_NAME},"
                  f" {LEAGUE_ENTRY_USDC} USDC entry, 4 seats")
    for p in personas:
        join_and_pay(p, lid, LEAGUE_ENTRY_USDC, "league")
    log("league", "all 4 entries paid on chain and verified by the server")
    wait_state(host.client, lid, "DRAFTING", "league")
    queues = {personas[i].address: list(board[i::4]) for i in range(4)}
    play_draft(host.client, clients, lid, queues, "league")
    log("league", "40-pick draft complete")
    # Captains over HTTP; the last one locks the draft (memo commit
    # + opening snapshot run server-side — allow it real time).
    state = None
    for p in personas:
        status, state = host.client.call(
            "GET", f"/api/leagues/{lid}/draft")
        mine = state["bags"][p.address]
        if not mine:
            raise StageError("league", f"{p.name} has no picks to captain")
        for attempt in range(12):
            status, body = p.client.call(
                "POST", f"/api/leagues/{lid}/draft/captain",
                {"asset_key": mine[0]["asset_key"]}, timeout=900)
            if status == 200:
                break
            log("league", f"{p.name}: captain attempt {attempt + 1}"
                          f" returned {status}, retrying")
            time.sleep(20)
        if status != 200:
            raise StageError("league", f"{p.name}: captain returned"
                                       f" {status}: {str(body)[:160]}")
    state = wait_state(host.client, lid, "LIVE", "league")
    lock = state.get("lock") or {}
    if not lock.get("doc_hash"):
        raise StageError("league", "draft locked but no lock hash in the"
                                   " draft state")
    log("league", f"draft locked — hash {lock['doc_hash'][:16]}…,"
                  f" memo tx {(lock.get('memo_tx_sig') or '')[:12]}…")
    from app import leagues as leagues_mod
    lock_time = leagues_mod.get_league(lid)["lock_time"]
    if clock_advance:
        settle_now = lock_time + 4 * ROUND_SECONDS_NORMAL + 300
        result = drive_settlement(lid, settle_now, "league")
    else:
        result = drive_settlement_realtime(lid, round_seconds, "league")
    log("league", "season settled (4 rounds closed, rake executed,"
                  " claims created)")
    # The trophy claim is read from the settle result, never
    # assumed: on 2026-12-05 this banner printed "trophy minted"
    # while the sidecar had refused the mint (no
    # TROPHY_METADATA_BASE_URL in the codespace env) and no
    # trophies row existed. Say what actually happened.
    if result and result.get("trophy"):
        log("league", "trophy minted — asset"
                      f" {result['trophy'].get('asset_id')},"
                      f" tx {result['trophy'].get('mint_tx_sig')}")
    elif result and result.get("trophy_error"):
        log("league", "WARNING: trophy NOT minted — settle recorded"
                      f" trophy_error: {result['trophy_error']}")
    else:
        log("league", "WARNING: trophy state unknown — the settle"
                      " result carried neither a trophy nor an error")
    return lid, result


def stage_duel(personas, board, round_seconds, clock_advance):
    challenger, rival = personas[0], personas[1]
    status, body = challenger.client.call("POST", "/api/duels", {
        "stake_amount": DUEL_STAKE_USDC, "stake_asset": "USDC",
        "duration_days": DUEL_DURATION_DAYS, "name": "Staging Duel"})
    if status != 201:
        raise StageError("duel", f"create returned {status}:"
                                 f" {str(body)[:160]}")
    duel = body["duel"]
    did = duel["id"]
    log("duel", f"created {did} — {DUEL_STAKE_USDC} USDC stake,"
                f" {DUEL_DURATION_DAYS} days")
    join_and_pay(challenger, did, DUEL_STAKE_USDC, "duel")
    status, body = rival.client.call("POST", f"/api/duels/{did}/accept", {})
    if status != 200 or "instructions" not in body:
        raise StageError("duel", f"accept returned {status}:"
                                 f" {str(body)[:160]}")
    persona_pay_entry(rival, did, body["instructions"]["reference_key"],
                      DUEL_STAKE_USDC)
    started = time.time()
    deadline = started + 600
    noted = False
    while True:
        status, body = rival.client.call(
            "POST", f"/api/leagues/{did}/verify-entry", {})
        if status == 200:
            break
        if time.time() > deadline:
            raise StageError("duel", "rival's stake never verified")
        if not noted and time.time() - started > 180:
            noted = True
            log("duel", "rival's stake still unverified after 180s —"
                        " the server's on-chain verification may be"
                        " riding out RPC rate limits; continuing to"
                        " wait (600s budget)")
        time.sleep(5)
    log("duel", "both stakes paid on chain and verified by the server")
    wait_state(challenger.client, did, "DRAFTING", "duel")
    clients = {p.address: p.client for p in personas}
    queues = {challenger.address: list(board[0:16:2]),
              rival.address: list(board[1:16:2])}
    play_draft(challenger.client, clients, did, queues, "duel")
    state = wait_state(challenger.client, did, "LIVE", "duel")
    log("duel", "10-pick draft complete and locked — hash"
                f" {(state.get('lock') or {}).get('doc_hash', '')[:16]}…")
    from app import leagues as leagues_mod
    lock_time = leagues_mod.get_league(did)["lock_time"]
    if clock_advance:
        settle_now = lock_time + DUEL_DURATION_DAYS * 24 * 3600 + 300
        result = drive_settlement(did, settle_now, "duel")
    else:
        result = drive_settlement_realtime(did, round_seconds, "duel")
    log("duel", "duel settled")
    return did, result


def post_feed_messages(personas, league_id):
    lines = {
        "Nova": "Nova here. Bag is locked, captain is set. See you all"
                " at the final whistle.",
        "Kite": "Kite checking in. Quietly confident about this bag.",
        "Orbit": "Orbit in. May the best bag win, preferably mine.",
        "Vega": "Vega reporting. Scoreboard watching starts now.",
    }
    for p in personas:
        status, body = p.client.call(
            "POST", f"/api/leagues/{league_id}/feed",
            {"body": lines[p.name]})
        if status != 201:
            raise StageError("feed", f"{p.name}: feed post returned"
                                     f" {status}: {str(body)[:160]}")
    log("feed", "one message posted per persona to the league feed")


# --- report ---------------------------------------------------------------------------

def human(amount_base, asset):
    from app import ledger
    return ledger.format_amount(int(amount_base), asset)


def build_report(personas, league_id, league_result, duel_id, duel_result,
                 anon, round_seconds, clock_advance):
    from app import claims as claims_mod
    by_addr = {p.address: p for p in personas}

    def name_of(wallet):
        p = by_addr.get(wallet)
        return f"{p.name} ({wallet})" if p else wallet

    status, table = anon.call("GET", f"/api/leagues/{league_id}/standings")
    lines = ["", "=" * 68, "FANTASY BAGS — STAGED DEMO GAMES REPORT", "=" * 68]
    if clock_advance:
        lines.append("Mode: CLOCK-ADVANCE (emergency flat pricing —"
                     " every round priced at its open prices)")
    else:
        lines.append(f"Mode: real-time short rounds"
                     f" ({round_seconds}s per round, real elapsed time,"
                     " real CoinGecko prices)")
    lines.append(f"League: {league_id} ({LEAGUE_NAME})")
    lines.append("Personas:")
    for p in personas:
        lines.append(f"  {p.name}: {p.address}")
    lines.append("")
    lines.append("Final standings (frozen):")
    cumulative = table.get("cumulative", {}) if status == 200 else {}
    frozen = table.get("frozen_rounds", []) if status == 200 else []
    ordered = sorted(cumulative.items(), key=lambda kv: -kv[1])
    for i, (wallet, score) in enumerate(ordered, 1):
        lines.append(f"  {i}. {name_of(wallet)} — {score:+.4f}%")
    lines.append(f"Rounds frozen: {len(frozen)} of 4")
    league_claims = claims_mod.list_claims(league_id=league_id)
    lines.append("")
    lines.append("League prizes (claims):")
    for c in sorted(league_claims, key=lambda c: (c["place"], c["id"])):
        lines.append(
            f"  place {c['place']}: {name_of(c['wallet'])} —"
            f" {human(c['amount'], c['asset'])} USDC — {c['state']}")
    if league_result:
        lines.append(f"Rake: {human(league_result['rake'], 'USDC')} USDC"
                     " to the house")
    status, verification = anon.call(
        "GET", f"/api/leagues/{league_id}/verify-full")
    trophy = (verification.get("trophy") or {}) if status == 200 else {}
    lines.append(f"Trophy: {trophy.get('asset_id') or 'not recorded'}"
                 f" (standard: {trophy.get('standard') or 'n/a'},"
                 f" to {name_of(trophy.get('winner_wallet')) if trophy.get('winner_wallet') else 'n/a'})")
    lines.append(f"Verify page checks green: "
                 f"{verification.get('ok') if status == 200 else 'n/a'}")
    lines.append("")
    lines.append(f"Duel: {duel_id} (Staging Duel,"
                 f" {DUEL_STAKE_USDC} USDC stakes)")
    duel_claims = claims_mod.list_claims(league_id=duel_id)
    if duel_claims:
        for c in duel_claims:
            lines.append(
                f"  winner: {name_of(c['wallet'])} —"
                f" {human(c['amount'], c['asset'])} USDC — {c['state']}")
    elif clock_advance:
        lines.append("  outcome: DRAW (margin within 0.01pp) — both"
                     " stakes refunded in full, no claims (see the"
                     " module docstring: a clock-advanced duel prices"
                     " both bags at their open prices)")
    else:
        lines.append("  outcome: DRAW (margin within 0.01pp) — both"
                     " stakes refunded in full, no claims. Priced on"
                     " real elapsed time, so this is a genuine"
                     " near-tie, not a pricing artifact.")
    lines.append("")
    lines.append("Public paths:")
    lines.append(f"  /leagues/{league_id}")
    lines.append(f"  /league/{league_id}")
    lines.append(f"  /league/{league_id}/verify")
    for p in personas:
        lines.append(f"  /players/{p.address}  ({p.name})")
    lines.append("=" * 68)
    return "\n".join(lines)


# --- main --------------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Stage persona demo games on a running Fantasy"
                    " Bags stack (see the module docstring).")
    parser.add_argument(
        "--round-seconds", type=int, default=DEFAULT_ROUND_SECONDS,
        help="round length for the default real-time short-rounds"
             " mode: the script waits this many REAL seconds per"
             " round, then closes it on real CoinGecko prices"
             f" (default {DEFAULT_ROUND_SECONDS}; the codespace run"
             " should pass a larger value, e.g. 900)")
    parser.add_argument(
        "--clock-advance", action="store_true",
        help="EMERGENCY ONLY flat pricing: settle instantly by"
             " advancing the clock past every boundary at the"
             " production round length. Future boundaries have no"
             " CoinGecko prices, so every pick prices at its open"
             " price (§5.4 fallback): the season ties at 0.00% and"
             " the duel draws. Complete and verifiable, but flat"
             " content — not the default for a reason.")
    args = parser.parse_args()
    if not args.clock_advance and args.round_seconds < 30:
        parser.error("--round-seconds must be at least 30 in"
                     " real-time mode")
    load_codespace_env()
    base = base_url()
    from app import claims as claims_mod
    from app.cg_client import CoinGeckoClient
    from app.solana_client import SidecarClient

    anon = Client(base)
    status, health = anon.call("GET", "/healthz")
    if status != 200:
        raise StageError("preflight", f"app server at {base} did not"
                                       f" answer /healthz ({status})")
    sidecar = SidecarClient()
    try:
        sidecar_health = sidecar.health()
    except Exception as e:
        raise StageError("preflight", f"sidecar unreachable: {e}")
    if not solana_client.usdc_mint():
        raise StageError("preflight", "USDC_MINT is not configured")
    log("preflight", f"app up at {base}; sidecar pot"
                     f" {sidecar_health['pot_wallet']}, mint"
                     f" {solana_client.usdc_mint()}")
    if args.clock_advance:
        log("preflight", "mode: CLOCK-ADVANCE (emergency flat pricing)")
    else:
        log("preflight", f"mode: real-time short rounds"
                         f" ({args.round_seconds}s per round)")
    install_patient_rpc()

    personas = load_or_create_personas()
    establish_sessions(personas, base)
    ensure_pot_usdc(sidecar)
    fund_personas(personas, sidecar)
    board = clean_board(CoinGeckoClient())

    league_id, league_result = stage_league(
        personas, board, args.round_seconds, args.clock_advance)
    # The league's first-place claim, executed by its owner over HTTP.
    league_claims = claims_mod.list_claims(league_id=league_id)
    if not league_claims:
        raise StageError("claims", "settlement created no claims")
    top_place = min(c["place"] for c in league_claims)
    top_claims = [c for c in league_claims if c["place"] == top_place]
    first = top_claims[0]
    owner = next(p for p in personas if p.address == first["wallet"])
    done = execute_claim_http(owner, first["id"], "claims")
    log("claims", f"{owner.name} claimed"
                  f" {human(done['amount'], done['asset'])} USDC"
                  f" (claim {done['id']}, tx"
                  f" {(done.get('payout_tx_sig') or '')[:12]}…) — CONFIRMED")

    duel_id, duel_result = stage_duel(
        personas, board, args.round_seconds, args.clock_advance)
    duel_claims = claims_mod.list_claims(league_id=duel_id)
    for c in duel_claims:
        if c["state"] == "CLAIMABLE":
            winner = next(p for p in personas
                          if p.address == c["wallet"])
            done = execute_claim_http(winner, c["id"], "duel")
            log("duel", f"{winner.name} claimed the duel prize"
                        f" {human(done['amount'], done['asset'])} USDC"
                        " — CONFIRMED")

    post_feed_messages(personas, league_id)
    print(build_report(personas, league_id, league_result,
                       duel_id, duel_result, anon,
                       args.round_seconds, args.clock_advance))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except StageError as e:
        print(f"\nSTAGING FAILED at stage '{e.stage}': {e}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"\nSTAGING FAILED (unexpected): {type(e).__name__}: {e}",
              file=sys.stderr)
        sys.exit(1)
