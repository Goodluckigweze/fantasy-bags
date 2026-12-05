"""Tests: draft engine + draft lock (spec §2.3, §3.3, §6.1, §12
Day 4). The catalogue is seeded directly into the assets table —
these tests pin the engine rules (snake order, exclusive
ownership, the clock, auto-pick, captains, the lock), not the
CoinGecko client. The sidecar is faked: it captures the memo text
the lock commits; the real devnet memo path is proven by the
Day-1/Day-2 smokes and the Day-4 gate run.
"""
import hashlib
import json
import os
import tempfile
import threading
import unittest

from app import db as dbmod
from app import draft, leagues

CREATOR = "CreatorWa11et1111111111111111111111111111111"
PLAYERS = [CREATOR] + [
    f"P{i}ayerWa11et111111111111111111111111111111" for i in range(2, 5)]
T0 = 1_700_000_000


class FakeSidecar:
    def __init__(self):
        self.memos = []

    def memo(self, memo_text):
        self.memos.append(memo_text)
        return {"signature": "FakeMemoSig" + str(len(self.memos)),
                "status": "confirmed"}


class DraftTestCase(unittest.TestCase):
    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.sidecar = FakeSidecar()
        self._seed_catalogue()

    def tearDown(self):
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self.db_path + suffix)
            except OSError:
                pass

    def _seed_catalogue(self, n=45):
        conn = dbmod.connect(self.db_path)
        for i in range(n):
            key = f"cg:coin-{i:02d}"
            conn.execute(
                "INSERT INTO assets(asset_key, kind, cg_id, mint, symbol,"
                " name, image_url, liquidity_usd, priceable, updated_at)"
                " VALUES (?,?,?,?,?,?,?,NULL,1,?)",
                (key, "cg", f"coin-{i:02d}", None, f"C{i:02d}",
                 f"Coin {i:02d}", None, T0))
            # Market cap desc with i: coin-00 is the biggest.
            conn.execute(
                "INSERT INTO catalog_prices(asset_key, price_usd,"
                " change_24h_pct, market_cap_usd, fetched_at)"
                " VALUES (?,?,?,?,?)",
                (key, 100.0 + i, float(i % 7) - 3.0,
                 (n - i) * 1_000_000.0, T0))
        # One unpriceable asset: in the data, never draftable.
        conn.execute(
            "INSERT INTO assets(asset_key, kind, cg_id, mint, symbol,"
            " name, image_url, liquidity_usd, priceable, updated_at)"
            " VALUES ('cg:dead-coin','cg','dead-coin',NULL,'DEAD',"
            " 'Dead Coin',NULL,NULL,0,?)", (T0,))
        conn.commit()

    def _league_in_draft(self, now=T0):
        league = leagues.create_league(
            CREATOR, "Draft Test", max_players=4, db_path=self.db_path,
            now=now)
        for w in PLAYERS:
            leagues.join_free(league["id"], w, db_path=self.db_path, now=now)
        league = leagues.get_league(league["id"], db_path=self.db_path)
        self.assertEqual(league["state"], "DRAFTING")
        return league

    def _turn_wallet(self, league_id, now=T0):
        state = draft.draft_state(league_id, db_path=self.db_path, now=now,
                                  sidecar=self.sidecar)
        return state["turn"]["wallet"] if state["turn"] else None

    def _pick_first_available(self, league_id, now=T0):
        wallet = self._turn_wallet(league_id, now)
        asset = draft.available_assets(league_id, db_path=self.db_path)[0]
        return draft.make_pick(league_id, wallet, asset["id"],
                               db_path=self.db_path, now=now)

    def _run_full_draft(self, league_id, now=T0):
        for _ in range(40):
            self._pick_first_available(league_id, now)
        state = draft.draft_state(league_id, db_path=self.db_path, now=now,
                                  sidecar=self.sidecar)
        self.assertEqual(state["draft"]["state"], "CAPTAIN")
        return state


class TestSnakeOrder(unittest.TestCase):
    def test_snake_order_four_players(self):
        order = draft.build_order(4, 10)
        self.assertEqual(len(order), 40)
        self.assertEqual(order[:8], [1, 2, 3, 4, 4, 3, 2, 1])
        self.assertEqual(order[8:12], [1, 2, 3, 4])
        for seat in (1, 2, 3, 4):
            self.assertEqual(order.count(seat), 10)

    def test_duel_order_alternates_challenger_first(self):
        self.assertEqual(draft.build_order(2, 5, kind="duel"),
                         [1, 2] * 5)


