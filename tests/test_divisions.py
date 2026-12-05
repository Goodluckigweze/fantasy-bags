"""Tests: Day-7 divisions + promotion/relegation (spec §2.4).

A season group of two 4-player free leagues, played on the
Day-5 fixture series and settled for real:

  Division 1: A1 growers +6.00, A2 mixed +1.4545, A3 flats 0,
              A4 fallers -4.00  -> bottom 2 = A3, A4 relegated
  Division 2: B1 growers +6.00, B2 mixed +1.4545, B3 flats 0,
              B4 fallers -4.00  -> top 2 = B1, B2 promoted

Plus the boundary-tie rule: when the cut falls inside a §2.8
tied group, the whole group moves (level players are never
split by an arbitrary tiebreak).
"""
import os
import tempfile
import unittest

from app import db as dbmod, divisions, draft, leagues, lifecycle
from app import settlement
from tests.test_lifecycle import (FALLERS, FLATS, GROWERS, T0,
                                  FixtureCG)
from tests.test_settlement import MoneySidecar

EXTRA_FLATS = [f"cg:x{i:02d}" for i in range(10)]
GROUP = "Test Group"


def wallet(tag):
    return f"{tag}Wa11et1111111111111111111111111111111"


A = [wallet(f"A{i}") for i in range(1, 5)]
B = [wallet(f"B{i}") for i in range(1, 5)]
STANDARD_PLAN = {
    0: GROWERS[0:10],                          # +6.00 over the season
    1: GROWERS[10:15] + FALLERS[10:15],        # +1.4545
    2: FLATS[0:10],                            # 0.00
    3: FALLERS[0:10],                          # -4.00
}
STANDARD_CAPTAINS = {0: GROWERS[0], 1: GROWERS[10], 2: FLATS[0],
                     3: FALLERS[0]}


class DivisionTestCase(unittest.TestCase):
    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self._env = dict(os.environ)
        os.environ["DEMO_MODE"] = "1"
        os.environ["DEMO_ROUND_MINUTES"] = "1"
        os.environ["DEMO_PICK_SECONDS"] = "5"
        os.environ["DEMO_CAPTAIN_SECONDS"] = "30"
        os.environ["HOUSE_WALLET_ADDRESS"] = "HouseWallet"
        self.cg = FixtureCG()
        self.sidecar = MoneySidecar()
        self._seed_catalogue()

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self.db_path + suffix)
            except OSError:
                pass

    def _seed_catalogue(self):
        conn = dbmod.connect(self.db_path)
        keys = GROWERS + FALLERS + FLATS + EXTRA_FLATS
        for i, key in enumerate(keys):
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
                (key, 100.0, 0.0, (100 - i) * 1_000_000.0, T0))
        conn.commit()

    def _play_league(self, players, name, division, plan=None,
                     captains=None, settle=True):
        plan = plan or STANDARD_PLAN
        captains = captains or STANDARD_CAPTAINS
        league = leagues.create_league(
            players[0], name, max_players=4, season_group=GROUP,
            division=division, db_path=self.db_path, now=T0)
        lid = league["id"]
        for w in players:
            leagues.join_free(lid, w, db_path=self.db_path, now=T0)
        draft.ensure_draft(lid, db_path=self.db_path, now=T0)
        queues = {players[i]: list(plan[i]) for i in range(4)}
        for _ in range(40):
            state = draft.draft_state(lid, db_path=self.db_path,
                                      now=T0, sidecar=self.sidecar)
            w = state["turn"]["wallet"]
            draft.make_pick(lid, w, queues[w].pop(0),
                            db_path=self.db_path, now=T0)
        for i, w in enumerate(players):
            draft.set_captain(lid, w, captains[i],
                              db_path=self.db_path, now=T0,
                              sidecar=self.sidecar, cg_client=self.cg)
        for rn in (1, 2, 3, 4):
            lifecycle.close_round(lid, rn, self.cg,
                                  db_path=self.db_path, now=T0 + 60 * rn)
        if settle:
            settlement.settle_league(lid, sidecar=self.sidecar,
                                     db_path=self.db_path, now=T0 + 300,
                                     confirmer=lambda s: True)
        return lid

    def _play_group(self):
        d1 = self._play_league(A, "D1 League", "Division 1")
        d2 = self._play_league(B, "D2 League", "Division 2")
        return d1, d2


