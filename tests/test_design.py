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


class TestDay10DesignPass(unittest.TestCase):
    """Round 2: real webfonts, SVG icons, no decorative dashes."""

    def test_webfonts_are_self_hosted_and_referenced(self):
        css = _css()
        self.assertIn("@font-face", css)
        self.assertIn('url("/static/fonts/inter-var.woff2")', css)
        self.assertIn('url("/static/fonts/space-grotesk-var.woff2")',
                      css)
        self.assertIn("font-display: swap", css)
        # The files actually ship with the app.
        fonts = Path(STATIC_DIR) / "fonts"
        for name in ("inter-var.woff2", "space-grotesk-var.woff2"):
            f = fonts / name
            self.assertTrue(f.is_file(), f"missing {name}")
            self.assertGreater(f.stat().st_size, 10_000)

    def test_font_stacks_pair_inter_with_space_grotesk(self):
        css = _css()
        body = _block(css, "body")
        self.assertIn('"Inter"', body)
        self.assertIn("system-ui", body)  # graceful fallback
        headings = _block(css, "h1, h2, h3, .topbar .brand")
        self.assertIn('"Space Grotesk"', headings)

    def test_tabular_numbers_for_scores_and_prices(self):
        self.assertIn('font-feature-settings: "tnum"', _css())

    def test_toggle_uses_svg_icons_not_unicode_glyphs(self):
        page = render.leagues_page([], {}, {}, events=[])
        self.assertIn('class="theme-icon icon-sun"', page)
        self.assertIn('class="theme-icon icon-moon"', page)
        self.assertIn("<svg", page)

    def test_no_symbol_glyphs_in_rendered_pages(self):
        pages = [
            HOME_HTML,
            render.leagues_page([], {}, {}, events=[]),
            render.create_league_page(),
            render.duels_page([], {}, {}),
        ]
        for page in pages:
            for glyph in ("☀", "☾", "★", "✓", "✗", "🔒"):
                self.assertNotIn(glyph, page)

    def test_brand_mark_is_a_stroke_svg(self):
        page = render.leagues_page([], {}, {}, events=[])
        self.assertIn('fill="none"', page)
        self.assertIn('stroke="currentColor"', page)

    def test_no_em_dash_in_homepage(self):
        # The hero and sample cards are the homepage's whole
        # visible copy surface.
        self.assertNotIn("—", HOME_HTML)
        self.assertNotIn("–", HOME_HTML)

    def test_no_em_dash_in_shell_pages(self):
        for page in (render.leagues_page([], {}, {}, events=[]),
                     render.create_league_page(),
                     render.duels_page([], {}, {})):
            self.assertNotIn("—", page)

    def test_radius_scale_and_hero_glow(self):
        css = _css()
        dark = _block(css, ":root")
        light = _block(css, '[data-theme="light"]')
        for name in ("--radius-1", "--radius-2", "--radius-3",
                     "--glow", "--card-inset"):
            self.assertIsNotNone(_var(dark, name), f"dark missing {name}")
        self.assertIsNotNone(_var(light, "--glow"))
        self.assertIsNotNone(_var(light, "--card-inset"))
        self.assertIn("var(--radius-3)", css)
        self.assertIn("radial-gradient", css)


class TestTopbarAccountCluster(unittest.TestCase):
    """The signed-in topbar account cluster. The wallet used to
    render as a bare <span class="who"> holding the default
    display name (itself a truncated wallet): nav spacing came
    only from link margins, the span carried none, and it sat
    flush against the Profile link, reading as one merged word
    ("Profile7v54...VFi9" in the demo video). The wallet is now
    its own chip element and nav spacing is a container gap."""

    def _page(self, user):
        return render.leagues_page([], {}, {}, user=user, events=[])

    def test_wallet_is_a_chip_not_a_bare_span(self):
        user = {"wallet": WALLET,
                "display_name": WALLET[:4] + "…" + WALLET[-4:]}
        page = self._page(user)
        self.assertIn('class="wallet-chip"', page)
        self.assertIn(f'title="{WALLET}"', page)
        self.assertIn(f"<code>{SHORT}</code>", page)
        # The default display name is the same truncated wallet;
        # it must not also print as a bare "who" span beside it.
        self.assertNotIn('class="who"', page)

    def test_profile_signout_and_chip_are_distinct_elements(self):
        user = {"wallet": WALLET, "display_name": "player"}
        page = self._page(user)
        self.assertIn(f'<a href="/players/{WALLET}">Profile</a>', page)
        self.assertIn('id="nav-signout"', page)
        # The Profile link closes before the chip opens: separate
        # elements, not one merged text run.
        self.assertLess(page.index(">Profile</a>"),
                        page.index('class="wallet-chip"'))

    def test_custom_display_name_still_shows(self):
        user = {"wallet": WALLET, "display_name": "MarketFox"}
        page = self._page(user)
        self.assertIn('<span class="who">MarketFox</span>', page)
        self.assertIn('class="wallet-chip"', page)

    def test_nav_spacing_comes_from_the_container_gap(self):
        css = _css()
        nav = _block(css, ".topbar nav")
        self.assertIn("gap:", nav)
        chip = _block(css, ".wallet-chip")
        self.assertIn("border-radius: 999px", chip)
        self.assertIn("white-space: nowrap", chip)


class TestLiveTicker(unittest.TestCase):
    """Ticker sits straight under the header (no slant) and shows
    live CoinGecko prices via /api/ticker, never sample numbers."""

    def test_ticker_not_slanted(self):
        self.assertNotIn("rotate", _block(_css(), ".ticker"))

    def test_homepage_wires_live_ticker(self):
        self.assertIn('id="ticker-track"', HOME_HTML)
        self.assertIn("/static/ticker.js", HOME_HTML)
        self.assertNotIn("BTC +6.42%", HOME_HTML)
        js = (Path(STATIC_DIR) / "ticker.js").read_text()
        self.assertIn("/api/ticker", js)


class TestAlignmentHierarchyPass(unittest.TestCase):
    """Spacing and hierarchy: activity rows, settle cards and
    page actions carry their own hooks; the grid fills cells."""

    def test_hooks_rendered(self):
        page = render.leagues_page([], {}, {}, events=[])
        self.assertIn('class="panel activity-panel"', page)
        self.assertIn('class="seats activity-list"', page)
        self.assertIn('class="page-actions"', page)
        desk = render.settle_desk_page([])
        self.assertIn('class="settle-list"', desk)
        self.assertIn('class="page-actions"', desk)

    def test_css_rhythm(self):
        css = _css()
        for marker in (".activity-list li", ".settle-list", ".pot-line",
                       ".proof-links", ".page-actions",
                       "repeat(auto-fit,minmax(min(320px,100%),1fr))"):
            self.assertIn(marker, css)


class TestNoSlantAnywhere(unittest.TestCase):
    """No rotate/skew anywhere: settled and league cards, words
    and tables sit straight on mobile and desktop."""

    def test_no_rotate_or_skew_in_css(self):
        css = _css()
        self.assertNotIn("rotate", css)
        self.assertNotIn("skew", css)


if __name__ == "__main__":
    unittest.main()
