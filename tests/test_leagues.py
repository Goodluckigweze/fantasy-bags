"""Tests: league creation rules (Directive 8), joins, verified
entries (spec §3.1, §3.2). Chain access is faked where needed —
these tests pin the server-side rules, not the RPC.
"""
import os
import tempfile
import unittest

from app import leagues, ledger

CREATOR = "CreatorWa11et1111111111111111111111111111111"
SOL_PRICE = 200.0  # injected creation-time CoinGecko price


class LeagueTestCase(unittest.TestCase):
    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)

    def tearDown(self):
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self.db_path + suffix)
            except OSError:
                pass

    def paid_usdc(self, amount=10, **kw):
        return leagues.create_league(
            CREATOR, kw.pop("name", "Test League"), entry_amount=amount,
            entry_asset="USDC", db_path=self.db_path, **kw)


class TestCreateValidation(LeagueTestCase):
    def test_usdc_league_created_in_lobby(self):
        lg = self.paid_usdc(10)
        self.assertEqual(lg["state"], "LOBBY")
        self.assertEqual(lg["entry_amount"], 10_000_000)
        self.assertEqual(lg["entry_asset"], "USDC")
        self.assertTrue(lg["reference_key"])
        self.assertIsNone(lg["invite_code"])
        self.assertEqual(lg["rules_version"], "1.0")

    def test_usdc_floor_is_one_dollar(self):
        lg = self.paid_usdc(1)
        self.assertEqual(lg["entry_amount"], 1_000_000)
        with self.assertRaises(leagues.LeagueError):
            self.paid_usdc("0.99")

    def test_no_maximum(self):
        lg = self.paid_usdc(100_000)
        self.assertEqual(lg["entry_amount"], 100_000 * 1_000_000)

    def test_sol_floor_uses_creation_price(self):
        # 0.005 SOL at $200 = exactly $1.00 — allowed.
        lg = leagues.create_league(
            CREATOR, "SOL League", entry_amount="0.005", entry_asset="SOL",
            sol_price_usd=SOL_PRICE, db_path=self.db_path)
        self.assertEqual(lg["entry_amount"], 5_000_000)
        self.assertEqual(lg["entry_rate_usd"], SOL_PRICE)
        # 0.004 SOL = $0.80 — under the floor.
        with self.assertRaises(leagues.LeagueError):
            leagues.create_league(
                CREATOR, "SOL League", entry_amount="0.004",
                entry_asset="SOL", sol_price_usd=SOL_PRICE,
                db_path=self.db_path)

    def test_sol_league_requires_price(self):
        with self.assertRaises(leagues.LeagueError):
            leagues.create_league(
                CREATOR, "SOL League", entry_amount="0.01",
                entry_asset="SOL", db_path=self.db_path)

    def test_free_league(self):
        lg = leagues.create_league(CREATOR, "Free", db_path=self.db_path)
        self.assertEqual(lg["entry_asset"], "NONE")
        self.assertEqual(lg["entry_amount"], 0)
        with self.assertRaises(leagues.LeagueError):
            leagues.create_league(CREATOR, "Free", entry_amount=5,
                                   entry_asset="NONE", db_path=self.db_path)

    def test_player_bounds(self):
        with self.assertRaises(leagues.LeagueError):
            self.paid_usdc(10, max_players=3)
        with self.assertRaises(leagues.LeagueError):
            self.paid_usdc(10, max_players=13)
        self.assertEqual(self.paid_usdc(10, max_players=4)["max_players"], 4)
        self.assertEqual(self.paid_usdc(10, max_players=12)["max_players"], 12)

    def test_private_league_gets_invite_code(self):
        lg = self.paid_usdc(10, private=True)
        self.assertTrue(lg["invite_code"])


class TestFreeJoin(LeagueTestCase):
    def setUp(self):
        super().setUp()
        self.lg = leagues.create_league(
            CREATOR, "Free", max_players=4, db_path=self.db_path)

    def test_join_assigns_seats_in_order(self):
        for i in range(3):
            out = leagues.join_free(self.lg["id"], f"w{i}",
                                    db_path=self.db_path)
            self.assertEqual(out["seat"], i + 1)

    def test_double_join_rejected(self):
        leagues.join_free(self.lg["id"], "w0", db_path=self.db_path)
        with self.assertRaises(leagues.LeagueError):
            leagues.join_free(self.lg["id"], "w0", db_path=self.db_path)

    def test_full_league_moves_to_drafting(self):
        for i in range(4):
            leagues.join_free(self.lg["id"], f"w{i}", db_path=self.db_path)
        self.assertEqual(
            leagues.get_league(self.lg["id"], db_path=self.db_path)["state"],
            "DRAFTING")
        with self.assertRaises(leagues.LeagueError):
            leagues.join_free(self.lg["id"], "w4", db_path=self.db_path)

    def test_paid_league_rejects_free_join(self):
        lg = self.paid_usdc(10)
        with self.assertRaises(leagues.LeagueError):
            leagues.join_free(lg["id"], "w0", db_path=self.db_path)

    def test_private_league_needs_code(self):
        lg = leagues.create_league(CREATOR, "Priv", private=True,
                                    db_path=self.db_path)
        with self.assertRaises(leagues.LeagueError):
            leagues.join_free(lg["id"], "w0", invite_code="wrong",
                              db_path=self.db_path)
        out = leagues.join_free(lg["id"], "w0",
                                invite_code=lg["invite_code"],
                                db_path=self.db_path)
        self.assertEqual(out["seat"], 1)


