"""Fantasy Bags — league lifecycle + entries (spec §3.1, §3.2, §8.1).

League states (§8.1): LOBBY -> DRAFTING -> LIVE -> SETTLING ->
SETTLED, with CANCELLED as the failure exit. Day 3 builds creation,
the lobby, joins and verified entries; the draft engine (Day 4)
owns DRAFTING onwards.

Entry amounts (Directive 8): minimum $1, NO maximum — the server
enforces only the floor. USDC entries are checked directly; SOL
entries are converted at the creation-time CoinGecko price, which
is recorded on the league (entry_rate_usd) and shown to the
creator. A league's pot is single-asset; no conversion ever
happens inside a league (§4.1).

Money truth (§3.2 step 5): a paid seat exists only after the
payment poller's on-chain verification (app.solana_client) — never
on the client's word.
"""
import secrets
import time
from decimal import Decimal

from . import db as dbmod
from . import feed, ledger, solana_client

RULES_VERSION = "1.0"
MIN_ENTRY_USD = Decimal("1")          # Directive 8 floor
MIN_PLAYERS, MAX_PLAYERS = 4, 12      # §3.1
MIN_PAID_TO_START = 4                 # §3.2 step 6
DEFAULT_DRAFT_DEADLINE_DAYS = 7       # §3.7

STATES = ("LOBBY", "DRAFTING", "LIVE", "SETTLING", "SETTLED", "CANCELLED")


class LeagueError(Exception):
    pass


def _new_reference_key():
    """Solana Pay reference pubkey (§4.1): a random 32-byte key,
    used purely for payment attribution."""
    return solana_client.b58encode(secrets.token_bytes(32))


def _new_league_id():
    return "lg-" + secrets.token_hex(4)


def create_league(creator_wallet, name, entry_amount=None, entry_asset="NONE",
                  max_players=8, draft_mode="live", season_group=None,
                  division=None, private=False, sol_price_usd=None,
                  db_path=None, now=None):
    """Create a league in LOBBY. Returns the league dict.

    entry_amount is a HUMAN amount (e.g. 10 or "0.25"); it is stored
    as integer smallest units. For SOL leagues, sol_price_usd is the
    CoinGecko SOL/USD price at creation time (the server fetches it;
    tests inject it) — required, and recorded on the league.
    """
    now = int(time.time()) if now is None else int(now)
    if not creator_wallet:
        raise LeagueError("creator wallet required")
    name = (name or "").strip()
    if not name or len(name) > 60:
        raise LeagueError("league name must be 1-60 characters")
    if not (MIN_PLAYERS <= int(max_players) <= MAX_PLAYERS):
        raise LeagueError(
            f"max players must be {MIN_PLAYERS}-{MAX_PLAYERS} (§3.1)")
    if draft_mode not in ("live", "async"):
        raise LeagueError("draft mode must be 'live' or 'async'")
    entry_asset = (entry_asset or "NONE").upper()
    if entry_asset not in ("USDC", "SOL", "NONE"):
        raise LeagueError("entry asset must be USDC, SOL or NONE")

    entry_base = 0
    rate = None
    if entry_asset == "NONE":
        if entry_amount not in (None, 0, "0"):
            raise LeagueError("a free league has no entry amount")
    else:
        if entry_amount is None:
            raise LeagueError("paid league needs an entry amount")
        entry_base = ledger.to_base(entry_amount, entry_asset)
        if entry_base <= 0:
            raise LeagueError("entry amount must be positive")
        if entry_asset == "USDC":
            usd_value = ledger.to_human(entry_base, "USDC")
        else:  # SOL — floor checked at the creation-time CG price
            if sol_price_usd is None:
                raise LeagueError(
                    "SOL league creation needs the CoinGecko SOL price")
            rate = float(sol_price_usd)
            if rate <= 0:
                raise LeagueError("bad SOL price")
            usd_value = ledger.to_human(entry_base, "SOL") * Decimal(str(rate))
        if usd_value < MIN_ENTRY_USD:
            raise LeagueError(
                f"entry is worth ${usd_value:.2f} — the minimum is $1"
                " (Directive 8)")

    league = {
        "id": _new_league_id(),
        "kind": "league",
        "creator_wallet": creator_wallet,
        "name": name,
        "state": "LOBBY",
        "entry_amount": entry_base,
        "entry_asset": entry_asset,
        "seed_amount": 0,
        "max_players": int(max_players),
        "draft_mode": draft_mode,
        "rules_version": RULES_VERSION,
        "season_group": season_group or None,
        "division": division or None,
        "reference_key": _new_reference_key(),
        "invite_code": secrets.token_urlsafe(9) if private else None,
        "entry_rate_usd": rate,
        "draft_deadline": now + DEFAULT_DRAFT_DEADLINE_DAYS * 24 * 3600,
        "lock_time": None,
        "created_at": now,
    }
    conn = dbmod.connect(db_path)
    conn.execute(
        "INSERT INTO leagues(id, kind, creator_wallet, name, state,"
        " entry_amount, entry_asset, seed_amount, max_players, draft_mode,"
        " rules_version, season_group, division, reference_key, invite_code,"
        " entry_rate_usd, draft_deadline, lock_time, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        tuple(league[k] for k in (
            "id", "kind", "creator_wallet", "name", "state", "entry_amount",
            "entry_asset", "seed_amount", "max_players", "draft_mode",
            "rules_version", "season_group", "division", "reference_key",
            "invite_code", "entry_rate_usd", "draft_deadline", "lock_time",
            "created_at")),
    )
    conn.commit()
    creator = feed.display_name(creator_wallet, db_path=db_path)
    if entry_asset == "NONE":
        body = f"{creator} created this free league."
    else:
        body = (f"{creator} created this league — entry "
                f"{ledger.format_amount(entry_base, entry_asset)}"
                f" {entry_asset}.")
    if division:
        body += f" It plays in {division}" \
                + (f" of {season_group}." if season_group else ".")
    feed.post_system_quiet(league["id"], "league_created", body,
                           wallet=creator_wallet, db_path=db_path,
                           now=now)
    return league


