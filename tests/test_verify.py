"""Tests: the Verify re-derivation (spec §6.2, §9.5, §12 Day 6).

A settled paid league (the test_settlement fixture) with one
claim executed and one expired must re-derive FULLY green from
its stored artifacts — and tampering with a frozen score, a
snapshot price, or a claim amount must turn exactly the checks
that record feeds red.
"""
import unittest

from app import claims, db as dbmod, verify
from tests.test_settlement import (ENTRY, P1, P3, SettlementTestCase,
                                   always_confirm)


def check(report, name):
    return next(c for c in report["checks"] if c["name"] == name)


class VerifyTestCase(SettlementTestCase):
    def settled_report(self):
        self.play_season()
        self.settle()
        # P1 (champion) claims and is paid; P3's prize expires.
        mine = {c["wallet"]: c for c in claims.list_claims(
            league_id=self.league["id"], db_path=self.db_path)}
        claims.request_claim(
            mine[P1]["id"], P1, b"sig",
            verifier=lambda w, m, s: True, db_path=self.db_path,
            now=mine[P1]["claimable_at"] + 100)
        claims.execute_claim(mine[P1]["id"], sidecar=self.sidecar,
                             db_path=self.db_path,
                             confirmer=always_confirm)
        claims.expire_claims(db_path=self.db_path,
                             now=mine[P3]["expires_at"] + 1)
        return verify.build_verification(self.league["id"],
                                         db_path=self.db_path)


class TestVerifyGreen(VerifyTestCase):
    def test_settled_league_rederives_fully_green(self):
        report = self.settled_report()
        self.assertTrue(report["ok"],
                        [c for c in report["checks"] if not c["ok"]])
        for name in ("draft_lock", "snapshot_archives", "round_scores",
                     "standings", "prize_split", "ledger_reconciliation",
                     "trophy"):
            self.assertTrue(check(report, name)["ok"], name)
        self.assertEqual(report["pot"], 4 * ENTRY)
        self.assertEqual(report["rake"], 2_000_000)
        self.assertEqual(
            {p["wallet"]: p["amount"] for p in report["prizes"]},
            {P1: 10_800_000, P3: 5_400_000,
             report["prizes"][2]["wallet"]: 1_800_000})
        # The price chain covers 4 rounds x (OPEN + CLOSE), chained.
        phases = {(e["phase"], e["round_no"])
                  for e in report["price_chain"]}
        self.assertEqual(len(phases), 8)
        self.assertEqual(report["trophy"]["winner_wallet"], P1)
        # Ledger: 20 in; out = rake 2 + P1 payout 10.8. The expiry
        # run flips every still-CLAIMABLE prize (P3's 5.4 and P4's
        # 1.8 — same window), so the whole remaining balance of
        # 7.2 is unclaimed money still sitting in the pot.
        self.assertEqual(report["accounting"]["balance"], 7_200_000)
        self.assertEqual(report["accounting"]["unclaimed"], 7_200_000)


class TestVerifyTampering(VerifyTestCase):
    def test_tampered_frozen_score_turns_scores_red(self):
        self.play_season()
        self.settle()
        conn = dbmod.connect(self.db_path)
        conn.execute(
            "UPDATE scores SET score_pct = score_pct + 5"
            " WHERE league_id=? AND round_no=1 AND wallet=?",
            (self.league["id"], P1))
        conn.commit()
        report = verify.build_verification(self.league["id"],
                                           db_path=self.db_path)
        self.assertFalse(report["ok"])
        self.assertFalse(check(report, "round_scores")["ok"])
        self.assertTrue(check(report, "draft_lock")["ok"])

    def test_tampered_snapshot_price_turns_archive_red(self):
        self.play_season()
        self.settle()
        conn = dbmod.connect(self.db_path)
        conn.execute(
            "UPDATE price_snapshots SET price_usd = price_usd * 2"
            " WHERE league_id=? AND phase='CLOSE' AND round_no=1"
            " AND asset_key='cg:g00'", (self.league["id"],))
        conn.commit()
        report = verify.build_verification(self.league["id"],
                                           db_path=self.db_path)
        self.assertFalse(report["ok"])
        self.assertFalse(check(report, "snapshot_archives")["ok"])
        self.assertFalse(check(report, "round_scores")["ok"])

    def test_admin_adopted_crosscheck_price_stays_green(self):
        # The §8.3 resolution form: a CLOSE row whose price was
        # replaced by its cross-check figure, with the decision
        # written into source_step, is a legitimate divergence
        # from the archived primary price — Verify must accept
        # exactly that form and no other.
        self.play_season()
        self.settle()
        conn = dbmod.connect(self.db_path)
        conn.execute(
            "UPDATE price_snapshots SET price_usd = cross_check_usd,"
            " source_step = source_step ||"
            " ' ; admin resolution (§8.3): cross-check figure adopted'"
            " WHERE league_id=? AND phase='CLOSE' AND round_no=1"
            " AND asset_key='cg:g00'", (self.league["id"],))
        conn.commit()
        # Scores were frozen from the original price, so recompute
        # them the way the real resolution path does — through
        # the round close machinery the frozen rows came from.
        # (Here: refresh the frozen round from the resolved rows.)
        from app import lifecycle
        scores = lifecycle.compute_round_scores(
            self.league["id"], 1, db_path=self.db_path)
        for wallet, (score, detail) in scores.items():
            import json as _json
            conn.execute(
                "UPDATE scores SET score_pct=?, detail_json=?"
                " WHERE league_id=? AND wallet=? AND round_no=1",
                (score, _json.dumps(detail, sort_keys=True),
                 self.league["id"], wallet))
        conn.commit()
        report = verify.build_verification(self.league["id"],
                                           db_path=self.db_path)
        self.assertTrue(check(report, "snapshot_archives")["ok"],
                        check(report, "snapshot_archives"))
        # But a price that matches NEITHER the archived primary
        # NOR the archived cross-check is tampering, marker or not.
        conn.execute(
            "UPDATE price_snapshots SET price_usd = 999.0"
            " WHERE league_id=? AND phase='CLOSE' AND round_no=1"
            " AND asset_key='cg:g00'", (self.league["id"],))
        conn.commit()
        report = verify.build_verification(self.league["id"],
                                           db_path=self.db_path)
        self.assertFalse(check(report, "snapshot_archives")["ok"])

    def test_tampered_claim_amount_turns_prize_split_red(self):
        self.play_season()
        self.settle()
        conn = dbmod.connect(self.db_path)
        conn.execute(
            "UPDATE claims SET amount = amount + 1"
            " WHERE league_id=? AND wallet=?", (self.league["id"], P1))
        conn.commit()
        report = verify.build_verification(self.league["id"],
                                           db_path=self.db_path)
        self.assertFalse(report["ok"])
        self.assertFalse(check(report, "prize_split")["ok"])
        self.assertTrue(check(report, "round_scores")["ok"])


if __name__ == "__main__":
    unittest.main()
