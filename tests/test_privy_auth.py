"""Tests: Privy token verification against a locally crafted JWKS (§7.1).

A throwaway P-256 keypair is generated in pure Python; tokens are
signed with it and verified through app.auth.verify_privy_token —
the exact code path the server uses with the real Privy JWKS.
"""
import base64
import hashlib
import json
import os
import secrets
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("SESSION_SECRET", "test-secret-for-unit-tests")

from app import auth

APP_ID = "cm-test-app-id"
KID = "test-kid-1"


def b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


class Keypair:
    def __init__(self):
        self.d = secrets.randbelow(auth._N - 1) + 1
        self.q = auth._point_mul(self.d, auth._G)

    def jwks(self):
        x, y = self.q
        return {KID: (x, y)}

    def sign_token(self, claims, kid=KID, alg="ES256"):
        header = {"alg": alg, "typ": "JWT", "kid": kid}
        h = b64u(json.dumps(header, separators=(",", ":")).encode())
        p = b64u(json.dumps(claims, separators=(",", ":")).encode())
        signing_input = f"{h}.{p}".encode("ascii")
        z = int.from_bytes(hashlib.sha256(signing_input).digest(), "big")
        while True:
            k = secrets.randbelow(auth._N - 1) + 1
            r = auth._point_mul(k, auth._G)[0] % auth._N
            if r == 0:
                continue
            s = (pow(k, -1, auth._N) * (z + r * self.d)) % auth._N
            if s:
                break
        sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
        return f"{h}.{p}.{b64u(sig)}"


def good_claims(**overrides):
    now = int(time.time())
    claims = {
        "sub": "did:privy:testuser123",
        "iss": "privy.io",
        "aud": APP_ID,
        "iat": now,
        "exp": now + 3600,
    }
    claims.update(overrides)
    return claims


class TestVerifyPrivyToken(unittest.TestCase):
    def setUp(self):
        self.kp = Keypair()
        self.jwks = self.kp.jwks()

    def test_valid_token_verifies(self):
        token = self.kp.sign_token(good_claims())
        claims = auth.verify_privy_token(token, self.jwks, APP_ID)
        self.assertEqual(claims["sub"], "did:privy:testuser123")

    def test_expired_token_rejected(self):
        now = int(time.time())
        token = self.kp.sign_token(good_claims(exp=now - 10, iat=now - 7200))
        with self.assertRaises(auth.AuthError):
            auth.verify_privy_token(token, self.jwks, APP_ID)

    def test_wrong_audience_rejected(self):
        token = self.kp.sign_token(good_claims(aud="cm-someone-else"))
        with self.assertRaises(auth.AuthError):
            auth.verify_privy_token(token, self.jwks, APP_ID)

    def test_wrong_issuer_rejected(self):
        token = self.kp.sign_token(good_claims(iss="evil.example"))
        with self.assertRaises(auth.AuthError):
            auth.verify_privy_token(token, self.jwks, APP_ID)

    def test_unknown_kid_rejected(self):
        token = self.kp.sign_token(good_claims(), kid="nope")
        with self.assertRaises(auth.AuthError):
            auth.verify_privy_token(token, self.jwks, APP_ID)

    def test_tampered_payload_rejected(self):
        token = self.kp.sign_token(good_claims())
        h, _p, s = token.split(".")
        evil = b64u(json.dumps(good_claims(sub="did:privy:attacker")).encode())
        with self.assertRaises(auth.AuthError):
            auth.verify_privy_token(f"{h}.{evil}.{s}", self.jwks, APP_ID)

    def test_wrong_key_rejected(self):
        other = Keypair()
        token = other.sign_token(good_claims())  # same kid, different key
        with self.assertRaises(auth.AuthError):
            auth.verify_privy_token(token, self.jwks, APP_ID)

    def test_jwks_file_loading(self):
        x, y = self.kp.q
        doc = {"keys": [{
            "kty": "EC", "crv": "P-256", "kid": KID, "use": "sig",
            "alg": "ES256",
            "x": b64u(x.to_bytes(32, "big")), "y": b64u(y.to_bytes(32, "big")),
        }]}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "jwks.json"
            path.write_text(json.dumps(doc))
            loaded = auth.load_jwks(str(path))
        self.assertEqual(loaded, self.jwks)
        token = self.kp.sign_token(good_claims())
        claims = auth.verify_privy_token(token, loaded, APP_ID)
        self.assertEqual(claims["aud"], APP_ID)


