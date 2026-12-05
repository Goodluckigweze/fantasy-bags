"""Tests: round lifecycle + live scoring (spec §2.4, §3.4, §5.3,
§8.2, §12 Day 5).

A full DEMO_MODE season on a stub CoinGecko client. Prices are
compounding series fixed in the fixture — growers +2% per round,
fallers -1% per round, flats 0% — so every expected score is
hand-computable:

  P1: 10 growers, captain a grower  -> +1.50% per round
  P2: 10 fallers, captain a faller  -> -1.00% per round
  P3: 5 growers + 5 fallers, captain a grower
      -> (5x1.5 + 5x(-1) + 1.5)/11 = 4/11 = +0.3636...% per round
  P4: 10 flats                      ->  0.00% per round

Lock is at 2023-11-14 23:58:00 UTC and rounds are 60 s (demo), so
round closes land on both sides of UTC midnight — the fixture's
history figures are per-date, each within 2% of the ladder prices
they cross-check (the §5.3 gate stays shut unless a test opens it).
"""
import os
import tempfile
import time
import unittest
from pathlib import Path

from app import db as dbmod
from app import draft, jobs, leagues, lifecycle, scoring

T0 = 1_700_006_280  # 2023-11-14 23:58:00 UTC
CREATOR = "CreatorWa11et1111111111111111111111111111111"
PLAYERS = [CREATOR] + [
    f"P{i}ayerWa11et111111111111111111111111111111" for i in range(2, 5)]
P1, P2, P3, P4 = PLAYERS

GROWERS = [f"cg:g{i:02d}" for i in range(15)]
FALLERS = [f"cg:f{i:02d}" for i in range(15)]
FLATS = [f"cg:z{i:02d}" for i in range(10)]
PLAN = {
    P1: GROWERS[0:10],
    P2: FALLERS[0:10],
    P3: GROWERS[10:15] + FALLERS[10:15],
    P4: FLATS[0:10],
}
CAPTAINS = {P1: GROWERS[0], P2: FALLERS[0], P3: GROWERS[10], P4: FLATS[0]}


def series_price(key, ts):
    """The fixture's price for an asset at a timestamp: rounds are
    60 s from T0; growers compound x1.015/round, fallers x0.99.
    k is fractional so mid-round timestamps price mid-move."""
    k = max(0.0, (ts - T0) / 60.0)
    if key in GROWERS:
        return 100.0 * (1.015 ** k)
    if key in FALLERS:
        return 100.0 * (0.99 ** k)
    return 100.0


class FixtureCG:
    """Stub CoinGecko client: range points every 30 s from the
    series; history = the series price mid-round for that date
    (within 2% of every ladder price it cross-checks)."""

    def __init__(self):
        self.markets_calls = 0
        self.history_override = {}  # (cg_id, date) -> price

    def market_chart_range(self, cg_id, from_ts, to_ts):
        key = f"cg:{cg_id}"
        pts = []
        t = from_ts - (from_ts % 30)
        while t <= to_ts:
            pts.append([t * 1000, series_price(key, t)])
            t += 30
        return {"prices": pts}

    def coin_history(self, cg_id, date_str):
        if (cg_id, date_str) in self.history_override:
            v = self.history_override[(cg_id, date_str)]
            return {"market_data": {"current_price": {"usd": v}}}
        key = f"cg:{cg_id}"
        # A figure for the date that stays within the 2% gate of
        # every ladder price on that date: half a round in for the
        # 14th (open 100 / close ~101.5), 3 rounds in for the 15th
        # (closes at rounds 2-4, all within ~1.5% of it).
        ts = T0 + 30 if date_str == "14-11-2023" else T0 + 180
        return {"market_data": {"current_price":
                                {"usd": series_price(key, ts)}}}

    def coins_markets(self, ids=None, ttl=None, **kw):
        self.markets_calls += 1
        return [{"id": i, "current_price": self._market_price(i)}
                for i in (ids or [])]

    def _market_price(self, cg_id):
        return series_price(f"cg:{cg_id}", T0 + 30)  # mid-round-1

    def onchain_token_price(self, addresses, ttl=None):
        return {"data": {"attributes": {"token_prices": {}}}}

    def calls_today(self):
        return 0


