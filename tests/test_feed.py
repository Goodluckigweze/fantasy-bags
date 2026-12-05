"""Tests: Day-8 activity feed (spec §8.1 messages, §9.4, §12
Day 8).

The feed is a log of REAL transitions: every system row is
written by the module performing the transition, at the moment
it happens. These tests play real flows (the Day-5 free-league
fixture, the Day-6 paid settlement fixture, a real signed claim)
and read the feed back — an event that did not happen must not
appear, and an event that happened must appear exactly once.
User posts: players only, length-capped, rate-limited.
"""
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from app import auth, claims, feed, settlement
from app.server import Handler
from tests.ed25519_testutil import Ed25519Keypair

KP = Ed25519Keypair(bytes(range(32)))
KP2 = Ed25519Keypair(bytes(range(32, 64)))
from tests.test_lifecycle import LifecycleTestCase, PLAYERS, T0
from tests.test_settlement import (MoneySidecar, SettlementTestCase,
                                   always_confirm)

P1, P2, P3, P4 = PLAYERS
OUTSIDER = "OutsiderWa11et111111111111111111111111111"


def events(league_id, db_path):
    return [m for m in feed.list_messages(league_id, db_path=db_path)
            if m["kind"] == "system"]


class TestSystemEventsFreeLeague(LifecycleTestCase):
    """The fixture's setUp created the league, seated 4 players
    and locked the draft — the feed must already tell that story."""

    def test_creation_join_and_lock_events(self):
        ev = events(self.league["id"], self.db_path)
        kinds = [m["event"] for m in ev]
        self.assertEqual(kinds[0], "league_created")
        self.assertEqual(kinds.count("player_joined"), 4)
        self.assertEqual(kinds[-1], "draft_locked")
        joined_wallets = {m["wallet"] for m in ev
                          if m["event"] == "player_joined"}
        self.assertEqual(joined_wallets, set(PLAYERS))

    def test_round_close_event_names_the_leader(self):
        self.close(1)
        ev = events(self.league["id"], self.db_path)
        closed = [m for m in ev if m["event"] == "round_closed"]
        self.assertEqual(len(closed), 1)
        self.assertIn("Round 1 is final", closed[0]["body"])
        # P1 leads the fixture table after round 1 (+1.50%).
        self.assertEqual(closed[0]["wallet"], P1)
        # Closing again (idempotent path) writes no second event.
        self.close(1)
        ev = events(self.league["id"], self.db_path)
        self.assertEqual(
            len([m for m in ev if m["event"] == "round_closed"]), 1)


class TestUserPosts(LifecycleTestCase):
    def test_player_can_post(self):
        msg = feed.post_message(self.league["id"], P1,
                                "My bag is flying. Yours is not.",
                                db_path=self.db_path, now=T0 + 1000)
        self.assertEqual(msg["kind"], "user")
        self.assertEqual(msg["wallet"], P1)
        listed = feed.list_messages(self.league["id"],
                                    db_path=self.db_path)
        self.assertEqual(listed[-1]["id"], msg["id"])

    def test_non_player_cannot_post(self):
        with self.assertRaises(feed.FeedError):
            feed.post_message(self.league["id"], OUTSIDER, "let me in",
                              db_path=self.db_path, now=T0 + 1000)

    def test_body_validation(self):
        with self.assertRaises(feed.FeedError):
            feed.post_message(self.league["id"], P1, "   ",
                              db_path=self.db_path, now=T0 + 1000)
        with self.assertRaises(feed.FeedError):
            feed.post_message(self.league["id"], P1, "x" * 281,
                              db_path=self.db_path, now=T0 + 1000)

    def test_rate_limits(self):
        lid = self.league["id"]
        feed.post_message(lid, P1, "first", db_path=self.db_path,
                          now=T0 + 1000)
        with self.assertRaises(feed.RateLimitError):
            feed.post_message(lid, P1, "too soon",
                              db_path=self.db_path, now=T0 + 1002)
        # Spaced posts are fine up to the hourly cap.
        for i in range(19):
            feed.post_message(lid, P1, f"post {i}",
                              db_path=self.db_path,
                              now=T0 + 1010 + i * 6)
        with self.assertRaises(feed.RateLimitError):
            feed.post_message(lid, P1, "one too many",
                              db_path=self.db_path,
                              now=T0 + 1010 + 19 * 6)
        # Another player is limited by their own clock, not P1's.
        feed.post_message(lid, P2, "my own clock",
                          db_path=self.db_path, now=T0 + 1012)


