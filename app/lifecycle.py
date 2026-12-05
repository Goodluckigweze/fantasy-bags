"""Fantasy Bags — round lifecycle + live scoring (spec §2.4, §3.4,
§5.3, §8.2).

A season is 4 rounds (§2.4; a duel is 1 round). Round k opens at
lock_time + (k-1) x round_length and closes at lock_time + k x
round_length; the close snapshot of round k IS the open snapshot
of round k+1 (one pull, app/snapshots.py). Round length is 7 days,
or DEMO_ROUND_MINUTES under DEMO_MODE (§12 demo-mode clock) — the
lifecycle reads it through draft.round_seconds() so demo and
production run the identical code path.

State transitions are recorded in round_states: OPEN -> CLOSED,
or OPEN -> PAUSED_DISPUTE when a close snapshot fails the §5.3
cross-check — scores are NOT frozen on a disputed price; an admin
resolves it (resolve_dispute, §8.3) and the close completes. At
round 4's close the final standings are frozen and the league
moves to SETTLING; prize claims are Day 6 (§3.5) and deliberately
not created here.

Live scoring (§3.4): provisional round scores from current prices
against the round's OPEN snapshot. Prices come from BATCHED calls
— one /coins/markets for every cg: id in play, one onchain
token_price call for the sol: mints (§5.2) — through the cg
client's 60-second live cache (§5.5), never one call per asset.
The jobs live tick (§8.2) makes ONE batched call set across all
live leagues and stores the result in live_scores; the league
home serves stored rows while fresh, else computes on demand.
"""
import json
import time

from . import db as dbmod
from . import draft as draft_mod
from . import feed
from . import leagues as leagues_mod
from . import scoring, snapshots
from .cg_client import CGError, TTL_LIVE_PRICE

SEASON_ROUNDS = 4          # §2.4
LIVE_FRESH_SECONDS = 20 * 60  # stored live rows served while younger


class LifecycleError(Exception):
    pass


# --- round geometry ---------------------------------------------------------

def rounds_total(league):
    return 1 if league.get("kind") == "duel" else SEASON_ROUNDS


def round_length_seconds(league):
    """Length of one round for this league. Leagues: 7 days (§2.4).
    Duels: the creator-chosen duration — 3 or 7 days (§2.7) —
    stored on the league row. DEMO_MODE scales both (§12:
    "duel durations likewise")."""
    if draft_mod.demo_mode():
        return draft_mod.round_seconds()
    if league.get("kind") == "duel":
        return int(league.get("duration_days") or 7) * 24 * 3600
    return draft_mod.round_seconds()


def round_window(league, round_no):
    """(open_ts, close_ts) for a round from the lock time (§2.4)."""
    lock = league.get("lock_time")
    if lock is None:
        raise LifecycleError("league has not locked yet")
    length = round_length_seconds(league)
    return lock + (round_no - 1) * length, lock + round_no * length


def current_round_no(league, now=None):
    """The round in progress for a LIVE league, or None."""
    if league["state"] != "LIVE" or league.get("lock_time") is None:
        return None
    now = int(time.time()) if now is None else int(now)
    elapsed = now - league["lock_time"]
    if elapsed < 0:
        return 1
    k = elapsed // round_length_seconds(league) + 1
    return min(k, rounds_total(league))


# --- round state bookkeeping --------------------------------------------------

def _round_state(conn, league_id, round_no):
    row = conn.execute(
        "SELECT * FROM round_states WHERE league_id=? AND round_no=?",
        (league_id, round_no)).fetchone()
    return dict(row) if row else None


def _set_round_state(league_id, round_no, state, db_path=None, now=None,
                     note=None):
    now = int(time.time()) if now is None else int(now)
    conn = dbmod.connect(db_path)
    existing = _round_state(conn, league_id, round_no)
    if existing is None:
        conn.execute(
            "INSERT INTO round_states(league_id, round_no, state,"
            " opened_at, closed_at, note) VALUES (?,?,?,?,?,?)",
            (league_id, round_no, state,
             now if state == "OPEN" else None,
             now if state == "CLOSED" else None, note))
    else:
        conn.execute(
            "UPDATE round_states SET state=?, note=?,"
            " opened_at=COALESCE(opened_at, ?),"
            " closed_at=CASE WHEN ?='CLOSED' THEN ? ELSE closed_at END"
            " WHERE league_id=? AND round_no=?",
            (state, note if note is not None else existing["note"],
             now if state == "OPEN" else None, state, now,
             league_id, round_no))
    conn.commit()


