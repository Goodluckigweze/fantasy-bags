"""Tests: Directive 7 claim records + state machine (spec §3.5).

Exactly-once is the property under test: a double request, a
replayed signature and concurrent requests must all resolve to a
single CLAIMABLE -> CLAIM_REQUESTED transition, and the ledger
barrier must refuse a second PAYOUT row.

The Ed25519 vector below is REAL: generated with @noble/curves
(the sidecar's crypto stack) over the exact canonical claim
message for claim id 1 in league lg-test01 — so the pure-Python
verifier in app.claims is checked against production-grade
signatures, not a mock.
"""
import os
import sqlite3
import tempfile
import threading
import unittest

from app import claims, ledger

WALLET = "4pz84KGwid1ehVtPyeBZZDMyrArVEfM9YPmpJFob2F2r"
SIG = bytes.fromhex(
    "79cb250b741df5c9bb2ea41611f4a4583fc35c3268f3f1feb2f8ba462b24cc1d"
    "38fb115a4763a65b0c2a5cf8da30df57b2512ab35ca20d64973b258cda33ff08"
)
NOW = 1_800_000_000


def always_ok(wallet, message, signature):
    return True


class ClaimTestCase(unittest.TestCase):
    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)

    def tearDown(self):
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self.db_path + suffix)
            except OSError:
                pass

    def make_claim(self, league="lg-test01", wallet=WALLET, amount=54_000_000,
                   now=NOW):
        return claims.create_claim(league, wallet, 1, amount, "USDC",
                                   db_path=self.db_path, now=now)


class TestEd25519Vector(unittest.TestCase):
    def test_real_signature_verifies(self):
        claim = {"league_id": "lg-test01", "id": 1, "wallet": WALLET,
                 "amount": 54_000_000, "asset": "USDC"}
        message = claims.canonical_claim_message(claim).encode()
        self.assertTrue(claims.verify_ed25519(WALLET, message, SIG))

    def test_tampered_message_rejected(self):
        self.assertFalse(claims.verify_ed25519(
            WALLET, b"Fantasy Bags prize claim\namount: 999", SIG))

    def test_wrong_wallet_rejected(self):
        claim = {"league_id": "lg-test01", "id": 1, "wallet": WALLET,
                 "amount": 54_000_000, "asset": "USDC"}
        message = claims.canonical_claim_message(claim).encode()
        other = "8Ro85C3RXzdZswNUVWA3QTY7LNWmLnJLMw498n3fgter"
        self.assertFalse(claims.verify_ed25519(other, message, SIG))