class TestPaidEntry(LeagueTestCase):
    def setUp(self):
        super().setUp()
        self.lg = self.paid_usdc(10, max_players=4)

    def test_payment_instructions(self):
        ins = leagues.payment_instructions(self.lg["id"], "w0",
                                           db_path=self.db_path)
        self.assertEqual(ins["amount_base"], 10_000_000)
        self.assertEqual(ins["asset"], "USDC")
        self.assertEqual(ins["memo"], f"FB:{self.lg['id']}")
        self.assertEqual(ins["reference_key"], self.lg["reference_key"])
        self.assertTrue(ins["to"])

    def test_record_entry_writes_seat_and_ledger(self):
        out = leagues.record_paid_entry(self.lg["id"], "w0", "txsig1",
                                        10_000_000, db_path=self.db_path)
        self.assertEqual(out["seat"], 1)
        rows = ledger.list_rows(self.lg["id"], db_path=self.db_path)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "ENTRY")
        self.assertEqual(rows[0]["amount"], 10_000_000)
        self.assertEqual(rows[0]["tx_sig"], "txsig1")
        acct = ledger.pot_accounting(self.lg["id"], db_path=self.db_path)
        self.assertEqual(acct["balance"], 10_000_000)

    def test_record_entry_wrong_amount_rejected(self):
        with self.assertRaises(leagues.LeagueError):
            leagues.record_paid_entry(self.lg["id"], "w0", "tx", 9_000_000,
                                      db_path=self.db_path)
        self.assertEqual(leagues.player_count(self.lg["id"],
                                              db_path=self.db_path), 0)

    def test_one_entry_per_user(self):
        leagues.record_paid_entry(self.lg["id"], "w0", "tx1", 10_000_000,
                                  db_path=self.db_path)
        with self.assertRaises(leagues.LeagueError):
            leagues.record_paid_entry(self.lg["id"], "w0", "tx2", 10_000_000,
                                      db_path=self.db_path)

    def test_capacity_enforced_and_full_starts_draft(self):
        for i in range(4):
            leagues.record_paid_entry(self.lg["id"], f"w{i}", f"tx{i}",
                                      10_000_000, db_path=self.db_path)
        self.assertEqual(
            leagues.get_league(self.lg["id"], db_path=self.db_path)["state"],
            "DRAFTING")
        with self.assertRaises(leagues.LeagueError):
            leagues.record_paid_entry(self.lg["id"], "w4", "tx4", 10_000_000,
                                      db_path=self.db_path)

    def test_creator_start_draft_needs_four(self):
        lg = self.paid_usdc(10, max_players=8)  # room to start early
        leagues.record_paid_entry(lg["id"], "w0", "tx0", 10_000_000,
                                  db_path=self.db_path)
        with self.assertRaises(leagues.LeagueError):
            leagues.start_draft(lg["id"], CREATOR, db_path=self.db_path)
        for i in range(1, 4):
            leagues.record_paid_entry(lg["id"], f"w{i}", f"tx{i}",
                                      10_000_000, db_path=self.db_path)
        out = leagues.start_draft(lg["id"], CREATOR, db_path=self.db_path)
        self.assertEqual(out["state"], "DRAFTING")

    def test_only_creator_starts_or_cancels(self):
        with self.assertRaises(leagues.LeagueError):
            leagues.start_draft(self.lg["id"], "someone-else",
                                db_path=self.db_path)
        out = leagues.cancel_league(self.lg["id"], CREATOR,
                                    db_path=self.db_path)
        self.assertEqual(out["state"], "CANCELLED")
        with self.assertRaises(leagues.LeagueError):
            leagues.record_paid_entry(self.lg["id"], "w0", "tx", 10_000_000,
                                      db_path=self.db_path)


if __name__ == "__main__":
    unittest.main()
