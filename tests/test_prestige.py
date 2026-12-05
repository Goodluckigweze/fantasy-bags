"""Tests: Day-8 divisions PRESTIGE PACK (user decision
2026-12-05: promotion/relegation is prestige-only).

Prestige is made visible and permanent in exactly three places,
and each is tested against the played two-division group from
tests/test_divisions.py (identical plans in both divisions:
+6.00 / +1.4545 / 0.00 / -4.00, so B1+B2 are promoted, A3+A4
relegated, A1 and B1 are their divisions' champions):

  (a) the division badge beside player names in standings and
      tables (league home, group page, profile);
  (b) the public per-player division history, season by season
      (app.divisions.player_division_history + the profile
      page);
  (c) the champion's trophy minted PER DIVISION — the division
      is in the trophy's name, attributes and stored row.

And the money never moves with a move: prestige only.
"""
import unittest

from app import db as dbmod, divisions, feed, profiles
from app.pages import render
from tests.test_divisions import A, B, GROUP, DivisionTestCase


class PrestigeTestCase(DivisionTestCase):
    def setUp(self):
        super().setUp()
        self.d1, self.d2 = self._play_group()
        divisions.apply_season_moves(GROUP, db_path=self.db_path,
                                     now=1_700_006_280 + 400)


class TestTrophyPerDivision(PrestigeTestCase):
    def test_trophy_rows_carry_the_division(self):
        conn = dbmod.connect(self.db_path)
        rows = {r["league_id"]: dict(r) for r in conn.execute(
            "SELECT * FROM trophies").fetchall()}
        self.assertEqual(rows[self.d1]["division"], "Division 1")
        self.assertEqual(rows[self.d1]["winner_wallet"], A[0])
        self.assertEqual(rows[self.d2]["division"], "Division 2")
        self.assertEqual(rows[self.d2]["winner_wallet"], B[0])

    def test_trophy_metadata_names_the_division(self):
        by_recipient = {m["to"]: m["metadata"]
                        for m in self.sidecar.mints}
        d1_meta = by_recipient[A[0]]
        self.assertTrue(d1_meta["name"].endswith("(Division 1)"))
        self.assertEqual(d1_meta["division"], "Division 1")
        traits = {a["trait_type"]: a["value"]
                  for a in d1_meta["attributes"]}
        self.assertEqual(traits["division"], "Division 1")
        self.assertEqual(traits["season_group"], GROUP)
        d2_meta = by_recipient[B[0]]
        self.assertTrue(d2_meta["name"].endswith("(Division 2)"))


class TestDivisionHistory(PrestigeTestCase):
    def test_promoted_champion(self):
        history = divisions.player_division_history(
            B[0], db_path=self.db_path)
        self.assertEqual(len(history), 1)
        entry = history[0]
        self.assertEqual(entry["season_group"], GROUP)
        self.assertEqual(entry["division"], "Division 2")
        self.assertEqual(entry["place"], 1)
        self.assertTrue(entry["champion"])
        self.assertAlmostEqual(entry["total_pct"], 6.0, places=6)
        self.assertEqual(entry["move"]["direction"], "PROMOTED")
        self.assertEqual(entry["move"]["to_division"], "Division 1")
        current = divisions.player_current_division(
            B[0], db_path=self.db_path)
        self.assertEqual(current["division"], "Division 1")
        self.assertTrue(current["next_season"])

    def test_relegated_player(self):
        history = divisions.player_division_history(
            A[3], db_path=self.db_path)
        entry = history[0]
        self.assertEqual(entry["division"], "Division 1")
        self.assertEqual(entry["place"], 4)
        self.assertFalse(entry["champion"])
        self.assertEqual(entry["move"]["direction"], "RELEGATED")
        self.assertEqual(entry["move"]["to_division"], "Division 2")
        current = divisions.player_current_division(
            A[3], db_path=self.db_path)
        self.assertEqual(current["division"], "Division 2")

    def test_stayer_has_no_move(self):
        history = divisions.player_division_history(
            A[0], db_path=self.db_path)
        self.assertIsNone(history[0]["move"])
        self.assertTrue(history[0]["champion"])
        current = divisions.player_current_division(
            A[0], db_path=self.db_path)
        self.assertEqual(current["division"], "Division 1")
        self.assertFalse(current["next_season"])

    def test_no_group_no_history(self):
        self.assertEqual(
            divisions.player_division_history(
                "NeverPlayedWa11et1111111111111111111111",
                db_path=self.db_path), [])
        self.assertIsNone(
            divisions.player_current_division(
                "NeverPlayedWa11et1111111111111111111111",
                db_path=self.db_path))


