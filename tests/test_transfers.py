"""Tests: Day-7 transfer window (spec §2.5, §8.1).

Built on the Day-5 lifecycle fixture (growers +1.5%/round,
fallers -1.0%, flats 0, all hand-computable) plus ten extra
undrafted flat assets (cg:x*) as the swap pool. The window is
the round 2/3 boundary: round 2 CLOSED, round 3 not yet CLOSED.

Key expectations:
- P2's captain is f00. Swapping it for a flat costs the double
  weight: P2's round 3 becomes (9 x -1.0 + 0) / 10 = -0.90%
  over TEN units, while rounds 1-2 keep the captain's -1.00%.
- P1 swaps a non-captain grower for a flat: round 3 =
  (9 x 1.5 + 1.5) / 11 = 15/11 % (captain untouched).
- A full season with swaps still verifies green end to end —
  the draft hash is untouched and Verify composes bags as
  draft + swaps.
"""
import os
import unittest

from app import db as dbmod, draft, leagues, lifecycle
from app import settlement, transfers, verify as verify_mod
from tests.test_lifecycle import (CAPTAINS, FALLERS, FLATS, GROWERS,
                                  PLAN, PLAYERS, T0, LifecycleTestCase)
from tests.test_settlement import MoneySidecar

P1, P2, P3, P4 = PLAYERS
EXTRA = [f"cg:x{i:02d}" for i in range(10)]  # undrafted flats
HOUSE = "HouseWa11et11111111111111111111111111111111"


class TransferTestCase(LifecycleTestCase):
    def _seed_catalogue(self):
        super()._seed_catalogue()
        conn = dbmod.connect(self.db_path)
        for i, key in enumerate(EXTRA):
            cg_id = key.split(":", 1)[1]
            conn.execute(
                "INSERT INTO assets(asset_key, kind, cg_id, mint, symbol,"
                " name, image_url, liquidity_usd, priceable, updated_at)"
                " VALUES (?,?,?,?,?,?,NULL,NULL,1,?)",
                (key, "cg", cg_id, None, cg_id.upper(), f"Coin {cg_id}",
                 T0))
            conn.execute(
                "INSERT INTO catalog_prices(asset_key, price_usd,"
                " change_24h_pct, market_cap_usd, fetched_at)"
                " VALUES (?,?,?,?,?)",
                (key, 100.0, 0.0, (10 - i) * 1_000.0, T0))
        # One unpriceable asset for the §5.4 refusal.
        conn.execute(
            "INSERT INTO assets(asset_key, kind, cg_id, mint, symbol,"
            " name, image_url, liquidity_usd, priceable, updated_at)"
            " VALUES ('cg:bad0','cg','bad0',NULL,'BAD0','Bad coin',"
            " NULL,NULL,0,?)", (T0,))
        conn.commit()

    def open_window(self):
        self.close(1)
        self.close(2)
        status = transfers.window_status(self.league["id"],
                                         db_path=self.db_path)
        self.assertTrue(status["open"])
        return status


class TestWindowShape(TransferTestCase):
    def test_window_opens_at_the_boundary_and_closes_with_round_3(self):
        status = transfers.window_status(self.league["id"],
                                         db_path=self.db_path)
        self.assertFalse(status["open"])  # nothing closed yet
        self.close(1)
        status = transfers.window_status(self.league["id"],
                                         db_path=self.db_path)
        self.assertFalse(status["open"])  # round 2 still running
        self.open_window()
        self.close(3)
        status = transfers.window_status(self.league["id"],
                                         db_path=self.db_path)
        self.assertFalse(status["open"])  # round 3 frozen — shut

    def test_swap_outside_the_window_is_refused(self):
        with self.assertRaises(transfers.SwapError):
            transfers.make_swap(self.league["id"], P1, GROWERS[5],
                                EXTRA[0], cg_client=self.cg,
                                db_path=self.db_path, now=T0)
        self.open_window()
        self.close(3)
        with self.assertRaises(transfers.SwapError):
            transfers.make_swap(self.league["id"], P1, GROWERS[5],
                                EXTRA[0], cg_client=self.cg,
                                db_path=self.db_path, now=T0 + 200)


