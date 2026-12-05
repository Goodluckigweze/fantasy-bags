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


def esc(value):
    return html.escape(str(value if value is not None else ""))


def shell(title, body, user=None):
    who = ""
    if user:
        who = (f'<span class="who">{esc(user.get("display_name") or "")}</span>'
               f' <a href="#" id="nav-signout">Sign out</a>')
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)} — Fantasy Bags</title>
<link rel="stylesheet" href="/static/style.css">
</head>
<body>
<header class="topbar">
  <a class="brand" href="/">Fantasy Bags</a>
  <nav>
    <a href="/leagues">Leagues</a>
    <a href="/leagues/new">Create league</a>
    {who}
  </nav>
</header>
<main class="wrap wide">
{body}
  <footer>{BADGE}</footer>
</main>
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
        return "—"
    return (f'{ledger.format_amount(accounting["balance"], league["entry_asset"])}'
            f' {league["entry_asset"]}')


def leagues_page(leagues, players_by_league, accounting_by_league, user=None):
    cards = []
    for lg in leagues:
        n = len(players_by_league.get(lg["id"], []))
        acct = accounting_by_league.get(lg["id"], {"balance": 0})
        cards.append(f"""
    <article class="card">
      <h3><a href="/league/{esc(lg['id'])}">{esc(lg['name'])}</a></h3>
      <p class="meta">{esc(lg['state'])} · {esc(_entry_text(lg))}</p>
      <p class="meta">Players {n}/{lg['max_players']} · Pot {_pot_text(lg, acct)}</p>
      <p><a href="/league/{esc(lg['id'])}">Open league</a> ·
         <a href="/league/{esc(lg['id'])}/ledger">Ledger</a></p>
    </article>""")
    body = f"""
  <h1>Leagues</h1>
  <p class="tagline">Open leagues filling now. Draft the market,
  lock it on Solana, let real prices settle the season.</p>
  <p><a class="button" href="/leagues/new">Create a league</a></p>
  <section class="grid">
    {''.join(cards) if cards else '<p>No leagues yet — create the first one.</p>'}
  </section>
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
    <button type="submit">Create league</button>
    <p id="create-result" class="status"></p>
  </form>
  <p class="fineprint">The rake is fixed at 10% of the pot and the
  prize split is 60 / 30 / 10 — published on every league page
  before anyone pays. Prizes are claimed by the winners, never
  sent automatically.</p>
"""
    return shell("Create league", body, user)


