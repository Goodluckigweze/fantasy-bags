"""Fantasy Bags — Privy auth, backend side (spec §7.1, §8.1).

Players sign in with Privy (email / Google); Privy issues an access
token (a JWT signed ES256 by the app's key) and provisions an
embedded Solana wallet. This module verifies those tokens
server-side against the app's JWKS — signature, expiry, issuer
("privy.io") and audience (our app ID) — and turns a verified token
into our own HMAC-signed session cookie. Identity is the Privy user
(`users.privy_user_id`), keyed to their embedded wallet address.

Stdlib only: Python has no ECDSA in the standard library, so P-256
verification is implemented with plain modular arithmetic below
(verification only — we never sign with these keys).

Provenance note: the access token proves WHO the user is; it does
not carry the embedded wallet address. The client reports the
wallet address from the signed-in Privy user's linked accounts at
session creation and we store it (§8.1 `users.wallet`). Cross-check
against Privy's API (identity token / app secret) is deployment
work — api.privy.io is unreachable from this VM (see SPIKE_DAY1).
"""
import base64
import hashlib
import hmac
import json
import os
import time

from . import db as dbmod

# --- NIST P-256 (secp256r1) domain parameters -------------------------------
_P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
_A = _P - 3
_B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
_GX = 0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296
_GY = 0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5
_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
_G = (_GX, _GY)


def _inv(x, m):
    return pow(x % m, -1, m)


def _point_add(p, q):
    if p is None:
        return q
    if q is None:
        return p
    x1, y1 = p
    x2, y2 = q
    if x1 == x2 and (y1 + y2) % _P == 0:
        return None
    if p == q:
        lam = (3 * x1 * x1 + _A) * _inv(2 * y1, _P) % _P
    else:
        lam = (y2 - y1) * _inv(x2 - x1, _P) % _P
    x3 = (lam * lam - x1 - x2) % _P
    y3 = (lam * (x1 - x3) - y1) % _P
    return (x3, y3)


def _point_mul(k, point):
    result = None
    addend = point
    while k:
        if k & 1:
            result = _point_add(result, addend)
        addend = _point_add(addend, addend)
        k >>= 1
    return result


def _ecdsa_verify(pub_point, msg_hash_bytes, r, s):
    if not (1 <= r < _N and 1 <= s < _N):
        return False
    z = int.from_bytes(msg_hash_bytes, "big")
    w = _inv(s, _N)
    u1 = (z * w) % _N
    u2 = (r * w) % _N
    point = _point_add(_point_mul(u1, _G), _point_mul(u2, pub_point))
    if point is None:
        return False
    return point[0] % _N == r


# --- JWT plumbing -------------------------------------------------------------

class AuthError(Exception):
    pass


def _b64url_decode(segment):
    pad = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + pad)