def round_states(league_id, db_path=None):
    conn = dbmod.connect(db_path)
    rows = conn.execute(
        "SELECT * FROM round_states WHERE league_id=? ORDER BY round_no",
        (league_id,)).fetchall()
    return [dict(r) for r in rows]


def ensure_round_open(league, round_no, db_path=None, now=None):
    """Record round 1 opening at draft lock (called lazily — the
    lock predates this module, so the first lifecycle touch of a
    LIVE league seeds its round-1 OPEN row from lock_time)."""
    now = int(time.time()) if now is None else int(now)
    conn = dbmod.connect(db_path)
    if _round_state(conn, league["id"], round_no) is None:
        open_ts, _ = round_window(league, round_no)
        conn.execute(
            "INSERT INTO round_states(league_id, round_no, state,"
            " opened_at, closed_at, note) VALUES (?,?, 'OPEN', ?, NULL,"
            " NULL)", (league["id"], round_no, open_ts))
        conn.commit()


# --- bags ---------------------------------------------------------------------

def active_picks(league_id, round_no, db_path=None):
    """Picks scoring in a round (§8.1: transfers insert rows with
    active_from_round and close old rows with active_to_round)."""
    conn = dbmod.connect(db_path)
    rows = conn.execute(
        "SELECT * FROM picks WHERE league_id=? AND active_from_round<=?"
        " AND (active_to_round IS NULL OR active_to_round>=?)"
        " ORDER BY pick_order", (league_id, round_no, round_no)).fetchall()
    return [dict(r) for r in rows]


def _snapshot_prices(league_id, phase, round_no, db_path=None):
    rows = snapshots.snapshot_rows(league_id, phase, round_no,
                                   db_path=db_path)
    return {r["asset_key"]: r for r in rows}


def _asset_meta(db_path=None):
    conn = dbmod.connect(db_path)
    rows = conn.execute(
        "SELECT asset_key, symbol, name FROM assets").fetchall()
    return {r["asset_key"]: {"symbol": r["symbol"], "name": r["name"]}
            for r in rows}


def _bag_entries(picks_for_wallet, open_prices, close_prices, meta=None):
    """Resolve one bag's picks to scoring entries (§2.2, §5.4):
    each pick's return from its two bracketing snapshots; a pick
    whose close price came from the dead-pick fallback already
    carries its last price in the snapshot, so its return is
    computed normally (0% from its last priced point when the
    open also sits at that price). A pick with no price at all
    scores 0 and is flagged unpriced — never silently dropped."""
    entries = []
    for p in picks_for_wallet:
        key = p["asset_key"]
        open_row = open_prices.get(key) or {}
        close_row = close_prices.get(key) or {}
        r = scoring.pick_return(open_row.get("price_usd"),
                                close_row.get("price_usd"))
        unpriced = r is None
        entries.append({
            "asset_key": key,
            "symbol": (meta or {}).get(key, {}).get("symbol"),
            "open": open_row.get("price_usd"),
            "close": close_row.get("price_usd"),
            "return": 0.0 if unpriced else r,
            "weight": 2 if p["is_captain"] else 1,
            "is_captain": bool(p["is_captain"]),
            "dead": bool(close_row.get("dead")),
            "unpriced": unpriced,
        })
    return entries


def _boost_rounds(league_id, db_path=None):
    conn = dbmod.connect(db_path)
    rows = conn.execute(
        "SELECT wallet, round_no FROM boosts WHERE league_id=?",
        (league_id,)).fetchall()
    return {(r["wallet"], r["round_no"]) for r in rows}


# --- round close (the boundary settler's unit of work) ------------------------