class TestSwaps(TransferTestCase):
    def test_captain_swap_loses_the_double_weight(self):
        self.open_window()
        swap = transfers.make_swap(
            self.league["id"], P2, FALLERS[0], EXTRA[0],
            cg_client=self.cg, db_path=self.db_path, now=T0 + 130)
        self.assertEqual(swap["out_asset_key"], FALLERS[0])
        self.assertEqual(swap["in_asset_key"], EXTRA[0])
        self.assertEqual(swap["was_captain"], 1)
        self.assertEqual(swap["at_snapshot"], T0 + 120)  # boundary
        self.assertTrue(swap["boundary_priced"])
        self.assertEqual(swap["swaps_remaining"], 1)
        # Rows: f00 closed at round 2; x00 in from round 3, NOT
        # captain (single weight, §2.5).
        picks = {p["asset_key"]: p for p in
                 draft.list_picks(self.league["id"],
                                  db_path=self.db_path)
                 if p["wallet"] == P2}
        self.assertEqual(picks[FALLERS[0]]["active_to_round"], 2)
        self.assertEqual(picks[FALLERS[0]]["is_captain"], 1)
        self.assertEqual(picks[EXTRA[0]]["active_from_round"], 3)
        self.assertEqual(picks[EXTRA[0]]["is_captain"], 0)
        # Round 3: 9 fallers + 1 flat over TEN units = -0.90%.
        result = self.close(3)
        self.assertAlmostEqual(result["scores"][P2], -0.9, places=6)
        # Rounds 1-2 keep the captain's double weight: -1.00%.
        frozen = lifecycle.frozen_rounds(self.league["id"],
                                         db_path=self.db_path)
        self.assertAlmostEqual(frozen[2][P2][0], -1.0, places=6)
        detail = frozen[3][P2][1]
        self.assertEqual(sum(p["weight"] for p in detail["picks"]),
                         10)  # the double weight is gone
        # The locked draft still re-derives exactly (§6.1).
        v = draft.verify_draft(self.league["id"], db_path=self.db_path)
        self.assertTrue(v["hash_matches"] and v["document_matches"])

    def test_plain_swap_keeps_captain_and_scores(self):
        self.open_window()
        swap = transfers.make_swap(
            self.league["id"], P1, GROWERS[5], EXTRA[1],
            cg_client=self.cg, db_path=self.db_path, now=T0 + 130)
        self.assertEqual(swap["was_captain"], 0)
        result = self.close(3)
        # 9 growers (captain among them) + 1 flat, over 11 units.
        self.assertAlmostEqual(result["scores"][P1], 15.0 / 11,
                               places=6)
        bag = transfers.bag_at_round(self.league["id"], P1, 3,
                                     db_path=self.db_path)
        self.assertEqual(len(bag), 10)
        self.assertIn(EXTRA[1], [p["asset_key"] for p in bag])
        self.assertEqual(
            [p["asset_key"] for p in bag if p["is_captain"]],
            [CAPTAINS[P1]])

    def test_two_swaps_max_third_refused(self):
        self.open_window()
        for out_key, in_key in ((GROWERS[5], EXTRA[0]),
                                (GROWERS[6], EXTRA[1])):
            transfers.make_swap(self.league["id"], P1, out_key,
                                in_key, cg_client=self.cg,
                                db_path=self.db_path, now=T0 + 130)
        self.assertEqual(
            transfers.swaps_remaining(self.league["id"], P1,
                                      db_path=self.db_path), 0)
        with self.assertRaises(transfers.SwapError):
            transfers.make_swap(self.league["id"], P1, GROWERS[7],
                                EXTRA[2], cg_client=self.cg,
                                db_path=self.db_path, now=T0 + 131)

    def test_ownership_rules_in_the_window(self):
        self.open_window()
        # Owned by another player.
        with self.assertRaises(transfers.SwapError):
            transfers.make_swap(self.league["id"], P1, GROWERS[5],
                                FALLERS[5], cg_client=self.cg,
                                db_path=self.db_path, now=T0 + 130)
        # Owned by yourself.
        with self.assertRaises(transfers.SwapError):
            transfers.make_swap(self.league["id"], P1, GROWERS[5],
                                GROWERS[6], cg_client=self.cg,
                                db_path=self.db_path, now=T0 + 130)
        # Not your pick to swap out.
        with self.assertRaises(transfers.SwapError):
            transfers.make_swap(self.league["id"], P1, FALLERS[5],
                                EXTRA[0], cg_client=self.cg,
                                db_path=self.db_path, now=T0 + 130)
        # Unpriceable + unknown assets.
        with self.assertRaises(transfers.SwapError):
            transfers.make_swap(self.league["id"], P1, GROWERS[5],
                                "cg:bad0", cg_client=self.cg,
                                db_path=self.db_path, now=T0 + 130)
        with self.assertRaises(transfers.SwapError):
            transfers.make_swap(self.league["id"], P1, GROWERS[5],
                                "cg:nope", cg_client=self.cg,
                                db_path=self.db_path, now=T0 + 130)
        # A non-player cannot swap at all.
        with self.assertRaises(transfers.SwapError):
            transfers.make_swap(self.league["id"], "OutsiderWallet",
                                GROWERS[5], EXTRA[0],
                                cg_client=self.cg,
                                db_path=self.db_path, now=T0 + 130)

    def test_swapped_out_asset_returns_to_the_pool(self):
        self.open_window()
        transfers.make_swap(self.league["id"], P2, FALLERS[0],
                            EXTRA[0], cg_client=self.cg,
                            db_path=self.db_path, now=T0 + 130)
        # f00 is free again: P1 can take it in the same window.
        swap = transfers.make_swap(self.league["id"], P1, GROWERS[5],
                                   FALLERS[0], cg_client=self.cg,
                                   db_path=self.db_path, now=T0 + 131)
        self.assertEqual(swap["in_asset_key"], FALLERS[0])
        # And now it is owned again — P3 cannot take it.
        with self.assertRaises(transfers.SwapError):
            transfers.make_swap(self.league["id"], P3, GROWERS[10],
                                FALLERS[0], cg_client=self.cg,
                                db_path=self.db_path, now=T0 + 132)

    def test_swap_needs_a_boundary_price_or_a_client(self):
        self.open_window()
        with self.assertRaises(transfers.SwapError):
            transfers.make_swap(self.league["id"], P1, GROWERS[5],
                                EXTRA[3], cg_client=None,
                                db_path=self.db_path, now=T0 + 130)
        swap = transfers.make_swap(self.league["id"], P1, GROWERS[5],
                                   EXTRA[3], cg_client=self.cg,
                                   db_path=self.db_path, now=T0 + 130)
        self.assertTrue(swap["boundary_priced"])
        rows = lifecycle.snapshots.snapshot_rows(
            self.league["id"], "OPEN", 3, db_path=self.db_path)
        row = next(r for r in rows if r["asset_key"] == EXTRA[3])
        self.assertEqual(row["price_usd"], 100.0)  # the boundary price

    def test_full_season_with_swaps_verifies_green(self):
        self.open_window()
        transfers.make_swap(self.league["id"], P2, FALLERS[0],
                            EXTRA[0], cg_client=self.cg,
                            db_path=self.db_path, now=T0 + 130)
        transfers.make_swap(self.league["id"], P1, GROWERS[5],
                            EXTRA[1], cg_client=self.cg,
                            db_path=self.db_path, now=T0 + 130)
        self.close(3)
        self.close(4)
        league = leagues.get_league(self.league["id"],
                                    db_path=self.db_path)
        self.assertEqual(league["state"], "SETTLING")
        sidecar = MoneySidecar()
        os.environ["HOUSE_WALLET_ADDRESS"] = HOUSE
        settlement.settle_league(self.league["id"], sidecar=sidecar,
                                 db_path=self.db_path, now=T0 + 300,
                                 confirmer=lambda s: True)
        report = verify_mod.build_verification(
            self.league["id"], db_path=self.db_path)
        self.assertTrue(report["ok"],
                        [c for c in report["checks"] if not c["ok"]])


if __name__ == "__main__":
    unittest.main()