class TestPromotionRelegation(DivisionTestCase):
    def test_top2_up_bottom2_down(self):
        self._play_group()
        moves = divisions.compute_moves(GROUP, db_path=self.db_path)
        by_wallet = {m["wallet"]: m for m in moves}
        self.assertEqual(len(moves), 4)
        for w in (B[0], B[1]):
            self.assertEqual(by_wallet[w]["direction"], "PROMOTED")
            self.assertEqual(by_wallet[w]["to_division"], "Division 1")
        for w in (A[2], A[3]):
            self.assertEqual(by_wallet[w]["direction"], "RELEGATED")
            self.assertEqual(by_wallet[w]["to_division"], "Division 2")
        self.assertNotIn(A[0], by_wallet)
        self.assertNotIn(B[3], by_wallet)

    def test_apply_records_moves_and_next_season_assignments(self):
        self._play_group()
        recorded = divisions.apply_season_moves(GROUP,
                                                db_path=self.db_path,
                                                now=T0 + 400)
        self.assertEqual(len(recorded), 4)
        # Idempotent: applying again records nothing new.
        again = divisions.apply_season_moves(GROUP,
                                             db_path=self.db_path,
                                             now=T0 + 500)
        self.assertEqual(len(again), 4)
        assignments = divisions.next_season_assignments(
            GROUP, db_path=self.db_path)
        self.assertEqual(assignments[B[0]], "Division 1")
        self.assertEqual(assignments[B[1]], "Division 1")
        self.assertEqual(assignments[A[2]], "Division 2")
        self.assertEqual(assignments[A[3]], "Division 2")
        self.assertEqual(assignments[A[0]], "Division 1")
        self.assertEqual(assignments[B[2]], "Division 2")

    def test_unsettled_group_refuses(self):
        self._play_league(A, "D1 League", "Division 1")
        self._play_league(B, "D2 League", "Division 2", settle=False)
        with self.assertRaises(divisions.DivisionError):
            divisions.compute_moves(GROUP, db_path=self.db_path)

    def test_single_division_group_has_no_moves(self):
        self._play_league(A, "Only League", "Division 1")
        self.assertEqual(
            divisions.compute_moves(GROUP, db_path=self.db_path), [])

    def test_division_table_shape(self):
        self._play_group()
        table = divisions.division_table(GROUP, db_path=self.db_path)
        self.assertEqual([d["division"] for d in table["divisions"]],
                         ["Division 1", "Division 2"])
        d1 = table["divisions"][0]["standings"]
        self.assertEqual(d1["groups"][0], [A[0]])
        self.assertAlmostEqual(d1["totals"][A[0]], 6.0, places=6)


class TestBoundaryTie(DivisionTestCase):
    def test_tied_group_at_the_cut_moves_whole(self):
        # Division 1: +6.00, then TWO players level on 0.00, then
        # -4.00. The relegation cut (bottom 2 places) lands inside
        # the tied pair — both move, with the -4.00 player.
        plan = {0: GROWERS[0:10], 1: FLATS[0:10],
                2: EXTRA_FLATS[0:10], 3: FALLERS[0:10]}
        captains = {0: GROWERS[0], 1: FLATS[0], 2: EXTRA_FLATS[0],
                    3: FALLERS[0]}
        self._play_league(A, "D1 League", "Division 1", plan=plan,
                          captains=captains)
        self._play_league(B, "D2 League", "Division 2")
        moves = divisions.compute_moves(GROUP, db_path=self.db_path)
        relegated = {m["wallet"] for m in moves
                     if m["direction"] == "RELEGATED"}
        self.assertEqual(relegated, {A[1], A[2], A[3]})


class TestManualSwap(DivisionTestCase):
    def test_admin_manual_swap_records_a_move(self):
        self._play_group()
        move = divisions.manual_swap(GROUP, B[2], "Division 1",
                                     db_path=self.db_path, now=T0 + 400)
        self.assertEqual(move["direction"], "PROMOTED")
        self.assertIn("admin manual swap", move["basis"])
        assignments = divisions.next_season_assignments(
            GROUP, db_path=self.db_path)
        self.assertEqual(assignments[B[2]], "Division 1")
        with self.assertRaises(divisions.DivisionError):
            divisions.manual_swap(GROUP, B[2], "Division 1",
                                  db_path=self.db_path, now=T0 + 401)
        with self.assertRaises(divisions.DivisionError):
            divisions.manual_swap(GROUP, "NobodyWallet", "Division 1",
                                  db_path=self.db_path, now=T0 + 401)


if __name__ == "__main__":
    unittest.main()
