"""Tests: Lane-2 audit fixes, proven with the audit's own attack
shapes (audit_lane2_web_auth.md, F1/F3/F4/F5/F6) against the real
HTTP handler — crafted test JWKS for Privy tokens, real Ed25519
keypairs for wallets.

  F1  a client-reported wallet must never bind; a signed bind
      must; rebind/replay/garbage-proof attempts must fail.
  F3  a burst of junk sign-ins must hit 429s.
  F4  the session cookie must carry Secure (unless FB_DEV_HTTP=1).
  F5  a cross-Origin state-changing POST must be rejected.
  F6  bad numeric params are clean 400s; upstream pricing errors
      are generic 502s with no exception text.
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
from pathlib import Path

os.environ.setdefault("SESSION_SECRET", "test-secret-for-unit-tests")

from app import auth, claims, leagues
from app import server as server_mod
from app.server import Handler
from tests.ed25519_testutil import Ed25519Keypair
from tests.test_privy_auth import APP_ID, KID, Keypair, b64u, good_claims

VICTIM = Ed25519Keypair(b"\x11" * 32)
ATTACKER = Ed25519Keypair(b"\x22" * 32)
CANARY = "CANARY-ORACLE-DETAIL-7734"


class HardeningTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self._env = dict(os.environ)
        os.environ["FB_DB_PATH"] = self.db_path
        # Crafted Privy JWKS + app id, the audit's harness shape.
        self.p256 = Keypair()
        x, y = self.p256.q
        jwks_path = tmp / "jwks.json"
        jwks_path.write_text(json.dumps({"keys": [{
            "kty": "EC", "crv": "P-256", "kid": KID, "use": "sig",
            "alg": "ES256",
            "x": b64u(x.to_bytes(32, "big")),
            "y": b64u(y.to_bytes(32, "big")),
        }]}))
        os.environ["PRIVY_JWKS_PATH"] = str(jwks_path)
        os.environ["PRIVY_APP_ID"] = APP_ID
        server_mod._JWKS = None
        server_mod.AUTH_ATTEMPT_LIMITER.reset()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        server_mod._JWKS = None
        os.environ.clear()
        os.environ.update(self._env)
        self.tmp.cleanup()
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self.db_path + suffix)
            except OSError:
                pass

    # -- HTTP helpers -------------------------------------------------
    def call(self, method, path, payload=None, cookie=None,
             headers=None):
        data = json.dumps(payload).encode() if payload is not None \
            else None
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=data,
            method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if cookie:
            req.add_header("Cookie", cookie)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, self._body(resp.read().decode()), \
                    resp.headers
        except urllib.error.HTTPError as e:
            return e.code, self._body(e.read().decode()), e.headers

    @staticmethod
    def _body(text):
        try:
            return json.loads(text or "{}")
        except Exception:
            return text

    @staticmethod
    def _cookie(headers):
        raw = headers.get("Set-Cookie") or ""
        return raw.split(";")[0]  # fb_session=<value>

    def sign_in(self, sub, extra=None):
        token = self.p256.sign_token(good_claims(sub=sub))
        payload = {"token": token}
        payload.update(extra or {})
        status, body, headers = self.call(
            "POST", "/api/auth/session", payload)
        self.assertEqual(status, 200, body)
        return body, self._cookie(headers)

    def http_bind(self, cookie, kp):
        status, body, _ = self.call(
            "POST", "/api/auth/bind/nonce", {"wallet": kp.address},
            cookie=cookie)
        self.assertEqual(status, 200, body)
        sig = kp.sign(body["message"].encode("utf-8"))
        return self.call("POST", "/api/auth/bind", {
            "wallet": kp.address, "nonce": body["nonce"],
            "signature": base64.b64encode(sig).decode(),
        }, cookie=cookie)


class TestF1WalletBinding(HardeningTestCase):
    def test_reported_wallet_never_binds(self):
        # The audit's attack, verbatim shape: the attacker signs
        # in with their OWN token but reports the victim's wallet.
        claim = claims.create_claim("lg-f1", VICTIM.address, 1,
                                    54_000_000, "USDC",
                                    now=1_800_000_000)
        _body, cookie = self.sign_in(
            "did:privy:attacker", {"wallet": VICTIM.address})
        status, me, _ = self.call("GET", "/api/me", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIsNone(me["user"]["wallet"])
        # The victim's claim stays shut (wallet-less session).
        status, _b, _h = self.call(
            "GET", f"/api/claims/{claim['id']}", cookie=cookie)
        self.assertEqual(status, 401)

    def test_signed_bind_end_to_end(self):
        mine = claims.create_claim("lg-f1", VICTIM.address, 1,
                                   54_000_000, "USDC",
                                   now=1_800_000_000)
        theirs = claims.create_claim("lg-f1", ATTACKER.address, 2,
                                     27_000_000, "USDC",
                                     now=1_800_000_000)
        _body, cookie = self.sign_in("did:privy:victim")
        status, body, headers = self.http_bind(cookie, VICTIM)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["user"]["wallet"], VICTIM.address)
        cookie = self._cookie(headers)
        status, body, _ = self.call(
            "GET", f"/api/claims/{mine['id']}", cookie=cookie)
        self.assertEqual(status, 200, body)
        self.assertIn("message", body)
        # Someone else's prize is still forbidden after binding.
        status, _b, _h = self.call(
            "GET", f"/api/claims/{theirs['id']}", cookie=cookie)
        self.assertEqual(status, 403)

    def test_rebind_without_proof_and_replay_fail(self):
        _body, cookie = self.sign_in("did:privy:victim")
        status, body, headers = self.http_bind(cookie, VICTIM)
        self.assertEqual(status, 200, body)
        cookie = self._cookie(headers)
        # (a) A fresh login merely REPORTING a new wallet changes
        # nothing.
        _b, cookie2 = self.sign_in(
            "did:privy:victim", {"wallet": ATTACKER.address})
        status, me, _ = self.call("GET", "/api/me", cookie=cookie2)
        self.assertEqual(me["user"]["wallet"], VICTIM.address)
        # (b) A bind attempt for the new wallet with a garbage
        # signature is refused and burns its nonce…
        status, nbody, _ = self.call(
            "POST", "/api/auth/bind/nonce",
            {"wallet": ATTACKER.address}, cookie=cookie)
        self.assertEqual(status, 200, nbody)
        status, body, _ = self.call("POST", "/api/auth/bind", {
            "wallet": ATTACKER.address, "nonce": nbody["nonce"],
            "signature": base64.b64encode(b"\x00" * 64).decode(),
        }, cookie=cookie)
        self.assertEqual(status, 400, body)
        # …so even the CORRECT signature cannot replay that nonce.
        good_sig = ATTACKER.sign(nbody["message"].encode("utf-8"))
        status, body, _ = self.call("POST", "/api/auth/bind", {
            "wallet": ATTACKER.address, "nonce": nbody["nonce"],
            "signature": base64.b64encode(good_sig).decode(),
        }, cookie=cookie)
        self.assertEqual(status, 400, body)
        status, me, _ = self.call("GET", "/api/me", cookie=cookie)
        self.assertEqual(me["user"]["wallet"], VICTIM.address)
        # (c) A legitimate rebind — fresh nonce, the NEW wallet's
        # own signature — succeeds, proving rebinding is gated by
        # proof, not forbidden outright.
        status, body, headers = self.http_bind(cookie, ATTACKER)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["user"]["wallet"], ATTACKER.address)

    def test_impersonated_join_sabotage_fails(self):
        # The audit's second F1 shape: burn the victim's one seat
        # in a free league by joining "as" them.
        league = leagues.create_league(
            creator_wallet=VICTIM.address, name="Free League",
            entry_amount=0, entry_asset="NONE", max_players=4)
        _b, acookie = self.sign_in(
            "did:privy:attacker", {"wallet": VICTIM.address})
        # Wallet-less, the join is refused outright…
        status, body, _ = self.call(
            "POST", f"/api/leagues/{league['id']}/join", {},
            cookie=acookie)
        self.assertEqual(status, 401, body)
        # …and after binding their OWN wallet, the attacker's
        # seat is recorded under the attacker's address only.
        status, _b, headers = self.http_bind(acookie, ATTACKER)
        self.assertEqual(status, 200)
        acookie = self._cookie(headers)
        status, body, _ = self.call(
            "POST", f"/api/leagues/{league['id']}/join", {},
            cookie=acookie)
        self.assertEqual(status, 200, body)
        wallets = [p["wallet"]
                   for p in leagues.list_players(league["id"])]
        self.assertIn(ATTACKER.address, wallets)
        self.assertNotIn(VICTIM.address, wallets)
        # The victim's own seat is still there for them.
        _b, vcookie = self.sign_in("did:privy:victim")
        status, _b, headers = self.http_bind(vcookie, VICTIM)
        self.assertEqual(status, 200)
        vcookie = self._cookie(headers)
        status, body, _ = self.call(
            "POST", f"/api/leagues/{league['id']}/join", {},
            cookie=vcookie)
        self.assertEqual(status, 200, body)


class TestF3RateLimit(HardeningTestCase):
    def test_burst_hits_429(self):
        server_mod.AUTH_ATTEMPT_LIMITER.reset()
        statuses = []
        for _ in range(35):
            status, _b, _h = self.call(
                "POST", "/api/auth/session", {"token": "junk.junk.junk"})
            statuses.append(status)
        self.assertTrue(all(s == 401 for s in statuses[:30]),
                        statuses)
        self.assertTrue(all(s == 429 for s in statuses[30:]),
                        statuses)


class TestF4SecureCookie(HardeningTestCase):
    def test_cookie_secure_by_default(self):
        token = self.p256.sign_token(good_claims(sub="did:privy:u1"))
        _s, _b, headers = self.call(
            "POST", "/api/auth/session", {"token": token})
        self.assertIn("; Secure", headers.get("Set-Cookie") or "")

    def test_cookie_plain_http_opt_out(self):
        os.environ["FB_DEV_HTTP"] = "1"
        token = self.p256.sign_token(good_claims(sub="did:privy:u1"))
        _s, _b, headers = self.call(
            "POST", "/api/auth/session", {"token": token})
        self.assertNotIn("Secure", headers.get("Set-Cookie") or "")


class TestF5Csrf(HardeningTestCase):
    def test_cross_origin_post_rejected(self):
        _body, cookie = self.sign_in("did:privy:creator")
        status, _b, headers = self.http_bind(cookie, VICTIM)
        self.assertEqual(status, 200)
        cookie = self._cookie(headers)
        payload = {"name": "CSRF League", "entry_asset": "USDC",
                   "entry_amount": "10", "max_players": 4}
        status, body, _ = self.call(
            "POST", "/api/leagues", payload, cookie=cookie,
            headers={"Origin": "https://evil.example"})
        self.assertEqual(status, 403, body)
        self.assertEqual(leagues.list_leagues(), [])
        # Same-origin and header-less posts still work.
        status, body, _ = self.call(
            "POST", "/api/leagues", payload, cookie=cookie,
            headers={"Origin": f"http://127.0.0.1:{self.port}"})
        self.assertEqual(status, 201, body)
        status, body, _ = self.call(
            "POST", "/api/leagues", dict(payload, name="Second"),
            cookie=cookie)
        self.assertEqual(status, 201, body)


class TestF6ErrorHandling(HardeningTestCase):
    def test_bad_limit_is_clean_400(self):
        league = leagues.create_league(
            creator_wallet=VICTIM.address, name="Catalog League",
            entry_amount=0, entry_asset="NONE", max_players=4)
        status, body, _ = self.call(
            "GET", f"/api/leagues/{league['id']}/catalog?limit=abc")
        self.assertEqual(status, 400, body)
        self.assertIn("limit", body["error"])
        status, body, _ = self.call(
            "GET", f"/api/leagues/{league['id']}/catalog?limit=5")
        self.assertEqual(status, 200, body)

    def test_pricing_failure_is_generic_502(self):
        _body, cookie = self.sign_in("did:privy:creator")
        status, _b, headers = self.http_bind(cookie, VICTIM)
        self.assertEqual(status, 200)
        cookie = self._cookie(headers)
        original = server_mod.sol_price_usd

        def boom():
            raise RuntimeError(CANARY)

        server_mod.sol_price_usd = boom
        try:
            status, body, _ = self.call(
                "POST", "/api/leagues",
                {"name": "SOL League", "entry_asset": "SOL",
                 "entry_amount": "2", "max_players": 4},
                cookie=cookie)
        finally:
            server_mod.sol_price_usd = original
        self.assertEqual(status, 502, body)
        self.assertNotIn(CANARY, json.dumps(body))
        self.assertIn("could not price SOL entry", body["error"])


if __name__ == "__main__":
    unittest.main()