class TestMoneyEvents(SettlementTestCase):
    def _settle(self):
        self.play_season()
        return self.settle()

    def test_settlement_and_trophy_events(self):
        self._settle()
        ev = events(self.league["id"], self.db_path)
        kinds = [m["event"] for m in ev]
        self.assertEqual(kinds.count("season_settled"), 1)
        self.assertEqual(kinds.count("trophy_minted"), 1)
        settled = next(m for m in ev if m["event"] == "season_settled")
        # The settled summary carries the real prize figures.
        self.assertIn("10.8", settled["body"])
        trophy = next(m for m in ev if m["event"] == "trophy_minted")
        self.assertEqual(trophy["wallet"], P1)  # fixture champion
        # Re-running settlement on the SETTLED league (the
        # idempotent fill-in path) adds neither event.
        settlement.settle_league(
            self.league["id"], sidecar=self.sidecar,
            db_path=self.db_path, now=T0 + 900,
            confirmer=always_confirm)
        ev = events(self.league["id"], self.db_path)
        kinds = [m["event"] for m in ev]
        self.assertEqual(kinds.count("season_settled"), 1)
        self.assertEqual(kinds.count("trophy_minted"), 1)

    def test_claim_paid_event_exactly_once(self):
        self._settle()
        kp = Ed25519Keypair(bytes(range(32, 64)))
        claim = claims.create_claim(self.league["id"], kp.address, 1,
                                    123_456, "USDC",
                                    db_path=self.db_path, now=T0 + 700)
        signature = kp.sign(
            claims.canonical_claim_message(claim).encode("utf-8"))
        claims.request_claim(claim["id"], kp.address, signature,
                             db_path=self.db_path, now=T0 + 701)
        done = claims.execute_claim(claim["id"], sidecar=MoneySidecar(),
                                    db_path=self.db_path,
                                    confirmer=always_confirm,
                                    now=T0 + 702)
        self.assertEqual(done["state"], "CONFIRMED")
        ev = events(self.league["id"], self.db_path)
        paid = [m for m in ev if m["event"] == "claim_paid"
                and m["wallet"] == kp.address]
        self.assertEqual(len(paid), 1)
        self.assertIn("0.123456", paid[0]["body"])
        # The confirmation sweep re-run writes no second event.
        claims.confirm_pending_claims(db_path=self.db_path,
                                      confirmer=always_confirm)
        ev = events(self.league["id"], self.db_path)
        self.assertEqual(
            len([m for m in ev if m["event"] == "claim_paid"
                 and m["wallet"] == kp.address]), 1)

    def test_claim_expired_event(self):
        self._settle()
        # P2 finished 4th in the fixture — no settlement claim —
        # so this backdated claim is the only one the expiry job
        # can touch at T0+800 (the real prizes have 30 days).
        claim = claims.create_claim(self.league["id"], P2, 2,
                                    5_400_000, "USDC",
                                    db_path=self.db_path,
                                    now=T0 - 40 * 86400)
        expired = claims.expire_claims(db_path=self.db_path, now=T0 + 800)
        self.assertEqual([c["id"] for c in expired], [claim["id"]])
        ev = events(self.league["id"], self.db_path)
        gone = [m for m in ev if m["event"] == "claim_expired"]
        self.assertEqual(len(gone), 1)
        self.assertIn("UNCLAIMED", gone[0]["body"])
        # The expiry job re-run writes no second event.
        claims.expire_claims(db_path=self.db_path, now=T0 + 900)
        ev = events(self.league["id"], self.db_path)
        self.assertEqual(
            len([m for m in ev if m["event"] == "claim_expired"]), 1)