def get_league(league_id, db_path=None):
    conn = dbmod.connect(db_path)
    row = conn.execute(
        "SELECT * FROM leagues WHERE id=?", (league_id,)).fetchone()
    return dict(row) if row else None


def list_leagues(state=None, db_path=None):
    conn = dbmod.connect(db_path)
    if state:
        rows = conn.execute(
            "SELECT * FROM leagues WHERE state=? ORDER BY created_at DESC",
            (state,)).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM leagues ORDER BY created_at DESC").fetchall()
    return [dict(r) for r in rows]


def list_players(league_id, db_path=None):
    conn = dbmod.connect(db_path)
    rows = conn.execute(
        "SELECT league_id, wallet, seat, paid_tx, joined_at FROM"
        " league_players WHERE league_id=? ORDER BY seat",
        (league_id,)).fetchall()
    return [dict(r) for r in rows]


def player_count(league_id, db_path=None):
    conn = dbmod.connect(db_path)
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM league_players WHERE league_id=?",
        (league_id,)).fetchone()
    return int(row["n"])


def _check_joinable(league, invite_code):
    if league is None:
        raise LeagueError("league not found")
    if league["state"] != "LOBBY":
        raise LeagueError(f"league is {league['state']}, not open for joins")
    if league["invite_code"] and invite_code != league["invite_code"]:
        raise LeagueError("this league is private — invite code required")


def _seat_next(conn, league):
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM league_players WHERE league_id=?",
        (league["id"],)).fetchone()
    n = int(row["n"])
    if n >= league["max_players"]:
        raise LeagueError("league is full")
    return n + 1


def join_free(league_id, wallet, invite_code=None, db_path=None, now=None):
    """Free-league join (§3.2 step 2): a Privy-authenticated action
    only — the seat is reserved against the player's wallet. The
    capacity check and the seat insert run inside one BEGIN
    IMMEDIATE transaction (Lane-1 audit finding 7) so concurrent
    joins cannot overshoot max_players."""
    now = int(time.time()) if now is None else int(now)
    conn = dbmod.connect(db_path)
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            "SELECT * FROM leagues WHERE id=?", (league_id,)).fetchone()
        league = dict(row) if row else None
        _check_joinable(league, invite_code)
        if league["entry_asset"] != "NONE":
            raise LeagueError("paid league — join via the payment flow")
        if conn.execute(
                "SELECT 1 FROM league_players WHERE league_id=?"
                " AND wallet=?", (league_id, wallet)).fetchone():
            raise LeagueError("already joined this league")
        seat = _seat_next(conn, league)
        conn.execute(
            "INSERT INTO league_players(league_id, wallet, seat, paid_tx,"
            " joined_at) VALUES (?,?,?,?,?)",
            (league_id, wallet, seat, None, now))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    feed.post_system_quiet(
        league_id, "player_joined",
        f"{feed.display_name(wallet, db_path=db_path)} joined"
        f" — seat {seat}.",
        wallet=wallet, db_path=db_path, now=now)
    _maybe_start_draft(league_id, db_path=db_path, now=now)
    return {"league_id": league_id, "wallet": wallet, "seat": seat}


