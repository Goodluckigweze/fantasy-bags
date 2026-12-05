"""Fantasy Bags — duels (spec §2.7, §3.6, §8.2).

A duel is the pure form of the game: exactly 2 players, 5 picks
each, one round, no captain, no boost, no transfers. It reuses
the league machinery end to end — a duel IS a `leagues` row with
kind='duel' (2 seats), its stakes are ENTRY rows verified the
same way (§3.2), its draft is the shared engine in alternating
order with the challenger first (§2.7), its prices come from the
same snapshot ladder, and its winner's prize is a Directive-7
claim exactly like a league prize (§3.5).

What is duel-specific lives here:

- creation: the challenger sets the stake — $1 floor, NO maximum
  (Directive 8), USDC or SOL with the creation-time CoinGecko
  rate recorded on the league — and the duration, 3 or 7 days,
  the only two options (§2.7);
- acceptance: a second player pays the SAME stake; the duel
  activates (draft opens) on acceptance. An unaccepted duel
  expires after 48 hours and the creator's stake, if paid, is
  refunded in full automatically (§3.7);
- settlement (§2.7): at activation + duration both bags are
  priced from the ladder; the higher mean return wins the pot
  minus the 10% rake, as a CLAIMABLE prize. The priced period
  runs from the draft-lock snapshot — §3.6: create → accept →
  draft → lock (snapshot + memo hash, same as leagues) → live
  table → settlement at duration end.
- the DRAW RULE (§2.7): if the two bag returns differ by
  ≤ 0.01 percentage points the duel is a draw — BOTH stakes are
  refunded in full, automatically, with NO rake and NO claims.
  A refund is the player's own money back, not a prize (§4.4),
  so it never touches the claim flow.

Settlement is idempotent the same way league settlement is:
duel_meta.settled_at marks it done, the RAKE/PAYOUT ledger
partial unique index is the second barrier, and refunds key off
each wallet's REFUND row exactly like the league refund runner.
The money legs are record-before-send (Lane-1 audit finding 3):
the RAKE / REFUND ledger rows are written PENDING with their
on-chain refs before the sidecar is instructed, under the
per-league lock, and a lost transfer response is recovered by
adopting the on-chain transfer by ref — never by sending twice.
"""
import secrets
import time
from decimal import Decimal

from . import claims as claims_mod
from . import db as dbmod
from . import feed
from . import leagues as leagues_mod
from . import ledger, lifecycle, scoring, solana_client
from .leagues import LeagueError, MIN_ENTRY_USD

DUEL_PLAYERS = 2
DURATIONS_DAYS = (3, 7)              # §2.7 — the only two options
ACCEPT_WINDOW_SECONDS = 48 * 3600    # §2.7 — unaccepted duels expire
NEAR_TIE_PP = 0.01                   # §2.7 — the draw rule, in pp
_EPS = 1e-9                          # float guard on the boundary


class DuelError(Exception):
    pass


# --- creation + acceptance ---------------------------------------------------