class TestPrestigeRendering(PrestigeTestCase):
    def test_group_page_badges(self):
        table = divisions.division_table(GROUP, db_path=self.db_path)
        page = render.group_page(
            table, divisions.list_moves(GROUP, db_path=self.db_path),
            divisions.next_season_assignments(GROUP,
                                              db_path=self.db_path))
        self.assertIn('class="div-badge">Division 1<', page)
        self.assertIn('class="div-badge">Division 2<', page)
        self.assertIn("Data by Coingecko API", page)

    def test_profile_page_shows_the_record(self):
        profile = profiles.player_profile(B[0], db_path=self.db_path)
        self.assertEqual(profile["leagues_won"], 1)
        self.assertEqual(len(profile["trophies"]), 1)
        self.assertEqual(profile["trophies"][0]["division"],
                         "Division 2")
        page = render.player_page(profile)
        self.assertIn("Division history", page)
        self.assertIn('class="div-badge">Division 2<', page)
        self.assertIn("Promoted to Division 1", page)
        self.assertIn("prestige only", page)
        self.assertIn("Data by Coingecko API", page)

    def test_profile_of_unknown_wallet_is_none(self):
        self.assertIsNone(profiles.player_profile(
            "NeverPlayedWa11et1111111111111111111111",
            db_path=self.db_path))


class TestMovesLandOnTheFeed(PrestigeTestCase):
    def test_promotion_and_relegation_events(self):
        d2_events = [m for m in feed.list_messages(
            self.d2, db_path=self.db_path) if m["kind"] == "system"]
        promoted = {m["wallet"] for m in d2_events
                    if m["event"] == "promoted"}
        self.assertEqual(promoted, {B[0], B[1]})
        d1_events = [m for m in feed.list_messages(
            self.d1, db_path=self.db_path) if m["kind"] == "system"]
        relegated = {m["wallet"] for m in d1_events
                     if m["event"] == "relegated"}
        self.assertEqual(relegated, {A[2], A[3]})

    def test_reapplying_moves_posts_nothing_new(self):
        before = len(feed.list_messages(self.d2, db_path=self.db_path))
        divisions.apply_season_moves(GROUP, db_path=self.db_path,
                                     now=1_700_006_280 + 900)
        after = len(feed.list_messages(self.d2, db_path=self.db_path))
        self.assertEqual(before, after)


class TestEmptyStates(unittest.TestCase):
    """Sections render with honest empty states, never omitted:
    a fresh player's profile still shows every section the home
    page promises (record, trophies, division history, prizes
    waiting), and the leagues page always carries its Latest
    activity strip — including on a fresh deployment with zero
    events. The profile dict below is exactly the shape
    app.profiles.player_profile returns for a wallet whose only
    footprint is its user row."""

    FRESH_WALLET = "FreshWa11et1111111111111111111111111111"

    def _fresh_profile(self):
        return {
            "wallet": self.FRESH_WALLET,
            "display_name": None,
            "leagues_played": [],
            "leagues_won": 0,
            "trophies": [],
            "duel_record": {"wins": 0, "losses": 0, "draws": 0},
            "claims_claimable": [],
            "claims_claimed": [],
            "division_history": [],
            "current_division": None,
        }

    def test_fresh_profile_shows_every_section(self):
        page = render.player_page(self._fresh_profile())
        self.assertIn("Not placed in a division yet", page)
        self.assertIn("Prizes waiting", page)
        self.assertIn("No prizes waiting.", page)
        self.assertIn("Prizes claimed", page)
        self.assertIn("No prizes claimed yet.", page)
        self.assertIn("Trophies", page)
        self.assertIn("No trophies yet", page)
        self.assertIn("Division history", page)
        self.assertIn("No division seasons yet", page)
        self.assertNotIn("claim-btn", page)

    def test_leagues_page_without_events_shows_activity_strip(self):
        for page in (render.leagues_page([], {}, {}, events=[]),
                     render.leagues_page([], {}, {})):
            self.assertIn("Latest activity", page)
            self.assertIn("No activity yet", page)


if __name__ == "__main__":
    unittest.main()
