"""Tests: values embedded into inline <script> blocks must be
JavaScript literals, never HTML-escaped text.

Regression test for the draft-room bug found on build 5711204:
render.py embedded the league id as esc(repr(league['id'])).
repr() gives a Python-quoted string ('lg-...') and esc() then
HTML-escapes the quotes to &#x27;. A <script> block is raw text
in HTML, so the browser never decodes the entity: the JS parser
saw `window.FB_LEAGUE_ID = &#x27;lg-...&#x27;;`, threw a
SyntaxError, and draft.js / league.js / feed.js / transfers.js
all died on the undefined global. The room showed "Loading the
pool…" forever.

The fix embeds json.dumps(league['id']) instead: a JSON string
is a valid JS string literal, quotes included, no escaping
layer in between. These tests pin that for every page that
sets window.FB_LEAGUE_ID (league page, draft room).
"""
import json
import re
import unittest

from app.pages import render

WALLET = "9KPapc8PTtxQC6J1abtnCAx8QjdK3bB5qUKy2z9HDdEP"
LEAGUE_ID = "lg-test"

ENTITIES = ("&#", "&quot;", "&amp;", "&lt;", "&gt;", "&apos;")


def _league():
    return {
        "id": LEAGUE_ID, "name": "Script Test League",
        "kind": "league", "state": "LOBBY",
        "entry_asset": "NONE", "entry_amount": 0,
        "seed_amount": 0, "max_players": 8,
        "draft_mode": "live", "rules_version": "1.0",
        "invite_code": None, "creator_wallet": WALLET,
        "division": None,
    }


def _inline_scripts(page):
    """Bodies of <script> blocks without a src attribute."""
    blocks = re.findall(r"<script>(.*?)</script>", page, re.DOTALL)
    return blocks


class TestScriptEmbedding(unittest.TestCase):
    def _pages(self):
        league = _league()
        players = [{"seat": 1, "wallet": WALLET, "paid_tx": "sig"}]
        return {
            "league page": render.league_page(
                league, players, {"balance": 0}),
            "draft room": render.draft_room_page(league),
        }

    def test_league_id_assignment_is_a_valid_js_literal(self):
        for name, page in self._pages().items():
            with self.subTest(page=name):
                self.assertIn(
                    f'window.FB_LEAGUE_ID = "{LEAGUE_ID}";', page)

    def test_assignment_rhs_round_trips_as_json(self):
        # A JSON string is a valid JS string literal; if the
        # right-hand side parses as JSON and equals the id,
        # the browser's parser accepts it too.
        for name, page in self._pages().items():
            with self.subTest(page=name):
                m = re.search(
                    r"window\.FB_LEAGUE_ID = (.+?);", page)
                self.assertIsNotNone(m, "no FB_LEAGUE_ID assignment")
                self.assertEqual(json.loads(m.group(1)), LEAGUE_ID)

    def test_no_html_entities_inside_any_inline_script(self):
        for name, page in self._pages().items():
            with self.subTest(page=name):
                blocks = _inline_scripts(page)
                self.assertTrue(blocks, "expected inline scripts")
                for block in blocks:
                    for entity in ENTITIES:
                        self.assertNotIn(entity, block)

    def test_no_escaped_repr_anywhere_on_the_pages(self):
        for name, page in self._pages().items():
            with self.subTest(page=name):
                self.assertNotIn("&#x27;", page)
                self.assertNotIn(f"FB_LEAGUE_ID = &#", page)


if __name__ == "__main__":
    unittest.main()