def compute_round_scores(league_id, round_no, db_path=None):
    """Final scores for a closed round from its two snapshots.
    Returns {wallet: (score_pct, detail)} with the boost doubling
    applied to the round it was armed for (§2.2)."""
    open_prices = _snapshot_prices(league_id, "OPEN", round_no,
                                   db_path=db_path)
    close_prices = _snapshot_prices(league_id, "CLOSE", round_no,
                                    db_path=db_path)
    if not open_prices or not close_prices:
        raise LifecycleError(
            f"round {round_no} snapshots incomplete — cannot score")
    picks = active_picks(league_id, round_no, db_path=db_path)
    boosted = _boost_rounds(league_id, db_path=db_path)
    meta = _asset_meta(db_path=db_path)
    players = leagues_mod.list_players(league_id, db_path=db_path)
    out = {}
    for player in players:
        wallet = player["wallet"]
        entries = _bag_entries(
            [p for p in picks if p["wallet"] == wallet],
            open_prices, close_prices, meta=meta)
        score = scoring.bag_score(entries)
        boost = (wallet, round_no) in boosted
        if boost:
            score *= 2.0
        detail = {"picks": entries, "boost": boost,
                  "bag_value_usd": scoring.bag_value_usd(entries)}
        out[wallet] = (score, detail)
    return out


def _freeze_round_scores(league_id, round_no, db_path=None):
    scores = compute_round_scores(league_id, round_no, db_path=db_path)
    conn = dbmod.connect(db_path)
    for wallet, (score, detail) in scores.items():
        conn.execute(
            "INSERT OR REPLACE INTO scores(league_id, wallet, round_no,"
            " score_pct, detail_json) VALUES (?,?,?,?,?)",
            (league_id, wallet, round_no, score,
             json.dumps(detail, sort_keys=True)))
    conn.commit()
    return scores


def close_round(league_id, round_no, client, db_path=None, now=None):
    """Close one round at its boundary timestamp (§3.4 step 6):
    pull the close snapshot through the ladder (chained as the
    next round's open), freeze the round scores, record the
    transition. A disputed close PAUSES the round — no scores are
    frozen — until resolve_dispute() completes it (§5.3, §8.3).
    Idempotent: an already-CLOSED round returns its frozen scores.
    """
    now = int(time.time()) if now is None else int(now)
    league = leagues_mod.get_league(league_id, db_path=db_path)
    if league is None:
        raise LifecycleError("league not found")
    if league["state"] not in ("LIVE", "SETTLING", "SETTLED"):
        raise LifecycleError(f"league is {league['state']}, not live")
    total = rounds_total(league)
    if not (1 <= round_no <= total):
        raise LifecycleError(f"round {round_no} out of range")
    ensure_round_open(league, round_no, db_path=db_path, now=now)
    state = _round_state(dbmod.connect(db_path), league_id, round_no)
    if state and state["state"] == "CLOSED":
        return {"league_id": league_id, "round_no": round_no,
                "status": "already_closed",
                "scores": {w: s for w, (s, _d) in
                           _frozen_scores(league_id, round_no,
                                          db_path=db_path).items()}}
    _open_ts, close_ts = round_window(league, round_no)
    snap = snapshots.take_snapshot(
        client, league_id, "CLOSE", round_no, close_ts, db_path=db_path,
        also_open_round=round_no + 1 if round_no < total else None)
    if snap["disputed"]:
        note = ("settlement paused: cross-check disagreement >2% on "
                + ", ".join(snap["disputed"]) + " (§5.3)")
        _set_round_state(league_id, round_no, "PAUSED_DISPUTE",
                         db_path=db_path, now=now, note=note)
        return {"league_id": league_id, "round_no": round_no,
                "status": "paused_dispute", "disputed": snap["disputed"],
                "snapshot": snap}
    return _finish_close(league, round_no, snap, db_path=db_path, now=now)