class FakeSidecar:
    def __init__(self):
        self.memos = []

    def memo(self, memo_text):
        self.memos.append(memo_text)
        return {"signature": "FakeMemoSig", "status": "confirmed"}


class LifecycleTestCase(unittest.TestCase):
    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self._env = dict(os.environ)
        os.environ["DEMO_MODE"] = "1"
        os.environ["DEMO_ROUND_MINUTES"] = "1"
        os.environ["DEMO_PICK_SECONDS"] = "5"
        os.environ["DEMO_CAPTAIN_SECONDS"] = "30"
        self.cg = FixtureCG()
        self.sidecar = FakeSidecar()
        self._seed_catalogue()
        self.league = self._locked_league()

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
        for i, key in enumerate(GROWERS + FALLERS + FLATS):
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

    def _locked_league(self):
        league = leagues.create_league(CREATOR, "Lifecycle Test",
                                       max_players=4, db_path=self.db_path,
                                       now=T0)
        for w in PLAYERS:
            leagues.join_free(league["id"], w, db_path=self.db_path, now=T0)
        lid = league["id"]
        draft.ensure_draft(lid, db_path=self.db_path, now=T0)
        plan = {w: list(keys) for w, keys in PLAN.items()}
        for _ in range(40):
            state = draft.draft_state(lid, db_path=self.db_path, now=T0,
                                      sidecar=self.sidecar)
            wallet = state["turn"]["wallet"]
            draft.make_pick(lid, wallet, plan[wallet].pop(0),
                            db_path=self.db_path, now=T0)
        for w in PLAYERS:
            draft.set_captain(lid, w, CAPTAINS[w], db_path=self.db_path,
                              now=T0, sidecar=self.sidecar,
                              cg_client=self.cg)
        league = leagues.get_league(lid, db_path=self.db_path)
        self.assertEqual(league["state"], "LIVE")
        self.assertEqual(league["lock_time"], T0)
        return league

    def close(self, round_no, at=None):
        return lifecycle.close_round(
            self.league["id"], round_no, self.cg, db_path=self.db_path,
            now=T0 + 60 * round_no if at is None else at)


class TestLockSnapshot(LifecycleTestCase):
    def test_open_snapshot_came_through_the_ladder(self):
        rows = lifecycle.snapshots.snapshot_rows(
            self.league["id"], "OPEN", 1, db_path=self.db_path)
        self.assertEqual(len(rows), 40)
        for r in rows:
            self.assertEqual(r["source_step"],
                             "ladder-1 market_chart/range")
            self.assertAlmostEqual(r["price_usd"], 100.0)
            self.assertEqual(r["disputed"], 0)
        self.assertTrue(draft.verify_draft(
            self.league["id"], db_path=self.db_path)["hash_matches"])


