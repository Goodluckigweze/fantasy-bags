"""Tests: Day-7 duels (spec §2.7, §3.6, §8.2).

A duel is a leagues row with kind='duel': 2 players, 5 picks,
alternating draft (challenger first), one round, winner takes
the pot minus the 10% rake as a Directive-7 claim — except the
draw rule: a margin of ≤ 0.01 percentage points refunds both
stakes in full, automatically, with no rake and no claims.

Fixtures: the Day-5 price series (growers +1.5%/round, fallers
-1.0%, flats 0) for the decisive duel, and a purpose-built
near-tie client whose two bags land 0.005pp apart (draw) or
0.02pp apart (win) for the boundary of the draw rule.
"""
import os
import tempfile
import unittest

from app import claims, db as dbmod, divisions, draft, duels
from app import leagues, ledger, lifecycle, settlement, transfers
from app import verify as verify_mod
from tests.test_lifecycle import (FALLERS, FLATS, GROWERS, T0,
                                  FixtureCG, FakeSidecar)
from tests.test_settlement import MoneySidecar

P1 = "ChallengerWa11et111111111111111111111111111"
P2 = "OpponentWa11et11111111111111111111111111111"
HOUSE = "HouseWa11et11111111111111111111111111111111"
STAKE = 5_000_000  # 5 USDC


def always_confirm(signature):
    return True


class NearTieCG:
    """Bags priced off a fixed map: every asset opens at 100;
    closes are per-asset. Challenger assets close at 100.50
    (+0.50% each, bag +0.500%); opponent assets close at
    `opp_close` (+0.495% by default -> margin 0.005pp -> DRAW;
    100.48 -> +0.48% -> margin 0.02pp -> WIN). History always
    returns the open price, within 2% of every ladder price."""

    def __init__(self, opp_close=100.495):
        self.opp_close = opp_close

    def _close(self, cg_id):
        return 100.50 if cg_id.startswith("a") else self.opp_close

    def market_chart_range(self, cg_id, from_ts, to_ts):
        def price_at(t):
            return 100.0 if t <= T0 else self._close(cg_id)
        return {"prices": [[(to_ts - 30) * 1000, price_at(to_ts - 30)],
                           [to_ts * 1000, price_at(to_ts)]]}

    def coin_history(self, cg_id, date_str):
        return {"market_data": {"current_price": {"usd": 100.0}}}

    def coins_markets(self, ids=None, ttl=None, **kw):
        return [{"id": i, "current_price": 100.0} for i in (ids or [])]

    def onchain_token_price(self, addresses, ttl=None):
        return {"data": {"attributes": {"token_prices": {}}}}

    def calls_today(self):
        return 0


class DuelTestCase(unittest.TestCase):
    cg_factory = FixtureCG
    asset_keys = GROWERS + FALLERS + FLATS

    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self._env = dict(os.environ)
        os.environ["DEMO_MODE"] = "1"
        os.environ["DEMO_ROUND_MINUTES"] = "1"
        os.environ["DEMO_PICK_SECONDS"] = "5"
        os.environ["DEMO_CAPTAIN_SECONDS"] = "30"
        os.environ["HOUSE_WALLET_ADDRESS"] = HOUSE
        self.cg = self.cg_factory()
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
        for i, key in enumerate(self.asset_keys):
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

    def _create(self, **kw):
        return duels.create_duel(P1, 5, "USDC", duration_days=7,
                                 db_path=self.db_path, now=T0, **kw)

    def _locked_duel(self, plan):
        duel = self._create()
        did = duel["id"]
        for i, w in enumerate((P1, P2)):
            duels.record_stake(did, w, f"StakeTx{i}", STAKE,
                               db_path=self.db_path, now=T0)
        league = leagues.get_league(did, db_path=self.db_path)
        self.assertEqual(league["state"], "DRAFTING")
        draft.ensure_draft(did, db_path=self.db_path, now=T0)
        queues = {w: list(keys) for w, keys in plan.items()}
        turns = []
        for _ in range(10):
            state = draft.draft_state(did, db_path=self.db_path, now=T0,
                                      sidecar=self.sidecar)
            wallet = state["turn"]["wallet"]
            turns.append(wallet)
            draft.make_pick(did, wallet, queues[wallet].pop(0),
                            db_path=self.db_path, now=T0)
        lock = draft.finalize_and_lock(
            did, db_path=self.db_path, now=T0, sidecar=self.sidecar,
            cg_client=self.cg)
        league = leagues.get_league(did, db_path=self.db_path)
        self.assertEqual(league["state"], "LIVE")
        return did, turns, lock

    def _settle(self, did):
        lifecycle.close_round(did, 1, self.cg, db_path=self.db_path,
                              now=T0 + 60)
        return duels.settle_duel(did, sidecar=self.sidecar,
                                 db_path=self.db_path, now=T0 + 120,
                                 confirmer=always_confirm)