class TestDraftFlow(DraftTestCase):
    def test_full_draft_reaches_captain_window(self):
        league = self._league_in_draft()
        state = self._run_full_draft(league["id"])
        picks = draft.list_picks(league["id"], db_path=self.db_path)
        self.assertEqual(len(picks), 40)
        self.assertEqual(len({p["asset_key"] for p in picks}), 40)
        for w in PLAYERS:
            self.assertEqual(
                len([p for p in picks if p["wallet"] == w]), 10)
        self.assertIsNotNone(state["captain_seconds_left"])

    def test_out_of_turn_pick_rejected(self):
        league = self._league_in_draft()
        draft.ensure_draft(league["id"], db_path=self.db_path, now=T0)
        with self.assertRaises(draft.DraftError):
            draft.make_pick(league["id"], PLAYERS[1], "cg:coin-00",
                            db_path=self.db_path, now=T0)

    def test_exclusive_ownership_rejected(self):
        league = self._league_in_draft()
        first = self._pick_first_available(league["id"])
        nxt = self._turn_wallet(league["id"])
        with self.assertRaises(draft.DraftError) as ctx:
            draft.make_pick(league["id"], nxt, first["asset_key"],
                            db_path=self.db_path, now=T0)
        self.assertIn("exclusive ownership", str(ctx.exception))

    def test_unpriceable_and_unknown_assets_rejected(self):
        league = self._league_in_draft()
        draft.ensure_draft(league["id"], db_path=self.db_path, now=T0)
        with self.assertRaises(draft.DraftError):
            draft.make_pick(league["id"], CREATOR, "cg:dead-coin",
                            db_path=self.db_path, now=T0)
        with self.assertRaises(draft.DraftError):
            draft.make_pick(league["id"], CREATOR, "cg:nope",
                            db_path=self.db_path, now=T0)

    def test_concurrent_same_asset_exactly_one_winner(self):
        league = self._league_in_draft()
        draft.ensure_draft(league["id"], db_path=self.db_path, now=T0)
        barrier = threading.Barrier(2)
        results, errors = [], []

        def attempt():
            barrier.wait()
            try:
                results.append(draft.make_pick(
                    league["id"], CREATOR, "cg:coin-00",
                    db_path=self.db_path, now=T0))
            except draft.DraftError as e:
                errors.append(str(e))

        threads = [threading.Thread(target=attempt) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(results), 1)
        self.assertEqual(len(errors), 1)
        picks = [p for p in draft.list_picks(league["id"],
                                             db_path=self.db_path)
                 if p["asset_key"] == "cg:coin-00"]
        self.assertEqual(len(picks), 1)


class TestAutoPick(DraftTestCase):
    def _expire_turn(self, league_id):
        conn = dbmod.connect(self.db_path)
        conn.execute("UPDATE drafts SET turn_deadline=? WHERE league_id=?",
                     (T0 - 1, league_id))
        conn.commit()

    def test_timeout_auto_picks_highest_ranked(self):
        league = self._league_in_draft()
        draft.ensure_draft(league["id"], db_path=self.db_path, now=T0)
        self._expire_turn(league["id"])
        actions = draft.advance_timeouts(league["id"], db_path=self.db_path,
                                         now=T0, sidecar=self.sidecar)
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0]["type"], "auto_pick")
        # coin-00 has the largest market cap in the fixture.
        self.assertEqual(actions[0]["asset_key"], "cg:coin-00")
        picks = draft.list_picks(league["id"], db_path=self.db_path)
        self.assertEqual(picks[0]["auto_picked"], 1)

    def test_auto_pick_follows_trending_order_when_cached(self):
        league = self._league_in_draft()
        draft.ensure_draft(league["id"], db_path=self.db_path, now=T0)
        conn = dbmod.connect(self.db_path)
        trending = {"coins": [{"item": {"id": "coin-30"}},
                              {"item": {"id": "coin-00"}}]}
        conn.execute(
            "INSERT INTO cg_cache(cache_key, response_json, fetched_at,"
            " expires_at) VALUES (?,?,?,?)",
            ("GET /search/trending {}", json.dumps(trending), T0,
             T0 + 900))
        conn.commit()
        self._expire_turn(league["id"])
        actions = draft.advance_timeouts(league["id"], db_path=self.db_path,
                                         now=T0, sidecar=self.sidecar)
        self.assertEqual(actions[0]["asset_key"], "cg:coin-30")


