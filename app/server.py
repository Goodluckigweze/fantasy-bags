#!/usr/bin/env python3
"""Fantasy Bags — HTTP server (Python 3.12 stdlib only, spec §7.1).

Day 1: placeholder home page (with the CoinGecko attribution badge)
and a health endpoint. Day 2: Privy auth end-to-end — /api/config
exposes the (public) Privy app ID, /api/auth/session verifies a
Privy access token against the app JWKS and sets our signed session
cookie, /api/me returns the session user. Wallet binding is
sign-to-bind (audit F1): /api/auth/bind/nonce issues a single-use
nonce and /api/auth/bind stores the wallet only against a valid
Ed25519 signature from it — a client-reported address alone never
binds. The auth route is rate-limited (F3), the session cookie is
Secure by default (F4), state-changing POSTs are Origin-checked
(F5), and uncaught handler errors become JSON 500s (F6). Day 3: leagues + entries
+ ledger — /leagues (list), /leagues/new (create), /league/<id>
(lobby + Rules), /league/<id>/ledger (public ledger), and the JSON
API behind them (/api/leagues, .../join, .../verify-entry,
/api/claims/<id>/request). Day 6: the claim request now executes
(§3.5 step 3 — sidecar payout + on-chain confirmation, resumable
via /api/claims/<id>/execute; GET /api/claims/<id> serves the
claim + its canonical signing message), the league page carries
the prizes/claim block (§9.4 settled state), and Verify is the
full re-derivation (§9.5): /league/<id>/verify renders every
check green/red with the archived snapshot responses downloadable
under /league/<id>/verify/archive/, and
/api/leagues/<id>/verify-full serves the same report as JSON.

Run:  python3 -m app.server        (PORT env, default 8080)
"""
import base64
import json
import os
import re
import threading
import time
import traceback
from collections import deque
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from . import auth, cg_client, claims, draft, leagues, ledger, lifecycle
from . import divisions, duels, feed, profiles, settle_desk, transfers
from . import verify as verify_mod
from .pages import render

STATIC_DIR = Path(__file__).parent / "static"
SECRETS_DIR = Path.home() / "workspace" / "longtail" / "fantasy-bags-secrets"
APP_ID_FILE = Path.home() / "workspace" / "longtail" / "privy_app_id.txt"

_JWKS = None
_CG = None


def cg():
    """Lazy CoinGecko client (SOL price at league creation, §3.1)."""
    global _CG
    if _CG is None:
        _CG = cg_client.CoinGeckoClient()
    return _CG


def sol_price_usd():
    data = cg().simple_price(["solana"])
    return float(data["solana"]["usd"])


def privy_app_id():
    env = os.environ.get("PRIVY_APP_ID", "").strip()
    if env:
        return env
    try:
        m = re.search(r":\s*([A-Za-z0-9]{16,})\s*$", APP_ID_FILE.read_text().splitlines()[0])
        return m.group(1) if m else ""
    except Exception:
        return ""


def privy_jwks():
    global _JWKS
    if _JWKS is None:
        path = os.environ.get(
            "PRIVY_JWKS_PATH", str(SECRETS_DIR / "privy_jwks.json")
        )
        _JWKS = auth.load_jwks(path)
    return _JWKS


class AttemptLimiter:
    """Per-key sliding-window attempt limiter (audit F3).

    In-memory and process-local by design: the auth endpoint's
    cost asymmetry (a junk Privy token forces ~10 ms of pure-
    Python ECDSA) is a single-process CPU problem, so a single-
    process bucket is the proportionate control.
    """

    def __init__(self, limit, window_seconds):
        self.limit = limit
        self.window = window_seconds
        self._hits = {}
        self._lock = threading.Lock()

    def allow(self, key, now=None):
        now = time.time() if now is None else now
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= now - self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                return False
            hits.append(now)
            return True

    def reset(self):
        with self._lock:
            self._hits.clear()


# ~30 sign-in attempts per minute per IP (audit F3's suggested
# shape); a human retrying a login never comes close.
AUTH_ATTEMPT_LIMITER = AttemptLimiter(limit=30, window_seconds=60)


def session_cookie_header(cookie_value, max_age):
    """Set-Cookie value for the session cookie (audit F4).

    `Secure` is on by default — the deployed surface is HTTPS —
    and is only dropped when FB_DEV_HTTP=1 marks a deliberate
    plain-HTTP local setup.
    """
    attrs = (
        f"fb_session={cookie_value}; Path=/; HttpOnly;"
        f" Max-Age={max_age}; SameSite=Lax"
    )
    if os.environ.get("FB_DEV_HTTP") != "1":
        attrs += "; Secure"
    return attrs


