"""Tests: Day-3 HTTP API — league create/join/verify + claim
request — against the real server handler on an ephemeral port,
with a temp DB. The chain is not touched: verify-entry is checked
for its honest "not found yet" answer, and payment recording is
covered at the module level in test_leagues.py.
"""
import base64
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

os.environ.setdefault("SESSION_SECRET", "test-secret-for-unit-tests")

from app import auth, claims
from app.server import Handler
from tests.ed25519_testutil import Ed25519Keypair

# A real Ed25519 keypair stands in for the player's embedded
# wallet, so the suite binds it through the production
# sign-to-bind flow and signs prize claims with it — no mocks,
# no shortcuts around the verifier.
KP = Ed25519Keypair(bytes(range(32)))
WALLET = KP.address


class ApiTestCase(unittest.TestCase):
    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self._old_db = os.environ.get("FB_DB_PATH")
        os.environ["FB_DB_PATH"] = self.db_path
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()
        # Bind the wallet the way production does (audit F1):
        # server-issued nonce + the wallet's own signature.
        auth.upsert_user("did:privy:api-user")
        issued = auth.issue_bind_nonce("did:privy:api-user", WALLET)
        auth.bind_wallet(
            "did:privy:api-user", WALLET, issued["nonce"],
            KP.sign(issued["message"].encode("utf-8")))
        self.cookie = "fb_session=" + auth.make_session_cookie(
            "did:privy:api-user", WALLET)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        if self._old_db is None:
            os.environ.pop("FB_DB_PATH", None)
        else:
            os.environ["FB_DB_PATH"] = self._old_db
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self.db_path + suffix)
            except OSError:
                pass

    def call(self, method, path, payload=None, cookie=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if cookie:
            req.add_header("Cookie", cookie)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, self._body(resp.read().decode())
        except urllib.error.HTTPError as e:
            return e.code, self._body(e.read().decode())

    @staticmethod
    def _body(text):
        try:
            return json.loads(text or "{}")
        except Exception:
            return text

    def create_usdc_league(self):
        status, body = self.call("POST", "/api/leagues", {
            "name": "API League", "entry_asset": "USDC",
            "entry_amount": "10", "max_players": 4,
        }, cookie=self.cookie)
        self.assertEqual(status, 201, body)
        return body["league"]


class TestLeagueApi(ApiTestCase):
    def test_create_requires_signin(self):
        status, _ = self.call("POST", "/api/leagues",
                              {"name": "X", "entry_asset": "USDC",
                               "entry_amount": "10"})
        self.assertEqual(status, 401)

    def test_create_and_fetch_pages(self):
        league = self.create_usdc_league()
        self.assertEqual(league["entry_amount"], 10_000_000)
        status, _ = self.call("GET", "/leagues", cookie=self.cookie)
        self.assertEqual(status, 200)
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/league/{league['id']}")
        with urllib.request.urlopen(req, timeout=10) as resp:
            page = resp.read().decode()
        self.assertIn("API League", page)
        self.assertIn("Data by Coingecko API", page)
        self.assertIn("Prizes are not sent automatically", page)
        self.assertIn("10% of the pot", page)

    def test_create_below_floor_rejected(self):
        status, body = self.call("POST", "/api/leagues", {
            "name": "Cheap", "entry_asset": "USDC", "entry_amount": "0.50",
        }, cookie=self.cookie)
        self.assertEqual(status, 400)
        self.assertIn("minimum is $1", body["error"])

    def test_join_paid_returns_instructions(self):
        league = self.create_usdc_league()
        status, body = self.call(
            "POST", f"/api/leagues/{league['id']}/join", {},
            cookie=self.cookie)
        self.assertEqual(status, 200, body)
        ins = body["instructions"]
        self.assertEqual(ins["memo"], f"FB:{league['id']}")
        self.assertEqual(ins["amount_base"], 10_000_000)

    def test_verify_entry_honest_when_unpaid(self):
        league = self.create_usdc_league()
        status, body = self.call(
            "POST", f"/api/leagues/{league['id']}/verify-entry", {},
            cookie=self.cookie)
        self.assertEqual(status, 404)
        self.assertIn("no verified payment", body["error"])

    def test_ledger_json(self):
        league = self.create_usdc_league()
        status, body = self.call(
            "GET", f"/api/leagues/{league['id']}/ledger", cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertEqual(body["accounting"]["balance"], 0)
        self.assertEqual(body["rows"], [])

    def test_standings_json_for_lobby_league(self):
        # Day 5 (§9.4): a league that has not locked has frozen
        # rounds = none and no live table — the payload is honest
        # about it and needs no CoinGecko call.
        league = self.create_usdc_league()
        status, body = self.call(
            "GET", f"/api/leagues/{league['id']}/standings",
            cookie=self.cookie)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["state"], "LOBBY")
        self.assertEqual(body["frozen_rounds"], [])
        self.assertIsNone(body["live"])
        self.assertEqual(body["cumulative"], {})


class TestClaimApi(ApiTestCase):
    def _signed_claim(self):
        claim = claims.create_claim("lg-test01", WALLET, 1, 54_000_000,
                                    "USDC", now=1_800_000_000)
        sig = KP.sign(
            claims.canonical_claim_message(claim).encode("utf-8"))
        return claim, sig

    def test_claim_request_with_real_signature(self):
        claim, sig = self._signed_claim()
        self.assertEqual(claim["id"], 1)
        status, body = self.call("POST", "/api/claims/1/request", {
            "signature": base64.b64encode(sig).decode(),
        }, cookie=self.cookie)
        self.assertEqual(status, 200, body)
        self.assertTrue(body["transitioned"])
        self.assertEqual(body["claim"]["state"], "CLAIM_REQUESTED")
        # Replay: answered with the existing state, no second move.
        status, body = self.call("POST", "/api/claims/1/request", {
            "signature": base64.b64encode(sig).decode(),
        }, cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertFalse(body["transitioned"])
        self.assertEqual(body["claim"]["state"], "CLAIM_REQUESTED")

    def test_claim_request_bad_signature(self):
        _claim, sig = self._signed_claim()
        bad = bytearray(sig)
        bad[0] ^= 1
        status, _ = self.call("POST", "/api/claims/1/request", {
            "signature": base64.b64encode(bytes(bad)).decode(),
        }, cookie=self.cookie)
        self.assertEqual(status, 400)


if __name__ == "__main__":
    unittest.main()
