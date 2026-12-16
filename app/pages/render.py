"""Fantasy Bags — server-rendered pages (spec §9).

Day 3: home league list (§9.1), create-league form, league lobby +
Rules (§9.2) and the Ledger view (§9.5). Plain string templates,
no engine (§7.1). Functional layouts per §9.0 — desktop gets the
two-column lobby (rules left, sticky join panel right), mobile
stacks — the polish pass is Day 8.

Every screen that shows prices or price-derived numbers (pot,
prizes) carries the "Data by Coingecko API" badge (§9.8).
"""
import html
import json
import time

from .. import claims as claims_mod
from .. import ledger, scoring, solana_client

BADGE = '<span class="badge">Data by Coingecko API</span>'

# Day-9 design pass: the brand mark, the pre-paint theme
# bootstrap, and the topbar theme toggle. The bootstrap runs in
# <head> so a saved light choice never flashes dark;
# /static/theme.js wires the button. Dark is the default when
# nothing is saved.
#
# Day-10 design pass: the mark is redrawn as a geometric tied
# bag built from a few straight strokes (a cinched knot, a
# trapezoid body, one rising chevron inside), and every icon on
# the site is a stroke-style inline SVG in one family (1.5px
# stroke on a 24 grid). No emoji or unicode symbol glyphs are
# used anywhere in the UI.
_SVG24 = ('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" '
          'stroke-width="1.5" stroke-linecap="round" '
          'stroke-linejoin="round" aria-hidden="true" focusable="false">')
ICON_SUN = (
    _SVG24 +
    '<circle cx="12" cy="12" r="4"/>'
    '<path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41'
    'M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/>'
    '</svg>')
ICON_MOON = (
    _SVG24 +
    '<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/>'
    '</svg>')
CHECK_ICON = (
    '<svg class="check-icon ok" viewBox="0 0 24 24" fill="none" '
    'stroke="currentColor" stroke-width="2" stroke-linecap="round" '
    'stroke-linejoin="round" aria-hidden="true" focusable="false">'
    '<polyline points="4 12.5 9.5 18 20 6.5"/></svg>')
CROSS_ICON = (
    '<svg class="check-icon bad" viewBox="0 0 24 24" fill="none" '
    'stroke="currentColor" stroke-width="2" stroke-linecap="round" '
    'stroke-linejoin="round" aria-hidden="true" focusable="false">'
    '<path d="M6 6l12 12M18 6L6 18"/></svg>')
BRAND_MARK = (
    '<svg class="brand-mark" viewBox="0 0 32 32" fill="none" '
    'stroke="currentColor" stroke-width="2.3" stroke-linecap="round" '
    'stroke-linejoin="round" aria-hidden="true" focusable="false">'
    '<path d="M13.5 4.5h5"/>'
    '<path d="M12 10.5 13.5 4.5M20 10.5 18.5 4.5"/>'
    '<path d="M9.5 10.5h13l2.3 14.2a3 3 0 0 1-3 3.3H10.2a3 3 0 0 1-3-3.3Z"/>'
    '<polyline points="11.8,21.8 16,16.8 20.2,21.8"/>'
    '</svg>')

THEME_BOOTSTRAP = (
    "<script>(function(){try{var t=localStorage.getItem('fb-theme');"
    "if(t==='light'||t==='dark'){"
    "document.documentElement.setAttribute('data-theme',t);}"
    "}catch(e){}})();</script>")

THEME_TOGGLE = (
    '<button type="button" id="theme-toggle" class="theme-toggle" '
    'aria-label="Switch to light theme">'
    f'<span class="theme-icon icon-sun" aria-hidden="true">{ICON_SUN}</span>'
    f'<span class="theme-icon icon-moon" aria-hidden="true">{ICON_MOON}</span>'
    '<span class="theme-label">Light</span></button>')


def esc(value):
    return html.escape(str(value if value is not None else ""))


# Plain-language state labels (§9.8): the raw state names are
# for the record (ledger, verify); people get words.
STATE_LABELS = {
    "LOBBY": "Open for entries",
    "DRAFTING": "Drafting now",
    "LIVE": "Live, season running",
    "SETTLING": "Final whistle, settling",
    "SETTLED": "Settled",
    "CANCELLED": "Cancelled",
}


def _state_label(state):
    return STATE_LABELS.get(state, state or "")


def division_badge(division):
    """The prestige pack's visible mark (Day 8): a player's
    division, shown beside their name wherever standings and
    tables are printed. Divisions are prestige-only — the badge
    is a standing, never a price."""
    if not division:
        return ""
    return f' <span class="div-badge">{esc(division)}</span>'


def player_link(wallet):
    return f"/players/{esc(wallet)}"


def shell(title, body, user=None):
    # Signed-in account cluster: Profile link, the wallet as its
    # own chip, Sign out. Every piece is a separate flex item in
    # the nav (the stylesheet gives the nav a real gap), so no
    # two pieces can run together. The wallet chip replaces the
    # old bare "who" span: the default display name IS a
    # truncated wallet (auth.default_display_name), and as a
    # plain span it carried no margin in a nav whose spacing
    # came only from link margins, so it sat flush against the
    # Profile link and read as one merged word. A custom
    # display name (not the default wallet truncation) still
    # shows, ahead of the chip.
    account = ""
    if user:
        parts = []
        wallet = user.get("wallet")
        name = user.get("display_name") or ""
        if wallet:
            parts.append(
                f'<a href="{player_link(wallet)}">Profile</a>')
            default_name = f"{wallet[:4]}…{wallet[-4:]}" \
                if len(wallet) > 10 else wallet
            if name and name not in (wallet, default_name,
                                     _short_wallet(wallet)):
                parts.append(f'<span class="who">{esc(name)}</span>')
            parts.append(
                f'<span class="wallet-chip" title="{esc(wallet)}">'
                f'<code>{esc(_short_wallet(wallet))}</code></span>')
        elif name:
            parts.append(f'<span class="who">{esc(name)}</span>')
        parts.append('<a href="#" id="nav-signout">Sign out</a>')
        account = "".join(parts)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)} | Fantasy Bags</title>
<link rel="stylesheet" href="/static/style.css">
{THEME_BOOTSTRAP}
</head>
<body>
<header class="topbar">
  <a class="brand" href="/">{BRAND_MARK} Fantasy Bags</a>
  <nav>
    <a href="/leagues">Leagues</a>
    <a href="/leagues/new">Create league</a>
    <a href="/duels">Duels</a>
    <a href="/duels/new">Create duel</a>
    <a href="/settle-desk">Settle Desk</a>{account}
    {THEME_TOGGLE}
  </nav>
</header>
<main class="wrap wide">
{body}
  <footer>{BADGE}</footer>
</main>
<script src="/static/theme.js"></script>
<script type="module" src="/static/leagues.js"></script>
</body>
</html>
"""


def _entry_text(league):
    if league["entry_asset"] == "NONE":
        return "Free entry"
    text = (f'{ledger.format_amount(league["entry_amount"], league["entry_asset"])}'
            f' {league["entry_asset"]}')
    if league["entry_asset"] == "SOL" and league.get("entry_rate_usd"):
        usd = float(ledger.to_human(league["entry_amount"], "SOL")) \
            * league["entry_rate_usd"]
        text += f" (≈ ${usd:,.2f} at creation)"
    return text


def _pot_text(league, accounting):
    if league["entry_asset"] == "NONE":
        return "No pot"
    return (f'{ledger.format_amount(accounting["balance"], league["entry_asset"])}'
            f' {league["entry_asset"]}')


def leagues_page(leagues, players_by_league, accounting_by_league, user=None,
                 events=None):
    cards = []
    for lg in leagues:
        if lg.get("kind") == "duel":
            continue  # duels have their own board (§9.6)
        n = len(players_by_league.get(lg["id"], []))
        acct = accounting_by_league.get(lg["id"], {"balance": 0})
        cards.append(f"""
    <article class="card">
      <h3><a href="/league/{esc(lg['id'])}">{esc(lg['name'])}</a></h3>
      <p class="meta">{esc(_state_label(lg['state']))} · {esc(_entry_text(lg))}{division_badge(lg.get('division'))}</p>
      <p class="meta">Players {n}/{lg['max_players']} · Pot {_pot_text(lg, acct)}</p>
      <p class="card-actions"><a href="/league/{esc(lg['id'])}">Open league</a>
         <a href="/league/{esc(lg['id'])}/ledger">Ledger</a></p>
    </article>""")
    if events:
        items = "".join(
            f'<li><a href="/league/{esc(e["league_id"])}">'
            f'{esc(e["league_name"])}</a> · {esc(e["body"])} '
            f'<span class="meta">'
            f'{time.strftime("%b %d, %H:%M", time.gmtime(e["created_at"]))}'
            f' UTC</span></li>'
            for e in events)
    else:
        items = ("<li>No activity yet. The first league's story "
                 "will appear here.</li>")
    activity = f"""
  <section class="panel activity-panel">
    <h2>Latest activity</h2>
    <ul class="seats activity-list">{items}</ul>
  </section>"""
    body = f"""
  <h1>Leagues</h1>
  <p class="tagline">Open leagues filling now. Draft the market,
  lock it on Solana, let real prices settle the season.</p>
  <p class="page-actions"><a class="button primary" href="/leagues/new">Create a league</a>
     <a class="button" href="/duels">Head-to-head duels</a></p>
  <section class="grid">
    {''.join(cards) if cards else '<p>No leagues yet. Create the first one.</p>'}
  </section>
  {activity}
