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

    def test_upsert_user_defaults_display_name(self):
        user = auth.upsert_user(
            "did:privy:abc", "H7msdJHKBbTZtQobYaB7C4CDdMB5ucihUXwsoHsH6whB",
            db_path=self.db,
        )
        self.assertEqual(user["wallet"],
                         "H7msdJHKBbTZtQobYaB7C4CDdMB5ucihUXwsoHsH6whB")
        self.assertEqual(user["display_name"], "H7ms…6whB")
        again = auth.upsert_user("did:privy:abc", db_path=self.db)
        self.assertEqual(again["created_at"], user["created_at"])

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