def create_duel(creator_wallet, stake_amount, stake_asset="USDC",
                duration_days=7, draft_mode="live", name=None,
                sol_price_usd=None, db_path=None, now=None):
    """Create a duel in LOBBY and return its league dict.

    stake_amount is a HUMAN amount; it is stored as integer
    smallest units on the shared leagues row (entry_amount /
    entry_asset), so the standard payment verification (§3.2)
    attributes both stakes to this duel by its reference key.
    The creator stakes through the same entry flow as everyone —
    no free seats (§3.1's spirit, applied to duels).
    """
    now = int(time.time()) if now is None else int(now)
    if not creator_wallet:
        raise DuelError("creator wallet required")
    if int(duration_days) not in DURATIONS_DAYS:
        raise DuelError("duel duration must be 3 or 7 days (§2.7)")
    if draft_mode not in ("live", "async"):
        raise DuelError("draft mode must be 'live' or 'async'")
    stake_asset = (stake_asset or "").upper()
    if stake_asset not in ("USDC", "SOL"):
        raise DuelError("duel stake must be USDC or SOL (§2.7)")
    if stake_amount is None:
        raise DuelError("duel needs a stake amount")
    stake_base = ledger.to_base(stake_amount, stake_asset)
    if stake_base <= 0:
        raise DuelError("stake amount must be positive")
    rate = None
    if stake_asset == "USDC":
        usd_value = ledger.to_human(stake_base, "USDC")
    else:  # SOL — floor checked at the creation-time CG price
        if sol_price_usd is None:
            raise DuelError(
                "SOL duel creation needs the CoinGecko SOL price")
        rate = float(sol_price_usd)
        if rate <= 0:
            raise DuelError("bad SOL price")
        usd_value = ledger.to_human(stake_base, "SOL") \
            * Decimal(str(rate))
    if usd_value < MIN_ENTRY_USD:
        raise DuelError(
            f"stake is worth ${usd_value:.2f} — the minimum is $1"
            " (Directive 8)")

    duel_id = "lg-" + secrets.token_hex(4)
    name = (name or "").strip() \
        or f"Duel — {ledger.format_amount(stake_base, stake_asset)}" \
           f" {stake_asset}"
    if len(name) > 60:
        raise DuelError("duel name must be at most 60 characters")
    expires_at = now + ACCEPT_WINDOW_SECONDS
    conn = dbmod.connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO leagues(id, kind, creator_wallet, name, state,"
            " entry_amount, entry_asset, seed_amount, max_players,"
            " draft_mode, rules_version, season_group, division,"
            " reference_key, invite_code, entry_rate_usd,"
            " draft_deadline, lock_time, created_at, duration_days)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (duel_id, "duel", creator_wallet, name, "LOBBY",
             stake_base, stake_asset, 0, DUEL_PLAYERS, draft_mode,
             leagues_mod.RULES_VERSION, None, None,
             leagues_mod._new_reference_key(), None, rate,
             expires_at, None, now, int(duration_days)))
        conn.execute(
            "INSERT INTO duel_meta(league_id, duration_days,"
            " expires_at) VALUES (?,?,?)",
            (duel_id, int(duration_days), expires_at))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    feed.post_system_quiet(
        duel_id, "duel_created",
        f"{feed.display_name(creator_wallet, db_path=db_path)} opened"
        f" a duel — stake {ledger.format_amount(stake_base, stake_asset)}"
        f" {stake_asset}, {int(duration_days)} days. The first player"
        " to accept plays.",
        wallet=creator_wallet, db_path=db_path, now=now)
    return get_duel(duel_id, db_path=db_path)


def get_duel(duel_id, db_path=None):
    league = leagues_mod.get_league(duel_id, db_path=db_path)
    if league is None or league.get("kind") != "duel":
        return None
    conn = dbmod.connect(db_path)
    row = conn.execute(
        "SELECT * FROM duel_meta WHERE league_id=?",
        (duel_id,)).fetchone()
    league["duel"] = dict(row) if row else None
    return league


def list_duels(state=None, db_path=None):
    out = []
    for league in leagues_mod.list_leagues(db_path=db_path):
        if league.get("kind") != "duel":
            continue
        if state and league["state"] != state:
            continue
        out.append(get_duel(league["id"], db_path=db_path))
    return out


def accept_instructions(duel_id, wallet, db_path=None, now=None):
    """What the accepting player must pay (§2.7): the SAME stake
    as the challenger, to the pot, under this duel's reference
    key. The seat lands only on the poller's on-chain
    verification — record_paid_entry / verify_and_record_entry
    from app.leagues, unchanged."""
    now = int(time.time()) if now is None else int(now)
    duel = get_duel(duel_id, db_path=db_path)
    if duel is None:
        raise DuelError("duel not found")
    meta = duel.get("duel") or {}
    if meta.get("expires_at") and now > meta["expires_at"] \
            and duel["state"] == "LOBBY":
        raise DuelError("this duel expired unaccepted (§2.7)")
    return leagues_mod.payment_instructions(duel_id, wallet,
                                            db_path=db_path)


def record_stake(duel_id, wallet, tx_sig, amount_base, db_path=None,
                 now=None):
    """Record one VERIFIED stake (§3.2 step 4, shared with
    leagues). The second stake fills the duel: the shared
    _maybe_start_draft flips it to DRAFTING — the duel has
    activated — and stamps duel_meta.accepted_at (that stamp
    lives in the shared transition so the payment-poller's
    verify_and_record_entry path stamps it identically)."""
    duel = get_duel(duel_id, db_path=db_path)
    if duel is None:
        raise DuelError("duel not found")
    return leagues_mod.record_paid_entry(
        duel_id, wallet, tx_sig, amount_base, db_path=db_path, now=now)


def expire_unaccepted_duels(sidecar=None, db_path=None, now=None,
                            confirmer=None, finder=None):
    """The 48-hour exit (§2.7, §3.7): a duel still in LOBBY past
    its accept window is cancelled; the creator's stake, if one
    was paid, is refunded in full by the shared refund runner —
    automatic, no rake, never the claim flow (§4.4)."""
    from . import settlement as settlement_mod
    now = int(time.time()) if now is None else int(now)
    actions = []
    for duel in list_duels(state="LOBBY", db_path=db_path):
        meta = duel.get("duel") or {}
        if not meta.get("expires_at") or now <= meta["expires_at"]:
            continue
        conn = dbmod.connect(db_path)
        conn.execute("UPDATE leagues SET state='CANCELLED' WHERE id=?",
                     (duel["id"],))
        conn.commit()
        result = settlement_mod.refund_league(
            duel["id"], sidecar=sidecar, db_path=db_path, now=now,
            confirmer=confirmer, finder=finder)
        actions.append({"duel_id": duel["id"], "action": "expired",
                        "refunds": result["refunds"]})
    return actions