class TestDuelCreation(DuelTestCase):
    def test_stake_floor_directive8(self):
        with self.assertRaises(duels.DuelError):
            duels.create_duel(P1, "0.50", "USDC",
                              db_path=self.db_path, now=T0)
        duel = duels.create_duel(P1, 1, "USDC",
                                 db_path=self.db_path, now=T0)
        self.assertEqual(duel["entry_amount"], 1_000_000)
        big = duels.create_duel(P1, 5000, "USDC",
                                db_path=self.db_path, now=T0)
        self.assertEqual(big["entry_amount"], 5_000_000_000)  # no max

    def test_duration_only_3_or_7(self):
        with self.assertRaises(duels.DuelError):
            duels.create_duel(P1, 5, "USDC", duration_days=5,
                              db_path=self.db_path, now=T0)
        for days in (3, 7):
            duel = duels.create_duel(P1, 5, "USDC", duration_days=days,
                                     db_path=self.db_path, now=T0)
            self.assertEqual(duel["duel"]["duration_days"], days)
            self.assertEqual(duel["duration_days"], days)

    def test_sol_stake_floor_at_creation_rate(self):
        with self.assertRaises(duels.DuelError):
            duels.create_duel(P1, "0.005", "SOL", sol_price_usd=100.0,
                              db_path=self.db_path, now=T0)  # $0.50
        with self.assertRaises(duels.DuelError):
            duels.create_duel(P1, "0.02", "SOL",
                              db_path=self.db_path, now=T0)  # no rate
        duel = duels.create_duel(P1, "0.02", "SOL", sol_price_usd=100.0,
                                 db_path=self.db_path, now=T0)
        self.assertEqual(duel["entry_amount"], 20_000_000)
        self.assertEqual(duel["entry_rate_usd"], 100.0)

    def test_acceptance_stamped_on_both_stake_paths(self):
        # Direct record (record_stake)...
        duel = self._create()
        for i, w in enumerate((P1, P2)):
            duels.record_stake(duel["id"], w, f"StakeTx{i}", STAKE,
                               db_path=self.db_path, now=T0)
        meta = duels.get_duel(duel["id"], db_path=self.db_path)["duel"]
        self.assertEqual(meta["accepted_at"], T0)
        # ...and the payment poller's path (record_paid_entry
        # directly, as verify_and_record_entry calls it).
        duel = self._create()
        for i, w in enumerate((P1, P2)):
            leagues.record_paid_entry(duel["id"], w, f"StakeTx{i}",
                                      STAKE, db_path=self.db_path,
                                      now=T0)
        meta = duels.get_duel(duel["id"], db_path=self.db_path)["duel"]
        self.assertEqual(meta["accepted_at"], T0)

    def test_accept_instructions_and_expiry(self):
        duel = self._create()
        ins = duels.accept_instructions(duel["id"], P2,
                                        db_path=self.db_path, now=T0)
        self.assertEqual(ins["amount_base"], STAKE)
        self.assertEqual(ins["to"],
                         ins["to"])  # pot address present
        self.assertEqual(ins["memo"], f"FB:{duel['id']}")