class TestClaimLifecycle(ClaimTestCase):
    def test_create_claim_window(self):
        claim = self.make_claim()
        self.assertEqual(claim["state"], "CLAIMABLE")
        self.assertEqual(claim["claimable_at"], NOW)
        self.assertEqual(claim["expires_at"], NOW + 30 * 24 * 3600)

    def test_one_claim_row_per_prize(self):
        self.make_claim()
        with self.assertRaises(sqlite3.IntegrityError):
            self.make_claim()

    def test_request_with_real_signature(self):
        claim = self.make_claim()
        self.assertEqual(claim["id"], 1)  # the signed vector's claim id
        updated, transitioned = claims.request_claim(
            1, WALLET, SIG, db_path=self.db_path, now=NOW + 60)
        self.assertTrue(transitioned)
        self.assertEqual(updated["state"], "CLAIM_REQUESTED")
        self.assertTrue(updated["claim_sig"])

    def test_bad_signature_leaves_claimable(self):
        claim = self.make_claim()
        bad = bytearray(SIG)
        bad[3] ^= 1
        with self.assertRaises(claims.ClaimError):
            claims.request_claim(claim["id"], WALLET, bytes(bad),
                                 db_path=self.db_path, now=NOW + 60)
        self.assertEqual(
            claims.get_claim(claim["id"], db_path=self.db_path)["state"],
            "CLAIMABLE")

    def test_wrong_wallet_rejected(self):
        claim = self.make_claim()
        with self.assertRaises(claims.ClaimError):
            claims.request_claim(claim["id"], "someoneelse", SIG,
                                 verifier=always_ok, db_path=self.db_path,
                                 now=NOW + 60)

    def test_double_request_is_answered_not_repeated(self):
        claim = self.make_claim()
        _, first = claims.request_claim(claim["id"], WALLET, b"x",
                                        verifier=always_ok,
                                        db_path=self.db_path, now=NOW + 60)
        again, second = claims.request_claim(claim["id"], WALLET, b"x",
                                             verifier=always_ok,
                                             db_path=self.db_path, now=NOW + 61)
        self.assertTrue(first)
        self.assertFalse(second)
        self.assertEqual(again["state"], "CLAIM_REQUESTED")

    def test_replayed_signature_after_full_claim(self):
        claim = self.make_claim()
        claims.request_claim(claim["id"], WALLET, b"x", verifier=always_ok,
                             db_path=self.db_path, now=NOW + 60)
        claims.mark_sent(claim["id"], "payouttx", db_path=self.db_path)
        claims.mark_confirmed(claim["id"], db_path=self.db_path)
        again, transitioned = claims.request_claim(
            claim["id"], WALLET, b"x", verifier=always_ok,
            db_path=self.db_path, now=NOW + 62)
        self.assertFalse(transitioned)
        self.assertEqual(again["state"], "CONFIRMED")
        self.assertEqual(again["payout_tx_sig"], "payouttx")
        payouts = [r for r in ledger.list_rows("lg-test01",
                                               db_path=self.db_path)
                   if r["kind"] == "PAYOUT"]
        self.assertEqual(len(payouts), 1)

    def test_concurrent_requests_transition_once(self):
        claim = self.make_claim()
        results = []

        def worker():
            try:
                _, transitioned = claims.request_claim(
                    claim["id"], WALLET, b"x", verifier=always_ok,
                    db_path=self.db_path, now=NOW + 60)
                results.append(transitioned)
            except Exception as e:  # sqlite lock contention is not a pass
                results.append(f"error: {e}")

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(results.count(True), 1, results)
        self.assertEqual(
            claims.get_claim(claim["id"], db_path=self.db_path)["state"],
            "CLAIM_REQUESTED")

    def test_mark_sent_writes_one_payout_row(self):
        claim = self.make_claim()
        claims.request_claim(claim["id"], WALLET, b"x", verifier=always_ok,
                             db_path=self.db_path, now=NOW + 60)
        out = claims.mark_sent(claim["id"], "txsig9", db_path=self.db_path)
        self.assertEqual(out["state"], "SENT")
        rows = ledger.list_rows("lg-test01", db_path=self.db_path)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "PAYOUT")
        self.assertEqual(rows[0]["state"], "SENT")
        with self.assertRaises(claims.ClaimError):
            claims.mark_sent(claim["id"], "txsig10", db_path=self.db_path)

    def test_expired_window_rejects_request(self):
        claim = self.make_claim(now=NOW)
        with self.assertRaises(claims.ClaimError):
            claims.request_claim(claim["id"], WALLET, b"x",
                                 verifier=always_ok, db_path=self.db_path,
                                 now=NOW + 31 * 24 * 3600)


class TestClaimExpiry(ClaimTestCase):
    def test_expiry_flips_and_discloses(self):
        claim = self.make_claim(now=NOW)
        expired = claims.expire_claims(db_path=self.db_path,
                                       now=NOW + 31 * 24 * 3600)
        self.assertEqual([c["id"] for c in expired], [claim["id"]])
        self.assertEqual(
            claims.get_claim(claim["id"], db_path=self.db_path)["state"],
            "EXPIRED")
        rows = ledger.list_rows("lg-test01", db_path=self.db_path)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "UNCLAIMED")
        self.assertIsNone(rows[0]["tx_sig"])
        acct = ledger.pot_accounting("lg-test01", db_path=self.db_path)
        self.assertEqual(acct["unclaimed"], 54_000_000)

    def test_expiry_is_idempotent_and_skips_live_claims(self):
        later = NOW + 31 * 24 * 3600
        live = self.make_claim(league="lg-live", now=later)
        self.make_claim(league="lg-dead", now=NOW)
        claims.expire_claims(db_path=self.db_path, now=later + 3600)
        again = claims.expire_claims(db_path=self.db_path, now=later + 7200)
        self.assertEqual(again, [])
        rows = ledger.list_rows("lg-dead", db_path=self.db_path)
        self.assertEqual(len([r for r in rows if r["kind"] == "UNCLAIMED"]), 1)
        self.assertEqual(
            claims.get_claim(live["id"], db_path=self.db_path)["state"],
            "CLAIMABLE")

    def test_unexpired_claim_survives(self):
        claim = self.make_claim(now=NOW)
        expired = claims.expire_claims(db_path=self.db_path, now=NOW + 3600)
        self.assertEqual(expired, [])
        self.assertEqual(
            claims.get_claim(claim["id"], db_path=self.db_path)["state"],
            "CLAIMABLE")


if __name__ == "__main__":
    unittest.main()
