import tempfile
import unittest
from pathlib import Path

from app import db as dbmod
from app import settle_desk
from app.pages import render


class SettleDeskTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = dbmod.connect(self.db_path)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_empty_history_is_honest(self):
        history = settle_desk.settled_history(db_path=self.db_path)
        self.assertEqual(history, [])
        page = render.settle_desk_page(history)
        self.assertIn("No settled games yet", page)
        self.assertIn("No sample history is shown as real", page)
        self.assertIn('href="/settle-desk"', page)

    def test_settled_league_history(self):
        c = self.conn
        c.execute(
            "INSERT INTO leagues(id, kind, creator_wallet, name, state, "
            "entry_amount, entry_asset, max_players, draft_mode, "
            "reference_key, created_at) VALUES "
            "('lg-test', 'league', 'creator', 'Proof League', 'SETTLED', "
            "10000000, 'USDC', 4, 'live', 'ref', 1000)")
        c.execute(
            "INSERT INTO league_players VALUES "
            "('lg-test', 'winnerwallet111', 1, 'entrytx', 1001)")
        c.execute(
            "INSERT INTO scores VALUES ('lg-test', 'winnerwallet111', "
            "1, 12.5, '{}')")
        c.execute(
            "INSERT INTO claims(league_id, wallet, place, amount, asset, "
            "state, payout_tx_sig, claimable_at, expires_at) VALUES "
            "('lg-test', 'winnerwallet111', 1, 27000000, 'USDC', "
            "'CONFIRMED', 'payoutsig', 2000, 3000)")
        rows = [
            ("ENTRY", "winnerwallet111", 40000000, "entrytx"),
            ("RAKE", "house", 4000000, "rakesig"),
            ("PAYOUT", "winnerwallet111", 27000000, "payoutsig"),
            ("REFUND", "other", 1000000, "refundsig"),
        ]
        for kind, wallet, amount, sig in rows:
            c.execute(
                "INSERT INTO money_ledger(league_id, kind, wallet, amount, "
                "asset, tx_sig, state, created_at) VALUES "
                "('lg-test', ?, ?, ?, 'USDC', ?, 'CONFIRMED', 2000)",
                (kind, wallet, amount, sig))
        c.commit()

        history = settle_desk.settled_history(db_path=self.db_path)
        self.assertEqual(len(history), 1)
        item = history[0]
        self.assertEqual(item["pot"], 40000000)
        self.assertEqual(item["rake"], 4000000)
        self.assertEqual(item["payouts"], 27000000)
        self.assertEqual(item["refunds"], 1000000)
        page = render.settle_desk_page(history)
        self.assertIn("Proof League", page)
        self.assertIn("+12.50%", page)
        self.assertIn("CONFIRMED", page)
        self.assertIn("payout transaction", page)
        self.assertIn("explorer.solana.com/tx/payoutsig", page)


if __name__ == "__main__":
    unittest.main()