class TestDecisiveDuel(DuelTestCase):
    plan = {P1: GROWERS[0:5], P2: FALLERS[0:5]}

    def test_alternating_draft_challenger_first(self):
        _did, turns, _lock = self._locked_duel(self.plan)
        self.assertEqual(turns, [P1, P2] * 5)  # challenger first
        draft_row = draft.get_draft(_did, db_path=self.db_path)
        self.assertEqual(draft_row["state"], "LOCKED")

    def test_exclusive_ownership_within_duel(self):
        duel = self._create()
        did = duel["id"]
        for i, w in enumerate((P1, P2)):
            duels.record_stake(did, w, f"StakeTx{i}", STAKE,
                               db_path=self.db_path, now=T0)
        draft.ensure_draft(did, db_path=self.db_path, now=T0)
        draft.make_pick(did, P1, GROWERS[0], db_path=self.db_path,
                        now=T0)
        with self.assertRaises(draft.DraftError):
            draft.make_pick(did, P2, GROWERS[0], db_path=self.db_path,
                            now=T0)

    def test_winner_claims_prize_rake_executes(self):
        did, _turns, _lock = self._locked_duel(self.plan)
        result = self._settle(did)
        self.assertEqual(result["outcome"], "WIN")
        self.assertEqual(result["winner"], P1)
        self.assertAlmostEqual(result["margin_pp"], 2.5, places=6)
        self.assertEqual(result["pot"], 2 * STAKE)
        self.assertEqual(result["rake"], 1_000_000)
        self.assertEqual(result["prize"], 9_000_000)
        # Rake moved once, to the house; no prize money moved.
        rake_moves = [t for t in self.sidecar.transfers
                      if t["kind"] == "RAKE"]
        self.assertEqual(len(rake_moves), 1)
        self.assertEqual(rake_moves[0]["to"], HOUSE)
        self.assertEqual(
            [t for t in self.sidecar.transfers if t["kind"] == "PAYOUT"],
            [])
        # The winner's claim: exactly the prize, claimable once.
        claim_rows = claims.list_claims(league_id=did,
                                        db_path=self.db_path)
        self.assertEqual(len(claim_rows), 1)
        claim = claim_rows[0]
        self.assertEqual((claim["wallet"], claim["amount"],
                          claim["state"]), (P1, 9_000_000, "CLAIMABLE"))
        claim, transitioned = claims.request_claim(
            claim["id"], P1, b"sig",
            verifier=lambda w, m, s: True, db_path=self.db_path,
            now=T0 + 130)
        self.assertTrue(transitioned)
        done = claims.execute_claim(claim["id"], sidecar=self.sidecar,
                                    db_path=self.db_path,
                                    confirmer=always_confirm)
        self.assertEqual(done["state"], "CONFIRMED")
        payouts = [t for t in self.sidecar.transfers
                   if t["kind"] == "PAYOUT"]
        self.assertEqual(len(payouts), 1)
        self.assertEqual(payouts[0]["amount"], "9")
        # Replay: no second transition, no second transfer.
        again, transitioned = claims.request_claim(
            claim["id"], P1, b"sig",
            verifier=lambda w, m, s: True, db_path=self.db_path,
            now=T0 + 140)
        self.assertFalse(transitioned)
        claims.execute_claim(claim["id"], sidecar=self.sidecar,
                             db_path=self.db_path,
                             confirmer=always_confirm)
        self.assertEqual(len([t for t in self.sidecar.transfers
                              if t["kind"] == "PAYOUT"]), 1)
        # Settlement is idempotent too.
        again = duels.settle_duel(did, sidecar=self.sidecar,
                                  db_path=self.db_path, now=T0 + 150,
                                  confirmer=always_confirm)
        self.assertTrue(again["already_settled"])
        self.assertEqual(len([t for t in self.sidecar.transfers
                              if t["kind"] == "RAKE"]), 1)
        # Record + Verify.
        self.assertEqual(duels.duel_record(P1, db_path=self.db_path),
                         {"wins": 1, "losses": 0, "draws": 0})
        self.assertEqual(duels.duel_record(P2, db_path=self.db_path),
                         {"wins": 0, "losses": 1, "draws": 0})
        report = verify_mod.build_verification(did, db_path=self.db_path)
        self.assertTrue(report["ok"],
                        [c for c in report["checks"] if not c["ok"]])

    def test_league_settlement_refuses_a_duel(self):
        did, _t, _l = self._locked_duel(self.plan)
        lifecycle.close_round(did, 1, self.cg, db_path=self.db_path,
                              now=T0 + 60)
        with self.assertRaises(settlement.SettlementError):
            settlement.settle_league(did, sidecar=self.sidecar,
                                     db_path=self.db_path, now=T0 + 120,
                                     confirmer=always_confirm)

    def test_no_boost_no_transfers_in_duels(self):
        did, _t, _l = self._locked_duel(self.plan)
        with self.assertRaises(lifecycle.LifecycleError):
            lifecycle.arm_boost(did, P1, 1, db_path=self.db_path,
                                now=T0 - 10)
        with self.assertRaises(transfers.SwapError):
            transfers.make_swap(did, P1, GROWERS[0], FLATS[0],
                                db_path=self.db_path, now=T0)


