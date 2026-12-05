"""Test utility: a pure-Python Ed25519 keypair that can SIGN.

The production code only verifies (app/claims.py) — signing
exists here so tests can drive the real flows (wallet binding,
prize claims) with genuine signatures instead of mocks. Built on
the claims module's own curve primitives, so anything signed
here verifies through the production verifier by construction.
"""
import hashlib

from app import claims
from app import solana_client


class Ed25519Keypair:
    def __init__(self, seed: bytes):
        if len(seed) != 32:
            raise ValueError("seed must be 32 bytes")
        self.seed = seed
        h = bytearray(hashlib.sha512(seed).digest())
        h[0] &= 248
        h[31] &= 127
        h[31] |= 64
        self._a = int.from_bytes(h[:32], "little")
        self._prefix = bytes(h[32:])
        self.public_bytes = claims._encode_point(
            claims._scalarmult(claims._B, self._a))
        self.address = solana_client.b58encode(self.public_bytes)

    def sign(self, message: bytes) -> bytes:
        r = int.from_bytes(
            hashlib.sha512(self._prefix + message).digest(),
            "little") % claims._L
        r_bytes = claims._encode_point(claims._scalarmult(claims._B, r))
        k = int.from_bytes(
            hashlib.sha512(
                r_bytes + self.public_bytes + message).digest(),
            "little") % claims._L
        s = (r + k * self._a) % claims._L
        return r_bytes + s.to_bytes(32, "little")
