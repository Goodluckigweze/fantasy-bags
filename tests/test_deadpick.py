"""Tests: the dead-pick rule (spec §5.4, ladder step 3 in §5.3).

An asset that cannot be priced at a settlement timestamp settles
at its last available price — so its return for that round is 0%
from its last priced point — and the record says DEAD. A pick is
never silently dropped or repriced by hand.
"""
import os
import tempfile
import time
import unittest
from pathlib import Path

from app import db as dbmod
from app import lifecycle, snapshots
from app.cg_client import CGError

T0 = 1_700_006_280  # 2023-11-14 23:58:00 UTC; round = 60s (demo)


class DyingCG:
    """alpha prices normally at open; at the round close its range
    comes back empty and /coins/history errors — the asset died."""

    def __init__(self):
        self.dead = False

    def market_chart_range(self, cg_id, from_ts, to_ts):
        if self.dead:
            return {"prices": []}
        return {"prices": [[(to_ts - 30) * 1000, 100.0]]}

    def coin_history(self, cg_id, date_str):
        if self.dead:
            raise CGError("gone", status=404)
        return {"market_data": {"current_price": {"usd": 100.0}}}


class DeadPickTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "t.db")
        self._env = dict(os.environ)
        os.environ["DEMO_MODE"] = "1"
        os.environ["DEMO_ROUND_MINUTES"] = "1"
        conn = dbmod.connect(self.db_path)
        conn.execute(
            "INSERT INTO leagues(id, kind, creator_wallet, name, state,"
            " entry_amount, entry_asset, seed_amount, max_players,"
            " draft_mode, rules_version, season_group, division,"
            " reference_key, invite_code, entry_rate_usd, draft_deadline,"
            " lock_time, created_at) VALUES ('lg-dead','league','W1',"
            " 'Dead','LIVE',0,'NONE',0,4,'live','1.0',NULL,NULL,'ref',"
            " NULL,NULL,NULL,?,?)", (T0, T0))
        conn.execute(
            "INSERT INTO league_players(league_id, wallet, seat, paid_tx,"
            " joined_at) VALUES ('lg-dead','W1',1,NULL,?)", (T0,))
        conn.execute(
            "INSERT INTO assets(asset_key, kind, cg_id, mint, symbol,"
            " name, image_url, liquidity_usd, priceable, updated_at)"
            " VALUES ('cg:alpha','cg','alpha',NULL,'ALP','Alpha',NULL,"
            " NULL,1,?)", (T0,))
        conn.execute(
            "INSERT INTO picks(league_id, wallet, asset_key, pick_order,"
            " drafted_at, auto_picked, is_captain, active_from_round,"
            " active_to_round) VALUES ('lg-dead','W1','cg:alpha',1,?,"
            " 0,0,1,NULL)", (T0,))
        conn.commit()
        self.cg = DyingCG()

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        self.tmp.cleanup()

    def test_dead_pick_settles_at_last_price(self):
        # Open snapshot while the asset is alive: price 100.
        snap = snapshots.take_snapshot(self.cg, "lg-dead", "OPEN", 1, T0,
                                       db_path=self.db_path)
        self.assertEqual(snap["prices"]["cg:alpha"], 100.0)
        # The asset dies before the close.
        self.cg.dead = True
        result = lifecycle.close_round("lg-dead", 1, self.cg,
                                       db_path=self.db_path, now=T0 + 60)
        self.assertEqual(result["status"], "closed")
        self.assertEqual(result["snapshot"]["dead"], ["cg:alpha"])
        row = snapshots.snapshot_rows("lg-dead", "CLOSE", 1,
                                      db_path=self.db_path)[0]
        self.assertEqual(row["price_usd"], 100.0)  # last available price
        self.assertEqual(row["dead"], 1)
        self.assertIn("dead-pick", row["source_step"])
        # Return for the round is 0% from the last priced point,
        # and the pick's detail carries the DEAD flag (§5.4).
        frozen = lifecycle.frozen_rounds("lg-dead", db_path=self.db_path)
        score, detail = frozen[1]["W1"]
        self.assertAlmostEqual(score, 0.0)
        self.assertTrue(detail["picks"][0]["dead"])
        self.assertAlmostEqual(detail["picks"][0]["return"], 0.0)

    def test_never_priced_asset_is_flagged_not_dropped(self):
        # The asset was ALREADY dead at the open: its snapshot row
        # carries no price, the close finds nothing either, and the
        # pick still appears in the frozen detail — return 0,
        # flagged unpriced, never silently dropped (§5.4).
        self.cg.dead = True
        snap = snapshots.take_snapshot(self.cg, "lg-dead", "OPEN", 1, T0,
                                       db_path=self.db_path)
        self.assertEqual(snap["unpriced"], ["cg:alpha"])
        self.assertIsNone(snap["prices"]["cg:alpha"])
        result = lifecycle.close_round("lg-dead", 1, self.cg,
                                       db_path=self.db_path, now=T0 + 60)
        self.assertEqual(result["status"], "closed")
        frozen = lifecycle.frozen_rounds("lg-dead", db_path=self.db_path)
        _score, detail = frozen[1]["W1"]
        self.assertEqual(len(detail["picks"]), 1)
        self.assertTrue(detail["picks"][0]["unpriced"])
        self.assertAlmostEqual(detail["picks"][0]["return"], 0.0)


if __name__ == "__main__":
    unittest.main()