HOME_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Fantasy Bags: draft the market, settle it on-chain</title>
<link rel="stylesheet" href="/static/style.css">
__FB_THEME_BOOTSTRAP__
</head>
<body>
<header class="topbar">
  <a class="brand" href="/">__FB_BRAND_MARK__ Fantasy Bags</a>
  <nav>
    <a href="/leagues">Leagues</a>
    <a href="/leagues/new">Create league</a>
    <a href="/duels">Duels</a>
    <a href="/duels/new">Create duel</a>
    <a href="/settle-desk">Settle Desk</a>
    __FB_THEME_TOGGLE__
  </nav>
</header>
<main class="wrap home-wrap">
  <div class="ticker" role="marquee" aria-label="Live token prices from CoinGecko">
    <div class="ticker-track" id="ticker-track">
    <span>Live prices loading</span><span>Draft ten</span>
    <span>Captain counts double</span><span>Winner takes 60%</span>
    <span>Live prices loading</span><span>Draft ten</span>
    <span>Captain counts double</span><span>Winner takes 60%</span>
  </div></div>
  <section class="hero">
   <div class="hero-copy">
    <p class="eyebrow">Fantasy football, for markets</p>
    <div class="hero-lockup">__FB_BRAND_MARK__<h1>Fantasy<br>Bags</h1></div>
    <p class="tagline">Draft the <span class="hl">market</span>.
    Pick ten assets, lock the draft on Solana, and let real prices
    settle the season.</p>
    <p class="hero-ctas">
      <a class="button primary" href="/leagues">Browse leagues</a>
      <a class="button" href="/leagues/new">Create a league</a>
    </p>
    <ul class="hero-stats">
      <li><strong>10</strong><span>picks a bag</span></li>
      <li><strong>4</strong><span>rounds a season</span></li>
      <li><strong>60%</strong><span>of the pot to first</span></li>
    </ul>
   </div>
    <div class="hero-sample">
      <article class="card">
        <h3>Sample bag <span class="meta">one player's ten picks, scored live</span></h3>
        <ul class="sample-list">
          <li><span>Bitcoin <span class="cap-chip">CAPTAIN ×2</span></span>
              <span class="up">+6.42%</span></li>
          <li><span>Ethereum</span><span class="up">+3.18%</span></li>
          <li><span>Solana</span><span class="down">−1.24%</span></li>
          <li><span>NVIDIA</span><span class="up">+4.57%</span></li>
          <li><span>Tesla</span><span class="up">+0.86%</span></li>
        </ul>
        <p class="sample-total">Bag score this round:
        <span class="up">+3.37%</span></p>
      </article>
      <article class="card">
        <h3>Sample standings</h3>
        <ol class="sample-ranks">
          <li><span>#1 · You</span><span class="up">+3.37%</span></li>
          <li><span>#2 · MarketFox</span><span class="up">+2.41%</span></li>
          <li><span>#3 · QuietWhale</span><span class="up">+0.86%</span></li>
          <li><span>#4 · MoonBagz</span><span class="down">−1.35%</span></li>
        </ol>
        <p class="meta">Four rounds a season. Top of the table
        takes 60% of the pot.</p>
      </article>
    </div>
  </section>

  <section class="how">
    <article class="card step"><p class="step-no">1</p>
      <h3>Draft ten assets</h3>
      <p>Snake draft, exclusive ownership. Your captain pick
      counts double.</p></article>
    <article class="card step"><p class="step-no">2</p>
      <h3>Lock it on Solana</h3>
      <p>The draft is hashed and committed on chain. Picks
      cannot be edited after the lock.</p></article>
    <article class="card step"><p class="step-no">3</p>
      <h3>Prices settle it</h3>
      <p>Four rounds of real prices. Winners claim their own
      prizes from the pot.</p></article>
  </section>

  <section id="auth-box" class="auth">
    <h2>Sign in</h2>
    <p id="auth-status" class="status">Checking sign-in state…</p>
    <div id="auth-signed-out">
      <form id="email-form">
        <label>Email
          <input type="email" id="email-input" required
                 placeholder="you@example.com" autocomplete="email">
        </label>
        <button type="submit">Email me a code</button>
      </form>
      <form id="code-form" hidden>
        <label>6-digit code
          <input type="text" id="code-input" inputmode="numeric"
                 autocomplete="one-time-code" required>
        </label>
        <button type="submit">Verify &amp; sign in</button>
      </form>
      <p class="or">or</p>
      <button id="google-btn" type="button">Continue with Google</button>
      <p class="fineprint">Sign-in is handled by Privy. An embedded
      Solana wallet is created for you automatically. No seed phrase,
      no browser extension.</p>
    </div>
    <div id="auth-signed-in" hidden>
      <p>Signed in as <strong id="me-name"></strong></p>
      <p class="fineprint">Wallet: <code id="me-wallet"></code></p>
      <p><a id="me-profile" href="#" hidden>Your profile: record,
      trophies, division history, prizes waiting</a></p>
      <button id="signout-btn" type="button">Sign out</button>
    </div>
  </section>

  <footer>
    <span class="badge">Data by Coingecko API</span>
  </footer>
