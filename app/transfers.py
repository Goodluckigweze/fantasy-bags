"""Fantasy Bags — the transfer window (spec §2.5, §8.1).

The window sits at the season's midpoint: round 2's close IS
round 3's open (one chained snapshot, §5.3), so the window is
open while round 2 is CLOSED and round 3 is still running — the
boundary settler "opens the transfer window / next round" as one
act (§8.2). A swap made in the window prices its incoming asset
from the boundary snapshot (the round-3 open): no retroactive
gains or losses, and the outgoing pick's round-2 score is already
final (§2.5).

A swap is a first-class event, never an edit:

- the outgoing pick row is CLOSED (active_to_round=2) — its
  rounds 1-2 history, captaincy included, stays exactly as the
  locked draft and the frozen scores recorded it;
- the incoming pick is a NEW row (active_from_round=3);
- the `swaps` table records the pair, the boundary timestamp and
  whether the captain was swapped out.

Bag composition at any round is therefore a pure function of
draft + swaps (lifecycle.active_picks), and the draft-lock
document (§6.1) is untouched: it was built from the draft's own
rows only, and Verify's re-derivation still matches it — the
swaps are accounted for as post-lock events with their own
records, which is the honest version of the story.

Rules enforced here (§2.5):
- at most 2 swaps per player per season;
- the incoming asset must not be owned by ANY player in the
  league at that moment (exclusive ownership survives the
  window); the swapped-out asset returns to the pool and can be
  picked up again — by anyone, including its old owner;
- the incoming asset must be priceable (§5.4) and must have a
  boundary price: its round-3 OPEN snapshot row. When a CoinGecko
  client is supplied, a missing row is pulled through the §5.3
  ladder at the boundary timestamp; without one, the swap waits
  (SwapError) rather than inventing a price;
- a swapped-in asset CANNOT become captain. If the outgoing pick
  WAS the captain, the captaincy passes to the incoming asset at
  SINGLE weight — the double weight is lost (§2.5, published);
  the swap record flags it (was_captain) and the UI warns.
"""
import time

from . import db as dbmod
from . import draft as draft_mod
from . import feed
from . import leagues as leagues_mod
from . import lifecycle, snapshots

MAX_SWAPS = 2                # §2.5
WINDOW_AFTER_ROUND = 2       # the window follows round 2's close
WINDOW_FROM_ROUND = 3        # swaps take effect from round 3


class SwapError(Exception):
    pass


def boundary_ts(league, db_path=None):
    """The swap pricing timestamp: the round-3 open, which is
    round 2's close (§2.4 chaining)."""
    _open2, close2 = lifecycle.round_window(league, WINDOW_AFTER_ROUND)
    return close2


def window_status(league_id, db_path=None, now=None):
    """Is the transfer window open for this league right now, and
    what has happened in it? The window needs: a league (not a
    duel), state LIVE, round 2 CLOSED, round 3 not yet CLOSED.
    Once round 3 closes its scores are frozen — a swap after
    that would rewrite history, so the window is shut."""
    now = int(time.time()) if now is None else int(now)
    league = leagues_mod.get_league(league_id, db_path=db_path)
    if league is None:
        raise SwapError("league not found")
    states = {r["round_no"]: r["state"]
              for r in lifecycle.round_states(league_id, db_path=db_path)}
    is_open = (
        league.get("kind") == "league"
        and league["state"] == "LIVE"
        and states.get(WINDOW_AFTER_ROUND) == "CLOSED"
        and states.get(WINDOW_FROM_ROUND) != "CLOSED")
    swaps = list_swaps(league_id, db_path=db_path)
    return {
        "league_id": league_id,
        "open": is_open,
        "boundary_ts": boundary_ts(league, db_path=db_path)
        if league.get("lock_time") else None,
        "max_swaps": MAX_SWAPS,
        "swaps": swaps,
        "swaps_by_wallet": {
            w: sum(1 for s in swaps if s["wallet"] == w)
            for w in {s["wallet"] for s in swaps}},
    }


def list_swaps(league_id, wallet=None, db_path=None):
    conn = dbmod.connect(db_path)
    sql = "SELECT * FROM swaps WHERE league_id=?"
    args = [league_id]
    if wallet:
        sql += " AND wallet=?"
        args.append(wallet)
    rows = conn.execute(sql + " ORDER BY id", args).fetchall()
    return [dict(r) for r in rows]


def swaps_remaining(league_id, wallet, db_path=None):
    used = len(list_swaps(league_id, wallet=wallet, db_path=db_path))
    return max(0, MAX_SWAPS - used)


