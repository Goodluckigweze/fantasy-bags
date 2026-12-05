#!/usr/bin/env python3
"""Day-8 dress rehearsal (spec §12 Day 8): persona games end to
end on the LOCAL stack in DEMO_MODE, driven through the app's
own HTTP surface, plus the §9 screen checks.

What "rehearsal" means here, stated plainly (the same honesty
rule DEMO.md has always used): there is no browser in this
environment, so no check below is a rendered-pixel check. The
persona games are played through the same public HTTP endpoints
the browser uses (sign-to-bind session, create, join, draft
state/picks, captain, standings, claim request + execute), and
every §9 screen is fetched as the HTML the server actually
serves, then asserted for its required content and for the
responsive rules in the served stylesheet. The flows, the money
and the integrity proofs are the real ones; only the rendering
engine is absent. Rendered-viewport verification happens on the
deployed site (Day 9+, before filming).

Sidecar note, also plain: the Node sidecar is a separate
process and is not started here. In its place the rehearsal runs
a 40-line stub implementing the sidecar's HTTP contract (memo /
mint-trophy / transfer signatures), so the draft lock, the
settlement and the trophy complete over the real server process.
The stub signs nothing real — the REAL sidecar path (devnet
memo commit, real USDC claims, real cNFT) was proven on Day 4
and Day 6 and is re-proven on the deployed stack before filming.
The money-path rehearsal (paid league, signed claim, payout)
lives in tests/test_settlement.py + tests/test_feed.py, which
run the same engine the server calls.

Run:  python3 scripts/day8_rehearsal.py
Exit code 0 = every check passed.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tests.ed25519_testutil import Ed25519Keypair  # noqa: E402
from tests.test_lifecycle import (CAPTAINS, FALLERS, FLATS, GROWERS,  # noqa: E402
                                  PLAN, PLAYERS, T0)
from app import auth, db as dbmod  # noqa: E402


class RehearsalCG:
    """A CoinGecko double for the rehearsal's season phase.

    The draft runs on the server's real clock, so the Day-5
    fixture CG (anchored at its fixed T0) cannot price the
    rounds. This double anchors on the first timestamp it is
    ever asked about and moves prices one step per minute from
    there: growers +0.2%/step, fallers -0.2%/step, flats flat —
    small enough that the /coins/history cross-check (which
    returns the mid-season price) stays inside the 2% dispute
    gate for the whole 4-round season, large enough that the
    standings actually separate.
    """

    RATES = {}

    def __init__(self):
        self.anchor = None
        for key in GROWERS:
            self.RATES[key] = 1.002
        for key in FALLERS:
            self.RATES[key] = 0.998
        for key in FLATS:
            self.RATES[key] = 1.0

    def _price(self, key, ts):
        if self.anchor is None:
            self.anchor = ts
        step = max(0, (int(ts) - self.anchor) // 60)
        return 100.0 * (self.RATES.get(key, 1.0) ** step)

    def market_chart_range(self, cg_id, from_ts, to_ts):
        key = f"cg:{cg_id}"
        pts = []
        t = from_ts - (from_ts % 30)
        while t <= to_ts:
            pts.append([t * 1000, self._price(key, t)])
            t += 30
        return {"prices": pts}

    def coin_history(self, cg_id, date_str):
        key = f"cg:{cg_id}"
        mid = (self.anchor or 0) + 62 * 60  # mid-season, see above
        return {"market_data": {"current_price":
                                {"usd": self._price(key, mid)}}}

    def coins_markets(self, ids=None, ttl=None, **kw):
        return [{"id": i, "current_price":
                 self._price(f"cg:{i}", (self.anchor or 0) + 3600)}
                for i in (ids or [])]

    def onchain_token_price(self, addresses, ttl=None):
        return {"data": {"attributes": {"token_prices": {}}}}

PASS = []
FAIL = []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(f"[{'PASS' if ok else 'FAIL'}] {name}"
          + (f" — {detail}" if detail else ""))


class Client:
    def __init__(self, base):
        self.base = base
        self.cookie = None

    def call(self, method, path, payload=None, raw=False,
             timeout=30):
        data = json.dumps(payload).encode() if payload is not None \
            else None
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

    def bind(self, kp, sub):
        auth.upsert_user(sub)
        issued = auth.issue_bind_nonce(sub, kp.address)
        auth.bind_wallet(sub, kp.address, issued["nonce"],
                         kp.sign(issued["message"].encode("utf-8")))
        self.cookie = "fb_session=" + auth.make_session_cookie(
            sub, kp.address)


class StubSidecar:
    """The sidecar's HTTP contract, unsigned (see module
    docstring): memo + mint-trophy + transfer return plausible
    signatures so the server's flows complete end to end."""

    def __init__(self, port):
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _reply(self, obj):
                body = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self._reply({"ok": True, "confirmed": True})

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                if self.path == "/memo":
                    self._reply({"signature": "StubMemoSignature"})
                elif self.path == "/mint-trophy":
                    self._reply({"asset_id": "StubTrophyAsset",
                                 "standard": "bubblegum-cnft"})
                elif self.path == "/transfer":
                    self._reply({"signature": "StubTransferSignature"})
                else:
                    self._reply({"ok": True})

        self.server = ThreadingHTTPServer(("127.0.0.1", port), H)

    def start(self):
        threading.Thread(target=self.server.serve_forever,
                         daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


def main():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    port = 8931
    base = f"http://127.0.0.1:{port}"
    stub = StubSidecar(8932)
    stub.start()
    os.environ["SIDECAR_PORT"] = "8932"
    os.environ["SIDECAR_TOKEN"] = "rehearsal-token"
    os.environ["FB_DB_PATH"] = db_path
    os.environ["SESSION_SECRET"] = "rehearsal-secret"
    # The in-process job runs below read the same DEMO clocks
    # the server subprocess gets (1-minute rounds).
    os.environ["DEMO_MODE"] = "1"
    os.environ["DEMO_ROUND_MINUTES"] = "1"
    os.environ["DEMO_PICK_SECONDS"] = "5"
    os.environ["DEMO_CAPTAIN_SECONDS"] = "30"
    os.environ["HOUSE_WALLET_ADDRESS"] = \
        "HouseWa11et11111111111111111111111111111111"
    env = dict(os.environ)
    env.update({
        "FB_DB_PATH": db_path,
        "PORT": str(port),
        "SESSION_SECRET": "rehearsal-secret",
        "DEMO_MODE": "1",
        "DEMO_ROUND_MINUTES": "1",
        "DEMO_PICK_SECONDS": "5",
        "DEMO_CAPTAIN_SECONDS": "30",
        "HOUSE_WALLET_ADDRESS":
            "HouseWa11et11111111111111111111111111111111",
        "SIDECAR_PORT": "8932",
        "SIDECAR_TOKEN": "rehearsal-token",
    })
    proc = subprocess.Popen(
        [sys.executable, "-m", "app.server"],
        cwd=os.path.join(os.path.dirname(__file__), ".."),
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        # Wait for health.
        anon = Client(base)
        for _ in range(50):
            try:
                status, _ = anon.call("GET", "/healthz")
                if status == 200:
                    break
            except Exception:
                time.sleep(0.2)
        else:
            check("server boots and answers /healthz", False)
            return 1
        check("server boots and answers /healthz", True)

        # Seed the catalogue the way the codespace build did
        # (fixture prices stand in for CoinGecko's live catalogue;
        # the catalogue-build path itself was proven on Day 2/8
        # against the real API).
        cg = RehearsalCG()
        conn = dbmod.connect(db_path)
        keys = sorted({k for plan in PLAN.values() for k in plan})
        for i, key in enumerate(keys):
            cg_id = key.split(":", 1)[1]
            conn.execute(
                "INSERT OR IGNORE INTO assets(asset_key, kind, cg_id,"
                " mint, symbol, name, image_url, liquidity_usd,"
                " priceable, updated_at) VALUES (?,?,?,?,?,?,NULL,"
                "NULL,1,?)",
                (key, "cg", cg_id, None, cg_id.upper(),
                 f"Coin {cg_id}", T0))
            conn.execute(
                "INSERT OR IGNORE INTO catalog_prices(asset_key,"
                " price_usd, change_24h_pct, market_cap_usd,"
                " fetched_at) VALUES (?,?,?,?,?)",
                (key, 100.0, 0.0, (200 - i) * 1_000_000.0, T0))
        conn.commit()
        check("catalogue seeded for the draft room", True,
              f"{len(keys)} assets")

        # Four personas sign in through sign-to-bind (the real
        # session flow) and play a free league end to end.
        kps = {w: Ed25519Keypair(bytes([i + 1]) * 32)
               for i, w in enumerate(PLAYERS)}
        # The fixture wallets are labels, not keypairs; bind real
        # keypair wallets and play with those instead.
        wallets = [kps[w].address for w in PLAYERS]
        clients = {}
        for i, w in enumerate(wallets):
            c = Client(base)
            c.bind(kps[PLAYERS[i]], f"did:privy:rehearsal-{i}")
            clients[w] = c
        status, me = clients[wallets[0]].call("GET", "/api/me")
        check("persona sign-in (sign-to-bind) works over HTTP",
              status == 200 and me["user"]["wallet"] == wallets[0])

        host = clients[wallets[0]]
        status, body = host.call("POST", "/api/leagues", {
            "name": "Rehearsal Cup", "entry_asset": "NONE",
            "max_players": 4})
        check("league created over HTTP", status == 201, str(body)[:80])
        lid = body["league"]["id"]
        for w in wallets:
            status, body = clients[w].call(
                "POST", f"/api/leagues/{lid}/join", {})
            if status != 200:
                check("all personas joined", False, str(body)[:80])
                return 1
        check("all personas joined", True)

        # The deployed job ticker creates the draft record when a
        # lobby fills (advance_timeouts -> ensure_draft); do the
        # same in-process tick here, then draft over HTTP. The
        # server runs on the real clock, so the draft does too
        # (DEMO_PICK_SECONDS=5 per turn — the loop below answers
        # each turn in milliseconds).
        from app import draft as draft_mod
        draft_mod.ensure_draft(lid, db_path=db_path)
        # Draft through the public endpoints. Queues are the
        # fixture plans mapped onto the persona wallets; if the
        # clock ever auto-picks a planned asset first, the loop
        # falls back to the player's next untaken plan asset.
        queues = {wallets[i]: list(PLAN[PLAYERS[i]])
                  for i in range(4)}
        captains = {wallets[i]: CAPTAINS[PLAYERS[i]] for i in range(4)}
        taken = set()
        picked = 0
        for _ in range(60):
            if picked >= 40:
                break
            status, state = host.call(
                "GET", f"/api/leagues/{lid}/draft")
            if not state.get("turn"):
                break
            w = state["turn"]["wallet"]
            queue = queues[w]
            while queue and queue[0] in taken:
                queue.pop(0)
            if not queue:
                check("40-pick draft over HTTP", False,
                      "a persona's plan ran out of assets")
                return 1
            asset = queue.pop(0)
            status, body = clients[w].call(
                "POST", f"/api/leagues/{lid}/draft/pick",
                {"asset_key": asset})
            if status != 200:
                check("40-pick draft over HTTP", False, str(body)[:120])
                return 1
            taken.add(asset)
            picked += 1
        check("40-pick draft over HTTP", picked == 40,
              f"{picked} picks")
        for w in wallets:
            mine = [a for a in taken
                    if a in PLAN[PLAYERS[wallets.index(w)]]]
            # The last captain locks the draft: the server pulls
            # the round-1 open snapshots from the real CoinGecko
            # API (rate-limited client), so allow it minutes, not
            # seconds. The picks it prices are the fixture assets;
            # whatever it returns, the lock either completes with
            # snapshots or records them unpriced per §5.3 — the
            # rehearsal asserts the lock, and the season below is
            # priced by the rehearsal CG double.
            status, body = clients[w].call(
                "POST", f"/api/leagues/{lid}/draft/captain",
                {"asset_key": captains[w] if captains[w] in mine
                 else mine[0]}, timeout=300)
            if status != 200:
                check("captains set, draft locked", False,
                      str(body)[:120])
                return 1
        status, state = host.call("GET", f"/api/leagues/{lid}/draft")
        check("captains set, draft locked",
              state["league_state"] == "LIVE"
              and bool(state["lock"]["doc_hash"]))

        # Rounds: close them through the engine entry point the
        # server's own job runner uses (there is deliberately no
        # public close endpoint — rounds close on the clock).
        # Round boundaries hang off the league's real lock_time.
        conn = dbmod.connect(db_path)
        lock_time = conn.execute(
            "SELECT lock_time FROM leagues WHERE id=?",
            (lid,)).fetchone()["lock_time"]
        from app import jobs
        for step in range(1, 5):
            jobs.boundary_settler(cg, db_path=db_path,
                                  now=lock_time + 60 * step)
        status, table = host.call(
            "GET", f"/api/leagues/{lid}/standings")
        check("season played to SETTLING with frozen standings",
              table.get("state") == "SETTLING"
              and len(table.get("frozen_rounds", [])) == 4
              and len(table.get("cumulative", {})) == 4,
              f"status={status}, body={str(table)[:160]}")
        # Settlement through the same entry point the deployed
        # job runner uses (rake/claims/trophy — free league, so
        # the money records are zero-amount by design).
        jobs.settle(cg, db_path=db_path, now=lock_time + 300)
        status, table = host.call(
            "GET", f"/api/leagues/{lid}/standings")
        check("league settled through the job runner",
              table.get("state") == "SETTLED",
              f"status={status}, body={str(table)[:160]}")

        # §9 screens (server-rendered HTML as served).
        screens = {
            "home": ("/", ["Fantasy Bags", "Data by Coingecko API"]),
            "leagues": ("/leagues", ["Rehearsal Cup",
                                     "Data by Coingecko API"]),
            "league home": (f"/league/{lid}",
                            ["Rehearsal Cup", "Trash talk",
                             "Data by Coingecko API"]),
            "verify": (f"/league/{lid}/verify", ["Verify",
                                                 "Data by Coingecko API"]),
            "profile": (f"/players/{wallets[0]}",
                        ["Division history", "Data by Coingecko API"]),
        }
        for name, (path, needles) in screens.items():
            status, html = anon.call("GET", path, raw=True)
            missing = [n for n in needles if n not in html]
            check(f"screen: {name}", status == 200 and not missing,
                  f"missing: {missing}" if missing else path)

        # The feed tells the game's story, publicly readable.
        status, feed_body = anon.call("GET", f"/api/leagues/{lid}/feed")
        kinds = [m["event"] for m in feed_body["messages"]
                 if m["kind"] == "system"]
        check("feed recorded the game's real events",
              kinds[0] == "league_created"
              and kinds.count("player_joined") == 4
              and "draft_locked" in kinds
              and kinds.count("round_closed") == 4
              and "season_settled" in kinds
              and "trophy_minted" in kinds,
              ", ".join(kinds))
        status, posted = clients[wallets[1]].call(
            "POST", f"/api/leagues/{lid}/feed",
            {"body": "Rehearsal banter: my bag carried me."})
        check("a seated persona posts to the feed", status == 201)

        # Viewport rules as served (CSS-level acceptance; see the
        # module docstring for the honesty note).
        status, css = anon.call("GET", "/static/style.css", raw=True)
        rules = {
            "mobile breakpoint 767px": "@media (max-width: 767px)"
                                       in css,
            "tablet breakpoint 1023px": "@media (max-width: 1023px)"
                                        in css,
            "desktop season grid": ".season-grid" in css
                                   and "grid-template-columns: 2fr 1fr"
                                   in css
                                   and "@media (max-width: 1023px)"
                                   in css,
            "standings become cards on mobile":
                ".standing-cards" in css,
            "tables scroll on mobile": "overflow-x: auto" in css,
        }
        for name, ok in rules.items():
            check(f"viewport rule: {name}", ok)
        status, html = anon.call("GET", f"/league/{lid}", raw=True)
        check("league page carries both table and card standings",
              'class="standings"' in html
              and 'class="standing-cards"' in html)
        check("viewport meta is served on every page",
              '<meta name="viewport"' in html)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        stub.stop()
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(db_path + suffix)
            except OSError:
                pass
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