"""
    return shell("Leagues", body, user)


def create_league_page(user=None):
    body = """
  <h1>Create a league</h1>
  <form id="create-form" class="form">
    <label>League name
      <input type="text" id="f-name" maxlength="60" required>
    </label>
    <label>Entry type
      <select id="f-kind">
        <option value="paid">Paid entry</option>
        <option value="free">Free league</option>
      </select>
    </label>
    <div id="paid-fields">
      <label>Entry amount (minimum $1, no maximum)
        <input type="text" id="f-amount" inputmode="decimal" value="10">
      </label>
      <label>Entry asset
        <select id="f-asset">
          <option value="USDC">USDC</option>
          <option value="SOL">SOL (converted at the live CoinGecko price)</option>
        </select>
      </label>
    </div>
    <label>Max players (4-12)
      <input type="number" id="f-max" min="4" max="12" value="8">
    </label>
    <label>Draft mode
      <select id="f-draft">
        <option value="live">Live draft (60-second clock)</option>
        <option value="async">Async draft</option>
      </select>
    </label>
    <label class="check">
      <input type="checkbox" id="f-private"> Private league (invite code)
    </label>
    <button type="submit" class="primary">Create league</button>
    <p id="create-result" class="status"></p>
  </form>
  <p class="fineprint">The rake is fixed at 10% of the pot and the
  prize split is 60 / 30 / 10, published on every league page
  before anyone pays. Prizes are claimed by the winners, never
  sent automatically.</p>
"""
    return shell("Create league", body, user)


def duel_rules_html(league):
    """The published duel rules (§2.7) with this duel's numbers —
    shown before anyone stakes (the pre-entry contract, §9.2)."""
    meta = league.get("duel") or {}
    days = meta.get("duration_days") or league.get("duration_days") or 7
    stake = _entry_text(league)
    return f"""
    <h2>Duel rules (version {esc(league['rules_version'])})</h2>
    <ul class="rules">
      <li>Two players, 5 picks each, one round of {days} days.
      The challenger drafts first; picks then alternate. An asset
      drafted by one player leaves the board for the other
      (exclusive ownership). No captain, no boost, no transfers.
      The pure form.</li>
      <li>Stake: {esc(stake)}, paid into the pot wallet by both
      players. The duel starts when the second player stakes the
      same amount. A duel nobody accepts within 48 hours expires
      and the challenger's stake is refunded in full.</li>
      <li>After the draft, the picks are locked: the draft is
      hashed and the hash is committed in a Solana transaction.
      Picks cannot be edited after the lock.</li>
      <li>Winner takes the pot minus the house rake of exactly
      10%. The prize is <strong>claimed, not sent</strong>: the
      winner taps Claim, signs with their wallet, and is paid the
      exact amount (30 days to claim; the network fee is paid by
      the pot, never deducted).</li>
      <li><strong>Draw rule:</strong> if the two bags finish
      within 0.01 percentage points of each other, the duel is a
      draw. Both stakes are returned in full, automatically,
      with no rake taken.</li>
      <li>Dead picks: an asset that cannot be priced at the
      close settles at its last available price.</li>
    </ul>
"""


def duels_page(duel_list, players_by_id, accounting_by_id, user=None):
    """The duel board (§9.6, §9.1): open challenges anyone can
    accept, duels in flight, and settled results."""
    my_wallet = (user or {}).get("wallet")
    open_cards, live_cards, done_cards = [], [], []
    for duel in duel_list:
        players = players_by_id.get(duel["id"], [])
        acct = accounting_by_id.get(duel["id"], {"balance": 0})
        meta = duel.get("duel") or {}
        mine = any(p["wallet"] == my_wallet for p in players)
        outcome = ""
        if meta.get("outcome") == "WIN":
            outcome = (f' · Won by <code>'
                       f'{esc(_short_wallet(meta.get("winner_wallet")))}'
                       f'</code> by {meta.get("margin_pp"):.2f}pp')
        elif meta.get("outcome") == "DRAW":
            outcome = " · Draw, both stakes refunded in full"
        card = f"""
    <article class="card">
      <h3><a href="/league/{esc(duel['id'])}">{esc(duel['name'])}</a></h3>
      <p class="meta">{esc(_state_label(duel['state']))} · Stake {esc(_entry_text(duel))}
      · {esc(meta.get('duration_days') or duel.get('duration_days') or 7)} days
      · Players {len(players)}/2{outcome}</p>
      <p><a href="/league/{esc(duel['id'])}">Open duel</a> ·
         <a href="/league/{esc(duel['id'])}/ledger">Ledger</a></p>
    </article>"""
        if duel["state"] == "LOBBY" and not mine:
            open_cards.append(card)
        elif duel["state"] in ("SETTLED", "CANCELLED"):
            done_cards.append(card)
        else:
            live_cards.append(card)
    body = f"""
  <h1>Duels</h1>
  <p class="tagline">Head-to-head: 5 picks each, winner takes the
  pot minus the 10% rake. Finish within 0.01 points of each other
  and both stakes come back in full, with no rake on a draw.</p>
  <p class="page-actions"><a class="button" href="/duels/new">Create a duel</a></p>
  <h2>Open challenges</h2>
  <section class="grid">
    {''.join(open_cards) if open_cards else '<p>No open challenges. Create one.</p>'}
  </section>
  <h2>In flight</h2>
  <section class="grid">
    {''.join(live_cards) if live_cards else '<p>Nothing in flight.</p>'}
  </section>
  <h2>Settled</h2>
  <section class="grid">
    {''.join(done_cards) if done_cards else '<p>No settled duels yet.</p>'}
  </section>
"""
    return shell("Duels", body, user)


def create_duel_page(user=None):
    body = """
  <h1>Create a duel</h1>
  <form id="duel-form" class="form">
    <label>Duel name (optional)
      <input type="text" id="d-name" maxlength="60">
    </label>
    <label>Stake amount (minimum $1, no maximum)
      <input type="text" id="d-amount" inputmode="decimal" value="5">
    </label>
    <label>Stake asset
      <select id="d-asset">
        <option value="USDC">USDC</option>
        <option value="SOL">SOL (converted at the live CoinGecko price)</option>
      </select>
    </label>
    <label>Duration
      <select id="d-days">
        <option value="7">7 days</option>
        <option value="3">3 days</option>
      </select>
    </label>
    <label>Draft mode
      <select id="d-draft">
        <option value="live">Live draft (60-second clock)</option>
        <option value="async">Async draft</option>
      </select>
    </label>
    <button type="submit" class="primary">Create duel</button>
    <p id="duel-result" class="status"></p>
  </form>
  <p class="fineprint">You stake first from the duel page; the
  duel starts when a second player stakes the same amount. If
  nobody accepts within 48 hours, your stake is refunded in
  full. Winner takes the pot minus the fixed 10% rake; a finish
  within 0.01 points is a draw and both stakes come back.</p>
  <script type="module" src="/static/duels.js"></script>
"""
    return shell("Create duel", body, user)


def group_page(table, moves, assignments, user=None):
    """A season group's division tables (§9, §2.4): each
    division's final standings, the recorded promotion /
    relegation moves, and next season's assignments."""
    blocks = []
    for div in table["divisions"]:
        standings = div["standings"]
        rows = []
        rank = 1
        for group in standings["groups"]:
            for wallet in group:
                rows.append({
                    "wallet": wallet, "rank": rank, "picks": [],
                    "bag_value_usd": None, "round_score_pct": None,
                    "cumulative_pct": standings["totals"].get(wallet),
                    "seat": standings["seats"].get(wallet)})
            rank += len(group)
        blocks.append(
            f'<section><h2>{esc(div["division"] or "Division")}: '
            f'{esc(div["league_name"])} ({esc(_state_label(div["state"]))})</h2>'
            + _standings_block(rows, "close", "Standings",
                               division=div["division"])
            + "</section>")
    move_rows = "".join(
        f'<tr><td>{esc(m["direction"])}</td>'
        f'<td><code>{esc(_short_wallet(m["wallet"]))}</code></td>'
        f'<td>{esc(m["from_division"] or "")} to '
        f'{esc(m["to_division"] or "")}</td>'
        f'<td>{esc(m["basis"] or "")}</td></tr>'
        for m in moves)
    moves_block = f"""
  <section class="panel">
    <h2>Promotion &amp; relegation: next season</h2>
    <p class="fineprint">Top 2 of each lower division go up,
    bottom 2 of the division above come down, from the final
    standings. A tie at the cut moves the whole tied group.
    Level players are never split by a coin flip.</p>
    <table class="standings moves-table">
      <thead><tr><th>Move</th><th>Player</th><th>Division</th>
      <th>Basis</th></tr></thead>
      <tbody>{move_rows if move_rows else
              '<tr><td colspan="4">No moves recorded yet.</td></tr>'}</tbody>
    </table>
  </section>""" if moves is not None else ""
    body = f"""
  <h1>{esc(table['season_group'])}</h1>
  {''.join(blocks)}
  {moves_block}
"""
    return shell(table["season_group"], body, user)