def payment_instructions(league_id, wallet, invite_code=None, db_path=None):
    """What a player's embedded wallet must send to enter (§3.2
    step 3): pot wallet, exact amount, league reference key, memo."""
    league = get_league(league_id, db_path=db_path)
    _check_joinable(league, invite_code)
    if league["entry_asset"] == "NONE":
        raise LeagueError("free league — no payment needed")
    conn = dbmod.connect(db_path)
    if conn.execute(
            "SELECT 1 FROM league_players WHERE league_id=? AND wallet=?",
            (league_id, wallet)).fetchone():
        raise LeagueError("already joined this league")
    _seat_next(conn, league)  # capacity check only
    return {
        "league_id": league_id,
        "to": solana_client.pot_wallet_address(),
        "amount_base": league["entry_amount"],
        "amount": ledger.format_amount(league["entry_amount"],
                                       league["entry_asset"]),
        "asset": league["entry_asset"],
        "reference_key": league["reference_key"],
        "memo": f"FB:{league_id}",
    }


def record_paid_entry(league_id, wallet, tx_sig, amount_base, db_path=None,
                      now=None):
    """Record a VERIFIED entry (§3.2 step 4): seat + ENTRY ledger
    row, atomically. One entry per user per league — the
    league_players primary key and this check both enforce it.
    The state/duplicate/capacity checks and both inserts run
    inside one BEGIN IMMEDIATE transaction (Lane-1 audit finding
    7): the league row is re-read under the write lock, so two
    concurrent recordings cannot both take the last seat."""
    now = int(time.time()) if now is None else int(now)
    conn = dbmod.connect(db_path)
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            "SELECT * FROM leagues WHERE id=?", (league_id,)).fetchone()
        league = dict(row) if row else None
        if league is None:
            raise LeagueError("league not found")
        if league["state"] != "LOBBY":
            raise LeagueError(
                f"league is {league['state']}, entries closed")
        if int(amount_base) != league["entry_amount"]:
            raise LeagueError(
                "verified amount does not match the entry amount")
        if conn.execute(
                "SELECT 1 FROM league_players WHERE league_id=?"
                " AND wallet=?", (league_id, wallet)).fetchone():
            raise LeagueError("already joined this league")
        seat = _seat_next(conn, league)
        conn.execute(
            "INSERT INTO league_players(league_id, wallet, seat, paid_tx,"
            " joined_at) VALUES (?,?,?,?,?)",
            (league_id, wallet, seat, tx_sig, now))
        conn.execute(
            "INSERT INTO money_ledger(league_id, kind, wallet, amount,"
            " asset, tx_sig, state, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (league_id, "ENTRY", wallet, league["entry_amount"],
             league["entry_asset"], tx_sig, "CONFIRMED", now))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    name = feed.display_name(wallet, db_path=db_path)
    if league.get("kind") == "duel" and seat == 2:
        body = (f"{name} accepted the duel — both stakes are in"
                " and the draft can start.")
    elif league.get("kind") == "duel":
        body = f"{name} staked and is waiting for an opponent."
    else:
        body = f"{name} joined — seat {seat} (entry verified on chain)."
    feed.post_system_quiet(league_id, "player_joined", body,
                           wallet=wallet, db_path=db_path, now=now)
    _maybe_start_draft(league_id, db_path=db_path, now=now)
    return {"league_id": league_id, "wallet": wallet, "seat": seat,
            "tx_sig": tx_sig}


def verify_and_record_entry(league_id, wallet, db_path=None, rpc_url=None):
    """The payment poller's core (§3.2 step 4, §8.2): find this
    wallet's verified entry payment on chain and record it.
    Returns the entry dict, or None when no verified payment is
    found yet.

    A payment that verifies on chain but cannot be seated — the
    wallet already has a seat, the league filled, entries closed —
    is recorded as a STRANDED ledger row (Lane-1 audit finding 6)
    instead of vanishing: the money is in the pot, and the refund
    runner returns it to the payer automatically. Re-polling the
    same payment is idempotent — a row already carrying its
    signature is reported, never duplicated."""
    league = get_league(league_id, db_path=db_path)
    if league is None:
        raise LeagueError("league not found")
    found = solana_client.find_entry_payment(league, wallet, url=rpc_url)
    if not found:
        return None
    try:
        return record_paid_entry(league_id, wallet, found["signature"],
                                 found["amount_base"], db_path=db_path)
    except LeagueError:
        return _record_stranded(league, wallet, found, db_path=db_path)