def _finish_close(league, round_no, snap, db_path=None, now=None):
    now = int(time.time()) if now is None else int(now)
    league_id = league["id"]
    scores = _freeze_round_scores(league_id, round_no, db_path=db_path)
    _set_round_state(league_id, round_no, "CLOSED", db_path=db_path,
                     now=now,
                     note=f"close snapshot {snap['raw_hash'][:12]}…"
                     if snap else "scores frozen")
    # The feed (§9.4, Day 8): a round closing is a system event,
    # written from the frozen numbers themselves.
    totals = cumulative_scores(league_id, db_path=db_path,
                               upto_round=round_no)
    if totals:
        leader = max(totals, key=lambda w: totals[w])
        lead = (f"{feed.display_name(leader, db_path=db_path)} leads"
                f" at {totals[leader]:+.2f}%")
        if round_no >= rounds_total(league):
            body = (f"Round {round_no} is final — the season is over."
                    f" {lead} on the frozen table.")
        elif league.get("kind") == "duel":
            body = f"The duel round is final. {lead}."
        else:
            body = f"Round {round_no} is final. {lead}."
        feed.post_system_quiet(league_id, "round_closed", body,
                               wallet=leader, db_path=db_path, now=now)
    total = rounds_total(league)
    result = {"league_id": league_id, "round_no": round_no,
              "status": "closed", "snapshot": snap,
              "scores": {w: s for w, (s, _d) in scores.items()}}
    if round_no < total:
        _set_round_state(league_id, round_no + 1, "OPEN",
                         db_path=db_path, now=now)
        result["next_round"] = round_no + 1
    else:
        # Season over: final standings frozen. Prize claims are
        # created by the Day-6 settlement (§3.5) — the league sits
        # in SETTLING until then, with the table final.
        conn = dbmod.connect(db_path)
        conn.execute("UPDATE leagues SET state='SETTLING' WHERE id=?",
                     (league_id,))
        conn.commit()
        result["status"] = "season_closed"
        result["final_standings"] = final_standings(league_id,
                                                    db_path=db_path)
    return result


def _rechain_open_rows(conn, league_id, round_no, asset_keys):
    """Keep the §5.3 snapshot chain consistent after a dispute
    resolution (Lane-1 audit finding 4): the next round's OPEN
    rows were chained from this round's ORIGINAL close pull, so
    when the adopted close price differs, the next round would be
    measured from a base that was never a close. Rewrite those
    OPEN rows to the adopted close values — same price, same
    archive-hash lineage; the CLOSE row's source_step already
    carries the admin-resolution note that Verify's
    legitimate-divergence clause looks for."""
    for key in asset_keys:
        close_row = conn.execute(
            "SELECT price_usd, source_step, raw_hash, cross_check_usd,"
            " dead FROM price_snapshots WHERE league_id=? AND"
            " phase='CLOSE' AND round_no=? AND asset_key=?",
            (league_id, round_no, key)).fetchone()
        if close_row is None:
            continue
        conn.execute(
            "UPDATE price_snapshots SET price_usd=?, source_step=?,"
            " raw_hash=?, cross_check_usd=?, dead=?, disputed=0"
            " WHERE league_id=? AND phase='OPEN' AND round_no=?"
            " AND asset_key=?",
            (close_row["price_usd"], close_row["source_step"],
             close_row["raw_hash"], close_row["cross_check_usd"],
             close_row["dead"], league_id, round_no + 1, key))