def rules_html(league):
    """The published rules block (§2.9) with this league's numbers."""
    paid = league["entry_asset"] != "NONE"
    if paid:
        rake, prizes = scoring.compute_split(
            league["entry_amount"] * max(league["max_players"], 4))
        money_lines = f"""
      <li>Entry: {esc(_entry_text(league))}, paid into the league pot.
      Everyone pays, including the creator. No free seats.</li>
      <li>The house rake is exactly 10% of the pot, taken only at
      settlement. No other fee exists anywhere.</li>
      <li>The prize pool splits 60 / 30 / 10 to 1st / 2nd / 3rd.
      Rounding dust goes to 1st place.</li>
      <li>Ties: players tied for a paid place split the combined
      shares of the places they occupy, equally.</li>"""
    else:
        money_lines = """
      <li>This is a free league: no entry, no rake.</li>"""
    return f"""
    <h2>Rules (version {esc(league['rules_version'])})</h2>
    <ul class="rules">
      <li>Draft 10 assets in a snake draft. An asset can be drafted
      by only one player in this league (exclusive ownership).
      Each pick counts equally; your captain pick counts double.
      One all-in boost per season.</li>
      <li>Season: 4 rounds of 7 days. A transfer window opens at
      the round 2/3 boundary, up to 2 swaps.</li>
      <li>Draft mode: {esc(league['draft_mode'])}
      {'(60-second pick clock; a timeout or a disconnect means an auto-pick, and you can rejoin at any time)' if league['draft_mode'] == 'live' else '(async picks)'}.</li>
      <li>After the draft, the picks are locked: the draft is
      hashed and the hash is committed in a Solana transaction.
      Picks cannot be edited after the lock.</li>
      <li>Dead picks: an asset that cannot be priced at a round
      close settles at its last available price.</li>
      {money_lines}
      <li><strong>Prizes are not sent automatically.</strong>
      If you win, your prize waits for you in the app: tap Claim,
      sign with your wallet, and it is paid to that wallet. You
      have 30 days from settlement to claim. A prize not claimed
      in 30 days stays in the pot wallet and is shown as
      unclaimed on the league's public ledger. Claiming costs
      nothing. The network fee is paid by the pot, never
      deducted from your prize.</li>
      <li>Refunds are automatic and in full, with no rake: a
      league that fails to reach 4 paid players by its draft
      deadline is cancelled and every entry refunded; you can
      leave before the draft starts and get your entry back.
      After the draft locks, there are no refunds.</li>
    </ul>
"""


def _pct(value):
    if value is None:
        return "n/a"
    return f"{value:+.2f}%"


def _usd(value):
    if value is None:
        return "n/a"
    return f"${value:,.2f}"


def _price(value):
    if value is None:
        return "n/a"
    return f"${value:,.4f}" if value < 10 else f"${value:,.2f}"


def _short_wallet(wallet):
    if not wallet or len(wallet) <= 12:
        return wallet or ""
    return wallet[:6] + "…" + wallet[-4:]


def _pick_rows(picks, price_field):
    """Per-pick drill-down rows (§9.4): open -> current/close,
    return, contribution, captain + dead markers."""
    rows = []
    for p in picks:
        cap = ' <span class="cap-chip">CAPTAIN ×2</span>' if p.get("is_captain") else ""
        dead = (' <span class="dead-chip">DEAD, settled at last price</span>'
                if p.get("dead") else "")
        stale = ' <span class="stale-chip">last known price</span>' if p.get("stale") else ""
        label = esc(p.get("symbol") or p["asset_key"])
        rows.append(
            f'<tr><td>{label}{cap}{dead}{stale}</td>'
            f'<td>{_price(p.get("open"))}</td>'
            f'<td>{_price(p.get(price_field))}</td>'
            f'<td>{_pct(p.get("return") * 100 if p.get("return") is not None else None)}</td>'
            f'<td>{p.get("weight", 1)} unit{"s" if p.get("weight", 1) != 1 else ""}</td></tr>')
    return "".join(rows)


def _standings_block(standings, price_field, heading, provisional=False,
                     division=None):
    """Standings table (desktop) + cards (mobile) + bag drill-down,
    from one standings list (§9.4, §9.0). Used for the live table
    and re-rendered client-side by league.js from the same shape.
    Every name carries the division badge when the table belongs
    to a division (prestige pack, Day 8)."""
    if not standings:
        return f"<h2>{esc(heading)}</h2><p>No standings yet.</p>"
    badge = division_badge(division)
    table_rows, cards = [], []
    for s in standings:
        boost = ' <span class="boost-chip">BOOST ×2</span>' if s.get("boost") else ""
        who = (f'<a href="{player_link(s["wallet"])}">'
               f'<code title="{esc(s["wallet"])}">'
               f'{esc(_short_wallet(s["wallet"]))}</code></a>')
        table_rows.append(
            f'<tr><td>{s.get("rank", "")}</td><td>{who}{badge}{boost}</td>'
            f'<td>{_usd(s.get("bag_value_usd"))}</td>'
            f'<td>{_pct(s.get("round_score_pct"))}</td>'
            f'<td>{_pct(s.get("cumulative_pct"))}</td></tr>')
        cards.append(f"""
    <article class="standing-card">
      <p><strong>#{s.get('rank', '')} {who}</strong>{badge}{boost}</p>
      <p class="meta">Bag {_usd(s.get('bag_value_usd'))} · Round
      {_pct(s.get('round_score_pct'))} · Season {_pct(s.get('cumulative_pct'))}</p>
    </article>""")
    drills = []
    for s in standings:
        drills.append(f"""
    <details class="bag-drill">
      <summary>Bag: <code>{esc(_short_wallet(s['wallet']))}</code>
      (seat {esc(s.get('seat') or '')})</summary>
      <table class="bag-table">
        <thead><tr><th>Pick</th><th>Open</th><th>Now / close</th>
        <th>Return</th><th>Weight</th></tr></thead>
        <tbody>{_pick_rows(s.get('picks', []), price_field)}</tbody>
      </table>
    </details>""")
    note = ('<p class="fineprint">Provisional. This round is still '
            'running; scores freeze at the round close.</p>'
            if provisional else "")
    return f"""
  <h2>{esc(heading)}</h2>
  {note}
  <table class="standings">
    <thead><tr><th>#</th><th>Player</th><th>Bag value</th>
    <th>Round</th><th>Season</th></tr></thead>
    <tbody>{''.join(table_rows)}</tbody>
  </table>
  <div class="standing-cards">{''.join(cards)}</div>
  {''.join(drills)}"""