class TestCaptainAndLock(DraftTestCase):
    def test_captain_weighting_in_bag(self):
        league = self._league_in_draft()
        self._run_full_draft(league["id"])
        my_first = draft.bag_positions(league["id"], CREATOR,
                                       db_path=self.db_path)[0]
        draft.set_captain(league["id"], CREATOR, my_first["asset_key"],
                          db_path=self.db_path, now=T0, sidecar=self.sidecar)
        bag = draft.bag_positions(league["id"], CREATOR,
                                  db_path=self.db_path)
        self.assertEqual(sum(p["weight_units"] for p in bag), 11)
        self.assertEqual(sum(p["paper_usd"] for p in bag), 11000)
        captains = [p for p in bag if p["is_captain"]]
        self.assertEqual(len(captains), 1)
        self.assertEqual(captains[0]["paper_usd"], 2000)
        self.assertEqual(captains[0]["asset_key"], my_first["asset_key"])

    def test_lock_commits_hash_and_verify_rederives(self):
        league = self._league_in_draft()
        self._run_full_draft(league["id"])
        d = draft.get_draft(league["id"], db_path=self.db_path)
        actions = draft.advance_timeouts(
            league["id"], db_path=self.db_path,
            now=d["captain_deadline"] + 1, sidecar=self.sidecar)
        self.assertEqual(actions[-1]["type"], "draft_lock")
        lock = actions[-1]
        # The memo carries exactly the §6.1 pattern.
        self.assertEqual(self.sidecar.memos,
                         [f"FB:v1:{league['id']}:{lock['doc_hash']}"])
        # Default captains: everyone who never chose got their first pick.
        for w in PLAYERS:
            bag = draft.bag_positions(league["id"], w, db_path=self.db_path)
            caps = [p for p in bag if p["is_captain"]]
            self.assertEqual(len(caps), 1)
            self.assertEqual(caps[0]["pick_order"],
                             min(p["pick_order"] for p in bag))
        league = leagues.get_league(league["id"], db_path=self.db_path)
        self.assertEqual(league["state"], "LIVE")
        self.assertIsNotNone(league["lock_time"])
        self.assertTrue(draft.picks_locked(league["id"],
                                           db_path=self.db_path))
        v = draft.verify_draft(league["id"], db_path=self.db_path)
        self.assertTrue(v["hash_matches"])
        self.assertTrue(v["document_matches"])
        self.assertEqual(v["committed_hash"], lock["doc_hash"])
        # Picks are write-locked after the lock.
        with self.assertRaises(draft.DraftError):
            draft.make_pick(league["id"], CREATOR, "cg:coin-44",
                            db_path=self.db_path, now=T0)

    def test_verify_detects_tampered_pick(self):
        league = self._league_in_draft()
        self._run_full_draft(league["id"])
        d = draft.get_draft(league["id"], db_path=self.db_path)
        draft.advance_timeouts(league["id"], db_path=self.db_path,
                               now=d["captain_deadline"] + 1,
                               sidecar=self.sidecar)
        conn = dbmod.connect(self.db_path)
        conn.execute("UPDATE picks SET asset_key='cg:coin-44'"
                     " WHERE league_id=? AND pick_order=1",
                     (league["id"],))
        conn.commit()
        v = draft.verify_draft(league["id"], db_path=self.db_path)
        self.assertFalse(v["hash_matches"])

    def test_canonical_hash_is_key_order_independent(self):
        doc_a = {"b": 1, "a": {"y": [1, 2], "x": "z"}}
        doc_b = {"a": {"x": "z", "y": [1, 2]}, "b": 1}
        hash_a, raw_a = draft.canonical_hash(doc_a)
        hash_b, _ = draft.canonical_hash(doc_b)
        self.assertEqual(hash_a, hash_b)
        self.assertEqual(hash_a,
                         hashlib.sha256(raw_a).hexdigest())


class TestDemoMode(DraftTestCase):
    def setUp(self):
        super().setUp()
        self._env = dict(os.environ)
        os.environ["DEMO_MODE"] = "1"
        os.environ["DEMO_PICK_SECONDS"] = "5"
        os.environ["DEMO_CAPTAIN_SECONDS"] = "5"

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        super().tearDown()

    def test_demo_clock_compresses(self):
        league = self._league_in_draft()
        self.assertEqual(draft.pick_clock_seconds(league), 5)
        self.assertEqual(draft.captain_window_seconds(league), 5)
        self.assertEqual(draft.round_seconds(), 3600)  # DEMO default 60m

    def test_full_demo_draft_completes_in_minutes(self):
        league = self._league_in_draft()
        draft.ensure_draft(league["id"], db_path=self.db_path, now=T0)
        t = T0
        # Nobody picks: the clock auto-picks every turn. Simulated
        # elapsed time must stay in minutes, not the production
        # 40 picks x 60s + 5-minute captain window.
        state = None
        for _ in range(200):
            state = draft.draft_state(league["id"], db_path=self.db_path,
                                      now=t, sidecar=self.sidecar)
            if state["league_state"] == "LIVE":
                break
            t += 6
        self.assertEqual(state["league_state"], "LIVE")
        self.assertLessEqual(t - T0, 300)
        picks = draft.list_picks(league["id"], db_path=self.db_path)
        self.assertEqual(len(picks), 40)
        self.assertTrue(all(p["auto_picked"] for p in picks))
        v = draft.verify_draft(league["id"], db_path=self.db_path)
        self.assertTrue(v["hash_matches"])


if __name__ == "__main__":
    unittest.main()