def rules_html(league):
    """The published rules block (§2.9) with this league's numbers."""
    paid = league["entry_asset"] != "NONE"
    if paid:
        rake, prizes = scoring.compute_split(
            league["entry_amount"] * max(league["max_players"], 4))
        money_lines = f"""
      <li>Entry: {esc(_entry_text(league))}, paid into the league pot.
      Everyone pays, including the creator — no free seats.</li>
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
      the round 2/3 boundary — up to 2 swaps.</li>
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
      nothing — the network fee is paid by the pot, never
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
        return "—"
    return f"{value:+.2f}%"


def _usd(value):
    if value is None:
        return "—"
    return f"${value:,.2f}"


def _price(value):
    if value is None:
        return "—"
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
        dead = (' <span class="dead-chip">DEAD — settled at last price</span>'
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


def _standings_block(standings, price_field, heading, provisional=False):
    """Standings table (desktop) + cards (mobile) + bag drill-down,
    from one standings list (§9.4, §9.0). Used for the live table
    and re-rendered client-side by league.js from the same shape."""
    if not standings:
        return f"<h2>{esc(heading)}</h2><p>No standings yet.</p>"
    table_rows, cards = [], []
    for s in standings:
        boost = ' <span class="boost-chip">BOOST ×2</span>' if s.get("boost") else ""
        who = (f'<code title="{esc(s["wallet"])}">'
               f'{esc(_short_wallet(s["wallet"]))}</code>')
        table_rows.append(
            f'<tr><td>{s.get("rank", "")}</td><td>{who}{boost}</td>'
            f'<td>{_usd(s.get("bag_value_usd"))}</td>'
            f'<td>{_pct(s.get("round_score_pct"))}</td>'
            f'<td>{_pct(s.get("cumulative_pct"))}</td></tr>')
        cards.append(f"""
    <article class="standing-card">
      <p><strong>#{s.get('rank', '')} {who}</strong>{boost}</p>
      <p class="meta">Bag {_usd(s.get('bag_value_usd'))} · Round
      {_pct(s.get('round_score_pct'))} · Season {_pct(s.get('cumulative_pct'))}</p>
    </article>""")
    drills = []
    for s in standings:
        drills.append(f"""
    <details class="bag-drill">
      <summary>Bag — <code>{esc(_short_wallet(s['wallet']))}</code>
      (seat {esc(s.get('seat') or '')})</summary>
      <table class="bag-table">
        <thead><tr><th>Pick</th><th>Open</th><th>Now / close</th>
        <th>Return</th><th>Weight</th></tr></thead>
        <tbody>{_pick_rows(s.get('picks', []), price_field)}</tbody>
      </table>
    </details>""")
    note = ('<p class="fineprint">Provisional — this round is still '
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


def season_html(league, season, players, user=None):
    """The season screen (§9.4) for LIVE / SETTLING / SETTLED
    leagues: live table, frozen round tabs, cumulative standings,
    boost arming, dispute banner. Prices shown -> the shell footer
    carries the badge (§9.8)."""
    my_wallet = (user or {}).get("wallet")
    parts = []
    if season.get("demo_mode"):
        parts.append('<p class="demo-label">Demo league — accelerated'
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
                                   f'Round {current} — live table',
                                   provisional=True)
                + "</div>")
        else:
            parts.append(
                '<div id="standings-live"><h2>Live table</h2>'
                '<p>The live table is loading — prices refresh on the'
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
                                   f'Round {fr["round_no"]} — final')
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
        parts.append(_standings_block(rows, "close", "Season standings"))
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
    rows = []
    for c in sorted(claims_list, key=lambda c: (c["place"] or 99, c["id"])):
        amount = (f'{ledger.format_amount(c["amount"], c["asset"])}'
                  f' {esc(c["asset"])}')
        who = (f'<code title="{esc(c["wallet"])}">'
               f'{esc(_short_wallet(c["wallet"]))}</code>')
        if c["state"] == "CLAIMABLE":
            days = max(0, (c["expires_at"] - int(time.time())) // 86400)
            state = f'CLAIMABLE — {days} days left to claim'
            if my_wallet == c["wallet"]:
                state += (
                    f' <button type="button" class="claim-btn"'
                    f' data-claim-id="{c["id"]}">Claim {esc(amount)}</button>'
                    f'<span class="claim-panel" id="claim-panel-{c["id"]}"'
                    f' hidden></span>')
        elif c["state"] in ("CLAIM_REQUESTED", "SENT"):
            state = "Claim in flight — payment on its way"
        elif c["state"] == "CONFIRMED":
            tx = solana_client.explorer_tx_url(c["payout_tx_sig"] or "")
            state = (f'CLAIMED — <a href="{esc(tx)}">payout'
                     f' transaction</a>')
        elif c["state"] == "EXPIRED":
            state = ("UNCLAIMED — the 30-day window closed; the prize"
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
    <h2>Prizes — claimed by the winners</h2>
    <p class="fineprint">Prizes are never sent automatically. Each
    winner taps Claim, signs with their own wallet, and the exact
    amount is paid to that wallet — the network fee is paid by the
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


def league_page(league, players, accounting, user=None, season=None,
                demo=False, claims_list=None):
    paid = league["entry_asset"] != "NONE"
    signed_in = bool(user)
    my_wallet = (user or {}).get("wallet")
    joined = any(p["wallet"] == my_wallet for p in players)
    pot_now = accounting["balance"]
    example_pot = league["entry_amount"] * max(len(players), 4) \
        if paid else league["seed_amount"]
    rake_ex, prize_ex = (scoring.compute_split(example_pot)
                         if paid else (0, [0, 0, 0]))
    seats = "".join(
        f'<li>Seat {p["seat"]}: <code>{esc(p["wallet"])}</code>'
        f'{" · paid" if p["paid_tx"] else ""}</li>'
        for p in players) or "<li>No players yet.</li>"
    if not signed_in:
        join_panel = ('<p><a href="/">Sign in</a> to join this league.</p>')
    elif joined:
        join_panel = "<p>You are in. Your seat is reserved.</p>"
    elif league["state"] != "LOBBY":
        join_panel = f"<p>This league is {esc(league['state'])} — entries are closed.</p>"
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
          on chain — never on trust.</p>
          <p>Pot wallet: <code id="pi-to"></code></p>
          <p>Memo: <code id="pi-memo"></code></p>
          <p>Reference: <code id="pi-ref"></code></p>
          <button type="button" id="verify-btn">I've paid — verify my entry</button>
          <p id="join-result" class="status"></p>
        </div>
      </div>"""
    invite = ""
    if league["invite_code"] and my_wallet == league["creator_wallet"]:
        invite = (f'<p>Invite code (you are the creator): '
                  f'<code>{esc(league["invite_code"])}</code></p>')
    body = f"""
  <h1>{esc(league['name'])}</h1>
  <p class="meta">State: {esc(league['state'])} · Draft: {esc(league['draft_mode'])}
  · Invite link: <code>/league/{esc(league['id'])}</code></p>
  {invite}
  <div class="lobby">
    <section class="lobby-rules">{rules_html(league)}</section>
    <aside class="lobby-side">
      <h2>Lobby</h2>
      <p>Pot so far: <strong>{esc(_pot_text(league, accounting))}</strong>
      (live from the ledger)</p>
      <p>Entry: {esc(_entry_text(league))}</p>
      <p>Players: {len(players)}/{league['max_players']}</p>
      <ul class="seats">{seats}</ul>
      {'<p class="fineprint">At 4+ players the split is: rake ' + ledger.format_amount(rake_ex, league['entry_asset']) + ', prizes ' + ' / '.join(ledger.format_amount(p, league['entry_asset']) for p in prize_ex) + f' {league["entry_asset"]} (shown for a ' + str(max(len(players), 4)) + '-player pot).</p>' if paid else ''}
      {join_panel}
      {'<p><a class="button" href="/league/' + esc(league['id']) + '/draft">Enter the draft room</a></p>' if league['state'] == 'DRAFTING' else ''}
      {'<p><a href="/league/' + esc(league['id']) + '/verify">Verify the draft lock</a></p>' if league['state'] in ('LIVE', 'SETTLING', 'SETTLED') else ''}
      <p><a href="/league/{esc(league['id'])}/ledger">Public ledger</a></p>
    </aside>
  </div>
  {season_html(league, season, players, user) if season else ''}
  {_claims_html(league, claims_list or [], user)}
  <script>window.FB_LEAGUE_ID = {esc(repr(league['id']))};</script>
  {'<script type="module" src="/static/league.js"></script>' if season else ''}
"""
    return shell(league["name"], body, user)