class TestFeedApi(unittest.TestCase):
    """The feed over the real HTTP surface: public reads, and
    posts gated by sign-in + a seat in the league + rate limits."""

    def setUp(self):
        import json as _json  # local: mirrors tests/test_api.py
        self._json = _json
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self._old_db = os.environ.get("FB_DB_PATH")
        os.environ["FB_DB_PATH"] = self.db_path
        os.environ.setdefault("SESSION_SECRET", "test-secret-feed")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.cookie = self._bind(KP)
        self.other_cookie = self._bind(KP2, "did:privy:feed-other")

    def _bind(self, kp, sub="did:privy:feed-user"):
        auth.upsert_user(sub)
        issued = auth.issue_bind_nonce(sub, kp.address)
        auth.bind_wallet(sub, kp.address, issued["nonce"],
                         kp.sign(issued["message"].encode("utf-8")))
        return "fb_session=" + auth.make_session_cookie(sub, kp.address)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        if self._old_db is None:
            os.environ.pop("FB_DB_PATH", None)
        else:
            os.environ["FB_DB_PATH"] = self._old_db
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self.db_path + suffix)
            except OSError:
                pass

    def call(self, method, path, payload=None, cookie="__default__"):
        data = self._json.dumps(payload).encode() \
            if payload is not None else None
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=data,
            method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        use = self.cookie if cookie == "__default__" else cookie
        if use:
            req.add_header("Cookie", use)
        # POSTs are Origin-checked (audit F5): send a same-origin
        # header like a browser on the site would.
        if method == "POST":
            req.add_header("Origin", f"http://127.0.0.1:{self.port}")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, self._json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            body = e.read().decode()
            try:
                return e.code, self._json.loads(body)
            except Exception:
                return e.code, {}

    def _league_with_seat(self):
        status, body = self.call("POST", "/api/leagues", {
            "name": "Feed API League", "entry_asset": "NONE",
            "max_players": 4})
        self.assertEqual(status, 201, body)
        lid = body["league"]["id"]
        status, body = self.call("POST", f"/api/leagues/{lid}/join", {})
        self.assertEqual(status, 200, body)
        return lid

    def test_feed_reads_publicly_and_posts_as_player(self):
        lid = self._league_with_seat()
        status, body = self.call("GET", f"/api/leagues/{lid}/feed",
                                 cookie=None)
        self.assertEqual(status, 200)
        kinds = [m["event"] for m in body["messages"]
                 if m["kind"] == "system"]
        self.assertEqual(kinds, ["league_created", "player_joined"])
        status, body = self.call("POST", f"/api/leagues/{lid}/feed",
                                 {"body": "Talking already."})
        self.assertEqual(status, 201, body)
        self.assertEqual(body["message"]["kind"], "user")
        status, body = self.call("GET", f"/api/leagues/{lid}/feed",
                                 cookie=None)
        self.assertEqual(body["messages"][-1]["body"],
                         "Talking already.")

    def test_post_requires_signin_and_a_seat(self):
        lid = self._league_with_seat()
        status, _ = self.call("POST", f"/api/leagues/{lid}/feed",
                              {"body": "anon"}, cookie=None)
        self.assertEqual(status, 401)
        # Signed in, but KP2 holds no seat in this league.
        status, body = self.call("POST", f"/api/leagues/{lid}/feed",
                                 {"body": "not my league"},
                                 cookie=self.other_cookie)
        self.assertEqual(status, 400)
        self.assertIn("only players", body["error"])

    def test_post_rate_limit_is_a_429(self):
        lid = self._league_with_seat()
        status, _ = self.call("POST", f"/api/leagues/{lid}/feed",
                              {"body": "one"})
        self.assertEqual(status, 201)
        status, body = self.call("POST", f"/api/leagues/{lid}/feed",
                                 {"body": "two, instantly"})
        self.assertEqual(status, 429)
        self.assertIn("slow down", body["error"])


if __name__ == "__main__":
    unittest.main()
