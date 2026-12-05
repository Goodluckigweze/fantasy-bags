"""Tests: the snapshot ladder (spec §5.3).

A stub CoinGecko client drives the ladder deterministically:
range points, history figures and pool candles are fixtures, and
every expected price is read off the fixture by hand.
"""
import json
import os
import tempfile
import unittest
from pathlib import Path

from app import db as dbmod
from app import snapshots
from app.cg_client import CGError

T = 1_700_006_280  # 2023-11-14 23:58:00 UTC


class StubCG:
    def __init__(self):
        self.range_points = {}   # cg_id -> [(ts, price)]
        self.history = {}        # (cg_id, date_str) -> price | Exception
        self.range_error = set()
        self.history_error = set()
        self.pools = {}          # mint -> pools payload
        self.ohlcv = {}          # pool_addr -> candles

    def market_chart_range(self, cg_id, from_ts, to_ts):
        if cg_id in self.range_error:
            raise CGError("range down", status=500)
        pts = [(t, p) for (t, p) in self.range_points.get(cg_id, [])
               if from_ts <= t <= to_ts]
        return {"prices": [[t * 1000, p] for (t, p) in pts]}

    def coin_history(self, cg_id, date_str):
        if cg_id in self.history_error:
            raise CGError("history down", status=500)
        v = self.history.get((cg_id, date_str))
        if v is None:
            return {}
        return {"market_data": {"current_price": {"usd": v}}}

    def onchain_token_pools(self, address):
        return self.pools.get(address, {"data": []})

    def onchain_pool_ohlcv_day(self, pool_address, before_ts=None,
                               limit=100):
        candles = [c for c in self.ohlcv.get(pool_address, [])
                   if before_ts is None or c[0] < before_ts]
        return {"data": {"attributes": {"ohlcv_list": candles}}}


class SnapshotTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "t.db")
        self.cg = StubCG()
        conn = dbmod.connect(self.db_path)
        conn.execute(
            "INSERT INTO leagues(id, kind, creator_wallet, name, state,"
            " entry_amount, entry_asset, seed_amount, max_players,"
            " draft_mode, rules_version, season_group, division,"
            " reference_key, invite_code, entry_rate_usd, draft_deadline,"
            " lock_time, created_at) VALUES ('lg-snap','league','W',"
            " 'Snap','LIVE',0,'NONE',0,4,'live','1.0',NULL,NULL,'ref',"
            " NULL,NULL,NULL,?,?)", (T, T))
        for order, (key, kind, cg_id, mint) in enumerate((
                ("cg:alpha", "cg", "alpha", None),
                ("cg:beta", "cg", "beta", None),
                ("sol:mintx", "sol", None, "MintX")), start=1):
            conn.execute(
                "INSERT INTO assets(asset_key, kind, cg_id, mint, symbol,"
                " name, image_url, liquidity_usd, priceable, updated_at)"
                " VALUES (?,?,?,?,?,?,NULL,NULL,1,?)",
                (key, kind, cg_id, mint, key.upper(), key, T))
            conn.execute(
                "INSERT INTO picks(league_id, wallet, asset_key,"
                " pick_order, drafted_at, auto_picked, is_captain,"
                " active_from_round, active_to_round)"
                " VALUES ('lg-snap','W',?,?,?,0,0,1,NULL)",
                (key, order, T))
        conn.commit()

    def tearDown(self):
        self.tmp.cleanup()

    def date(self, ts):
        import time
        return time.strftime("%d-%m-%Y", time.gmtime(ts))