def resolve_dispute(league_id, round_no, client, choice="crosscheck",
                    db_path=None, now=None):
    """Admin resolution of a PAUSED_DISPUTE round (§8.3): either
    adopt the stored /coins/history cross-check figure for the
    disputed assets, or re-pull the ladder at the boundary. The
    decision is written into the rows' source_step and the round
    note — never silent. Then the close completes."""
    now = int(time.time()) if now is None else int(now)
    league = leagues_mod.get_league(league_id, db_path=db_path)
    if league is None:
        raise LifecycleError("league not found")
    state = _round_state(dbmod.connect(db_path), league_id, round_no)
    if not state or state["state"] != "PAUSED_DISPUTE":
        raise LifecycleError(f"round {round_no} is not paused on a dispute")
    _open_ts, close_ts = round_window(league, round_no)
    conn = dbmod.connect(db_path)
    disputed = [r["asset_key"] for r in conn.execute(
        "SELECT asset_key FROM price_snapshots WHERE league_id=?"
        " AND phase='CLOSE' AND round_no=? AND disputed=1",
        (league_id, round_no)).fetchall()]
    if choice == "crosscheck":
        for key in disputed:
            conn.execute(
                "UPDATE price_snapshots SET price_usd=cross_check_usd,"
                " disputed=0, source_step=source_step ||"
                " ' ; admin resolution (§8.3): cross-check figure adopted'"
                " WHERE league_id=? AND phase='CLOSE' AND round_no=?"
                " AND asset_key=? AND cross_check_usd IS NOT NULL",
                (league_id, round_no, key))
        conn.commit()
        missing = [r["asset_key"] for r in conn.execute(
            "SELECT asset_key FROM price_snapshots WHERE league_id=?"
            " AND phase='CLOSE' AND round_no=? AND disputed=1",
            (league_id, round_no)).fetchall()]
        if missing:
            raise LifecycleError(
                "no cross-check figure stored for "
                + ", ".join(missing) + " — re-pull instead")
        _rechain_open_rows(conn, league_id, round_no, disputed)
        conn.commit()
        snap = {"raw_hash": "admin-crosscheck"}
    elif choice == "repull":
        snap = snapshots.take_snapshot(
            client, league_id, "CLOSE", round_no, close_ts,
            db_path=db_path, asset_keys=disputed)
        if snap["disputed"]:
            raise LifecycleError(
                "re-pull still disputed on "
                + ", ".join(snap["disputed"]))
        _rechain_open_rows(conn, league_id, round_no, disputed)
        conn.commit()
    else:
        raise LifecycleError(f"unknown resolution choice {choice!r}")
    _set_round_state(league_id, round_no, "OPEN", db_path=db_path,
                     now=now,
                     note=f"dispute resolved by admin: {choice} (§8.3)")
    return _finish_close(league, round_no, snap, db_path=db_path, now=now)


def boundary_settler(client, db_path=None, now=None, league_id=None):
    """The §8.2 boundary settler: close every round whose boundary
    has passed, in order, for every LIVE league (or one league).
    Stops a league at a dispute pause. Returns the actions taken."""
    now = int(time.time()) if now is None else int(now)
    if league_id:
        leagues = [leagues_mod.get_league(league_id, db_path=db_path)]
    else:
        leagues = [lg for lg in leagues_mod.list_leagues(db_path=db_path)
                   if lg["state"] == "LIVE"]
    actions = []
    for league in leagues:
        if league is None or league["state"] != "LIVE":
            continue
        total = rounds_total(league)
        for round_no in range(1, total + 1):
            state = _round_state(dbmod.connect(db_path), league["id"],
                                 round_no)
            if state and state["state"] == "CLOSED":
                continue
            if state and state["state"] == "PAUSED_DISPUTE":
                break
            _open_ts, close_ts = round_window(league, round_no)
            if now < close_ts:
                break
            result = close_round(league["id"], round_no, client,
                                 db_path=db_path, now=now)
            actions.append(result)
            if result["status"] == "paused_dispute":
                break
    return actions


# --- frozen standings -----------------------------------------------------------

def _frozen_scores(league_id, round_no, db_path=None):
    conn = dbmod.connect(db_path)
    rows = conn.execute(
        "SELECT wallet, score_pct, detail_json FROM scores"
        " WHERE league_id=? AND round_no=?", (league_id, round_no)).fetchall()
    return {r["wallet"]: (r["score_pct"],
                          json.loads(r["detail_json"] or "{}"))
            for r in rows}


def frozen_rounds(league_id, db_path=None):
    """Every frozen round: {round_no: {wallet: (score, detail)}}."""
    conn = dbmod.connect(db_path)
    round_nos = [r["round_no"] for r in conn.execute(
        "SELECT DISTINCT round_no FROM scores WHERE league_id=?"
        " ORDER BY round_no", (league_id,)).fetchall()]
    return {rn: _frozen_scores(league_id, rn, db_path=db_path)
            for rn in round_nos}


def cumulative_scores(league_id, db_path=None, upto_round=None):
    """Season standings so far: sum of frozen round scores (§2.4)."""
    totals = {}
    for rn, per_wallet in frozen_rounds(league_id, db_path=db_path).items():
        if upto_round is not None and rn > upto_round:
            continue
        for wallet, (score, _d) in per_wallet.items():
            totals[wallet] = totals.get(wallet, 0.0) + score
    return totals