# --- settlement (§2.7) ---------------------------------------------------------

def _default_confirmer(signature):
    try:
        solana_client.wait_for_confirmation(signature)
        return True
    except solana_client.RPCError as e:
        if "failed on chain" in str(e):
            raise DuelError(str(e))
        return False


def duel_scores(duel_id, db_path=None):
    """Both bags' final returns for the duel's single round, from
    the frozen scores (§2.2 mean return — no captain, no boost,
    so the frozen round score IS the bag return in percent)."""
    frozen = lifecycle.frozen_rounds(duel_id, db_path=db_path)
    if 1 not in frozen:
        raise DuelError("the duel round has not closed yet")
    return {w: s for w, (s, _d) in frozen[1].items()}


def settle_duel(duel_id, sidecar=None, db_path=None, now=None,
                confirmer=None, finder=None):
    """Settle one duel (§2.7, §3.6). Runs on a duel whose round
    has closed (state SETTLING, made by the boundary settler).

    Margin > 0.01pp: the rake executes to the house wallet
    (automatic — revenue, §3.5) and the winner's prize becomes a
    CLAIMABLE claim (Directive 7 — claimed, never pushed).
    Margin ≤ 0.01pp: a DRAW — both stakes refunded in full,
    automatically; no rake row, no claim rows, ever.
    """
    now = int(time.time()) if now is None else int(now)
    duel = get_duel(duel_id, db_path=db_path)
    if duel is None:
        raise DuelError("duel not found")
    meta = duel.get("duel") or {}
    if meta.get("settled_at"):
        return _settled_summary(duel, db_path=db_path)
    if duel["state"] not in ("SETTLING", "SETTLED"):
        raise DuelError(
            f"duel is {duel['state']} — settlement needs the round"
            " closed (SETTLING)")
    states = {r["round_no"]: r["state"]
              for r in lifecycle.round_states(duel_id, db_path=db_path)}
    if states.get(1) == "PAUSED_DISPUTE":
        raise DuelError(
            "the duel round is PAUSED_DISPUTE — resolve it via the"
            " admin path (§8.3) before settlement")
    if states.get(1) != "CLOSED":
        raise DuelError("the duel round is not closed yet")
    confirm = confirmer or _default_confirmer
    client = sidecar if sidecar is not None \
        else solana_client.SidecarClient()
    asset = duel["entry_asset"]
    scores = duel_scores(duel_id, db_path=db_path)
    players = leagues_mod.list_players(duel_id, db_path=db_path)
    if len(players) != 2 or len(scores) != 2:
        raise DuelError("a duel settles with exactly two scored bags")
    (w_a, s_a), (w_b, s_b) = sorted(scores.items())
    margin = abs(s_a - s_b)
    pot = sum(r["amount"] for r in ledger.list_rows(duel_id,
                                                   db_path=db_path)
              if r["kind"] == "ENTRY"
              and r["state"] in ledger.COUNTED_STATES)
    result = {"duel_id": duel_id, "pot": pot, "asset": asset,
              "scores": scores, "margin_pp": margin}

    if margin <= NEAR_TIE_PP + _EPS:
        # DRAW (§2.7): full automatic refunds, no rake, no claims.
        with ledger.league_lock(duel_id, db_path=db_path):
            refunds = _refund_stakes(duel, client, confirm,
                                     finder=finder, db_path=db_path,
                                     now=now)
            _finish(duel_id, "DRAW", None, margin, db_path=db_path,
                    now=now)
        feed.post_system_quiet(
            duel_id, "duel_settled",
            f"Dead heat — the bags finished {margin:.4f} points apart,"
            " inside the 0.01-point draw line, so both stakes were"
            " refunded in full. No rake on a draw.",
            db_path=db_path, now=now)
        result.update({"outcome": "DRAW", "winner": None, "rake": 0,
                       "prize": 0, "refunds": refunds, "claims": []})
        return result

    winner = w_a if s_a > s_b else w_b
    rake, prize = scoring.duel_prize(pot)
    result.update({"outcome": "WIN", "winner": winner, "rake": rake,
                   "prize": prize, "refunds": []})
    if rake > 0:
        house = solana_client.house_wallet_address()
        if not house:
            raise DuelError("house wallet is not configured")
        # Record-before-send, same pattern as league rake.
        ref = ledger.outflow_ref("RAKE", duel_id)
        with ledger.league_lock(duel_id, db_path=db_path):
            row, created = ledger.prepare_outflow(
                ref, duel_id, "RAKE", house, rake, asset,
                db_path=db_path, now=now)
            out = ledger.execute_outflow(
                row["id"], ref, client, confirm, finder=finder,
                scan_first=not created, db_path=db_path)
        result["rake_tx"] = out["tx_sig"]
        result["rake_state"] = out["state"]
    # The winner's prize: a claim record only (Directive 7).
    try:
        claim = claims_mod.create_claim(
            duel_id, winner, 1, prize, asset, db_path=db_path, now=now)
    except Exception:
        claim = next(
            (c for c in claims_mod.list_claims(league_id=duel_id,
                                              db_path=db_path)
             if c["wallet"] == winner), None)
        if claim is None:
            raise
    result["claims"] = [claim]
    _finish(duel_id, "WIN", winner, margin, db_path=db_path, now=now)
    feed.post_system_quiet(
        duel_id, "duel_settled",
        f"{feed.display_name(winner, db_path=db_path)} wins the duel"
        f" by {margin:.2f} points — the prize of"
        f" {ledger.format_amount(prize, asset)} {asset} is ready"
        " for the winner to claim.",
        wallet=winner, db_path=db_path, now=now)
    result["state"] = "SETTLED"
    return result