class TestRoundClose(LifecycleTestCase):
    def test_round_one_scores_hand_computed(self):
        result = self.close(1)
        self.assertEqual(result["status"], "closed")
        s = result["scores"]
        self.assertAlmostEqual(s[P1], 1.5, places=6)
        self.assertAlmostEqual(s[P2], -1.0, places=6)
        self.assertAlmostEqual(s[P3], 4.0 / 11, places=6)
        self.assertAlmostEqual(s[P4], 0.0, places=6)
        # Round 2 opened, chained from the same pull (§5.3).
        states = {r["round_no"]: r["state"] for r in
                  lifecycle.round_states(self.league["id"],
                                         db_path=self.db_path)}
        self.assertEqual(states[1], "CLOSED")
        self.assertEqual(states[2], "OPEN")
        close_rows = lifecycle.snapshots.snapshot_rows(
            self.league["id"], "CLOSE", 1, db_path=self.db_path)
        open_rows = lifecycle.snapshots.snapshot_rows(
            self.league["id"], "OPEN", 2, db_path=self.db_path)
        self.assertEqual(
            {r["asset_key"]: r["price_usd"] for r in close_rows},
            {r["asset_key"]: r["price_usd"] for r in open_rows})
        # Bag values: P1's 11 units all +1.5% -> $11,165 of paper.
        frozen = lifecycle.frozen_rounds(self.league["id"],
                                         db_path=self.db_path)
        self.assertAlmostEqual(frozen[1][P1][1]["bag_value_usd"],
                               11165.0, places=4)

    def test_close_is_idempotent(self):
        first = self.close(1)
        again = self.close(1)
        self.assertEqual(again["status"], "already_closed")
        self.assertEqual(again["scores"], first["scores"])

    def test_full_season_freezes_in_settling(self):
        actions = lifecycle.boundary_settler(
            self.cg, db_path=self.db_path, now=T0 + 240,
            league_id=self.league["id"])
        self.assertEqual([a["round_no"] for a in actions], [1, 2, 3, 4])
        league = leagues.get_league(self.league["id"],
                                    db_path=self.db_path)
        self.assertEqual(league["state"], "SETTLING")
        final = lifecycle.final_standings(self.league["id"],
                                          db_path=self.db_path)
        # Four identical rounds: P1 +6, P3 +16/11, P4 0, P2 -4.
        self.assertAlmostEqual(final["totals"][P1], 6.0, places=6)
        self.assertAlmostEqual(final["totals"][P3], 16.0 / 11,
                               places=6)
        self.assertAlmostEqual(final["totals"][P4], 0.0, places=6)
        self.assertAlmostEqual(final["totals"][P2], -4.0, places=6)
        self.assertEqual(final["groups"], [[P1], [P3], [P4], [P2]])
        # The frozen groups feed the §2.8 split directly (Day 6).
        rake, prizes = scoring.prizes_for_standings(
            final["groups"], 20_000_000)
        self.assertEqual(rake, 2_000_000)
        self.assertEqual(prizes[P1], (1, 10_800_000))
        self.assertEqual(prizes[P3], (2, 5_400_000))
        self.assertEqual(prizes[P4], (3, 1_800_000))


class TestBoost(LifecycleTestCase):
    def test_boost_doubles_the_armed_round_only(self):
        self.close(1)
        lifecycle.arm_boost(self.league["id"], P2, 3,
                            db_path=self.db_path, now=T0 + 90)
        self.close(2)
        result = self.close(3)
        # P2's round 3: -1.00% doubled -> -2.00%; round 2 untouched.
        self.assertAlmostEqual(result["scores"][P2], -2.0, places=6)
        frozen = lifecycle.frozen_rounds(self.league["id"],
                                         db_path=self.db_path)
        self.assertAlmostEqual(frozen[2][P2][0], -1.0, places=6)
        self.assertTrue(frozen[3][P2][1]["boost"])

    def test_late_arm_rejected(self):
        # Round 1 opened at lock (T0) — arming for it at T0+30 is late.
        with self.assertRaises(lifecycle.LifecycleError):
            lifecycle.arm_boost(self.league["id"], P1, 1,
                                db_path=self.db_path, now=T0 + 30)

    def test_second_boost_rejected(self):
        lifecycle.arm_boost(self.league["id"], P1, 2,
                            db_path=self.db_path, now=T0 + 30)
        with self.assertRaises(lifecycle.LifecycleError):
            lifecycle.arm_boost(self.league["id"], P1, 3,
                                db_path=self.db_path, now=T0 + 30)

    def test_non_player_cannot_arm(self):
        with self.assertRaises(lifecycle.LifecycleError):
            lifecycle.arm_boost(self.league["id"], "OutsiderWallet", 2,
                                db_path=self.db_path, now=T0 + 30)


