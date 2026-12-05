"""Tests: ledger rows + pot accounting (spec §4.5, §8.1)."""
import os
import sqlite3
import tempfile
import unittest

from app import ledger


class LedgerTestCase(unittest.TestCase):
    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)

    def tearDown(self):
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self.db_path + suffix)
            except OSError:
                pass

    def entry(self, league, wallet, amount, kind="ENTRY", **kw):
        return ledger.append_row(league, kind, wallet, amount, "USDC",
                                 db_path=self.db_path, **kw)


class TestUnitConversion(unittest.TestCase):
    def test_to_base(self):
        self.assertEqual(ledger.to_base("10", "USDC"), 10_000_000)
        self.assertEqual(ledger.to_base("0.25", "SOL"), 250_000_000)
        self.assertEqual(ledger.to_base(1, "USDC"), 1_000_000)

    def test_to_base_rejects_excess_precision(self):
        with self.assertRaises(ledger.LedgerError):
            ledger.to_base("0.0000001", "USDC")  # 7dp > USDC's 6

    def test_round_trip_and_format(self):
        self.assertEqual(ledger.format_amount(10_500_000, "USDC"), "10.5")
        self.assertEqual(ledger.format_amount(10_000_000, "USDC"), "10")
        self.assertEqual(ledger.format_amount(1, "SOL"), "0.000000001")


class TestPotAccounting(LedgerTestCase):
    def test_entries_sum_to_pot(self):
        for i in range(4):
            self.entry("lg-1", f"w{i}", 10 * 1_000_000, tx_sig=f"sig{i}")
        acct = ledger.pot_accounting("lg-1", db_path=self.db_path)
        self.assertEqual(acct["inflows"], 40 * 1_000_000)
        self.assertEqual(acct["outflows"], 0)
        self.assertEqual(acct["balance"], 40 * 1_000_000)

    def test_full_lifecycle_reconciles(self):
        for i in range(4):
            self.entry("lg-1", f"w{i}", 10 * 1_000_000, tx_sig=f"sig{i}")
        self.entry("lg-1", "house", 4 * 1_000_000, kind="RAKE", tx_sig="r")
        self.entry("lg-1", "w0", 21_600_000, kind="PAYOUT", tx_sig="p0")
        self.entry("lg-1", "w1", 10_800_000, kind="PAYOUT", tx_sig="p1")
        # 3rd prize never claimed: UNCLAIMED disclosure, still in pot.
        self.entry("lg-1", "w2", 3_600_000, kind="UNCLAIMED", tx_sig=None)
        acct = ledger.pot_accounting("lg-1", db_path=self.db_path)
        self.assertEqual(acct["inflows"], 40 * 1_000_000)
        self.assertEqual(acct["outflows"], 4 * 1_000_000 + 21_600_000 + 10_800_000)
        self.assertEqual(acct["unclaimed"], 3_600_000)
        self.assertEqual(acct["balance"], 3_600_000)
        self.assertEqual(acct["inflows"], acct["outflows"] + acct["balance"])

    def test_pending_rows_do_not_count(self):
        self.entry("lg-1", "w0", 5_000_000, state="PENDING")
        acct = ledger.pot_accounting("lg-1", db_path=self.db_path)
        self.assertEqual(acct["inflows"], 0)

    def test_leagues_are_isolated(self):
        self.entry("lg-1", "w0", 5_000_000)
        self.entry("lg-2", "w0", 7_000_000)
        self.assertEqual(
            ledger.pot_accounting("lg-1", db_path=self.db_path)["balance"],
            5_000_000)
        self.assertEqual(
            ledger.pot_accounting("lg-2", db_path=self.db_path)["balance"],
            7_000_000)

    def test_second_payout_row_is_rejected(self):
        # The §8.1 partial unique index: second exactly-once barrier.
        self.entry("lg-1", "w0", 100, kind="PAYOUT", tx_sig="p1")
        with self.assertRaises(sqlite3.IntegrityError):
            self.entry("lg-1", "w0", 100, kind="PAYOUT", tx_sig="p2")

    def test_second_rake_row_is_rejected(self):
        self.entry("lg-1", "house", 100, kind="RAKE", tx_sig="r1")
        with self.assertRaises(sqlite3.IntegrityError):
            self.entry("lg-1", "house", 100, kind="RAKE", tx_sig="r2")

    def test_refund_then_reentry_allowed(self):
        # REFUND / ENTRY are not barrier kinds: a lobby exit refund
        # followed by a fresh entry must stay possible.
        self.entry("lg-1", "w0", 100)
        self.entry("lg-1", "w0", 100, kind="REFUND", tx_sig="rf")
        self.entry("lg-1", "w0", 100)
        acct = ledger.pot_accounting("lg-1", db_path=self.db_path)
        self.assertEqual(acct["inflows"], 200)
        self.assertEqual(acct["outflows"], 100)


if __name__ == "__main__":
    unittest.main()