def _refund_stakes(duel, client, confirm, finder=None, db_path=None,
                   now=None):
    """Refund both stakes in full (§2.7 draw, §4.4) — plus any
    STRANDED payment recorded against the duel. Exactly once per
    source row, record-before-send via the shared refund
    machinery (settlement._refund_source_rows): the REFUND row
    (ref FB-REF:<source row id>) is written before the transfer
    is sent, and a later pass finds it and sends nothing."""
    from . import settlement as settlement_mod
    rows = ledger.list_rows(duel["id"], db_path=db_path)
    sent, _already = settlement_mod._refund_source_rows(
        duel["id"], rows, client, confirm, finder, db_path, now)
    return sent


def _finish(duel_id, outcome, winner, margin, db_path=None, now=None):
    conn = dbmod.connect(db_path)
    conn.execute(
        "UPDATE duel_meta SET outcome=?, winner_wallet=?, margin_pp=?,"
        " settled_at=? WHERE league_id=?",
        (outcome, winner, margin, now, duel_id))
    conn.execute("UPDATE leagues SET state='SETTLED' WHERE id=?",
                 (duel_id,))
    conn.commit()


def _settled_summary(duel, db_path=None):
    meta = duel.get("duel") or {}
    rows = ledger.list_rows(duel["id"], db_path=db_path)
    return {
        "duel_id": duel["id"], "already_settled": True,
        "outcome": meta.get("outcome"),
        "winner": meta.get("winner_wallet"),
        "margin_pp": meta.get("margin_pp"),
        "scores": duel_scores(duel["id"], db_path=db_path)
        if duel["state"] in ("SETTLING", "SETTLED") else {},
        "claims": claims_mod.list_claims(league_id=duel["id"],
                                         db_path=db_path),
        "refunds": [r for r in rows if r["kind"] == "REFUND"],
        "state": "SETTLED",
    }


def settle_ready_duels(sidecar=None, db_path=None, now=None,
                       confirmer=None, finder=None):
    """The §8.2 duel settler: settle every duel sitting in
    SETTLING. A duel whose round is dispute-paused never reaches
    SETTLING, so it is not seen here. Returns one entry per duel
    attempted."""
    out = []
    for duel in list_duels(state="SETTLING", db_path=db_path):
        try:
            out.append(settle_duel(
                duel["id"], sidecar=sidecar, db_path=db_path,
                now=now, confirmer=confirmer, finder=finder))
        except (DuelError, LeagueError, solana_client.SidecarError) as e:
            out.append({"duel_id": duel["id"], "error": str(e)})
    return out


def duel_record(wallet, db_path=None):
    """A player's duel record (§2.7: W/L/D on the profile)."""
    record = {"wins": 0, "losses": 0, "draws": 0}
    conn = dbmod.connect(db_path)
    rows = conn.execute(
        "SELECT m.outcome, m.winner_wallet FROM duel_meta m"
        " JOIN league_players p ON p.league_id = m.league_id"
        " WHERE p.wallet=? AND m.settled_at IS NOT NULL",
        (wallet,)).fetchall()
    for r in rows:
        if r["outcome"] == "DRAW":
            record["draws"] += 1
        elif r["winner_wallet"] == wallet:
            record["wins"] += 1
        else:
            record["losses"] += 1
    return record