def _record_stranded(league, wallet, found, db_path=None):
    """Write (or report) the STRANDED row for a verified payment
    that could not be seated. Dedupe is by tx signature: the same
    payment re-polled returns the existing row's outcome."""
    now = int(time.time())
    conn = dbmod.connect(db_path)
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            "SELECT * FROM money_ledger WHERE league_id=? AND tx_sig=?"
            " AND kind IN ('ENTRY', 'STRANDED')",
            (league["id"], found["signature"])).fetchone()
        if row is not None:
            result = {"league_id": league["id"], "wallet": wallet,
                      "tx_sig": found["signature"]}
            if row["kind"] == "ENTRY":
                seat = conn.execute(
                    "SELECT seat FROM league_players WHERE league_id=?"
                    " AND wallet=?",
                    (league["id"], wallet)).fetchone()
                result["seat"] = seat["seat"] if seat else None
            else:
                result["seat"] = None
                result["stranded"] = True
            conn.commit()
            return result
        conn.execute(
            "INSERT INTO money_ledger(league_id, kind, wallet, amount,"
            " asset, tx_sig, state, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (league["id"], "STRANDED", wallet, int(found["amount_base"]),
             league["entry_asset"], found["signature"], "CONFIRMED",
             now))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"league_id": league["id"], "wallet": wallet, "seat": None,
            "tx_sig": found["signature"], "stranded": True}


def _set_state(league_id, state, db_path=None):
    conn = dbmod.connect(db_path)
    conn.execute("UPDATE leagues SET state=? WHERE id=?", (state, league_id))
    conn.commit()


def _maybe_start_draft(league_id, db_path=None, now=None):
    """Full league -> DRAFTING (§3.2 step 6). For a duel this
    transition IS the acceptance (§2.7: the duel activates when
    the second stake lands), so the acceptance time is stamped
    on duel_meta here — the one transition point both stake
    paths (direct record + payment poller) pass through."""
    league = get_league(league_id, db_path=db_path)
    if league and league["state"] == "LOBBY" \
            and player_count(league_id, db_path=db_path) >= league["max_players"]:
        _set_state(league_id, "DRAFTING", db_path=db_path)
        if league.get("kind") == "duel":
            conn = dbmod.connect(db_path)
            conn.execute(
                "UPDATE duel_meta SET"
                " accepted_at=COALESCE(accepted_at, ?) WHERE league_id=?",
                (int(time.time()) if now is None else int(now),
                 league_id))
            conn.commit()
        return True
    return False


def start_draft(league_id, by_wallet, db_path=None):
    """Creator starts the draft early with >= MIN_PAID_TO_START
    players (§3.2 step 6)."""
    league = get_league(league_id, db_path=db_path)
    if league is None:
        raise LeagueError("league not found")
    if by_wallet != league["creator_wallet"]:
        raise LeagueError("only the creator can start the draft")
    if league["state"] != "LOBBY":
        raise LeagueError(f"league is {league['state']}")
    if player_count(league_id, db_path=db_path) < MIN_PAID_TO_START:
        raise LeagueError(
            f"need at least {MIN_PAID_TO_START} players to start")
    _set_state(league_id, "DRAFTING", db_path=db_path)
    return get_league(league_id, db_path=db_path)


def cancel_league(league_id, by_wallet, db_path=None):
    """Cancel a LOBBY league (§3.7). Refund execution is the refund
    runner's job (§8.2, Day 6 wiring) — refunds stay automatic and
    never use the claim flow (§4.4); the state change here is the
    trigger it keys off."""
    league = get_league(league_id, db_path=db_path)
    if league is None:
        raise LeagueError("league not found")
    if by_wallet != league["creator_wallet"]:
        raise LeagueError("only the creator can cancel the league")
    if league["state"] != "LOBBY":
        raise LeagueError("only a league in the lobby can be cancelled")
    _set_state(league_id, "CANCELLED", db_path=db_path)
    return get_league(league_id, db_path=db_path)
