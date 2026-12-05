"""Tests: Day-8 stress matrix (§13.4) — the scenarios not already
owned by an earlier day's suite.

Already covered elsewhere (re-run, not rewritten):
  S3  transfer window      -> tests/test_transfers.py
  S4  boost + captain      -> tests/test_lifecycle.py, test_scoring.py
  S5  dead pick            -> tests/test_deadpick.py
  S6  near-tie duel        -> tests/test_duels.py
  S7  league fails to fill -> tests/test_settlement.py
                              (test_deadline_runner_cancels_and_refunds)
  S8  settlement integrity -> tests/test_verify.py + claim
                              exactly-once in test_settlement.py /
                              test_audit_fixes.py
  S9  disputed snapshot    -> tests/test_lifecycle.py,
                              test_settlement.py
  S11 double-claim         -> tests/test_audit_fixes.py
  S12 signing failure      -> tests/test_settlement.py
  S13 unclaimed prize      -> tests/test_settlement.py,
                              tests/test_feed.py (the feed event)

Built here:
  S1  concurrency/isolation: 3 leagues + 2 duels live at once in
      different states; ticks and the boundary settler serve all
      of them; no cross-league bleed; every ledger reconciles
      independently.
  S2  a full 8-player draft under the clock: 80 picks, snake
      order, deliberate timeouts (auto-picks), one player
      "disconnecting" for two of their turns and rejoining, and
      the draft locking with its memo commit.
"""
import os
import tempfile
import unittest

from app import db as dbmod, draft, duels, jobs, leagues, ledger
from app import lifecycle, settlement
from tests.test_lifecycle import (CAPTAINS, FALLERS, FLATS, GROWERS,
                                  PLAN, PLAYERS, T0, FixtureCG,
                                  FakeSidecar)
from tests.test_settlement import MoneySidecar, always_confirm

P1, P2, P3, P4 = PLAYERS
ENTRY = 5_000_000


def seed_catalogue(db_path, extra=()):
    conn = dbmod.connect(db_path)
    keys = GROWERS + FALLERS + FLATS + list(extra)
    for i, key in enumerate(keys):
        cg_id = key.split(":", 1)[1]
        conn.execute(
            "INSERT INTO assets(asset_key, kind, cg_id, mint, symbol,"
            " name, image_url, liquidity_usd, priceable, updated_at)"
            " VALUES (?,?,?,?,?,?,NULL,NULL,1,?)",
            (key, "cg", cg_id, None, cg_id.upper(), f"Coin {cg_id}", T0))
        conn.execute(
            "INSERT INTO catalog_prices(asset_key, price_usd,"
            " change_24h_pct, market_cap_usd, fetched_at)"
            " VALUES (?,?,?,?,?)",
            (key, 100.0, 0.0, (200 - i) * 1_000_000.0, T0))
    conn.commit()


def draft_league(db_path, cg, sidecar, creator, players, name,
                 plan=None, **create_kwargs):
    """Create + seat + draft + lock a free league (the Day-5
    fixture flow). Returns the league id, LIVE."""
    league = leagues.create_league(creator, name, max_players=len(players),
                                   db_path=db_path, now=T0, **create_kwargs)
    lid = league["id"]
    for w in players:
        leagues.join_free(lid, w, db_path=db_path, now=T0)
    draft.ensure_draft(lid, db_path=db_path, now=T0)
    plan = plan or PLAN
    queues = {w: list(keys) for w, keys in plan.items()}
    for _ in range(len(players) * 10):
        state = draft.draft_state(lid, db_path=db_path, now=T0,
                                  sidecar=sidecar)
        w = state["turn"]["wallet"]
        draft.make_pick(lid, w, queues[w].pop(0), db_path=db_path, now=T0)
    for w in players:
        draft.set_captain(lid, w, CAPTAINS[w], db_path=db_path, now=T0,
                          sidecar=sidecar, cg_client=cg)
    return lid


class StressTestCase(unittest.TestCase):
    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self._env = dict(os.environ)
        os.environ["DEMO_MODE"] = "1"
        os.environ["DEMO_ROUND_MINUTES"] = "1"
        os.environ["DEMO_PICK_SECONDS"] = "5"
        os.environ["DEMO_CAPTAIN_SECONDS"] = "30"
        os.environ["HOUSE_WALLET_ADDRESS"] = \
            "HouseWa11et11111111111111111111111111111111"
        self.cg = FixtureCG()
        self.sidecar = MoneySidecar()

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self.db_path + suffix)
            except OSError:
                pass