def _transfer_panel(league, transfer, swap_assets, players, user):
    """The transfer-window panel (§9.4, §2.5): rendered only
    while the window is open. Shows swaps remaining, the viewer's
    bag with a swap form, the captain warning, and the window's
    swap history for the whole league."""
    if not transfer or not transfer.get("open"):
        return ""
    my_wallet = (user or {}).get("wallet")
    is_player = any(p["wallet"] == my_wallet for p in players)
    history = "".join(
        f'<li><code>{esc(_short_wallet(s["wallet"]))}</code>: '
        f'{esc(s.get("out_symbol") or s["out_asset_key"])} for '
        f'{esc(s.get("in_symbol") or s["in_asset_key"])}'
        f'{" (captain swapped, double weight lost)" if s.get("was_captain") else ""}</li>'
        for s in transfer.get("swaps", []))
    form = ""
    if is_player:
        remaining = transfer.get("my_swaps_remaining")
        out_options = "".join(
            '<option value="' + esc(p["asset_key"]) + '"'
            + (' data-captain="1"' if p["is_captain"] else '')
            + '>' + esc(p.get("symbol") or p["asset_key"])
            + (' (captain)' if p["is_captain"] else '') + '</option>'
            for p in transfer.get("my_bag", []))
        in_options = "".join(
            f'<option value="{esc(a["id"])}">'
            f'{esc(a.get("symbol") or a["id"])} · '
            f'{esc(a.get("name") or "")}</option>'
            for a in (swap_assets or []))
        form = f"""
      <p>You have <strong>{remaining}</strong> swap(s) left in
      this window (maximum 2 per season).</p>
      <form id="swap-form" class="form">
        <label>Swap out
          <select id="swap-out">{out_options}</select>
        </label>
        <label>Swap in (not owned by anyone in this league)
          <select id="swap-in">{in_options}</select>
        </label>
        <p class="fineprint" id="swap-captain-warn" hidden>
        Warning: that pick is your captain. The replacement takes
        the slot at SINGLE weight. The captain's double weight
        is lost for the rest of the season.</p>
        <button type="submit" id="swap-btn"
        {'disabled' if not remaining else ''}>Make the swap</button>
        <p id="swap-result" class="status"></p>
      </form>"""
    return f"""
  <section class="panel" id="transfer-panel">
    <h2>Transfer window: open</h2>
    <p class="fineprint">The mid-season window is open (it closes
    when round 3 closes). A swapped-in asset's run starts from
    the round 2/3 boundary price, with no retroactive gains. Every
    swap is recorded on the league record and the draft lock is
    never edited.</p>
    {form}
    {'<h3>Swaps so far</h3><ul class="seats">' + history + '</ul>'
     if history else '<p>No swaps yet in this window.</p>'}
  </section>
  <script type="module" src="/static/transfers.js"></script>"""


def season_html(league, season, players, user=None, transfer=None,
                swap_assets=None):
    """The season screen (§9.4) for LIVE / SETTLING / SETTLED
    leagues: live table, frozen round tabs, cumulative standings,
    boost arming, dispute banner. Prices shown -> the shell footer
    carries the badge (§9.8)."""
    my_wallet = (user or {}).get("wallet")
    parts = []
    if season.get("demo_mode"):
        parts.append('<p class="demo-label">Demo league, accelerated'
                     ' rounds</p>')
    for rs in season.get("round_states", []):
        if rs["state"] == "PAUSED_DISPUTE":
            parts.append(
                f'<p class="dispute-banner">Round {rs["round_no"]} '
                f'settlement is paused: {esc(rs.get("note") or "")} '
                f'No score freezes on a disputed price.</p>')
    current = season.get("current_round")
    live = season.get("live")
    if league["state"] == "LIVE":
        if live and live.get("standings"):
            parts.append(
                '<div id="standings-live">'
                + _standings_block(live["standings"], "current",
                                   f'Round {current}: live table',
                                   provisional=True,
                                   division=league.get("division"))
                + "</div>")
        else:
            parts.append(
                '<div id="standings-live"><h2>Live table</h2>'
                '<p>The live table is loading. Prices refresh on the'
                ' 15-minute tick.</p></div>')
        # Boost arming (§2.2): only for rounds that have not opened.
        if my_wallet and any(p["wallet"] == my_wallet for p in players) \
                and league.get("kind") != "duel" and current:
            buttons = "".join(
                f'<button type="button" class="boost-btn" '
                f'data-round="{rn}">Arm all-in boost for round {rn}</button>'
                for rn in range(current + 1, season["rounds_total"] + 1))
            if buttons:
                parts.append(
                    f'<section class="panel"><h2>All-in boost</h2>'
                    f'<p class="fineprint">Once per season: double one'
                    f' round\'s score. It must be armed before that'
                    f' round opens.</p>{buttons}'
                    f'<p id="boost-result" class="status"></p></section>')
    # Transfer window (§2.5): the panel exists only while open.
    panel = _transfer_panel(league, transfer, swap_assets, players, user)
    if panel:
        parts.append(panel)
    # Frozen rounds, behind tabs (§9.4 round tabs).
    frozen = season.get("frozen_rounds", [])
    if frozen:
        tabs = "".join(
            f'<button type="button" class="chip round-tab'
            f'{" active" if i == len(frozen) - 1 else ""}" '
            f'data-round="{fr["round_no"]}">Round {fr["round_no"]}</button>'
            for i, fr in enumerate(frozen))
        sections = []
        for i, fr in enumerate(frozen):
            rows = []
            for wallet, score in sorted(fr["scores"].items(),
                                        key=lambda kv: -kv[1]):
                detail = fr["detail"].get(wallet, {})
                rows.append({
                    "wallet": wallet, "rank": len(rows) + 1,
                    "bag_value_usd": detail.get("bag_value_usd"),
                    "round_score_pct": score,
                    "cumulative_pct": None,
                    "boost": detail.get("boost", False),
                    "picks": detail.get("picks", []),
                    "seat": next((p["seat"] for p in players
                                  if p["wallet"] == wallet), None),
                })
            for row in rows:
                row["cumulative_pct"] = sum(
                    f2["scores"].get(row["wallet"], 0.0)
                    for f2 in frozen if f2["round_no"] <= fr["round_no"])
            hidden = "" if i == len(frozen) - 1 else " hidden"
            sections.append(
                f'<div class="round-section" data-round="{fr["round_no"]}"'
                f'{hidden}>'
                + _standings_block(rows, "close",
                                   f'Round {fr["round_no"]}: final',
                                   division=league.get("division"))
                + "</div>")
        parts.append(
            f'<section><h2>Finished rounds</h2><div class="chips">'
            f'{tabs}</div>{"".join(sections)}</section>')
    # Cumulative season standings (frozen rounds only).
    cumulative = season.get("cumulative") or {}
    if cumulative:
        rows = []
        groups = season.get("groups") or []
        rank = 1
        for group in groups:
            for wallet in group:
                rows.append({
                    "wallet": wallet, "rank": rank,
                    "bag_value_usd": None, "round_score_pct": None,
                    "cumulative_pct": cumulative[wallet], "picks": [],
                    "seat": next((p["seat"] for p in players
                                  if p["wallet"] == wallet), None),
                })
            rank += len(group)
        parts.append(_standings_block(rows, "close", "Season standings",
                                      division=league.get("division")))
    return "\n".join(parts)