class TestUsersAndSession(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_upsert_user_starts_unbound(self):
        # Audit F1: creating a user never binds a wallet — there
        # is no client report in this API at all any more.
        user = auth.upsert_user("did:privy:abc", db_path=self.db)
        self.assertIsNone(user["wallet"])
        self.assertEqual(user["display_name"], "player")
        again = auth.upsert_user("did:privy:abc", db_path=self.db)
        self.assertEqual(again["created_at"], user["created_at"])
        self.assertIsNone(again["wallet"])

    def test_bind_wallet_with_real_signature(self):
        from tests.ed25519_testutil import Ed25519Keypair

        kp = Ed25519Keypair(b"\x01" * 32)
        auth.upsert_user("did:privy:abc", db_path=self.db)
        issued = auth.issue_bind_nonce(
            "did:privy:abc", kp.address, db_path=self.db)
        sig = kp.sign(issued["message"].encode("utf-8"))
        user = auth.bind_wallet(
            "did:privy:abc", kp.address, issued["nonce"], sig,
            db_path=self.db)
        self.assertEqual(user["wallet"], kp.address)
        self.assertEqual(user["display_name"],
                         auth.default_display_name(kp.address))
        # A later login (upsert) must not disturb the binding.
        again = auth.upsert_user("did:privy:abc", db_path=self.db)
        self.assertEqual(again["wallet"], kp.address)

    def test_bind_rejects_garbage_signature_and_burns_nonce(self):
        from tests.ed25519_testutil import Ed25519Keypair

        kp = Ed25519Keypair(b"\x02" * 32)
        auth.upsert_user("did:privy:abc", db_path=self.db)
        issued = auth.issue_bind_nonce(
            "did:privy:abc", kp.address, db_path=self.db)
        with self.assertRaises(auth.AuthError):
            auth.bind_wallet("did:privy:abc", kp.address,
                             issued["nonce"], b"\x00" * 64,
                             db_path=self.db)
        # The failed attempt consumed the nonce: even the correct
        # signature cannot replay it now.
        sig = kp.sign(issued["message"].encode("utf-8"))
        with self.assertRaises(auth.AuthError):
            auth.bind_wallet("did:privy:abc", kp.address,
                             issued["nonce"], sig, db_path=self.db)
        self.assertIsNone(
            auth.get_user("did:privy:abc", db_path=self.db)["wallet"])

    def test_bind_rejects_other_users_nonce_and_wrong_wallet(self):
        from tests.ed25519_testutil import Ed25519Keypair

        kp = Ed25519Keypair(b"\x03" * 32)
        other = Ed25519Keypair(b"\x04" * 32)
        auth.upsert_user("did:privy:abc", db_path=self.db)
        auth.upsert_user("did:privy:mallory", db_path=self.db)
        issued = auth.issue_bind_nonce(
            "did:privy:abc", kp.address, db_path=self.db)
        sig = kp.sign(issued["message"].encode("utf-8"))
        # Mallory cannot spend abc's nonce…
        with self.assertRaises(auth.AuthError):
            auth.bind_wallet("did:privy:mallory", kp.address,
                             issued["nonce"], sig, db_path=self.db)
        # …and the nonce is not usable for a different wallet,
        # even signed by that wallet (the message names kp's).
        issued2 = auth.issue_bind_nonce(
            "did:privy:abc", kp.address, db_path=self.db)
        sig2 = other.sign(auth.canonical_bind_message(
            "did:privy:abc", other.address, issued2["nonce"]
        ).encode("utf-8"))
        with self.assertRaises(auth.AuthError):
            auth.bind_wallet("did:privy:abc", other.address,
                             issued2["nonce"], sig2, db_path=self.db)

    def test_bind_rejects_expired_nonce(self):
        from tests.ed25519_testutil import Ed25519Keypair

        kp = Ed25519Keypair(b"\x05" * 32)
        auth.upsert_user("did:privy:abc", db_path=self.db)
        t0 = 1_800_000_000
        issued = auth.issue_bind_nonce(
            "did:privy:abc", kp.address, db_path=self.db, now=t0)
        sig = kp.sign(issued["message"].encode("utf-8"))
        with self.assertRaises(auth.AuthError):
            auth.bind_wallet("did:privy:abc", kp.address,
                             issued["nonce"], sig, db_path=self.db,
                             now=t0 + auth.BIND_NONCE_TTL_SECONDS + 1)

    def test_session_cookie_roundtrip_and_tamper(self):
        cookie = auth.make_session_cookie("did:privy:abc", "Wallet111")
        payload = auth.read_session_cookie(cookie)
        self.assertEqual(payload["sub"], "did:privy:abc")
        self.assertEqual(payload["wallet"], "Wallet111")
        body, _, sig = cookie.partition(".")
        self.assertIsNone(auth.read_session_cookie(f"{body}.AAAA{sig[4:]}"))
        self.assertIsNone(auth.read_session_cookie("garbage"))
        self.assertIsNone(auth.read_session_cookie(None))


if __name__ == "__main__":
    unittest.main()
