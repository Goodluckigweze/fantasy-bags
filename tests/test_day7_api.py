"""Tests: Day-7 HTTP surface — duel creation + the transfer
window endpoints — against the real server handler on an
ephemeral port with a temp DB (the test_api.py pattern).

The swap test builds its league at module level (fixture season
to the transfer window), then drives the swap over HTTP as the
player. The incoming asset's boundary price row is pre-seeded so
the route's CoinGecko client is never invoked (no network in
tests); the module-level pricing path is covered in
tests/test_transfers.py.
"""
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

os.environ.setdefault("SESSION_SECRET", "test-secret-for-unit-tests")

from app import auth, db as dbmod, draft, leagues, lifecycle
from app import transfers
from app.server import Handler
from tests.test_lifecycle import (CAPTAINS, FALLERS, FLATS, GROWERS,
                                  PLAN, PLAYERS, T0, FixtureCG,
                                  FakeSidecar)

P1, P2, P3, P4 = PLAYERS
EXTRA = "cg:x00"


class Day7ApiTestCase(unittest.TestCase):
    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self._env = dict(os.environ)
        os.environ["FB_DB_PATH"] = self.db_path
        os.environ["DEMO_MODE"] = "1"
        os.environ["DEMO_ROUND_MINUTES"] = "1"
        os.environ["DEMO_PICK_SECONDS"] = "5"
        os.environ["DEMO_CAPTAIN_SECONDS"] = "30"
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()
        self.cookies = {}
        for i, w in enumerate(PLAYERS):
            sub = f"did:privy:day7-{i}"
            auth.upsert_user(sub)
            # Bind through the production nonce flow (audit F1).
            # The lifecycle fixture wallets are synthetic strings,
            # not real keys, so they cannot produce an Ed25519
            # signature; the verifier is injected for those —
            # exactly the seam claims.request_claim uses — while
            # the HTTP bind route itself never injects one and
            # always runs the real verifier (covered for real
            # keys in tests/test_auth_hardening.py).
            issued = auth.issue_bind_nonce(sub, w)
            auth.bind_wallet(sub, w, issued["nonce"], b"\x00" * 64,
                             verifier=lambda w_, m, s: True)
            self.cookies[w] = "fb_session=" + auth.make_session_cookie(
                sub, w)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        os.environ.clear()
        os.environ.update(self._env)
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self.db_path + suffix)
            except OSError:
                pass

    def call(self, method, path, payload=None, cookie=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=data,
            method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if cookie:
            req.add_header("Cookie", cookie)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = resp.read().decode("utf-8")
                return resp.status, body
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8")

    def _seed_catalogue(self, extra=False):
        conn = dbmod.connect(self.db_path)
        keys = GROWERS + FALLERS + FLATS + ([EXTRA] if extra else [])
        for i, key in enumerate(keys):
            cg_id = key.split(":", 1)[1]
            conn.execute(
                "INSERT INTO assets(asset_key, kind, cg_id, mint, symbol,"
                " name, image_url, liquidity_usd, priceable, updated_at)"
                " VALUES (?,?,?,?,?,?,NULL,NULL,1,?)",
                (key, "cg", cg_id, None, cg_id.upper(), f"Coin {cg_id}",
                 T0))
            conn.execute(
                "INSERT INTO catalog_prices(asset_key, price_usd,"
                " change_24h_pct, market_cap_usd, fetched_at)"
                " VALUES (?,?,?,?,?)",
                (key, 100.0, 0.0, (100 - i) * 1_000_000.0, T0))
        conn.commit()


class TestDuelApi(Day7ApiTestCase):
    def test_create_duel_and_pages(self):
        status, body = self.call(
            "POST", "/api/duels",
            {"stake_amount": 5, "stake_asset": "USDC",
             "duration_days": 3}, cookie=self.cookies[P1])
        self.assertEqual(status, 201)
        duel = json.loads(body)["duel"]
        self.assertEqual(duel["kind"], "duel")
        self.assertEqual(duel["duel"]["duration_days"], 3)
        self.assertEqual(duel["entry_amount"], 5_000_000)
        # Below the $1 floor -> 400.
        status, _ = self.call(
            "POST", "/api/duels",
            {"stake_amount": "0.50", "stake_asset": "USDC"},
            cookie=self.cookies[P1])
        self.assertEqual(status, 400)
        # Signed out -> 401.
        status, _ = self.call(
            "POST", "/api/duels", {"stake_amount": 5,
                                   "stake_asset": "USDC"})
        self.assertEqual(status, 401)
        # Pages render.
        status, body = self.call("GET", "/duels")
        self.assertEqual(status, 200)
        self.assertIn("Open challenges", body)
        self.assertIn("Data by Coingecko API", body)
        status, body = self.call("GET", "/duels/new")
        self.assertEqual(status, 200)
        status, body = self.call("GET", f"/league/{duel['id']}")
        self.assertEqual(status, 200)
        self.assertIn("Duel rules", body)
        self.assertIn("Draw rule", body)
        # Accept instructions for the second player.
        status, body = self.call(
            "POST", f"/api/duels/{duel['id']}/accept",
            {}, cookie=self.cookies[P2])
        self.assertEqual(status, 200)
        ins = json.loads(body)["instructions"]
        self.assertEqual(ins["amount_base"], 5_000_000)
        self.assertEqual(ins["memo"], f"FB:{duel['id']}")


class TestSwapApi(Day7ApiTestCase):
    def _league_at_window(self):
        self._seed_catalogue(extra=True)
        cg = FixtureCG()
        sidecar = FakeSidecar()
        league = leagues.create_league(P1, "API Window League",
                                       max_players=4,
                                       db_path=self.db_path, now=T0)
        lid = league["id"]
        for w in PLAYERS:
            leagues.join_free(lid, w, db_path=self.db_path, now=T0)
        draft.ensure_draft(lid, db_path=self.db_path, now=T0)
        plan = {w: list(keys) for w, keys in PLAN.items()}
        for _ in range(40):
            state = draft.draft_state(lid, db_path=self.db_path,
                                      now=T0, sidecar=sidecar)
            w = state["turn"]["wallet"]
            draft.make_pick(lid, w, plan[w].pop(0),
                            db_path=self.db_path, now=T0)
        for w in PLAYERS:
            draft.set_captain(lid, w, CAPTAINS[w],
                              db_path=self.db_path, now=T0,
                              sidecar=sidecar, cg_client=cg)
        for rn in (1, 2):
            lifecycle.close_round(lid, rn, cg, db_path=self.db_path,
                                  now=T0 + 60 * rn)
        # Pre-seed the incoming asset's boundary price (round-3
        # OPEN) so the HTTP route never needs the live CG client.
        conn = dbmod.connect(self.db_path)
        conn.execute(
            "INSERT INTO price_snapshots(league_id, phase, round_no,"
            " ts, asset_key, price_usd, source_step, raw_hash,"
            " disputed) VALUES (?,?,?,?,?,?,?,?,0)",
            (lid, "OPEN", 3, T0 + 120, EXTRA, 100.0,
             "ladder-1 market_chart/range", "testhash"))
        conn.commit()
        return lid

    def test_swap_over_http(self):
        lid = self._league_at_window()
        status, body = self.call(
            "GET", f"/api/leagues/{lid}/transfers",
            cookie=self.cookies[P1])
        self.assertEqual(status, 200)
        panel = json.loads(body)
        self.assertTrue(panel["open"])
        self.assertEqual(panel["my_swaps_remaining"], 2)
        # The league page carries the panel + badge.
        status, body = self.call("GET", f"/league/{lid}",
                                 cookie=self.cookies[P1])
        self.assertEqual(status, 200)
        self.assertIn("Transfer window", body)
        self.assertIn("Data by Coingecko API", body)
        # Make the swap as P1.
        status, body = self.call(
            "POST", f"/api/leagues/{lid}/swap",
            {"out_asset_key": GROWERS[5], "in_asset_key": EXTRA},
            cookie=self.cookies[P1])
        self.assertEqual(status, 200, body)
        swap = json.loads(body)["swap"]
        self.assertEqual(swap["in_asset_key"], EXTRA)
        self.assertEqual(swap["swaps_remaining"], 1)
        # Another player cannot swap P1's picks.
        status, _ = self.call(
            "POST", f"/api/leagues/{lid}/swap",
            {"out_asset_key": GROWERS[6], "in_asset_key": "cg:x00"},
            cookie=self.cookies[P2])
        self.assertEqual(status, 400)
        self.assertEqual(
            len(transfers.list_swaps(lid, db_path=self.db_path)), 1)


if __name__ == "__main__":
    unittest.main()