def final_standings(league_id, db_path=None):
    """The frozen season table: cumulative scores grouped by the
    §2.8 tie rule — the exact shape Day-6 settlement feeds into
    scoring.prizes_for_standings()."""
    totals = cumulative_scores(league_id, db_path=db_path)
    return {"totals": totals, "groups": scoring.standings_groups(totals)}


# --- boost (§2.2) -----------------------------------------------------------------

def arm_boost(league_id, wallet, round_no, db_path=None, now=None):
    """Arm the one-per-season all-in boost for a round. It must be
    armed BEFORE that round's opening snapshot (§2.2): the server
    rejects late arms, double arms, and arms by non-players.

    Round 1's opening snapshot is taken AT draft lock, so a
    round-1 boost can only ever be armed while the draft is still
    running (state DRAFTING, no lock time yet) — arming is open
    from the moment the draft starts. (Previously arming required
    state LIVE, which made the round-1 window zero-length: the
    league turns LIVE exactly at lock, when round 1 has already
    opened.)"""
    now = int(time.time()) if now is None else int(now)
    league = leagues_mod.get_league(league_id, db_path=db_path)
    if league is None:
        raise LifecycleError("league not found")
    if league["state"] not in ("DRAFTING", "LIVE"):
        raise LifecycleError(
            "boosts arm while the draft is running or the league"
            " is live")
    if league.get("kind") == "duel":
        raise LifecycleError("duels have no boost (§2.7)")
    total = rounds_total(league)
    if not (1 <= round_no <= total):
        raise LifecycleError(f"round {round_no} out of range")
    players = {p["wallet"] for p in
               leagues_mod.list_players(league_id, db_path=db_path)}
    if wallet not in players:
        raise LifecycleError("only a player in this league can arm a boost")
    if league.get("lock_time") is not None:
        open_ts, _close_ts = round_window(league, round_no)
        if now >= open_ts:
            raise LifecycleError(
                f"round {round_no} has already opened — the boost must be"
                " armed before its opening snapshot (§2.2)")
    conn = dbmod.connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        used = conn.execute(
            "SELECT 1 FROM boost_used WHERE league_id=? AND wallet=?",
            (league_id, wallet)).fetchone()
        if used:
            raise LifecycleError("the boost is once per season (§2.2)")
        conn.execute(
            "INSERT INTO boost_used(league_id, wallet) VALUES (?,?)",
            (league_id, wallet))
        conn.execute(
            "INSERT INTO boosts(league_id, wallet, round_no, armed_at)"
            " VALUES (?,?,?,?)", (league_id, wallet, round_no, now))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"league_id": league_id, "wallet": wallet,
            "round_no": round_no, "armed_at": now}


# --- live scoring (§3.4) -----------------------------------------------------------

def batched_current_prices(client, asset_keys, db_path=None):
    """Current prices for a set of assets in batched calls (§5.2):
    ONE /coins/markets for all cg:/rwa ids, ONE onchain
    token_price call per 30 sol: mints. Returns {asset_key: price}.
    """
    conn = dbmod.connect(db_path)
    cg_ids, mints = [], []
    kind_by_key = {}
    for key in asset_keys:
        row = conn.execute(
            "SELECT kind, cg_id, mint FROM assets WHERE asset_key=?",
            (key,)).fetchone()
        if row is None:
            continue
        kind_by_key[key] = row
        if row["kind"] in ("cg", "rwa") and row["cg_id"]:
            cg_ids.append(row["cg_id"])
        elif row["kind"] == "sol" and row["mint"]:
            mints.append(row["mint"])
    prices = {}
    if cg_ids:
        rows = client.coins_markets(ids=sorted(set(cg_ids)),
                                    ttl=TTL_LIVE_PRICE)
        by_id = {r["id"]: r.get("current_price") for r in rows or []}
        for key, row in kind_by_key.items():
            if row["kind"] in ("cg", "rwa") and by_id.get(row["cg_id"]):
                prices[key] = float(by_id[row["cg_id"]])
    for i in range(0, len(mints), 30):
        resp = client.onchain_token_price(mints[i:i + 30],
                                          ttl=TTL_LIVE_PRICE)
        token_prices = (((resp or {}).get("data") or {})
                        .get("attributes") or {}).get("token_prices") or {}
        for key, row in kind_by_key.items():
            if row["kind"] == "sol" and row["mint"] in token_prices:
                try:
                    prices[key] = float(token_prices[row["mint"]])
                except (TypeError, ValueError):
                    pass
    return prices