class TestS1ConcurrencyIsolation(StressTestCase):
    def test_five_games_in_five_states(self):
        seed_catalogue(self.db_path)
        # League A: LIVE, round 1 running (free).
        a = draft_league(self.db_path, self.cg, self.sidecar,
                         P1, PLAYERS, "Alpha Live")
        # League B: LOBBY with two seats taken (free).
        b = leagues.create_league(P1, "Bravo Lobby", max_players=4,
                                  db_path=self.db_path, now=T0)
        for w in (P1, P2):
            leagues.join_free(b["id"], w, db_path=self.db_path, now=T0)
        # League C: paid, fully played and settled (SETTLED).
        c = leagues.create_league(P1, "Charlie Paid", entry_amount=5,
                                  entry_asset="USDC", max_players=4,
                                  db_path=self.db_path, now=T0)
        for i, w in enumerate(PLAYERS):
            leagues.record_paid_entry(c["id"], w, f"EntryTx{i}", ENTRY,
                                      db_path=self.db_path, now=T0)
        draft.ensure_draft(c["id"], db_path=self.db_path, now=T0)
        queues = {w: list(keys) for w, keys in PLAN.items()}
        for _ in range(40):
            state = draft.draft_state(c["id"], db_path=self.db_path,
                                      now=T0, sidecar=self.sidecar)
            w = state["turn"]["wallet"]
            draft.make_pick(c["id"], w, queues[w].pop(0),
                            db_path=self.db_path, now=T0)
        for w in PLAYERS:
            draft.set_captain(c["id"], w, CAPTAINS[w],
                              db_path=self.db_path, now=T0,
                              sidecar=self.sidecar, cg_client=self.cg)
        for rn in (1, 2, 3, 4):
            lifecycle.close_round(c["id"], rn, self.cg,
                                  db_path=self.db_path, now=T0 + 60 * rn)
        settlement.settle_league(c["id"], sidecar=self.sidecar,
                                 db_path=self.db_path, now=T0 + 300,
                                 confirmer=always_confirm)
        # Duel D1: both stakes in, drafted, LIVE.
        d1 = duels.create_duel(P1, 2, "USDC", db_path=self.db_path,
                               now=T0)
        for i, w in enumerate((P1, P2)):
            duels.record_stake(d1["id"], w, f"StakeTx{i}", 2_000_000,
                               db_path=self.db_path, now=T0)
        draft.ensure_draft(d1["id"], db_path=self.db_path, now=T0)
        duel_plan = {P1: GROWERS[0:5], P2: FALLERS[0:5]}
        queues = {w: list(keys) for w, keys in duel_plan.items()}
        for _ in range(10):
            state = draft.draft_state(d1["id"], db_path=self.db_path,
                                      now=T0, sidecar=self.sidecar)
            w = state["turn"]["wallet"]
            draft.make_pick(d1["id"], w, queues[w].pop(0),
                            db_path=self.db_path, now=T0)
        draft.finalize_and_lock(d1["id"], db_path=self.db_path, now=T0,
                                sidecar=self.sidecar, cg_client=self.cg)
        # Duel D2: open challenge, only the creator staked (LOBBY).
        d2 = duels.create_duel(P3, 2, "USDC", db_path=self.db_path,
                               now=T0)
        duels.record_stake(d2["id"], P3, "StakeTxSolo", 2_000_000,
                           db_path=self.db_path, now=T0)

        states = {lg["id"]: lg["state"]
                  for lg in leagues.list_leagues(db_path=self.db_path)}
        self.assertEqual(states[a], "LIVE")
        self.assertEqual(states[b["id"]], "LOBBY")
        self.assertEqual(states[c["id"]], "SETTLED")
        self.assertEqual(states[d1["id"]], "LIVE")
        self.assertEqual(states[d2["id"]], "LOBBY")

        # One tick + one boundary pass serve every live game.
        tick = jobs.live_tick(self.cg, db_path=self.db_path, now=T0 + 30)
        self.assertEqual({t["league_id"] for t in tick["ticks"]},
                         {a, d1["id"]})
        jobs.boundary_settler(self.cg, db_path=self.db_path, now=T0 + 60)

        # No bleed: A's frozen round-1 scores are A's players only,
        # with the fixture's hand-computed values.
        frozen = lifecycle.frozen_rounds(a, db_path=self.db_path)
        self.assertEqual(set(frozen[1]), set(PLAYERS))
        self.assertAlmostEqual(frozen[1][P1][0], 1.5, places=6)
        # B never drafted: no picks, no scores, no snapshots.
        conn = dbmod.connect(self.db_path)
        for table, col in (("picks", "league_id"),
                           ("scores", "league_id"),
                           ("price_snapshots", "league_id")):
            n = conn.execute(
                f"SELECT COUNT(*) AS n FROM {table} WHERE {col}=?",
                (b["id"],)).fetchone()["n"]
            self.assertEqual(n, 0, table)
        # D2 is untouched: still an open challenge with one stake.
        self.assertEqual(
            leagues.get_league(d2["id"], db_path=self.db_path)["state"],
            "LOBBY")
        self.assertEqual(
            len(leagues.list_players(d2["id"], db_path=self.db_path)), 1)
        # Every ledger reconciles independently.
        acct_a = ledger.pot_accounting(a, db_path=self.db_path)
        self.assertEqual(acct_a["balance"], 0)  # free league
        acct_c = ledger.pot_accounting(c["id"], db_path=self.db_path)
        self.assertEqual(acct_c["inflows"], 20_000_000)
        self.assertEqual(acct_c["outflows"], 2_000_000)  # rake only
        self.assertEqual(acct_c["balance"], 18_000_000)
        acct_d1 = ledger.pot_accounting(d1["id"], db_path=self.db_path)
        self.assertEqual(acct_d1["balance"], 4_000_000)  # both stakes
        # C's claims belong to C's podium only.
        from app import claims as claims_mod
        c_claims = claims_mod.list_claims(league_id=c["id"],
                                          db_path=self.db_path)
        self.assertEqual({cl["wallet"] for cl in c_claims},
                         {P1, P3, P4})
        self.assertEqual(
            claims_mod.list_claims(league_id=a, db_path=self.db_path),
            [])