def _active_pick(conn, league_id, wallet, asset_key):
    return conn.execute(
        "SELECT * FROM picks WHERE league_id=? AND wallet=?"
        " AND asset_key=? AND active_to_round IS NULL",
        (league_id, wallet, asset_key)).fetchone()


def make_swap(league_id, wallet, out_asset_key, in_asset_key,
              cg_client=None, db_path=None, now=None):
    """Swap one of your picks for an undrafted asset (§2.5).

    Validates everything, then in ONE write transaction: closes
    the outgoing row at round 2, inserts the incoming row from
    round 3 (captain flag never carried — single weight), and
    writes the swap record. Afterwards, if the incoming asset has
    no boundary (round-3 OPEN) price row yet and a CoinGecko
    client was supplied, the ladder prices it at the boundary
    timestamp so its run starts exactly there.
    """
    now = int(time.time()) if now is None else int(now)
    league = leagues_mod.get_league(league_id, db_path=db_path)
    if league is None:
        raise SwapError("league not found")
    if league.get("kind") == "duel":
        raise SwapError("duels have no transfers (§2.7)")
    status = window_status(league_id, db_path=db_path, now=now)
    if not status["open"]:
        raise SwapError(
            "the transfer window is not open — it opens at the"
            " round 2/3 boundary and closes when round 3 closes"
            " (§2.5)")
    if out_asset_key == in_asset_key:
        raise SwapError("swapping a pick for itself changes nothing")
    players = {p["wallet"] for p in
               leagues_mod.list_players(league_id, db_path=db_path)}
    if wallet not in players:
        raise SwapError("only a player in this league can swap")
    if swaps_remaining(league_id, wallet, db_path=db_path) <= 0:
        raise SwapError(
            f"you have used your {MAX_SWAPS} swaps for this season"
            " (§2.5)")
    conn = dbmod.connect(db_path)
    asset = conn.execute(
        "SELECT priceable FROM assets WHERE asset_key=?",
        (in_asset_key,)).fetchone()
    if asset is None:
        raise SwapError(f"unknown asset {in_asset_key}")
    if not asset["priceable"]:
        raise SwapError(
            f"{in_asset_key} is not priceable — not swappable (§5.4)")
    boundary = status["boundary_ts"]
    try:
        conn.execute("BEGIN IMMEDIATE")
        # Re-check the swap cap INSIDE the write transaction
        # (Lane-1 audit finding 9): the swaps_remaining() check
        # above ran on another connection, so two concurrent swaps
        # could both pass it and both land. Under BEGIN IMMEDIATE
        # the count is serialized — the second swap sees the
        # first one's row and is refused.
        used = conn.execute(
            "SELECT COUNT(*) AS n FROM swaps WHERE league_id=?"
            " AND wallet=?", (league_id, wallet)).fetchone()["n"]
        if used >= MAX_SWAPS:
            raise SwapError(
                f"you have used your {MAX_SWAPS} swaps for this season"
                " (§2.5)")
        out_pick = _active_pick(conn, league_id, wallet, out_asset_key)
        if out_pick is None:
            raise SwapError(
                f"{out_asset_key} is not one of your active picks")
        # The incoming asset must have a boundary price before
        # the swap lands (§2.5) — either the chained round-3 OPEN
        # snapshot already carries it, or a CoinGecko client is
        # supplied to pull it through the ladder below. Never
        # invent one.
        has_boundary_price = conn.execute(
            "SELECT 1 FROM price_snapshots WHERE league_id=?"
            " AND phase='OPEN' AND round_no=? AND asset_key=?"
            " AND price_usd IS NOT NULL",
            (league_id, WINDOW_FROM_ROUND, in_asset_key)).fetchone()
        if has_boundary_price is None and cg_client is None:
            raise SwapError(
                f"no boundary price for {in_asset_key} yet — the"
                " swap cannot be priced from the round-3 open")
        owner = conn.execute(
            "SELECT wallet FROM picks WHERE league_id=? AND asset_key=?"
            " AND active_to_round IS NULL",
            (league_id, in_asset_key)).fetchone()
        if owner is not None:
            raise SwapError(
                f"{in_asset_key} is owned by another player in this"
                " league — exclusive ownership holds in the window"
                " too (§2.5)")
        conn.execute(
            "UPDATE picks SET active_to_round=? WHERE id=?",
            (WINDOW_AFTER_ROUND, out_pick["id"]))
        max_order = conn.execute(
            "SELECT COALESCE(MAX(pick_order), 0) AS m FROM picks"
            " WHERE league_id=?", (league_id,)).fetchone()["m"]
        cur = conn.execute(
            "INSERT INTO picks(league_id, wallet, asset_key, pick_order,"
            " drafted_at, auto_picked, is_captain, active_from_round,"
            " active_to_round) VALUES (?,?,?,?,?,0,0,?,NULL)",
            (league_id, wallet, in_asset_key, max_order + 1, now,
             WINDOW_FROM_ROUND))
        in_pick_id = cur.lastrowid
        cur = conn.execute(
            "INSERT INTO swaps(league_id, wallet, out_pick_id,"
            " out_asset_key, in_pick_id, in_asset_key, was_captain,"
            " at_snapshot, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (league_id, wallet, out_pick["id"], out_asset_key,
             in_pick_id, in_asset_key,
             1 if out_pick["is_captain"] else 0, boundary, now))
        swap_id = cur.lastrowid
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    # Boundary price for the incoming asset (§2.5): its run starts
    # at the round-3 open. The chained snapshot only covered the
    # assets drafted at the boundary, so a fresh face needs its
    # own ladder pull at the boundary timestamp.
    priced = conn.execute(
        "SELECT 1 FROM price_snapshots WHERE league_id=? AND phase='OPEN'"
        " AND round_no=? AND asset_key=? AND price_usd IS NOT NULL",
        (league_id, WINDOW_FROM_ROUND, in_asset_key)).fetchone()
    if priced is None and cg_client is not None:
        snapshots.take_snapshot(
            cg_client, league_id, "OPEN", WINDOW_FROM_ROUND, boundary,
            db_path=db_path, asset_keys=[in_asset_key])
        priced = conn.execute(
            "SELECT 1 FROM price_snapshots WHERE league_id=?"
            " AND phase='OPEN' AND round_no=? AND asset_key=?"
            " AND price_usd IS NOT NULL",
            (league_id, WINDOW_FROM_ROUND, in_asset_key)).fetchone()
    swap = next(s for s in list_swaps(league_id, db_path=db_path)
                if s["id"] == swap_id)
    # §2.5: every swap is written to the league feed.
    symbols = {}
    conn = dbmod.connect(db_path)
    for key in (out_asset_key, in_asset_key):
        row = conn.execute(
            "SELECT symbol FROM assets WHERE asset_key=?",
            (key,)).fetchone()
        symbols[key] = (row["symbol"] if row and row["symbol"]
                        else key)
    body = (f"{feed.display_name(wallet, db_path=db_path)} swapped"
            f" {symbols[out_asset_key]} for {symbols[in_asset_key]}"
            " in the transfer window.")
    if swap.get("was_captain"):
        body += (" The swapped-out pick was their captain — the"
                 " replacement plays at single weight.")
    feed.post_system_quiet(league_id, "swap_made", body,
                           wallet=wallet, db_path=db_path, now=now)
    swap["boundary_priced"] = priced is not None
    swap["swaps_remaining"] = swaps_remaining(league_id, wallet,
                                              db_path=db_path)
    return swap