def live_scores(league_id, client, db_path=None, now=None, prices=None):
    """Provisional standings for the round in progress (§3.4):
    per-pick returns against the round's OPEN snapshot at current
    prices, bag values, round + cumulative (frozen rounds plus
    this provisional one). A pick whose current price cannot be
    fetched is carried at its last snapshot price and flagged
    stale — the display never invents a price."""
    now = int(time.time()) if now is None else int(now)
    league = leagues_mod.get_league(league_id, db_path=db_path)
    if league is None:
        raise LifecycleError("league not found")
    round_no = current_round_no(league, now=now)
    if round_no is None:
        raise LifecycleError(f"league is {league['state']}, not live")
    # If the boundary settler has not yet chained the clock's
    # round open (it runs every 60 s, §8.2), the latest round WITH
    # an open snapshot is the live one — never score a round whose
    # opening prices do not exist.
    while round_no > 1 and not _snapshot_prices(
            league_id, "OPEN", round_no, db_path=db_path):
        round_no -= 1
    ensure_round_open(league, round_no, db_path=db_path, now=now)
    open_prices = _snapshot_prices(league_id, "OPEN", round_no,
                                   db_path=db_path)
    picks = active_picks(league_id, round_no, db_path=db_path)
    if prices is None:
        prices = batched_current_prices(
            client, sorted({p["asset_key"] for p in picks}),
            db_path=db_path)
    last_prices = {}
    conn = dbmod.connect(db_path)
    for key in {p["asset_key"] for p in picks}:
        row = conn.execute(
            "SELECT price_usd FROM price_snapshots WHERE league_id=?"
            " AND asset_key=? AND price_usd IS NOT NULL"
            " ORDER BY ts DESC, id DESC LIMIT 1",
            (league_id, key)).fetchone()
        if row:
            last_prices[key] = row["price_usd"]
    boosted = _boost_rounds(league_id, db_path=db_path)
    meta = _asset_meta(db_path=db_path)
    frozen = cumulative_scores(league_id, db_path=db_path,
                               upto_round=round_no - 1)
    players = leagues_mod.list_players(league_id, db_path=db_path)
    standings = []
    for player in players:
        wallet = player["wallet"]
        entries = []
        for p in [x for x in picks if x["wallet"] == wallet]:
            key = p["asset_key"]
            open_row = open_prices.get(key) or {}
            current = prices.get(key)
            stale = current is None
            if stale:
                current = last_prices.get(key)
            r = scoring.pick_return(open_row.get("price_usd"), current)
            entries.append({
                "asset_key": key,
                "symbol": meta.get(key, {}).get("symbol"),
                "open": open_row.get("price_usd"),
                "current": current,
                "return": 0.0 if r is None else r,
                "weight": 2 if p["is_captain"] else 1,
                "is_captain": bool(p["is_captain"]),
                "stale": stale,
                "dead": bool(open_row.get("dead")),
            })
        round_score = scoring.bag_score(entries)
        boost = (wallet, round_no) in boosted
        if boost:
            round_score *= 2.0
        standings.append({
            "wallet": wallet, "seat": player["seat"],
            "bag_value_usd": scoring.bag_value_usd(entries),
            "round_score_pct": round_score,
            "cumulative_pct": frozen.get(wallet, 0.0) + round_score,
            "boost": boost, "picks": entries,
        })
    standings.sort(key=lambda s: (-s["cumulative_pct"], -s["round_score_pct"],
                                  s["seat"] or 0))
    for i, s in enumerate(standings):
        s["rank"] = i + 1
    open_ts, close_ts = round_window(league, round_no)
    return {
        "league_id": league_id, "round_no": round_no,
        "round_opens_at": open_ts, "round_closes_at": close_ts,
        "as_of": now, "demo_mode": draft_mod.demo_mode(),
        "provisional": True, "standings": standings,
    }


