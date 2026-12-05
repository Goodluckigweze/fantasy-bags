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


def league_page(league, players, accounting, user=None):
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
  <script>window.FB_LEAGUE_ID = {esc(repr(league['id']))};</script>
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


def verify_page(league, verification, user=None):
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