class TestLiveScoring(LifecycleTestCase):
    def test_live_table_mid_round(self):
        payload = lifecycle.live_scores(self.league["id"], self.cg,
                                        db_path=self.db_path, now=T0 + 30)
        self.assertEqual(payload["round_no"], 1)
        self.assertTrue(payload["provisional"])
        self.assertTrue(payload["demo_mode"])
        by_wallet = {s["wallet"]: s for s in payload["standings"]}
        # Mid-round prices are the +30s series points (half a
        # round of move): growers at 100 x 1.015^0.5, so P1's
        # provisional score is (1.015^0.5 - 1) x 100.
        p1 = by_wallet[P1]
        self.assertEqual(p1["rank"], 1)
        self.assertAlmostEqual(p1["round_score_pct"],
                               (1.015 ** 0.5 - 1) * 100, places=4)
        self.assertAlmostEqual(by_wallet[P4]["round_score_pct"], 0.0)
        self.assertLess(by_wallet[P2]["round_score_pct"], 0.0)
        cap = [p for p in p1["picks"] if p["is_captain"]][0]
        self.assertEqual(cap["asset_key"], CAPTAINS[P1])
        self.assertEqual(cap["weight"], 2)
        # Ordering: growers > mixed > flats > fallers.
        order = [s["wallet"] for s in payload["standings"]]
        self.assertEqual(order, [P1, P3, P4, P2])

    def test_live_scores_fall_back_to_latest_open_round(self):
        # Round 1 closed (round 2 chained open), round 2 not yet
        # closed: at T0+150 the CLOCK says round 3, but round 3 has
        # no open snapshot — the live table must stay on round 2,
        # the latest round whose opening prices exist.
        self.close(1)
        payload = lifecycle.live_scores(self.league["id"], self.cg,
                                        db_path=self.db_path, now=T0 + 150)
        self.assertEqual(payload["round_no"], 2)

    def test_tick_uses_one_batched_call_set(self):
        result = jobs.live_tick(self.cg, db_path=self.db_path, now=T0 + 30)
        self.assertEqual(result["leagues"], 1)
        # All 40 cg ids across the league went in ONE markets call.
        self.assertEqual(self.cg.markets_calls, 1)
        stored = lifecycle.stored_live_scores(
            self.league["id"], 1, db_path=self.db_path, now=T0 + 40)
        self.assertIsNotNone(stored)
        self.assertTrue(stored["from_tick"])


class TestDisputePause(LifecycleTestCase):
    def test_disputed_close_pauses_then_resolves(self):
        self.close(1)
        # Corrupt the cross-check for one of P1's growers at the
        # round-2 close date: primary will be 103.0225, history
        # 110 -> 6.4% gap -> the round must pause, not settle.
        self.cg.history_override[("g00", "15-11-2023")] = 110.0
        result = lifecycle.close_round(self.league["id"], 2, self.cg,
                                       db_path=self.db_path, now=T0 + 120)
        self.assertEqual(result["status"], "paused_dispute")
        self.assertEqual(result["disputed"], ["cg:g00"])
        frozen = lifecycle.frozen_rounds(self.league["id"],
                                         db_path=self.db_path)
        self.assertNotIn(2, frozen)  # nothing froze on a dispute
        states = {r["round_no"]: r for r in
                  lifecycle.round_states(self.league["id"],
                                         db_path=self.db_path)}
        self.assertEqual(states[2]["state"], "PAUSED_DISPUTE")
        self.assertIn("g00", states[2]["note"])
        # The settler will not walk past the pause.
        actions = lifecycle.boundary_settler(
            self.cg, db_path=self.db_path, now=T0 + 240,
            league_id=self.league["id"])
        self.assertEqual(actions, [])
        # Admin adopts the cross-check figure (§8.3): g00's close
        # becomes 110.0, and the round completes with the decision
        # written on the row.
        done = lifecycle.resolve_dispute(self.league["id"], 2, self.cg,
                                         choice="crosscheck",
                                         db_path=self.db_path,
                                         now=T0 + 130)
        self.assertEqual(done["status"], "closed")
        row = [r for r in lifecycle.snapshots.snapshot_rows(
            self.league["id"], "CLOSE", 2, db_path=self.db_path)
            if r["asset_key"] == "cg:g00"][0]
        self.assertEqual(row["price_usd"], 110.0)
        self.assertEqual(row["disputed"], 0)
        self.assertIn("admin resolution", row["source_step"])
        frozen = lifecycle.frozen_rounds(self.league["id"],
                                         db_path=self.db_path)
        self.assertIn(2, frozen)


if __name__ == "__main__":
    unittest.main()