def _claims_html(league, claims_list, user=None):
    """The settled-state prizes block (§9.4, Directive 7): every
    prize with its live claim state. Only the winner sees a Claim
    button on their own prize — the button opens the confirmation
    (amount, asset, destination wallet), then the Privy signature
    prompt; the actual signing lives in /static/claim.js."""
    if not claims_list or league["state"] not in ("SETTLING", "SETTLED"):
        return ""
    my_wallet = (user or {}).get("wallet")
    badge = division_badge(league.get("division"))
    rows = []
    for c in sorted(claims_list, key=lambda c: (c["place"] or 99, c["id"])):
        amount = (f'{ledger.format_amount(c["amount"], c["asset"])}'
                  f' {esc(c["asset"])}')
        who = (f'<a href="{player_link(c["wallet"])}">'
               f'<code title="{esc(c["wallet"])}">'
               f'{esc(_short_wallet(c["wallet"]))}</code></a>{badge}')
        if c["state"] == "CLAIMABLE":
            days = max(0, (c["expires_at"] - int(time.time())) // 86400)
            state = f'CLAIMABLE: {days} days left to claim'
            if my_wallet == c["wallet"]:
                state += (
                    f' <button type="button" class="claim-btn"'
                    f' data-claim-id="{c["id"]}">Claim {esc(amount)}</button>'
                    f'<span class="claim-panel" id="claim-panel-{c["id"]}"'
                    f' hidden></span>')
        elif c["state"] in ("CLAIM_REQUESTED", "SENT"):
            state = "Claim in flight, payment on its way"
        elif c["state"] == "CONFIRMED":
            tx = solana_client.explorer_tx_url(c["payout_tx_sig"] or "")
            state = (f'CLAIMED: <a href="{esc(tx)}">payout'
                     f' transaction</a>')
        elif c["state"] == "EXPIRED":
            state = ("UNCLAIMED. The 30-day window closed; the prize"
                     " stays in the pot wallet and is disclosed on"
                     " the public ledger")
        else:
            state = esc(c["state"])
        place = {1: "1st", 2: "2nd", 3: "3rd"}.get(c["place"],
                                                   f'#{c["place"]}')
        rows.append(
            f'<tr><td>{place}</td><td>{who}</td><td>{esc(amount)}</td>'
            f'<td>{state}</td></tr>')
    return f"""
  <section class="panel">
    <h2>Prizes are claimed by the winners</h2>
    <p class="fineprint">Prizes are never sent automatically. Each
    winner taps Claim, signs with their own wallet, and the exact
    amount is paid to that wallet. The network fee is paid by the
    pot, never deducted from the prize. Unclaimed prizes stay in
    the pot wallet and are disclosed as UNCLAIMED on the
    <a href="/league/{esc(league['id'])}/ledger">public ledger</a>.</p>
    <table class="standings">
      <thead><tr><th>Place</th><th>Winner</th><th>Prize</th>
      <th>Claim state</th></tr></thead>
      <tbody>{''.join(rows)}</tbody>
    </table>
    <p id="claim-result" class="status"></p>
  </section>
  <script type="module" src="/static/claim.js"></script>"""


def _duel_outcome_html(league):
    """The settled duel's result banner (§9.6): winner + margin,
    or the draw with its automatic refunds. Claim state renders
    in the shared prizes block below (§3.5)."""
    meta = league.get("duel") or {}
    if not meta.get("outcome"):
        return ""
    if meta["outcome"] == "DRAW":
        return ('<p class="demo-label">Result: DRAW. The bags'
                f' finished within {abs(meta.get("margin_pp") or 0):.4f}'
                ' points. Both stakes were refunded in full,'
                ' automatically, with no rake.</p>')
    return (f'<p class="demo-label">Result: '
            f'<code>{esc(_short_wallet(meta.get("winner_wallet")))}</code>'
            f' wins by {abs(meta.get("margin_pp") or 0):.2f} points.'
            ' The prize waits below for the winner to claim it.</p>')


def _group_block(league, group_table):
    """Compact division standings for a grouped league (§2.4):
    every division's current top of table + a link to the full
    group page."""
    if not group_table:
        return ""
    lines = []
    for div in group_table["divisions"]:
        totals = div["standings"]["totals"]
        leader = max(totals.items(), key=lambda kv: kv[1])[0] \
            if totals else None
        lines.append(
            f'<li>{esc(div["division"] or "")}: '
            f'<a href="/league/{esc(div["league_id"])}">'
            f'{esc(div["league_name"])}</a>'
            + (f', led by <code>{esc(_short_wallet(leader))}</code>'
               f' ({totals[leader]:+.2f}%)' if leader else '')
            + '</li>')
    return f"""
  <section class="panel">
    <h2>Season group: {esc(league['season_group'])}</h2>
    <ul class="seats">{''.join(lines)}</ul>
    <p><a href="/groups/{esc(league['season_group'])}">Full
    division tables + promotion / relegation</a></p>
  </section>"""


def _feed_html(league, messages, players, user=None):
    """The league feed (§9.4, Day 8): system events written by
    the game itself at real transitions, plus trash-talk posts
    by the league's players. The post box appears only for a
    signed-in player of this league (the server enforces the
    same rule + the rate limits, app/feed.py). Live updates poll
    /api/leagues/<id>/feed via /static/feed.js."""
    my_wallet = (user or {}).get("wallet")
    is_player = any(p["wallet"] == my_wallet for p in players)
    rows = []
    for m in messages or []:
        when = time.strftime("%b %d, %H:%M", time.gmtime(m["created_at"]))
        if m["kind"] == "system":
            rows.append(
                f'<li class="feed-msg feed-system">'
                f'<p class="feed-meta">{when} UTC · game</p>'
                f'<p>{esc(m["body"])}</p></li>')
        else:
            rows.append(
                f'<li class="feed-msg">'
                f'<p class="feed-meta">{when} UTC · '
                f'<a href="{player_link(m["wallet"])}">'
                f'<code>{esc(_short_wallet(m["wallet"]))}</code></a></p>'
                f'<p>{esc(m["body"])}</p></li>')
    listing = "".join(rows) if rows else \
        '<li class="feed-msg"><p>Nothing yet. The first event lands here.</p></li>'
    if not user:
        post_box = ('<p class="fineprint"><a href="/">Sign in</a>'
                    ' to join the talk.</p>')
    elif is_player:
        post_box = f"""
      <form id="feed-form" class="form">
        <label>Talk trash (280 characters, play nice)
          <textarea id="feed-body" rows="2" maxlength="280"></textarea>
        </label>
        <button type="submit">Post</button>
        <p id="feed-result" class="status"></p>
      </form>"""
    else:
        post_box = ('<p class="fineprint">Only players in this'
                    ' league can post in its feed.</p>')
    return f"""
  <section class="panel feed-panel" id="feed-panel">
    <h2>Trash talk &amp; activity</h2>
    <ul class="feed-list" id="feed-list">{listing}</ul>
    {post_box}
  </section>
  <script type="module" src="/static/feed.js"></script>"""


def league_page(league, players, accounting, user=None, season=None,
                demo=False, claims_list=None, transfer=None,
                swap_assets=None, group_table=None, feed_messages=None):
    is_duel = league.get("kind") == "duel"
    paid = league["entry_asset"] != "NONE"
    signed_in = bool(user)
    my_wallet = (user or {}).get("wallet")
    joined = any(p["wallet"] == my_wallet for p in players)
    pot_now = accounting["balance"]
    example_pot = league["entry_amount"] * (
        2 if is_duel else max(len(players), 4)) \
        if paid else league["seed_amount"]
    rake_ex, prize_ex = (scoring.compute_split(example_pot)
                         if paid else (0, [0, 0, 0]))
    seats = "".join(
        f'<li>Seat {p["seat"]}: <code title="{esc(p["wallet"])}">'
        f'{esc(_short_wallet(p["wallet"]))}</code>'
        f'{" · paid" if p["paid_tx"] else ""}</li>'
        for p in players) or "<li>No players yet.</li>"
    if not signed_in:
        join_panel = ('<p><a href="/">Sign in</a> to join this league.</p>')
    elif joined:
        join_panel = "<p>You are in. Your seat is reserved.</p>"
    elif league["state"] != "LOBBY":
        join_panel = f"<p>This league is {esc(league['state'])}. Entries are closed.</p>"
    elif not paid:
        join_panel = f"""
      <form id="join-free-form" class="form">
        {'<label>Invite code <input type="text" id="j-code"></label>' if league['invite_code'] else ''}
        <button type="submit">Join this free league</button>
        <p id="join-result" class="status"></p>
      </form>"""
    else:
        join_panel = f"""
      <div id="join-paid">
        {'<label>Invite code <input type="text" id="j-code"></label>' if league['invite_code'] else ''}
        <button type="button" id="pay-info-btn">Join &amp; pay</button>
        <div id="pay-info" hidden>
          <p>Send exactly <strong>{esc(_entry_text(league))}</strong>
          from your wallet to the pot wallet, with the memo below.
          Your seat is confirmed only when the payment is verified
          on chain, never on trust.</p>
          <p>Pot wallet: <code id="pi-to"></code></p>
          <p>Memo: <code id="pi-memo"></code></p>
          <p>Reference: <code id="pi-ref"></code></p>
          <button type="button" id="verify-btn">I've paid, verify my entry</button>
          <p id="join-result" class="status"></p>
        </div>
      </div>"""
    invite = ""
    if league["invite_code"] and my_wallet == league["creator_wallet"]:
        invite = (f'<p>Invite code (you are the creator): '
                  f'<code>{esc(league["invite_code"])}</code></p>')
    body = f"""
  <h1>{esc(league['name'])}</h1>
  <p class="meta">{esc(_state_label(league['state']))}{division_badge(league.get('division'))} · Draft: {esc(league['draft_mode'])}
  · Invite link: <code>/league/{esc(league['id'])}</code></p>
  {invite}
  {_duel_outcome_html(league) if is_duel else ''}
  <div class="lobby">
    <section class="lobby-rules">{duel_rules_html(league) if is_duel else rules_html(league)}</section>
    <aside class="lobby-side">
      <h2>{'Duel' if is_duel else 'Lobby'}</h2>
      <p>Pot so far: <strong>{esc(_pot_text(league, accounting))}</strong>
      (live from the ledger)</p>
      <p>{'Stake' if is_duel else 'Entry'}: {esc(_entry_text(league))}</p>
      <p>Players: {len(players)}/{league['max_players']}</p>
      <ul class="seats">{seats}</ul>
      {'<p class="fineprint">The winner takes the pot minus the rake: rake ' + ledger.format_amount(rake_ex, league['entry_asset']) + ', winner ' + ledger.format_amount(prize_ex[0] + prize_ex[1] + prize_ex[2], league['entry_asset']) + f' {league["entry_asset"]} on a full pot. A draw refunds both stakes in full.</p>' if paid and is_duel else ''}
      {'<p class="fineprint">At 4+ players the split is: rake ' + ledger.format_amount(rake_ex, league['entry_asset']) + ', prizes ' + ' / '.join(ledger.format_amount(p, league['entry_asset']) for p in prize_ex) + f' {league["entry_asset"]} (shown for a ' + str(max(len(players), 4)) + '-player pot).</p>' if paid and not is_duel else ''}
      {join_panel}
      {'<p><a class="button" href="/league/' + esc(league['id']) + '/draft">Enter the draft room</a></p>' if league['state'] == 'DRAFTING' else ''}
      {'<p><a href="/league/' + esc(league['id']) + '/verify">Verify the draft lock</a></p>' if league['state'] in ('LIVE', 'SETTLING', 'SETTLED') else ''}
      <p><a href="/league/{esc(league['id'])}/ledger">Public ledger</a> ·
         <a href="/settle-desk">Settle Desk history</a></p>
    </aside>
  </div>
  <div class="season-grid">
    <div class="season-main">
  {season_html(league, season, players, user, transfer=transfer, swap_assets=swap_assets) if season else ''}
  {_group_block(league, group_table)}
  {_claims_html(league, claims_list or [], user)}
    </div>
    <aside class="season-side">
  {_feed_html(league, feed_messages or [], players, user)}
    </aside>
  </div>
  <script>window.FB_LEAGUE_ID = {json.dumps(league['id'])};</script>
  {'<script type="module" src="/static/league.js"></script>' if season else ''}
"""
    return shell(league["name"], body, user)


def draft_room_page(league, user=None, demo=False):
    """The draft room (§9.3): desktop three columns — catalogue
    (search + type filters) left, pick board centre, clock + my
    bag right; mobile stacks clock/bag first, then catalogue,
    then board (§9.0). Live state comes from the polling API
    (2s, §9.3) via /static/draft.js."""
    demo_label = ('<p class="demo-label">Demo league, accelerated'
                  ' rounds</p>') if demo else ""
    body = f"""
  <h1>Draft room: {esc(league['name'])}</h1>
  {demo_label}
  <p class="meta">Snake draft with exclusive ownership: an asset
  drafted by one player leaves the board for everyone. Your
  captain pick counts double. Prices below are for drafting;
  the prices that settle are the snapshots taken at lock.</p>
  <div class="draft-room">
    <section class="draft-pool panel">
      <h2>Available pool</h2>
      <input type="search" id="pool-search" placeholder="Search the catalogue…">
      <div class="chips" id="pool-chips">
        <button type="button" data-type="" class="chip active">All</button>
        <button type="button" data-type="crypto" class="chip">Crypto</button>
        <button type="button" data-type="stock" class="chip">Stocks</button>
        <button type="button" data-type="solana-token" class="chip">Solana tokens</button>
      </div>
      <ul id="pool-list" class="pool-list"><li>Loading the pool…</li></ul>
    </section>
    <section class="draft-board panel">
      <h2>Pick board</h2>
      <div id="board"><p>No picks yet.</p></div>
    </section>
    <aside class="draft-side panel">
      <div id="clock-box">
        <h2>On the clock</h2>
        <p id="on-clock"></p>
        <p id="clock" class="clock"></p>
        <p id="draft-status" class="status"></p>
      </div>
      <h2>My bag</h2>
      <ul id="my-bag" class="bag-list"><li>Nothing drafted yet.</li></ul>
      <p class="fineprint">Tap one of your picks during the captain
      window to make it your captain (double weight).</p>
    </aside>
  </div>
  <p id="draft-error" class="status"></p>
  <p><a href="/league/{esc(league['id'])}">Back to the league</a> ·
     <a href="/league/{esc(league['id'])}/verify">Verify</a></p>
  <script>window.FB_LEAGUE_ID = {json.dumps(league['id'])};</script>
  <script type="module" src="/static/draft.js"></script>
"""
    return shell(f"Draft room: {league['name']}", body, user)


def _verify_report_html(league, report):
    """The full re-derivation (§6.2, §9.5): every check green/red,
    the per-round price chain with its archived responses, the
    recomputed standings, the prize split and the claim
    transactions — all derived from stored artifacts alone."""
    if not report:
        return ""
    check_rows = "".join(
        f'<tr><td>{CHECK_ICON if c["ok"] else CROSS_ICON}</td>'
        f'<td>{esc(c["name"].replace("_", " "))}</td>'
        f'<td>{esc(c["detail"])}</td></tr>'
        for c in report["checks"])
    overall = ("Every check re-derives green. This result does "
               "not depend on trusting the server"
               if report["ok"] else
               "At least one check FAILED. See the rows marked "
               "with a cross")
    chain_blocks = []
    for entry in report["price_chain"]:
        rows = "".join(
            f'<tr><td>{esc(a["asset_key"])}</td>'
            f'<td>{_price(a["price_usd"])}</td>'
            f'<td>{esc(a["source_step"] or "")}</td>'
            f'<td>{_price(a["cross_check_usd"])}</td>'
            f'<td>{"DISPUTED" if a["disputed"] else ""}'
            f'{"DEAD, last price" if a["dead"] else ""}</td></tr>'
            for a in entry["assets"])
        chain_blocks.append(f"""
    <details class="bag-drill">
      <summary>Round {entry['round_no']} {esc(entry['phase'])}
      snapshot · {time.strftime('%Y-%m-%d %H:%M', time.gmtime(entry['ts']))}
      UTC · archive SHA-256 <code>{esc((entry['raw_hash'] or '')[:16])}…</code>
      · <a href="/league/{esc(league['id'])}/verify/archive/{esc(entry['archive_file'])}">download the archived response</a></summary>
      <table class="bag-table">
        <thead><tr><th>Asset</th><th>Price</th><th>How priced</th>
        <th>Cross-check</th><th>Flags</th></tr></thead>
        <tbody>{rows}</tbody>
      </table>
    </details>""")
    standings_rows = "".join(
        f'<tr><td>{i + 1}</td><td><code>{esc(s["wallet"])}</code></td>'
        f'<td>{_pct(s["total_pct"])}</td></tr>'
        for i, s in enumerate(report["standings"]))
    asset = league["entry_asset"]
    prize_rows = "".join(
        f'<tr><td>{p["place"]}</td><td><code>{esc(p["wallet"])}</code></td>'
        f'<td>{ledger.format_amount(p["amount"], asset)} {esc(asset)}</td></tr>'
        for p in report["prizes"])
    claim_lines = []
    for c in report["claims"]:
        line = (f'<li>Place {c["place"]}: <code>{esc(c["wallet"])}</code>'
                f' · {ledger.format_amount(c["amount"], c["asset"])}'
                f' {esc(c["asset"])} · {esc(c["state"])}')
        if c.get("payout_tx_sig"):
            line += (f' · <a href="{esc(solana_client.explorer_tx_url(c["payout_tx_sig"]))}">'
                     f'payout transaction</a>')
        claim_lines.append(line + "</li>")
    trophy = report.get("trophy")
    trophy_line = ""
    if trophy:
        trophy_line = (
            f'<p>Trophy: minted to <code>{esc(trophy["winner_wallet"])}</code>'
            f' ({esc(trophy.get("standard") or "")}), '
            f'<a href="{esc(solana_client.explorer_tx_url(trophy["mint_tx_sig"] or ""))}">'
            f'mint transaction</a>, asset <code>{esc(trophy.get("asset_id") or "")}</code>.</p>')
    acct = report["accounting"]
    return f"""
  <h2>Full re-derivation: settle it yourself</h2>
  <p><strong>{overall}.</strong> Every number below is recomputed
  from the stored artifacts: the draft document, the archived
  CoinGecko responses, the frozen snapshots, the scoring formula
  and the public ledger. The same report is available as JSON at
  <code>/api/leagues/{esc(league['id'])}/verify-full</code>.</p>
  <table class="ledger">
    <thead><tr><th></th><th>Check</th><th>Result</th></tr></thead>
    <tbody>{check_rows}</tbody>
  </table>
  <h3>Price chain (archived responses)</h3>
  {''.join(chain_blocks)}
  <h3>Recomputed final standings</h3>
  <table class="standings">
    <thead><tr><th>#</th><th>Player</th><th>Season score</th></tr></thead>
    <tbody>{standings_rows}</tbody>
  </table>
  <h3>Prize split, re-derived</h3>
  <p>Pot {ledger.format_amount(report['pot'], asset)} {esc(asset)} ·
  rake {ledger.format_amount(report['rake'], asset)} {esc(asset)}
  (10%, paid leagues only) · ledger balance
  {ledger.format_amount(acct['balance'], asset)} {esc(asset)}
  (inflows {ledger.format_amount(acct['inflows'], asset)} − outflows
  {ledger.format_amount(acct['outflows'], asset)}).</p>
  <table class="standings">
    <thead><tr><th>Place</th><th>Winner</th><th>Prize</th></tr></thead>
    <tbody>{prize_rows}</tbody>
  </table>
  <h3>Claims</h3>
  <ul>{''.join(claim_lines) if claim_lines else '<li>No claims yet.</li>'}</ul>
  {trophy_line}
"""


def verify_page(league, verification, user=None, report=None):
    """Ledger + Verify (§9.5): the draft-lock document, its hash,
    the memo transaction, and the re-derivation result — the same
    check anyone can run from the stored rows (§6.1)."""
    if not verification.get("locked"):
        body = f"""
  <h1>Verify: {esc(league['name'])}</h1>
  <p>This league's draft has not locked yet. When it does, the
  draft document, its SHA-256 hash and the Solana memo transaction
  committing it will appear here.</p>
  <p><a href="/league/{esc(league['id'])}">Back to the league</a></p>
"""
        return shell(f"Verify: {league['name']}", body, user)
    doc_json = esc(json.dumps(verification["document"], indent=2,
                              sort_keys=True))
    match = ("The re-derived hash matches the committed hash"
             if verification["hash_matches"] and verification["document_matches"]
             else "MISMATCH. The stored picks do not reproduce the"
                  " committed hash")
    body = f"""
  <h1>Verify: {esc(league['name'])}</h1>
  <p><strong>Draft lock:</strong> {match}.</p>
  <dl class="verify">
    <dt>Committed hash (SHA-256)</dt><dd><code>{esc(verification['committed_hash'])}</code></dd>
    <dt>Re-derived hash</dt><dd><code>{esc(verification['derived_hash'])}</code></dd>
    <dt>Memo transaction</dt>
    <dd><a href="{esc(verification['explorer_url'])}">{esc(verification['memo_tx_sig'])}</a></dd>
    <dt>Memo text</dt><dd><code>{esc(verification['memo_text'])}</code></dd>
  </dl>
  <h2>Hash it yourself</h2>
  <p>Take the document below, save it as canonical JSON (keys
  sorted, no whitespace, UTF-8), SHA-256 it, and compare with the
  memo text in the transaction above. No trust in this server is
  required.</p>
  <pre class="doc">{doc_json}</pre>
  {_verify_report_html(league, report)}
  <p><a href="/league/{esc(league['id'])}">Back to the league</a> ·
     <a href="/league/{esc(league['id'])}/ledger">Public ledger</a></p>
"""
    return shell(f"Verify: {league['name']}", body, user)


def ledger_page(league, rows, accounting, league_claims, user=None):
    asset = league["entry_asset"]
    body_rows = []
    for r in rows:
        tx = (f'<a href="{esc(solana_client.explorer_tx_url(r["tx_sig"]))}">'
              f'{esc(r["tx_sig"][:12])}…</a>') if r["tx_sig"] else "n/a"
        body_rows.append(
            f'<tr><td>{esc(r["kind"])}</td>'
            f'<td><code>{esc(r["wallet"] or "")}</code></td>'
            f'<td>{ledger.format_amount(r["amount"], r["asset"])} {esc(r["asset"])}</td>'
            f'<td>{tx}</td><td>{esc(r["state"])}</td>'
            f'<td>{time.strftime("%Y-%m-%d %H:%M", time.gmtime(r["created_at"]))} UTC</td></tr>')
    awaiting = []
    for c in league_claims:
        if c["state"] == "CLAIMABLE":
            days = max(0, (c["expires_at"] - int(time.time())) // 86400)
            awaiting.append(
                f'<li>Awaiting claim: <code>{esc(c["wallet"])}</code> · '
                f'{ledger.format_amount(c["amount"], c["asset"])} {esc(c["asset"])}'
                f' ({days} days left)</li>')
    recon = (
        f'Inflows {ledger.format_amount(accounting["inflows"], asset)} − '
        f'outflows {ledger.format_amount(accounting["outflows"], asset)} = '
        f'pot {ledger.format_amount(accounting["balance"], asset)} {esc(asset)}'
        + (f'; unclaimed still in pot: '
           f'{ledger.format_amount(accounting["unclaimed"], asset)} {esc(asset)}'
           if accounting["unclaimed"] else ""))
    body = f"""
  <h1>Ledger: {esc(league['name'])}</h1>
  <p class="meta">Every money movement for this league, in time
  order. Reconstruct the same numbers from the pot wallet's chain
  history plus the league reference key
  <code>{esc(league['reference_key'])}</code>.</p>
  <p><strong>Reconciliation:</strong> {esc(recon)}</p>
  {'<ul class="awaiting">' + ''.join(awaiting) + '</ul>' if awaiting else ''}
  <table class="ledger">
    <thead><tr><th>Kind</th><th>Wallet</th><th>Amount</th>
    <th>Transaction</th><th>State</th><th>When</th></tr></thead>
    <tbody>{''.join(body_rows) if body_rows else '<tr><td colspan="6">No movements yet.</td></tr>'}</tbody>
  </table>
  <p><a href="/league/{esc(league['id'])}">Back to the league</a></p>
"""
    return shell(f"Ledger: {league['name']}", body, user)


def settle_desk_page(history, user=None):
    """Public proof of settlement: every settled or cancelled
    league and duel, from frozen scores, claims and the ledger.
    Empty means empty. Nothing here is sample history."""
    cards = []
    for item in history:
        league = item["league"]
        asset = league["entry_asset"]
        kind = "Duel" if league.get("kind") == "duel" else "League"
        when = ""
        if item.get("settled_at"):
            when = (" · settled " + time.strftime(
                "%Y-%m-%d %H:%M", time.gmtime(item["settled_at"]))
                + " UTC")
        score_rows = "".join(
            f'<tr><td>{i + 1}</td>'
            f'<td><a href="{player_link(s["wallet"])}">'
            f'<code title="{esc(s["wallet"])}">'
            f'{esc(_short_wallet(s["wallet"]))}</code></a></td>'
            f'<td>{_pct(s["score_pct"])}</td></tr>'
            for i, s in enumerate(item["scores"]))
        if not score_rows:
            score_rows = ('<tr><td colspan="3">No frozen scores '
                          'recorded for this game.</td></tr>')
        claim_rows = []
        for c in item["claims"]:
            tx = ""
            if c.get("payout_tx_sig"):
                tx = (f' · <a href="{esc(solana_client.explorer_tx_url(c["payout_tx_sig"]))}">'
                      'payout transaction</a>')
            claim_rows.append(
                f'<li>Place {esc(c["place"])}: '
                f'<code title="{esc(c["wallet"])}">'
                f'{esc(_short_wallet(c["wallet"]))}</code> · '
                f'{ledger.format_amount(c["amount"], c["asset"])} '
                f'{esc(c["asset"])} · {esc(c["state"])}{tx}</li>')
        money_rows = []
        for r in item["ledger_rows"]:
            if r["kind"] not in ("RAKE", "PAYOUT", "REFUND", "UNCLAIMED"):
                continue
            tx = ""
            if r.get("tx_sig"):
                tx = (f' · <a href="{esc(solana_client.explorer_tx_url(r["tx_sig"]))}">'
                      'Solana transaction</a>')
            money_rows.append(
                f'<li>{esc(r["kind"].title())}: '
                f'{ledger.format_amount(r["amount"], r["asset"])} '
                f'{esc(r["asset"])} · {esc(r["state"])}{tx}</li>')
        proof = []
        if item.get("memo") and item["memo"].get("memo_tx_sig"):
            proof.append(
                f'<a href="{esc(solana_client.explorer_tx_url(item["memo"]["memo_tx_sig"]))}">'
                'draft lock transaction</a>')
        trophy = item.get("trophy")
        if trophy and trophy.get("mint_tx_sig"):
            proof.append(
                f'<a href="{esc(solana_client.explorer_tx_url(trophy["mint_tx_sig"]))}">'
                'trophy mint transaction</a>')
        winner = ""
        if item["claims"]:
            top = item["claims"][0]
            winner = (f'<p class="winner-line">Winner: <code title="{esc(top["wallet"])}">'
                      f'{esc(_short_wallet(top["wallet"]))}</code></p>')
        elif item["scores"]:
            top = item["scores"][0]
            winner = (f'<p class="winner-line">Top score: <code title="{esc(top["wallet"])}">'
                      f'{esc(_short_wallet(top["wallet"]))}</code> '
                      f'{_pct(top["score_pct"])}</p>')
        cards.append(f"""
    <article class="card settle-card">
      <h2><a href="/league/{esc(league['id'])}">{esc(league['name'])}</a></h2>
      <p class="meta">{kind} · {esc(_state_label(league['state']))}{when}
      · {len(item['players'])} players</p>
      {winner}
      <p class="pot-line">Pot {ledger.format_amount(item['pot'], asset)} {esc(asset)}
      · rake {ledger.format_amount(item['rake'], asset)} {esc(asset)}
      · paid out {ledger.format_amount(item['payouts'], asset)} {esc(asset)}
      · refunded {ledger.format_amount(item['refunds'], asset)} {esc(asset)}
      · balance {ledger.format_amount(item['balance'], asset)} {esc(asset)}</p>
      <h3>Final scores</h3>
      <table class="standings">
        <thead><tr><th>#</th><th>Player</th><th>Score</th></tr></thead>
        <tbody>{score_rows}</tbody>
      </table>
      <h3>Prizes and claims</h3>
      <ul>{''.join(claim_rows) if claim_rows else '<li>No prize claims recorded.</li>'}</ul>
      <h3>Money out</h3>
      <ul>{''.join(money_rows) if money_rows else '<li>No payout, refund or rake movement recorded yet.</li>'}</ul>
      <p class="proof-links"><a href="/league/{esc(league['id'])}">Open game</a>
         <a href="/league/{esc(league['id'])}/ledger">Public ledger</a> ·
         <a href="/league/{esc(league['id'])}/verify">Verify settlement</a>
         {(' · ' + ' · '.join(proof)) if proof else ''}</p>
    </article>""")
    if cards:
        listing = "".join(cards)
    else:
        listing = """
    <section class="panel">
      <h2>No settled games yet</h2>
      <p>This desk is empty because this deployment has not settled
      a league or duel yet. When a game settles, its final scores,
      winners, pot, rake, refunds, claim status and Solana
      transaction links will appear here automatically from the
      public ledger. No sample history is shown as real.</p>
      <p class="page-actions"><a class="button primary" href="/leagues">Browse leagues</a>
         <a class="button" href="/duels">Browse duels</a></p>
    </section>"""
    body = f"""
  <h1>Settle Desk</h1>
  <p class="tagline">The public history of finished Fantasy Bags
  games. Scores are frozen, prizes are claimable by winners, and
  every payout, refund and rake movement links back to the ledger
  and Solana where a transaction was recorded.</p>
  <section class="settle-list">{listing}</section>
"""
    return shell("Settle Desk", body, user)


def player_page(profile, user=None):
    """The public player profile (§9.7, Day 8): record, trophies,
    duel record, prizes waiting/claimed, and the division history
    season by season — the prestige record, permanently public.
    Claim buttons appear only on the owner's own view (the same
    rule as the league page, §9.4)."""
    wallet = profile["wallet"]
    mine = bool(user and user.get("wallet") == wallet)
    name = profile.get("display_name") or _short_wallet(wallet)
    current = profile.get("current_division")
    if current:
        when = " (from next season)" if current["next_season"] else ""
        current_line = (f'<p class="meta">Plays in '
                        f'{esc(current["season_group"])}'
                        f'{division_badge(current["division"])}{when}</p>')
    else:
        current_line = ('<p class="meta">Not placed in a division '
                        'yet. Finish a season in a division group '
                        'to earn your standing.</p>')
    record = profile["duel_record"]
    claimable = profile.get("claims_claimable") or []
    if claimable:
        items = []
        for c in claimable:
            amount = (f'{ledger.format_amount(c["amount"], c["asset"])}'
                      f' {esc(c["asset"])}')
            days = max(0, (c["expires_at"] - int(time.time())) // 86400)
            button = ""
            if mine:
                button = (
                    f' <button type="button" class="claim-btn"'
                    f' data-claim-id="{c["id"]}">Claim {esc(amount)}</button>'
                    f'<span class="claim-panel" id="claim-panel-{c["id"]}"'
                    f' hidden></span>')
            items.append(
                f'<li><a href="/league/{esc(c["league_id"])}">'
                f'{esc(c.get("league_name") or c["league_id"])}</a> · '
                f'{esc(amount)} · {days} days left to claim{button}</li>')
        waiting = f"""
  <section class="panel">
    <h2>Prizes waiting for {'you' if mine else 'this player'}</h2>
    <ul class="seats">{''.join(items)}</ul>
    {'<p id="claim-result" class="status"></p>'
     '<script type="module" src="/static/claim.js"></script>'
     if mine else ''}
  </section>"""
    else:
        waiting = f"""
  <section class="panel">
    <h2>Prizes waiting for {'you' if mine else 'this player'}</h2>
    <p>No prizes waiting.</p>
  </section>"""
    claimed = profile.get("claims_claimed") or []
    if claimed:
        items = "".join(
            f'<li><a href="/league/{esc(c["league_id"])}">'
            f'{esc(c.get("league_name") or c["league_id"])}</a> · '
            f'{ledger.format_amount(c["amount"], c["asset"])}'
            f' {esc(c["asset"])} · '
            f'<a href="{esc(solana_client.explorer_tx_url(c["payout_tx_sig"] or ""))}">'
            f'payout transaction</a></li>'
            for c in claimed)
        claimed_block = f"""
  <section class="panel">
    <h2>Prizes claimed</h2>
    <ul class="seats">{items}</ul>
  </section>"""
    else:
        claimed_block = """
  <section class="panel">
    <h2>Prizes claimed</h2>
    <p>No prizes claimed yet.</p>
  </section>"""
    trophies = profile.get("trophies") or []
    if trophies:
        items = "".join(
            f'<li><a href="/league/{esc(t["league_id"])}">'
            f'{esc(t["league_name"])}</a>'
            f'{division_badge(t.get("division"))} · '
            f'<a href="{esc(solana_client.explorer_tx_url(t["mint_tx_sig"] or ""))}">'
            f'mint transaction</a> · asset <code>'
            f'{esc(t.get("asset_id") or "")}</code></li>'
            for t in trophies)
        trophy_block = f"""
  <section class="panel">
    <h2>Trophies</h2>
    <p class="fineprint">One championship trophy per division
    title, minted to this wallet.</p>
    <ul class="seats">{items}</ul>
  </section>"""
    else:
        trophy_block = """
  <section class="panel">
    <h2>Trophies</h2>
    <p class="fineprint">One championship trophy per division
    title, minted to this wallet.</p>
    <p>No trophies yet. Win a division title to mint one.</p>
  </section>"""
    history = profile.get("division_history") or []
    history_block = """
  <section class="panel">
    <h2>Division history</h2>
    <p class="fineprint">Divisions are prestige only: moving up
    or down changes your standing, never your money. The record
    is permanent and public.</p>
    <p>No division seasons yet. Finish a season in a division
    group and the record lands here, season by season.</p>
  </section>"""
    if history:
        rows = []
        for h in history:
            move = h.get("move")
            if move:
                move_text = (f'{esc(move["direction"].title())} to '
                             f'{esc(move["to_division"] or "")}'
                             f' for next season')
            elif h["state"] == "SETTLED":
                move_text = "Stayed"
            else:
                move_text = "No move"
            finish = (f'#{h["place"]}' if h.get("place") else "in play") \
                + (" · champion" if h.get("champion") else "")
            rows.append(
                f'<tr><td>{esc(h["season_group"])}</td>'
                f'<td>{esc(h["division"] or "")}</td>'
                f'<td><a href="/league/{esc(h["league_id"])}">'
                f'{esc(h["league_name"])}</a></td>'
                f'<td>{finish}</td>'
                f'<td>{_pct(h.get("total_pct"))}</td>'
                f'<td>{move_text}</td></tr>')
        history_block = f"""
  <section class="panel">
    <h2>Division history</h2>
    <p class="fineprint">Divisions are prestige only: moving up
    or down changes your standing, never your money. The record
    is permanent and public.</p>
    <table class="standings">
      <thead><tr><th>Season group</th><th>Division</th>
      <th>League</th><th>Finish</th><th>Score</th><th>Move</th></tr></thead>
      <tbody>{''.join(rows)}</tbody>
    </table>
    <div class="standing-cards">{''.join(
        f'<article class="standing-card"><p><strong>'
        f'{esc(h["season_group"])} · {esc(h["division"] or "")}</strong></p>'
        f'<p class="meta">{esc(h["league_name"])} · '
        f'{"#" + str(h["place"]) if h.get("place") else "in play"} · '
        f'{_pct(h.get("total_pct"))}</p></article>'
        for h in history)}</div>
  </section>"""
    played = profile.get("leagues_played") or []
    played_items = "".join(
        f'<li><a href="/league/{esc(lg["id"])}">{esc(lg["name"])}</a>'
        f' · {esc(_state_label(lg["state"]))}'
        f'{division_badge(lg.get("division"))}</li>'
        for lg in played)
    body = f"""
  <h1>{esc(name)}</h1>
  <p class="meta">Wallet <code>{esc(wallet)}</code></p>
  {current_line}
  <p class="meta">Leagues played {len(played)} · won
  {profile.get('leagues_won', 0)} · Duels: {record['wins']} won,
  {record['losses']} lost, {record['draws']} drawn</p>
  {waiting}
  {trophy_block}
  {history_block}
  {claimed_block}
  <section class="panel">
    <h2>Leagues played</h2>
    <ul class="seats">{played_items if played_items else
                        '<li>No leagues yet.</li>'}</ul>
  </section>
"""
    return shell(f"Player: {name}", body, user)