def draft_room_page(league, user=None, demo=False):
    """The draft room (§9.3): desktop three columns — catalogue
    (search + type filters) left, pick board centre, clock + my
    bag right; mobile stacks clock/bag first, then catalogue,
    then board (§9.0). Live state comes from the polling API
    (2s, §9.3) via /static/draft.js."""
    demo_label = ('<p class="demo-label">Demo league — accelerated'
                  ' rounds</p>') if demo else ""
    body = f"""
  <h1>Draft room — {esc(league['name'])}</h1>
  {demo_label}
  <p class="meta">Snake draft · exclusive ownership — an asset
  drafted by one player leaves the board for everyone · your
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
        <p id="on-clock">—</p>
        <p id="clock" class="clock">—</p>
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
  <script>window.FB_LEAGUE_ID = {esc(repr(league['id']))};</script>
  <script type="module" src="/static/draft.js"></script>
"""
    return shell(f"Draft room — {league['name']}", body, user)


def _verify_report_html(league, report):
    """The full re-derivation (§6.2, §9.5): every check green/red,
    the per-round price chain with its archived responses, the
    recomputed standings, the prize split and the claim
    transactions — all derived from stored artifacts alone."""
    if not report:
        return ""
    check_rows = "".join(
        f'<tr><td>{"✓" if c["ok"] else "✗"}</td>'
        f'<td>{esc(c["name"].replace("_", " "))}</td>'
        f'<td>{esc(c["detail"])}</td></tr>'
        for c in report["checks"])
    overall = ("✓ every check re-derives green — this result does"
               " not depend on trusting the server"
               if report["ok"] else
               "✗ at least one check FAILED — see the red rows")
    chain_blocks = []
    for entry in report["price_chain"]:
        rows = "".join(
            f'<tr><td>{esc(a["asset_key"])}</td>'
            f'<td>{_price(a["price_usd"])}</td>'
            f'<td>{esc(a["source_step"] or "")}</td>'
            f'<td>{_price(a["cross_check_usd"])}</td>'
            f'<td>{"DISPUTED" if a["disputed"] else ""}'
            f'{"DEAD — last price" if a["dead"] else ""}</td></tr>'
            for a in entry["assets"])
        chain_blocks.append(f"""
    <details class="bag-drill">
      <summary>Round {entry['round_no']} {esc(entry['phase'])}
      snapshot — {time.strftime('%Y-%m-%d %H:%M', time.gmtime(entry['ts']))}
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
                f' — {ledger.format_amount(c["amount"], c["asset"])}'
                f' {esc(c["asset"])} — {esc(c["state"])}')
        if c.get("payout_tx_sig"):
            line += (f' — <a href="{esc(solana_client.explorer_tx_url(c["payout_tx_sig"]))}">'
                     f'payout transaction</a>')
        claim_lines.append(line + "</li>")
    trophy = report.get("trophy")
    trophy_line = ""
    if trophy:
        trophy_line = (
            f'<p>Trophy: minted to <code>{esc(trophy["winner_wallet"])}</code>'
            f' ({esc(trophy.get("standard") or "")}) — '
            f'<a href="{esc(solana_client.explorer_tx_url(trophy["mint_tx_sig"] or ""))}">'
            f'mint transaction</a>, asset <code>{esc(trophy.get("asset_id") or "")}</code>.</p>')
    acct = report["accounting"]
    return f"""
  <h2>Full re-derivation — settle it yourself</h2>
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
  <h1>Verify — {esc(league['name'])}</h1>
  <p>This league's draft has not locked yet. When it does, the
  draft document, its SHA-256 hash and the Solana memo transaction
  committing it will appear here.</p>
  <p><a href="/league/{esc(league['id'])}">Back to the league</a></p>
"""
        return shell(f"Verify — {league['name']}", body, user)
    doc_json = esc(json.dumps(verification["document"], indent=2,
                              sort_keys=True))
    match = ("✓ the re-derived hash matches the committed hash"
             if verification["hash_matches"] and verification["document_matches"]
             else "✗ MISMATCH — the stored picks do not reproduce the"
                  " committed hash")
    body = f"""
  <h1>Verify — {esc(league['name'])}</h1>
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
    return shell(f"Verify — {league['name']}", body, user)


def ledger_page(league, rows, accounting, league_claims, user=None):
    asset = league["entry_asset"]
    body_rows = []
    for r in rows:
        tx = (f'<a href="{esc(solana_client.explorer_tx_url(r["tx_sig"]))}">'
              f'{esc(r["tx_sig"][:12])}…</a>') if r["tx_sig"] else "—"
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
                f'<li>Awaiting claim: <code>{esc(c["wallet"])}</code> — '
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
  <h1>Ledger — {esc(league['name'])}</h1>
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
    return shell(f"Ledger — {league['name']}", body, user)