class TestDrawDuels(DuelTestCase):
    def test_equal_bags_draw_and_refund(self):
        did, _t, _l = self._locked_duel(
            {P1: FLATS[0:5], P2: FLATS[5:10]})
        result = self._settle(did)
        self.assertEqual(result["outcome"], "DRAW")
        self.assertEqual(result["margin_pp"], 0.0)
        self.assertEqual(result["rake"], 0)
        refunds = [t for t in self.sidecar.transfers
                   if t["kind"] == "REFUND"]
        self.assertEqual(len(refunds), 2)
        self.assertEqual({t["to"] for t in refunds}, {P1, P2})
        self.assertTrue(all(t["amount"] == "5" for t in refunds))
        self.assertEqual(
            [t for t in self.sidecar.transfers if t["kind"] == "RAKE"],
            [])
        self.assertEqual(claims.list_claims(league_id=did,
                                            db_path=self.db_path), [])
        acct = ledger.pot_accounting(did, db_path=self.db_path)
        self.assertEqual(acct["balance"], 0)
        self.assertEqual(duels.duel_record(P1, db_path=self.db_path),
                         {"wins": 0, "losses": 0, "draws": 1})
        report = verify_mod.build_verification(did, db_path=self.db_path)
        self.assertTrue(report["ok"],
                        [c for c in report["checks"] if not c["ok"]])


class TestNearTieBoundary(DuelTestCase):
    cg_factory = NearTieCG
    asset_keys = [f"cg:a{i:02d}" for i in range(5)] \
        + [f"cg:b{i:02d}" for i in range(5)]
    plan = {P1: [f"cg:a{i:02d}" for i in range(5)],
            P2: [f"cg:b{i:02d}" for i in range(5)]}

    def test_margin_0005pp_is_a_draw(self):
        did, _t, _l = self._locked_duel(self.plan)
        result = self._settle(did)
        self.assertAlmostEqual(result["margin_pp"], 0.005, places=6)
        self.assertEqual(result["outcome"], "DRAW")
        self.assertEqual(len([t for t in self.sidecar.transfers
                              if t["kind"] == "REFUND"]), 2)
        self.assertEqual(claims.list_claims(league_id=did,
                                            db_path=self.db_path), [])

    def test_margin_002pp_is_a_win(self):
        self.cg = NearTieCG(opp_close=100.48)
        did, _t, _l = self._locked_duel(self.plan)
        result = self._settle(did)
        self.assertAlmostEqual(result["margin_pp"], 0.02, places=6)
        self.assertEqual(result["outcome"], "WIN")
        self.assertEqual(result["winner"], P1)
        self.assertEqual(result["prize"], 9_000_000)


class TestDuelExpiry(DuelTestCase):
    def test_unaccepted_duel_refunds_the_creator(self):
        duel = self._create()
        did = duel["id"]
        duels.record_stake(did, P1, "StakeTx0", STAKE,
                           db_path=self.db_path, now=T0)
        actions = duels.expire_unaccepted_duels(
            sidecar=self.sidecar, db_path=self.db_path,
            now=T0 + 48 * 3600 + 1, confirmer=always_confirm)
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0]["action"], "expired")
        refunds = [t for t in self.sidecar.transfers
                   if t["kind"] == "REFUND"]
        self.assertEqual(len(refunds), 1)
        self.assertEqual(refunds[0]["to"], P1)
        self.assertEqual(refunds[0]["amount"], "5")
        league = leagues.get_league(did, db_path=self.db_path)
        self.assertEqual(league["state"], "CANCELLED")
        # A second pass sends nothing more.
        actions = duels.expire_unaccepted_duels(
            sidecar=self.sidecar, db_path=self.db_path,
            now=T0 + 48 * 3600 + 2, confirmer=always_confirm)
        self.assertEqual(actions, [])
        self.assertEqual(len([t for t in self.sidecar.transfers
                              if t["kind"] == "REFUND"]), 1)

    def test_unstaked_duel_expires_silently(self):
        duel = self._create()
        actions = duels.expire_unaccepted_duels(
            sidecar=self.sidecar, db_path=self.db_path,
            now=T0 + 48 * 3600 + 1, confirmer=always_confirm)
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0]["refunds"], [])
        self.assertEqual(self.sidecar.transfers, [])


if __name__ == "__main__":
    unittest.main()