def window_panel(league_id, wallet=None, db_path=None, now=None):
    """Everything the league home's transfer panel renders (§9.4):
    window state, the viewer's swaps remaining, their current
    bag (the round-3 composition), and the swap history."""
    status = window_status(league_id, db_path=db_path, now=now)
    conn = dbmod.connect(db_path)
    symbols = {r["asset_key"]: r["symbol"] for r in conn.execute(
        "SELECT asset_key, symbol FROM assets").fetchall()}
    panel = dict(status)
    panel["swaps"] = [
        dict(s, out_symbol=symbols.get(s["out_asset_key"]),
             in_symbol=symbols.get(s["in_asset_key"]))
        for s in status["swaps"]]
    panel["my_swaps_remaining"] = (
        swaps_remaining(league_id, wallet, db_path=db_path)
        if wallet else None)
    panel["my_bag"] = []
    if wallet and status["open"]:
        panel["my_bag"] = [
            {"asset_key": p["asset_key"],
             "symbol": symbols.get(p["asset_key"]),
             "is_captain": bool(p["is_captain"])}
            for p in bag_at_round(league_id, wallet, WINDOW_FROM_ROUND,
                                  db_path=db_path)]
    return panel


def bag_at_round(league_id, wallet, round_no, db_path=None):
    """A player's bag composition for a round, as draft + swaps
    compose it (§2.5, §8.1) — the same rows lifecycle.active_picks
    scores from, narrowed to one wallet."""
    return [p for p in lifecycle.active_picks(league_id, round_no,
                                              db_path=db_path)
            if p["wallet"] == wallet]