class TestS2DraftUnderTheClock(StressTestCase):
    def test_eighty_picks_timeouts_and_a_rejoin(self):
        extras = [f"cg:x{i:02d}" for i in range(60)]
        seed_catalogue(self.db_path, extra=extras)
        players = [f"D{i}PlayerWa11et11111111111111111111111111"
                   for i in range(1, 9)]
        league = leagues.create_league(players[0], "Big Draft Room",
                                       max_players=8,
                                       db_path=self.db_path, now=T0)
        lid = league["id"]
        for w in players:
            leagues.join_free(lid, w, db_path=self.db_path, now=T0)
        self.assertEqual(
            leagues.get_league(lid, db_path=self.db_path)["state"],
            "DRAFTING")
        draft.ensure_draft(lid, db_path=self.db_path, now=T0)
        conn = dbmod.connect(self.db_path)
        order = __import__("json").loads(conn.execute(
            "SELECT order_json FROM drafts WHERE league_id=?",
            (lid,)).fetchone()["order_json"])
        seat_wallet = {p["seat"]: p["wallet"]
                       for p in leagues.list_players(
                           lid, db_path=self.db_path)}
        expected_turns = [seat_wallet[seat] for seat in order]
        # The "disconnected" player: seat 3's wallet. Their turns
        # at pick_order 3 and 14 will expire; every other turn is
        # played by hand, including seat 3's later turns (rejoin).
        ghost = seat_wallet[3]
        ghost_turns = {3, 14}
        now = T0
        timeouts = 0
        for pick_no in range(1, 81):
            state = draft.draft_state(lid, db_path=self.db_path, now=now,
                                      sidecar=self.sidecar)
            turn_wallet = state["turn"]["wallet"]
            self.assertEqual(turn_wallet, expected_turns[pick_no - 1],
                             f"snake order broken at pick {pick_no}")
            if pick_no in ghost_turns:
                self.assertEqual(turn_wallet, ghost)
                deadline = conn.execute(
                    "SELECT turn_deadline FROM drafts"
                    " WHERE league_id=?", (lid,)).fetchone()[
                        "turn_deadline"]
                actions = draft.advance_timeouts(
                    lid, db_path=self.db_path, now=deadline + 1,
                    sidecar=self.sidecar, cg_client=self.cg)
                auto = [a for a in actions if a["type"] == "auto_pick"]
                self.assertEqual(len(auto), 1)
                self.assertEqual(auto[0]["wallet"], ghost)
                now = deadline + 1
                timeouts += 1
                continue
            taken = {p["asset_key"] for p in
                     draft.list_picks(lid, db_path=self.db_path)}
            key = next(k for k in GROWERS + FALLERS + FLATS + extras
                       if k not in taken)
            draft.make_pick(lid, turn_wallet, key, db_path=self.db_path,
                            now=now)
        self.assertEqual(timeouts, 2)
        picks = draft.list_picks(lid, db_path=self.db_path)
        self.assertEqual(len(picks), 80)
        self.assertEqual(len({p["asset_key"] for p in picks}), 80)
        self.assertEqual(
            len([p for p in picks if p["auto_picked"]]), 2)
        self.assertEqual(
            {p["wallet"] for p in picks if p["auto_picked"]}, {ghost})
        self.assertEqual(
            len([p for p in picks if p["wallet"] == ghost]), 10)
        # Captains + lock: the room locks with its memo commit.
        for w in players:
            mine = [p for p in picks if p["wallet"] == w]
            draft.set_captain(lid, w, mine[0]["asset_key"],
                              db_path=self.db_path, now=now,
                              sidecar=self.sidecar, cg_client=self.cg)
        league = leagues.get_league(lid, db_path=self.db_path)
        self.assertEqual(league["state"], "LIVE")
        check = draft.verify_draft(lid, db_path=self.db_path)
        self.assertTrue(check["hash_matches"])


if __name__ == "__main__":
    unittest.main()