</main>
<script src="/static/theme.js"></script>
<script src="/static/ticker.js"></script>
<script type="module" src="/static/privy.js"></script>
</body>
</html>
""".replace("__FB_THEME_BOOTSTRAP__", render.THEME_BOOTSTRAP) \
   .replace("__FB_BRAND_MARK__", render.BRAND_MARK) \
   .replace("__FB_THEME_TOGGLE__", render.THEME_TOGGLE)

CONTENT_TYPES = {
    ".css": "text/css",
    ".js": "text/javascript",
    ".html": "text/html; charset=utf-8",
    ".woff2": "font/woff2",
}


class Handler(BaseHTTPRequestHandler):
    # -- helpers ------------------------------------------------------
    def _json(self, code, obj, extra_headers=None):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            return {}

    def _session(self):
        cookie = SimpleCookie(self.headers.get("Cookie") or "")
        morsel = cookie.get("fb_session")
        if morsel is None:
            return None
        return auth.read_session_cookie(morsel.value)

    def _session_user(self):
        session = self._session()
        if not session:
            return None
        return auth.get_user(session["sub"])

    def _html(self, code, text):
        body = text.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _league_or_404(self, league_id):
        league = leagues.get_league(league_id)
        if league is None:
            self.send_error(404)
        return league

    def _serve_file(self, base: Path, name: str, content_type=None):
        """Serve the file `name` from directory `base`, else 404.

        `name` is URL-decoded and backslashes are normalised, then
        the candidate path is resolved and must stay inside `base`.
        A plain substring check for ".." is NOT sufficient: an
        absolute remainder ("/static//etc/passwd") makes Path
        joining discard `base` entirely. Resolution + containment
        rejects absolute remainders, ".." segments, encoded
        traversals and symlink escapes alike.
        """
        decoded = unquote(name).replace("\\", "/")
        try:
            root = base.resolve()
            candidate = (root / decoded).resolve()
        except (OSError, RuntimeError):
            self.send_error(404)
            return
        if not candidate.is_relative_to(root) or not candidate.is_file():
            self.send_error(404)
            return
        body = candidate.read_bytes()
        if content_type is None:
            content_type = CONTENT_TYPES.get(candidate.suffix,
                                             "text/plain")
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # -- request guards -------------------------------------------------
    def _origin_ok(self):
        """Server-side CSRF control (audit F5): for state-changing
        requests, an Origin header (falling back to Referer) that
        is present must name this host. Requests with neither
        header (non-browser clients) are unaffected — the control
        exists to stop a browser being driven cross-site, which is
        exactly the case where a browser always sends Origin.
        """
        candidate = self.headers.get("Origin") or self.headers.get(
            "Referer")
        if not candidate:
            return True
        host = self.headers.get("Host")
        if not host:
            return True
        return urlparse(candidate).netloc == host

    def do_GET(self):
        try:
            self._handle_GET()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            # Audit F6: an uncaught exception must become a JSON
            # 500 (logged server-side), never a dropped connection.
            traceback.print_exc()
            try:
                self._json(500, {"error": "internal server error"})
            except Exception:
                pass

    def do_POST(self):
        try:
            if not self._origin_ok():
                self._json(403, {
                    "error": "cross-origin request rejected"})
                return
            self._handle_POST()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            traceback.print_exc()
            try:
                self._json(500, {"error": "internal server error"})
            except Exception:
                pass

    # -- routes -------------------------------------------------------
    def _handle_GET(self):
        if self.path == "/healthz":
            self._json(200, {"ok": True, "app": "fantasy-bags"})
        elif self.path == "/api/config":
            self._json(200, {"privy_app_id": privy_app_id()})
        elif self.path == "/api/ticker":
            # Live homepage ticker: current USD price + 24h change
            # for the headline tokens, via the shared CoinGecko
            # client (60s cache TTL, rate capped). Display only;
            # never feeds scoring or settlement.
            coins = [("bitcoin", "BTC"), ("ethereum", "ETH"),
                     ("solana", "SOL"), ("ripple", "XRP"),
                     ("dogecoin", "DOGE")]
            try:
                data = cg().simple_price([c for c, _ in coins])
            except Exception:
                self._json(502, {"error": "prices unavailable"})
                return
            prices = []
            for coin_id, symbol in coins:
                row = data.get(coin_id) or {}
                if row.get("usd") is None:
                    continue
                prices.append({
                    "symbol": symbol,
                    "price_usd": row["usd"],
                    "change_24h": row.get("usd_24h_change"),
                })
            if not prices:
                self._json(502, {"error": "prices unavailable"})
                return
            self._json(200, {"prices": prices,
                             "source": "CoinGecko"})
        elif self.path == "/api/me":
            session = self._session()
            if not session:
                self._json(401, {"error": "not signed in"})
                return
            user = auth.get_user(session["sub"])
            if not user:
                self._json(401, {"error": "unknown user"})
                return
            self._json(200, {"user": user})
        elif self.path == "/leagues":
            user = self._session_user()
            all_leagues = leagues.list_leagues()
            players = {lg["id"]: leagues.list_players(lg["id"])
                       for lg in all_leagues}
            accounts = {lg["id"]: ledger.pot_accounting(lg["id"])
                        for lg in all_leagues}
            self._html(200, render.leagues_page(
                all_leagues, players, accounts, user,
                events=feed.recent_events()))
        elif self.path == "/leagues/new":
            self._html(200, render.create_league_page(self._session_user()))
        elif self.path == "/duels":
            user = self._session_user()
            all_duels = duels.list_duels()
            players = {d["id"]: leagues.list_players(d["id"])
                       for d in all_duels}
            accounts = {d["id"]: ledger.pot_accounting(d["id"])
                        for d in all_duels}
            self._html(200, render.duels_page(all_duels, players,
                                              accounts, user))
        elif self.path == "/duels/new":
            self._html(200, render.create_duel_page(self._session_user()))
        elif self.path == "/settle-desk":
            self._html(200, render.settle_desk_page(
                settle_desk.settled_history(), self._session_user()))
        elif self.path == "/api/duels":
            self._json(200, {"duels": duels.list_duels()})
        elif re.fullmatch(r"/groups/.+", urlparse(self.path).path):
            from urllib.parse import unquote
            group = unquote(urlparse(self.path).path.split("/", 2)[2])
            table = divisions.division_table(group)
            if not table["divisions"]:
                self.send_error(404)
                return
            try:
                moves = divisions.list_moves(group)
            except Exception:
                moves = []
            self._html(200, render.group_page(
                table, moves,
                divisions.next_season_assignments(group),
                self._session_user()))
        elif re.fullmatch(r"/league/[\w-]+/draft", self.path):
            league_id = self.path.split("/")[2]
            league = self._league_or_404(league_id)
            if league is None:
                return
            self._html(200, render.draft_room_page(
                league, self._session_user(), demo=draft.demo_mode()))
        elif re.fullmatch(r"/league/[\w-]+/verify", self.path):
            league_id = self.path.split("/")[2]
            league = self._league_or_404(league_id)
            if league is None:
                return
            try:
                verification = draft.verify_draft(league_id)
            except draft.DraftError as e:
                self._json(400, {"error": str(e)})
                return
            report = None
            try:
                report = verify_mod.build_verification(league_id)
            except Exception:
                report = None  # the draft-lock check still renders
            self._html(200, render.verify_page(
                league, verification, self._session_user(), report=report))
        elif re.fullmatch(r"/league/[\w-]+/verify/archive/[\w.\-]+",
                          self.path):
            league_id = self.path.split("/")[2]
            filename = self.path.split("/")[5]
            if self._league_or_404(league_id) is None:
                return
            from . import db as dbmod
            archive_dir = (dbmod.db_path().parent / "snapshots"
                           / league_id)
            self._serve_file(archive_dir, filename,
                             content_type="application/json")
        elif re.fullmatch(r"/api/leagues/[\w-]+/verify-full", self.path):
            league_id = self.path.split("/")[3]
            if self._league_or_404(league_id) is None:
                return
            try:
                self._json(200, verify_mod.build_verification(league_id))
            except Exception as e:
                self._json(400, {"error": str(e)})
                return
        elif re.fullmatch(r"/api/claims/\d+", self.path):
            user = self._session_user()
            if not user or not user.get("wallet"):
                self._json(401, {"error": "sign in first"})
                return
            claim = claims.get_claim(int(self.path.split("/")[3]))
            if claim is None:
                self._json(404, {"error": "claim not found"})
                return
            if claim["wallet"] != user["wallet"]:
                self._json(403, {"error": "this prize belongs to a"
                                          " different wallet"})
                return
            self._json(200, {
                "claim": claim,
                "amount_human": ledger.format_amount(
                    claim["amount"], claim["asset"]),
                "message": claims.canonical_claim_message(claim),
            })
        elif re.fullmatch(r"/api/leagues/[\w-]+/draft", urlparse(self.path).path):
            league_id = self.path.split("/")[3]
            if self._league_or_404(league_id) is None:
                return
            try:
                state = draft.draft_state(league_id, cg_client=cg())
            except draft.DraftError as e:
                self._json(400, {"error": str(e)})
                return
            state["me"] = (self._session_user() or {}).get("wallet")
            self._json(200, state)
        elif re.fullmatch(r"/api/leagues/[\w-]+/catalog", urlparse(self.path).path):
            league_id = self.path.split("/")[3]
            if self._league_or_404(league_id) is None:
                return
            qs = parse_qs(urlparse(self.path).query)
            try:
                limit = int((qs.get("limit") or ["100"])[0])
            except (TypeError, ValueError):
                self._json(400, {
                    "error": "limit must be an integer"})
                return
            assets = draft.available_assets(
                league_id,
                query=(qs.get("q") or [None])[0],
                type_tag=(qs.get("type") or [None])[0],
                limit=max(1, min(limit, 500)))
            self._json(200, {"assets": assets})
        elif re.fullmatch(r"/api/leagues/[\w-]+/verify", self.path):
            league_id = self.path.split("/")[3]
            if self._league_or_404(league_id) is None:
                return
            try:
                self._json(200, draft.verify_draft(league_id))
            except draft.DraftError as e:
                self._json(400, {"error": str(e)})
                return
        elif re.fullmatch(r"/league/[\w-]+/ledger", self.path):
            league_id = self.path.split("/")[2]
            league = self._league_or_404(league_id)
            if league is None:
                return
            rows = ledger.list_rows(league_id)
            accounting = ledger.pot_accounting(league_id)
            league_claims = claims.list_claims(league_id=league_id)
            self._html(200, render.ledger_page(
                league, rows, accounting, league_claims,
                self._session_user()))
        elif re.fullmatch(r"/league/[\w-]+", self.path):
            league_id = self.path.split("/")[2]
            league = self._league_or_404(league_id)
            if league is None:
                return
            if league.get("kind") == "duel":
                league = duels.get_duel(league_id) or league
            players = leagues.list_players(league_id)
            accounting = ledger.pot_accounting(league_id)
            user = self._session_user()
            season = None
            if league["state"] in ("LIVE", "SETTLING", "SETTLED"):
                # Frozen rounds + round states only — no CoinGecko
                # calls in page render; the live table is filled by
                # the standings API polling (§9.4).
                try:
                    season = lifecycle.standings_payload(league_id)
                except lifecycle.LifecycleError:
                    season = None
            transfer_ctx, swap_assets = None, None
            if league.get("kind") == "league" \
                    and league["state"] == "LIVE":
                try:
                    transfer_ctx = transfers.window_panel(
                        league_id, wallet=(user or {}).get("wallet"))
                    if transfer_ctx.get("open"):
                        swap_assets = draft.available_assets(
                            league_id, limit=200)
                except transfers.SwapError:
                    transfer_ctx = None
            group_table = None
            if league.get("season_group"):
                try:
                    group_table = divisions.division_table(
                        league["season_group"])
                except Exception:
                    group_table = None
            self._html(200, render.league_page(
                league, players, accounting, user,
                season=season, demo=draft.demo_mode(),
                claims_list=claims.list_claims(league_id=league_id),
                transfer=transfer_ctx, swap_assets=swap_assets,
                group_table=group_table,
                feed_messages=feed.list_messages(league_id)))
        elif re.fullmatch(r"/api/leagues/[\w-]+/ledger", self.path):
            league_id = self.path.split("/")[3]
            if self._league_or_404(league_id) is None:
                return
            self._json(200, {
                "rows": ledger.list_rows(league_id),
                "accounting": ledger.pot_accounting(league_id),
                "claims": claims.list_claims(league_id=league_id),
            })
        elif re.fullmatch(r"/api/leagues/[\w-]+/feed", self.path):
            league_id = self.path.split("/")[3]
            if self._league_or_404(league_id) is None:
                return
            self._json(200, {
                "messages": feed.list_messages(league_id)})
        elif re.fullmatch(r"/players/[\w-]+", self.path):
            wallet = self.path.split("/")[2]
            profile = profiles.player_profile(wallet)
            if profile is None:
                self.send_error(404)
                return
            self._html(200, render.player_page(
                profile, self._session_user()))
        elif re.fullmatch(r"/api/leagues/[\w-]+/standings", self.path):
            league_id = self.path.split("/")[3]
            if self._league_or_404(league_id) is None:
                return
            try:
                payload = lifecycle.standings_payload(league_id, client=cg())
            except lifecycle.LifecycleError as e:
                self._json(400, {"error": str(e)})
                return
            self._json(200, payload)
        elif re.fullmatch(r"/api/leagues/[\w-]+/transfers", self.path):
            league_id = self.path.split("/")[3]
            if self._league_or_404(league_id) is None:
                return
            user = self._session_user()
            try:
                panel = transfers.window_panel(
                    league_id, wallet=(user or {}).get("wallet"))
            except transfers.SwapError as e:
                self._json(400, {"error": str(e)})
                return
            panel["available"] = draft.available_assets(
                league_id, limit=200) if panel.get("open") else []
            self._json(200, panel)
        elif self.path.startswith("/static/"):
            self._serve_file(STATIC_DIR,
                             self.path[len("/static/"):])
        elif self.path == "/" or self.path == "":
            body = HOME_HTML.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_error(404)

    def _handle_POST(self):
        if self.path == "/api/auth/session":
            # Audit F3: rate-limit before any token work — the
            # ECDSA this route performs is the expensive part.
            if not AUTH_ATTEMPT_LIMITER.allow(self.client_address[0]):
                self._json(429, {
                    "error": "too many sign-in attempts, wait a"
                             " minute and try again"})
                return
            data = self._read_json_body()
            token = data.get("token") or ""
            if not token:
                self._json(400, {"error": "token required"})
                return
            try:
                token_claims = auth.verify_privy_token(
                    token, privy_jwks(), privy_app_id()
                )
            except auth.AuthError as e:
                self._json(401, {"error": f"token rejected: {e}"})
                return
            # Audit F1: a wallet in the request body is NOT bound
            # here — binding requires the sign-to-bind proof
            # (/api/auth/bind/nonce + /api/auth/bind). The session
            # carries whatever wallet is already bound (or none).
            user = auth.upsert_user(token_claims["sub"])
            cookie_value = auth.make_session_cookie(
                token_claims["sub"], user["wallet"])
            self._json(
                200,
                {"user": user,
                 "wallet_bound": bool(user["wallet"])},
                {"Set-Cookie": session_cookie_header(
                    cookie_value, auth.SESSION_TTL_SECONDS)},
            )
        elif self.path == "/api/auth/bind/nonce":
            session = self._session()
            if not session:
                self._json(401, {"error": "sign in first"})
                return
            data = self._read_json_body()
            try:
                issued = auth.issue_bind_nonce(
                    session["sub"], data.get("wallet") or "")
            except auth.AuthError as e:
                self._json(400, {"error": str(e)})
                return
            self._json(200, issued)
        elif self.path == "/api/auth/bind":
            session = self._session()
            if not session:
                self._json(401, {"error": "sign in first"})
                return
            data = self._read_json_body()
            try:
                signature = base64.b64decode(
                    data.get("signature") or "", validate=True)
            except Exception:
                self._json(400, {"error": "signature must be base64"})
                return
            try:
                user = auth.bind_wallet(
                    session["sub"], data.get("wallet") or "",
                    data.get("nonce") or "", signature)
            except auth.AuthError as e:
                self._json(400, {"error": str(e)})
                return
            cookie_value = auth.make_session_cookie(
                session["sub"], user["wallet"])
            self._json(
                200,
                {"user": user, "wallet_bound": True},
                {"Set-Cookie": session_cookie_header(
                    cookie_value, auth.SESSION_TTL_SECONDS)},
            )
        elif self.path == "/api/auth/logout":
            self._json(
                200,
                {"ok": True},
                {"Set-Cookie": session_cookie_header("", 0)},
            )
        elif self.path == "/api/leagues":
            user = self._session_user()
            if not user:
                self._json(401, {"error": "sign in first"})
                return
            if not user.get("wallet"):
                self._json(400, {"error": "your account has no wallet yet"})
                return
            data = self._read_json_body()
            try:
                price = None
                if (data.get("entry_asset") or "").upper() == "SOL":
                    price = sol_price_usd()
                league = leagues.create_league(
                    creator_wallet=user["wallet"],
                    name=data.get("name") or "",
                    entry_amount=data.get("entry_amount"),
                    entry_asset=data.get("entry_asset") or "NONE",
                    max_players=int(data.get("max_players") or 8),
                    draft_mode=data.get("draft_mode") or "live",
                    season_group=data.get("season_group"),
                    division=data.get("division"),
                    private=bool(data.get("private")),
                    sol_price_usd=price,
                )
            except (leagues.LeagueError, ledger.LedgerError,
                    ValueError) as e:
                self._json(400, {"error": str(e)})
                return
            except Exception:
                # Audit F6: upstream detail is logged server-side,
                # never returned — it fingerprints the pricing /
                # RPC stack for whoever provoked the failure.
                traceback.print_exc()
                self._json(502, {
                    "error": "could not price SOL entry,"
                             " please try again"})
                return
            self._json(201, {"league": league})
        elif re.fullmatch(r"/api/leagues/[\w-]+/feed", self.path):
            user = self._session_user()
            if not user or not user.get("wallet"):
                self._json(401, {"error": "sign in first"})
                return
            league_id = self.path.split("/")[3]
            if leagues.get_league(league_id) is None:
                self._json(404, {"error": "league not found"})
                return
            data = self._read_json_body()
            try:
                message = feed.post_message(
                    league_id, user["wallet"], data.get("body") or "")
            except feed.RateLimitError as e:
                self._json(429, {"error": str(e)})
                return
            except feed.FeedError as e:
                self._json(400, {"error": str(e)})
                return
            self._json(201, {"message": message})
        elif re.fullmatch(r"/api/leagues/[\w-]+/join", self.path):
            user = self._session_user()
            if not user or not user.get("wallet"):
                self._json(401, {"error": "sign in first"})
                return
            league_id = self.path.split("/")[3]
            data = self._read_json_body()
            league = leagues.get_league(league_id)
            if league is None:
                self._json(404, {"error": "league not found"})
                return
            try:
                if league["entry_asset"] == "NONE":
                    entry = leagues.join_free(
                        league_id, user["wallet"],
                        invite_code=data.get("invite_code"))
                    self._json(200, {"entry": entry})
                else:
                    instructions = leagues.payment_instructions(
                        league_id, user["wallet"],
                        invite_code=data.get("invite_code"))
                    self._json(200, {"instructions": instructions})
            except leagues.LeagueError as e:
                self._json(400, {"error": str(e)})
        elif re.fullmatch(r"/api/leagues/[\w-]+/verify-entry", self.path):
            user = self._session_user()
            if not user or not user.get("wallet"):
                self._json(401, {"error": "sign in first"})
                return
            league_id = self.path.split("/")[3]
            try:
                entry = leagues.verify_and_record_entry(
                    league_id, user["wallet"])
            except leagues.LeagueError as e:
                self._json(400, {"error": str(e)})
                return
            if entry is None:
                self._json(404, {
                    "error": "no verified payment found on chain yet. "
                             "Check the amount, memo and reference, then "
                             "try again"})
                return
            self._json(200, {"entry": entry})
        elif re.fullmatch(r"/api/leagues/[\w-]+/draft/pick", self.path):
            user = self._session_user()
            if not user or not user.get("wallet"):
                self._json(401, {"error": "sign in first"})
                return
            league_id = self.path.split("/")[3]
            data = self._read_json_body()
            try:
                result = draft.make_pick(league_id, user["wallet"],
                                         data.get("asset_key") or "")
            except draft.DraftError as e:
                self._json(400, {"error": str(e)})
                return
            self._json(200, {"pick": result})
        elif re.fullmatch(r"/api/leagues/[\w-]+/draft/captain", self.path):
            user = self._session_user()
            if not user or not user.get("wallet"):
                self._json(401, {"error": "sign in first"})
                return
            league_id = self.path.split("/")[3]
            data = self._read_json_body()
            try:
                result = draft.set_captain(league_id, user["wallet"],
                                           data.get("asset_key") or "",
                                           cg_client=cg())
            except draft.DraftError as e:
                self._json(400, {"error": str(e)})
                return
            self._json(200, {"captain": result})
        elif self.path == "/api/duels":
            user = self._session_user()
            if not user:
                self._json(401, {"error": "sign in first"})
                return
            if not user.get("wallet"):
                self._json(400, {"error": "your account has no wallet yet"})
                return
            data = self._read_json_body()
            try:
                price = None
                if (data.get("stake_asset") or "").upper() == "SOL":
                    price = sol_price_usd()
                duel = duels.create_duel(
                    creator_wallet=user["wallet"],
                    stake_amount=data.get("stake_amount"),
                    stake_asset=data.get("stake_asset") or "USDC",
                    duration_days=int(data.get("duration_days") or 7),
                    draft_mode=data.get("draft_mode") or "live",
                    name=data.get("name"),
                    sol_price_usd=price,
                )
            except (duels.DuelError, ledger.LedgerError,
                    ValueError) as e:
                self._json(400, {"error": str(e)})
                return
            except Exception:
                traceback.print_exc()
                self._json(502, {
                    "error": "could not price SOL stake,"
                             " please try again"})
                return
            self._json(201, {"duel": duel})
        elif re.fullmatch(r"/api/duels/[\w-]+/accept", self.path):
            user = self._session_user()
            if not user or not user.get("wallet"):
                self._json(401, {"error": "sign in first"})
                return
            duel_id = self.path.split("/")[3]
            try:
                instructions = duels.accept_instructions(
                    duel_id, user["wallet"])
            except (duels.DuelError, leagues.LeagueError) as e:
                self._json(400, {"error": str(e)})
                return
            self._json(200, {"instructions": instructions})
        elif re.fullmatch(r"/api/leagues/[\w-]+/swap", self.path):
            user = self._session_user()
            if not user or not user.get("wallet"):
                self._json(401, {"error": "sign in first"})
                return
            league_id = self.path.split("/")[3]
            data = self._read_json_body()
            try:
                swap = transfers.make_swap(
                    league_id, user["wallet"],
                    data.get("out_asset_key") or "",
                    data.get("in_asset_key") or "",
                    cg_client=cg())
            except transfers.SwapError as e:
                self._json(400, {"error": str(e)})
                return
            self._json(200, {"swap": swap})
        elif re.fullmatch(r"/api/leagues/[\w-]+/boost", self.path):
            user = self._session_user()
            if not user or not user.get("wallet"):
                self._json(401, {"error": "sign in first"})
                return
            league_id = self.path.split("/")[3]
            data = self._read_json_body()
            try:
                result = lifecycle.arm_boost(
                    league_id, user["wallet"],
                    int(data.get("round_no") or 0))
            except (lifecycle.LifecycleError, ValueError) as e:
                self._json(400, {"error": str(e)})
                return
            self._json(200, {"boost": result})
        elif re.fullmatch(r"/api/claims/\d+/request", self.path):
            user = self._session_user()
            if not user or not user.get("wallet"):
                self._json(401, {"error": "sign in first"})
                return
            claim_id = int(self.path.split("/")[3])
            data = self._read_json_body()
            try:
                signature = base64.b64decode(data.get("signature") or "")
            except Exception:
                self._json(400, {"error": "signature must be base64"})
                return
            try:
                claim, transitioned = claims.request_claim(
                    claim_id, user["wallet"], signature)
            except claims.ClaimError as e:
                self._json(400, {"error": str(e)})
                return
            # Day 6 (§3.5 step 3): the transition is the security
            # boundary; the executor now runs in the same request —
            # sidecar transfer of the exact prize, then on-chain
            # confirmation. An execution failure (sidecar down,
            # RPC slow) never undoes the verified request: the
            # claim stays CLAIM_REQUESTED / SENT and is resumable
            # via /api/claims/<id>/execute — never re-requestable
            # into a second transfer.
            execution = None
            if claim["state"] in ("CLAIM_REQUESTED", "SENT"):
                try:
                    claim = claims.execute_claim(claim_id)
                    execution = {"ok": claim["state"] == "CONFIRMED",
                                 "state": claim["state"]}
                except Exception as e:
                    execution = {"ok": False, "error": str(e)}
            self._json(200, {"claim": claim, "transitioned": transitioned,
                             "execution": execution})
        elif re.fullmatch(r"/api/claims/\d+/execute", self.path):
            user = self._session_user()
            if not user or not user.get("wallet"):
                self._json(401, {"error": "sign in first"})
                return
            claim_id = int(self.path.split("/")[3])
            claim = claims.get_claim(claim_id)
            if claim is None:
                self._json(404, {"error": "claim not found"})
                return
            if claim["wallet"] != user["wallet"]:
                self._json(403, {"error": "this prize belongs to a"
                                          " different wallet"})
                return
            try:
                claim = claims.execute_claim(claim_id)
            except claims.ClaimError as e:
                self._json(400, {"error": str(e)})
                return
            except Exception as e:
                self._json(502, {"error": f"execution failed: {e}",
                                 "claim": claim})
                return
            self._json(200, {"claim": claim})
        else:
            self.send_error(404)

    def log_message(self, fmt, *args):
        pass


def main():
    port = int(os.environ.get("PORT", "8080"))
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"fantasy-bags listening on :{port}")
    srv.serve_forever()


if __name__ == "__main__":
    main()