class TestListedLadder(SnapshotTestCase):
    def test_last_point_at_or_before_T_wins(self):
        # Points at T-600 (90), T-60 (100), T+60 (999, after T).
        self.cg.range_points["alpha"] = [(T - 600, 90.0), (T - 60, 100.0),
                                         (T + 60, 999.0)]
        self.cg.history[("alpha", self.date(T))] = 100.4
        snap = snapshots.take_snapshot(self.cg, "lg-snap", "OPEN", 1, T,
                                       db_path=self.db_path,
                                       asset_keys=["cg:alpha"])
        self.assertEqual(snap["prices"]["cg:alpha"], 100.0)
        self.assertEqual(snap["disputed"], [])
        row = snapshots.snapshot_rows("lg-snap", "OPEN", 1,
                                      db_path=self.db_path)[0]
        self.assertEqual(row["source_step"], "ladder-1 market_chart/range")
        self.assertEqual(row["cross_check_usd"], 100.4)
        self.assertEqual(row["raw_hash"], snap["raw_hash"])

    def test_cross_check_disagreement_flags_disputed(self):
        # Primary 100, history 110 -> 9.09% gap > 2% -> DISPUTED.
        self.cg.range_points["alpha"] = [(T - 60, 100.0)]
        self.cg.history[("alpha", self.date(T))] = 110.0
        snap = snapshots.take_snapshot(self.cg, "lg-snap", "CLOSE", 1, T,
                                       db_path=self.db_path,
                                       asset_keys=["cg:alpha"])
        self.assertEqual(snap["disputed"], ["cg:alpha"])
        row = snapshots.snapshot_rows("lg-snap", "CLOSE", 1,
                                      db_path=self.db_path)[0]
        self.assertEqual(row["disputed"], 1)
        self.assertEqual(row["price_usd"], 100.0)  # primary still stored

    def test_within_two_percent_is_not_disputed(self):
        self.cg.range_points["alpha"] = [(T - 60, 100.0)]
        self.cg.history[("alpha", self.date(T))] = 101.9  # 1.86% gap
        snap = snapshots.take_snapshot(self.cg, "lg-snap", "CLOSE", 1, T,
                                       db_path=self.db_path,
                                       asset_keys=["cg:alpha"])
        self.assertEqual(snap["disputed"], [])

    def test_history_is_step_two_when_range_empty(self):
        self.cg.range_points["beta"] = []
        self.cg.history[("beta", self.date(T))] = 42.5
        snap = snapshots.take_snapshot(self.cg, "lg-snap", "CLOSE", 1, T,
                                       db_path=self.db_path,
                                       asset_keys=["cg:beta"])
        self.assertEqual(snap["prices"]["cg:beta"], 42.5)
        row = snapshots.snapshot_rows("lg-snap", "CLOSE", 1,
                                      db_path=self.db_path)[0]
        self.assertEqual(row["source_step"], "ladder-2 coins/history")

    def test_raw_responses_archived_and_hashed(self):
        self.cg.range_points["alpha"] = [(T - 60, 100.0)]
        self.cg.history[("alpha", self.date(T))] = 100.0
        snap = snapshots.take_snapshot(self.cg, "lg-snap", "OPEN", 1, T,
                                       db_path=self.db_path,
                                       asset_keys=["cg:alpha"])
        path = Path(snap["archive_path"])
        self.assertTrue(path.is_file())
        doc = json.loads(path.read_bytes())
        self.assertEqual(doc["assets"]["cg:alpha"]["raw"]["primary"],
                         {"prices": [[(T - 60) * 1000, 100.0]]})
        import hashlib
        self.assertEqual(
            hashlib.sha256(path.read_bytes()).hexdigest(),
            snap["raw_hash"])


class TestSolLadder(SnapshotTestCase):
    def test_top_pool_candle_ending_at_or_before_T(self):
        day = 86400
        candle_open = T - (T % day)  # today's candle open (UTC)
        pools = {"data": [
            {"id": "solana_PoolSmall",
             "attributes": {"reserve_in_usd": "5000"}},
            {"id": "solana_PoolBig",
             "attributes": {"reserve_in_usd": "90000"}},
        ]}
        self.cg.pools["MintX"] = pools
        # Big pool candles: yesterday [open, o,h,l, close=7.5, v],
        # today (still open at T) close=9.9. The candle ENDING at
        # or before T is yesterday's -> close 7.5.
        self.cg.ohlcv["PoolBig"] = [
            [candle_open - day, 7.0, 7.8, 6.9, 7.5, 1000.0],
            [candle_open, 7.5, 10.0, 7.4, 9.9, 2000.0],
        ]
        snap = snapshots.take_snapshot(self.cg, "lg-snap", "CLOSE", 1, T,
                                       db_path=self.db_path,
                                       asset_keys=["sol:mintx"])
        self.assertEqual(snap["prices"]["sol:mintx"], 7.5)
        row = snapshots.snapshot_rows("lg-snap", "CLOSE", 1,
                                      db_path=self.db_path)[0]
        self.assertIn("ohlcv", row["source_step"])


class TestChaining(SnapshotTestCase):
    def test_close_pull_is_next_rounds_open(self):
        self.cg.range_points["alpha"] = [(T - 60, 100.0)]
        self.cg.history[("alpha", self.date(T))] = 100.0
        snap = snapshots.take_snapshot(self.cg, "lg-snap", "CLOSE", 1, T,
                                       db_path=self.db_path,
                                       asset_keys=["cg:alpha"],
                                       also_open_round=2)
        close = snapshots.snapshot_rows("lg-snap", "CLOSE", 1,
                                      db_path=self.db_path)
        open2 = snapshots.snapshot_rows("lg-snap", "OPEN", 2,
                                       db_path=self.db_path)
        self.assertEqual(len(close), 1)
        self.assertEqual(len(open2), 1)
        self.assertEqual(close[0]["price_usd"], open2[0]["price_usd"])
        self.assertEqual(close[0]["raw_hash"], open2[0]["raw_hash"])
        self.assertEqual(close[0]["raw_hash"], snap["raw_hash"])


if __name__ == "__main__":
    unittest.main()
