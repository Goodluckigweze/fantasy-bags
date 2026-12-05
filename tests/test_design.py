"""Tests: Day-9 design pass — theme system + homepage hero.

Presentation only, so the assertions are about what the
rendered pages and the stylesheet carry:

  (a) every page shell ships the pre-paint theme bootstrap
      (localStorage "fb-theme"), the topbar theme toggle, and
      the theme.js wiring;
  (b) the homepage ships the same kit plus the brand lockup,
      button CTAs and the sample-bag hero — with the Privy
      sign-in block's ids untouched;
  (c) the stylesheet defines a full [data-theme="light"]
      palette alongside the dark :root defaults, and the
      accent stays a readable green in both;
  (d) the lobby seat list truncates wallet addresses for
      display (full address only in the title attribute).
"""
import re
import unittest
from pathlib import Path

from app.pages import render
from app.server import HOME_HTML, STATIC_DIR

WALLET = "9KPapc8PTtxQC6J1abtnCAx8QjdK3bB5qUKy2z9HDdEP"
SHORT = WALLET[:6] + "…" + WALLET[-4:]


def _css():
    return (Path(STATIC_DIR) / "style.css").read_text()


def _block(css, selector):
    """The declaration block for one selector, braces included."""
    m = re.search(re.escape(selector) + r"\s*\{", css)
    assert m, f"no rule for {selector}"
    open_brace = m.end() - 1
    depth = 0
    for i in range(open_brace, len(css)):
        if css[i] == "{":
            depth += 1
        elif css[i] == "}":
            depth -= 1
            if depth == 0:
                return css[open_brace:i + 1]
    raise AssertionError(f"unclosed block for {selector}")


def _var(block, name):
    m = re.search(re.escape(name) + r":\s*([^;]+);", block)
    return m.group(1).strip() if m else None


class TestThemeKitOnEveryPage(unittest.TestCase):
    def assert_theme_kit(self, page):
        self.assertIn("fb-theme", page)               # bootstrap storage key
        self.assertIn("localStorage.getItem", page)   # pre-paint bootstrap
        self.assertIn('id="theme-toggle"', page)
        self.assertIn('class="theme-toggle"', page)
        self.assertIn("/static/theme.js", page)
        self.assertIn('class="brand-mark"', page)

    def test_shell_pages_carry_the_kit(self):
        self.assert_theme_kit(render.leagues_page([], {}, {}, events=[]))
        self.assert_theme_kit(render.create_league_page())
        self.assert_theme_kit(render.duels_page([], {}, {}))

    def test_homepage_carries_the_kit(self):
        self.assert_theme_kit(HOME_HTML)

    def test_bootstrap_runs_in_head_before_the_body(self):
        page = render.leagues_page([], {}, {}, events=[])
        self.assertLess(page.index("fb-theme"), page.index("</head>"))

    def test_theme_js_is_served_and_persists_the_choice(self):
        js = (Path(STATIC_DIR) / "theme.js").read_text()
        self.assertIn("fb-theme", js)
        self.assertIn("localStorage.setItem", js)
        self.assertIn("data-theme", js)
        self.assertIn("theme-toggle", js)


class TestHomepageHero(unittest.TestCase):
    def test_brand_lockup_and_ctas(self):
        self.assertIn('class="hero-lockup"', HOME_HTML)
        self.assertIn('class="button primary" href="/leagues"', HOME_HTML)
        self.assertIn('class="button" href="/leagues/new"', HOME_HTML)

    def test_sample_bag_and_standings(self):
        self.assertIn("Sample bag", HOME_HTML)
        self.assertIn("Sample standings", HOME_HTML)
        self.assertIn("Bitcoin", HOME_HTML)
        self.assertIn('class="up"', HOME_HTML)
        self.assertIn('class="down"', HOME_HTML)

    def test_privy_block_untouched(self):
        # The sign-in flow's ids are privy.js's contract.
        for marker in ('id="auth-box"', 'id="auth-status"',
                       'id="email-form"', 'id="email-input"',
                       'id="code-form"', 'id="google-btn"',
                       'id="auth-signed-in"', 'id="signout-btn"',
                       'src="/static/privy.js"'):
            self.assertIn(marker, HOME_HTML)

    def test_coingecko_attribution_kept(self):
        self.assertIn("Data by Coingecko API", HOME_HTML)


class TestThemePalettes(unittest.TestCase):
    def test_light_palette_exists_and_is_complete(self):
        css = _css()
        light = _block(css, '[data-theme="light"]')
        dark = _block(css, ":root")
        for name in ("--bg", "--surface", "--border", "--text",
                     "--muted", "--faint", "--accent", "--btn-bg",
                     "--input-bg", "--gold", "--danger", "--down",
                     "--badge-bg", "--focus"):
            self.assertIsNotNone(_var(light, name), f"light missing {name}")
            self.assertIsNotNone(_var(dark, name), f"dark missing {name}")

    def test_light_palette_is_not_the_dark_one(self):
        css = _css()
        light = _block(css, '[data-theme="light"]')
        dark = _block(css, ":root")
        self.assertNotEqual(_var(light, "--bg"), _var(dark, "--bg"))
        self.assertNotEqual(_var(light, "--text"), _var(dark, "--text"))
        # Light page is a soft off-white; dark stays near-black.
        self.assertTrue(_var(light, "--bg").startswith("#f"))
        self.assertTrue(_var(dark, "--bg").startswith("#0"))

    def test_accent_differs_per_theme_for_contrast(self):
        css = _css()
        light = _block(css, '[data-theme="light"]')
        dark = _block(css, ":root")
        # The dark theme's light green would wash out on white,
        # so the light theme must carry a darker green.
        self.assertEqual(_var(dark, "--accent"), "#9fd356")
        self.assertNotEqual(_var(light, "--accent"), "#9fd356")

    def test_no_hardcoded_palette_left_in_component_rules(self):
        # Spot-check the old literals are gone from the sheet:
        # every component colour now comes from a variable.
        css = _css()
        for literal in ("#0b0f14", "#10161d", "#22303f", "#e8eef4"):
            self.assertNotIn(literal, css.replace(
                _block(css, ":root"), "").replace(
                _block(css, '[data-theme="light"]'), ""))


class TestSeatTruncation(unittest.TestCase):
    def _league_page(self):
        league = {
            "id": "lg-test", "name": "Design Test League",
            "kind": "league", "state": "LOBBY",
            "entry_asset": "NONE", "entry_amount": 0,
            "seed_amount": 0, "max_players": 8,
            "draft_mode": "live", "rules_version": "1.0",
            "invite_code": None, "creator_wallet": WALLET,
            "division": None,
        }
        players = [{"seat": 1, "wallet": WALLET, "paid_tx": "sig"}]
        return render.league_page(league, players, {"balance": 0})

    def test_seat_shows_short_wallet_with_full_in_title(self):
        page = self._league_page()
        self.assertIn(f'title="{WALLET}"', page)
        self.assertIn(f"Seat 1: <code title=", page)
        self.assertIn(SHORT, page)

    def test_seat_line_itself_is_not_the_full_wallet(self):
        page = self._league_page()
        seat_line = next(line for line in page.splitlines()
                         if "Seat 1:" in line)
        visible = re.sub(r'title="[^"]*"', "", seat_line)
        self.assertNotIn(WALLET, visible)


if __name__ == "__main__":
    unittest.main()