def _b64url_encode(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def load_jwks(path):
    """Load a JWKS document -> {kid: (x, y)} for EC P-256 keys."""
    with open(path, "r", encoding="utf-8") as f:
        doc = json.load(f)
    keys = {}
    for jwk in doc.get("keys", []):
        if jwk.get("kty") != "EC" or jwk.get("crv") != "P-256":
            continue
        x = int.from_bytes(_b64url_decode(jwk["x"]), "big")
        y = int.from_bytes(_b64url_decode(jwk["y"]), "big")
        keys[jwk["kid"]] = (x, y)
    return keys


def verify_privy_token(token, jwks, app_id, now=None, leeway=0):
    """Verify a Privy access token. Returns the claims dict.

    Raises AuthError with a precise reason on any failure.
    """
    now = int(time.time()) if now is None else int(now)
    parts = token.split(".")
    if len(parts) != 3:
        raise AuthError("token is not a JWT")
    header_b, payload_b, sig_b = parts
    try:
        header = json.loads(_b64url_decode(header_b))
        claims = json.loads(_b64url_decode(payload_b))
        signature = _b64url_decode(sig_b)
    except Exception as e:
        raise AuthError(f"token does not decode: {e}")
    if header.get("alg") != "ES256":
        raise AuthError(f"unexpected alg: {header.get('alg')!r}")
    kid = header.get("kid")
    if kid not in jwks:
        raise AuthError(f"unknown kid: {kid!r}")
    if len(signature) != 64:
        raise AuthError("ES256 signature must be 64 bytes (r||s)")
    r = int.from_bytes(signature[:32], "big")
    s = int.from_bytes(signature[32:], "big")
    signing_input = f"{header_b}.{payload_b}".encode("ascii")
    digest = hashlib.sha256(signing_input).digest()
    if not _ecdsa_verify(jwks[kid], digest, r, s):
        raise AuthError("signature verification failed")
    exp = claims.get("exp")
    if exp is None or now > int(exp) + leeway:
        raise AuthError("token expired")
    nbf = claims.get("nbf")
    if nbf is not None and now + leeway < int(nbf):
        raise AuthError("token not yet valid")
    if claims.get("iss") != "privy.io":
        raise AuthError(f"unexpected issuer: {claims.get('iss')!r}")
    aud = claims.get("aud")
    if isinstance(aud, list):
        ok = app_id in aud
    else:
        ok = aud == app_id
    if not ok:
        raise AuthError("audience does not match this app")
    if not claims.get("sub"):
        raise AuthError("token has no subject")
    return claims


# --- Users (§8.1) --------------------------------------------------------------

def default_display_name(wallet):
    if wallet and len(wallet) > 10:
        return f"{wallet[:4]}…{wallet[-4:]}"
    return "player"


def upsert_user(privy_user_id, wallet=None, db_path=None):
    """Insert the user on first sight; refresh the wallet if it changed."""
    conn = dbmod.connect(db_path)
    now = int(time.time())
    row = conn.execute(
        "SELECT privy_user_id, wallet, display_name, created_at FROM users"
        " WHERE privy_user_id=?",
        (privy_user_id,),
    ).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO users(privy_user_id, wallet, display_name, created_at)"
            " VALUES (?,?,?,?)",
            (privy_user_id, wallet, default_display_name(wallet), now),
        )
        conn.commit()
    elif wallet and row["wallet"] != wallet:
        conn.execute(
            "UPDATE users SET wallet=? WHERE privy_user_id=?",
            (wallet, privy_user_id),
        )
        conn.commit()
    row = conn.execute(
        "SELECT privy_user_id, wallet, display_name, created_at FROM users"
        " WHERE privy_user_id=?",
        (privy_user_id,),
    ).fetchone()
    return dict(row)


def get_user(privy_user_id, db_path=None):
    conn = dbmod.connect(db_path)
    row = conn.execute(
        "SELECT privy_user_id, wallet, display_name, created_at FROM users"
        " WHERE privy_user_id=?",
        (privy_user_id,),
    ).fetchone()
    return dict(row) if row else None


# --- Session cookie (HMAC-signed, spec §7.1) ------------------------------------

SESSION_TTL_SECONDS = 7 * 24 * 3600


def _session_secret():
    secret = os.environ.get("SESSION_SECRET", "")
    if not secret:
        raise AuthError("SESSION_SECRET env not set")
    return secret.encode("utf-8")


def make_session_cookie(privy_user_id, wallet, now=None):
    now = int(time.time()) if now is None else int(now)
    payload = {
        "sub": privy_user_id,
        "wallet": wallet,
        "iat": now,
        "exp": now + SESSION_TTL_SECONDS,
    }
    body = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode())
    sig = hmac.new(_session_secret(), body.encode("ascii"), hashlib.sha256).digest()
    return f"{body}.{_b64url_encode(sig)}"


def read_session_cookie(value, now=None):
    """Returns the session payload dict, or None if invalid/expired."""
    if not value or "." not in value:
        return None
    body, _, sig = value.partition(".")
    try:
        expected = hmac.new(
            _session_secret(), body.encode("ascii"), hashlib.sha256
        ).digest()
        if not hmac.compare_digest(_b64url_encode(expected), sig):
            return None
        payload = json.loads(_b64url_decode(body))
    except Exception:
        return None
    now = int(time.time()) if now is None else int(now)
    if int(payload.get("exp", 0)) < now:
        return None
    return payload