def store_live_scores(payload, db_path=None):
    """Persist a live_scores payload for the tick job (§8.2)."""
    conn = dbmod.connect(db_path)
    for s in payload["standings"]:
        detail = {"picks": s["picks"], "boost": s["boost"],
                  "cumulative_pct": s["cumulative_pct"]}
        conn.execute(
            "INSERT OR REPLACE INTO live_scores(league_id, wallet,"
            " round_no, score_pct, bag_value_usd, detail_json,"
            " computed_at) VALUES (?,?,?,?,?,?,?)",
            (payload["league_id"], s["wallet"], payload["round_no"],
             s["round_score_pct"], s["bag_value_usd"],
             json.dumps(detail, sort_keys=True), payload["as_of"]))
    conn.commit()


def stored_live_scores(league_id, round_no, db_path=None, now=None):
    """Fresh stored live standings (from the tick), else None."""
    now = int(time.time()) if now is None else int(now)
    conn = dbmod.connect(db_path)
    rows = conn.execute(
        "SELECT * FROM live_scores WHERE league_id=? AND round_no=?"
        " ORDER BY score_pct DESC", (league_id, round_no)).fetchall()
    if not rows:
        return None
    if max(r["computed_at"] for r in rows) < now - LIVE_FRESH_SECONDS:
        return None
    players = {p["wallet"]: p for p in
               leagues_mod.list_players(league_id, db_path=db_path)}
    standings = []
    for r in rows:
        detail = json.loads(r["detail_json"] or "{}")
        standings.append({
            "wallet": r["wallet"],
            "seat": (players.get(r["wallet"]) or {}).get("seat"),
            "bag_value_usd": r["bag_value_usd"],
            "round_score_pct": r["score_pct"],
            "cumulative_pct": detail.get("cumulative_pct", r["score_pct"]),
            "boost": detail.get("boost", False),
            "picks": detail.get("picks", []),
        })
    standings.sort(key=lambda s: (-s["cumulative_pct"], -s["round_score_pct"],
                                  s["seat"] or 0))
    for i, s in enumerate(standings):
        s["rank"] = i + 1
    return {"league_id": league_id, "round_no": round_no,
            "as_of": max(r["computed_at"] for r in rows),
            "provisional": True, "from_tick": True, "standings": standings}


def standings_payload(league_id, client=None, db_path=None, now=None):
    """Everything the league home renders (§9.4): frozen rounds,
    cumulative standings with tie groups, round states, and the
    live provisional table for the round in progress (stored tick
    rows while fresh, else computed on demand when a client is
    available)."""
    now = int(time.time()) if now is None else int(now)
    league = leagues_mod.get_league(league_id, db_path=db_path)
    if league is None:
        raise LifecycleError("league not found")
    frozen = frozen_rounds(league_id, db_path=db_path)
    rounds = []
    for rn in sorted(frozen):
        rounds.append({
            "round_no": rn,
            "scores": {w: s for w, (s, _d) in frozen[rn].items()},
            "detail": {w: d for w, (_s, d) in frozen[rn].items()},
        })
    payload = {
        "league_id": league_id, "state": league["state"],
        "division": league.get("division"),
        "season_group": league.get("season_group"),
        "demo_mode": draft_mod.demo_mode(),
        "rounds_total": rounds_total(league) if league.get("lock_time")
        else SEASON_ROUNDS,
        "round_states": round_states(league_id, db_path=db_path),
        "frozen_rounds": rounds,
        "cumulative": cumulative_scores(league_id, db_path=db_path),
        "live": None, "live_error": None,
    }
    payload["groups"] = scoring.standings_groups(payload["cumulative"])
    if league["state"] == "LIVE":
        round_no = current_round_no(league, now=now)
        payload["current_round"] = round_no
        live = stored_live_scores(league_id, round_no, db_path=db_path,
                                  now=now)
        if live is None and client is not None:
            try:
                live = live_scores(league_id, client, db_path=db_path,
                                   now=now)
            except CGError as e:
                payload["live_error"] = f"live prices unavailable: {e}"
        payload["live"] = live
    return payload
