"""Fantasy Bags — draft engine + draft lock (spec §2.3, §3.3, §6.1).

The engine is a per-league state machine stored in the `drafts`
table: RUNNING (picks against the clock) -> CAPTAIN (the 5-minute
captain window, leagues only) -> LOCKED (hash computed, committed
in a Solana memo transaction, picks write-locked). Duels reuse the
same engine with 5 picks, alternating (non-snake) order and no
captain phase (§3.6).

EXCLUSIVE OWNERSHIP (§2.3) is enforced transactionally: every pick
is inserted inside a BEGIN IMMEDIATE transaction that re-checks the
turn and the board under the write lock, and the
UNIQUE(league_id, asset_key) index on `picks` is the hard barrier —
two concurrent attempts on the same asset resolve to exactly one
winner; the loser gets DraftError, never a second row.

The pick clock is config, not code paths (§2.3): live = 60s,
async = 12h. DEMO_MODE (§12 demo-mode clock) compresses the live
clock and the captain window so a full demo draft completes in
minutes; production timings stay the default.

Auto-pick (§2.3): the highest-ranked asset still on the board from
the trending order (§5.2) — the CoinGecko /search/trending order
when it is cached, else the catalogue rank (market cap, then 24h
change) — always skipping assets the catalogue flags unpriceable
(§5.4).

Draft lock (§6.1): at captain-window close the engine pulls the
opening snapshot (catalogue prices at lock; Day 5 swaps in the
§5.3 settlement ladder), builds the canonical document, hashes it
(SHA-256 over keys-sorted, whitespace-free UTF-8 JSON), commits
`FB:v1:<league_id>:<hash>` in a Memo-program transaction from the
pot wallet via the sidecar, and stores the document + signature.
verify_draft() re-derives the hash from the stored picks and
snapshot — the same check the public Verify view offers (§9.5).
"""
import hashlib
import json
import os
import time
import traceback
from pathlib import Path

from . import db as dbmod
from . import feed
from . import leagues as leagues_mod
from . import solana_client

PICKS_PER_PLAYER = 10          # §2.2 (leagues)
DUEL_PICKS = 5                 # §2.7 (duels)
LIVE_CLOCK_SECONDS = 60        # §2.3 live pick clock
ASYNC_CLOCK_SECONDS = 12 * 3600  # §2.3 async pick clock
CAPTAIN_WINDOW_SECONDS = 300   # §2.3 — 5 minutes after the last pick
PAPER_PER_PICK = 1000          # §2.2 — $1,000 paper per pick
CAPTAIN_PAPER = 2000           # §2.2 — captain counts double

REPO_ROOT = Path(__file__).resolve().parent.parent
RULES_PATH = REPO_ROOT / "RULES.md"


class DraftError(Exception):
    pass


# --- timing (config, not code paths) -------------------------------------------

def demo_mode():
    return os.environ.get("DEMO_MODE", "0").strip() == "1"


def pick_clock_seconds(league):
    """Seconds per pick for this league (§2.3 + §12 demo clock)."""
    if demo_mode():
        return int(os.environ.get("DEMO_PICK_SECONDS", "10"))
    if league["draft_mode"] == "async":
        return ASYNC_CLOCK_SECONDS
    return LIVE_CLOCK_SECONDS


def captain_window_seconds(league):
    if demo_mode():
        return int(os.environ.get("DEMO_CAPTAIN_SECONDS", "60"))
    return CAPTAIN_WINDOW_SECONDS


def round_seconds():
    """Round length (§2.4: 7 days; §12 DEMO_MODE: minutes)."""
    if demo_mode():
        return int(os.environ.get("DEMO_ROUND_MINUTES", "60")) * 60
    return 7 * 24 * 3600


def picks_per_player(league):
    return DUEL_PICKS if league.get("kind") == "duel" else PICKS_PER_PLAYER


def has_captain(league):
    return league.get("kind") != "duel"  # duels: no captain (§2.7)


# --- order generation (seeded, recorded) ----------------------------------------

def build_order(num_players, per_player, kind="league"):
    """Seat numbers in pick sequence. Leagues: snake (§2.3) —
    round 1 seats 1..N, round 2 N..1, alternating. Duels:
    alternating, challenger (seat 1) first (§2.7)."""
    order = []
    for r in range(per_player):
        if kind == "duel":
            # Alternating picks, challenger (seat 1) first (§2.7):
            # the seat sequence is 1,2,1,2,... — NOT a snake.
            seats = [1, 2]
        else:
            seats = list(range(1, num_players + 1))
            if r % 2 == 1:
                seats.reverse()
        order.extend(seats)
    return order


def _draft_seed(league, players):
    material = league["id"] + "|" + "|".join(
        f"{p['seat']}:{p['wallet']}" for p in players)
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:32]


# --- draft lifecycle -------------------------------------------------------------

def ensure_draft(league_id, db_path=None, now=None):
    """Create the draft record when a league enters DRAFTING.
    Idempotent: returns the existing record if one exists."""
    now = int(time.time()) if now is None else int(now)
    league = leagues_mod.get_league(league_id, db_path=db_path)
    if league is None:
        raise DraftError("league not found")
    conn = dbmod.connect(db_path)
    row = conn.execute(
        "SELECT * FROM drafts WHERE league_id=?", (league_id,)).fetchone()
    if row:
        return dict(row)
    if league["state"] != "DRAFTING":
        raise DraftError(f"league is {league['state']}, not drafting")
    players = leagues_mod.list_players(league_id, db_path=db_path)
    if len(players) < 2:
        raise DraftError("not enough players to draft")
    order = build_order(len(players), picks_per_player(league),
                        kind=league["kind"])
    draft = {
        "league_id": league_id,
        "state": "RUNNING",
        "seed": _draft_seed(league, players),
        "order_json": json.dumps(order),
        "current_pick": 0,
        "turn_deadline": now + pick_clock_seconds(league),
        "captain_deadline": None,
        "created_at": now,
        "updated_at": now,
    }
    conn.execute(
        "INSERT INTO drafts(league_id, state, seed, order_json,"
        " current_pick, turn_deadline, captain_deadline, created_at,"
        " updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
        tuple(draft[k] for k in (
            "league_id", "state", "seed", "order_json", "current_pick",
            "turn_deadline", "captain_deadline", "created_at",
            "updated_at")),
    )
    conn.commit()
    return draft


def get_draft(league_id, db_path=None):
    conn = dbmod.connect(db_path)
    row = conn.execute(
        "SELECT * FROM drafts WHERE league_id=?", (league_id,)).fetchone()
    return dict(row) if row else None


def list_picks(league_id, db_path=None):
    conn = dbmod.connect(db_path)
    rows = conn.execute(
        "SELECT * FROM picks WHERE league_id=? ORDER BY pick_order",
        (league_id,)).fetchall()
    return [dict(r) for r in rows]


def _players_by_seat(league_id, db_path=None):
    players = leagues_mod.list_players(league_id, db_path=db_path)
    return {p["seat"]: p for p in players}


def _current_turn(draft, players_by_seat):
    order = json.loads(draft["order_json"])
    idx = draft["current_pick"]
    if idx >= len(order):
        return None
    seat = order[idx]
    player = players_by_seat.get(seat)
    return {"pick_index": idx, "pick_number": idx + 1, "seat": seat,
            "wallet": player["wallet"] if player else None}


# --- the board + auto-pick order --------------------------------------------------

def _trending_keys(db_path=None):
    """CoinGecko /search/trending order (§5.2), when cached: a list
    of cg: asset keys, most-trending first. Empty when not cached."""
    conn = dbmod.connect(db_path)
    row = conn.execute(
        "SELECT response_json FROM cg_cache WHERE cache_key LIKE"
        " '%search/trending%' ORDER BY fetched_at DESC LIMIT 1").fetchone()
    if not row:
        return []
    try:
        data = json.loads(row["response_json"])
    except Exception:
        return []
    keys = []
    for coin in (data or {}).get("coins", []):
        item = coin.get("item") or {}
        if item.get("id"):
            keys.append(f"cg:{item['id']}")
    return keys


def board_order(db_path=None):
    """All priceable assets in auto-pick order (§2.3): trending
    order first when known, then catalogue rank — market cap
    descending (NULLs last), then 24h change descending."""
    conn = dbmod.connect(db_path)
    rows = conn.execute(
        "SELECT a.asset_key FROM assets a"
        " LEFT JOIN catalog_prices p ON p.asset_key=a.asset_key"
        " WHERE a.priceable=1"
        " ORDER BY (p.market_cap_usd IS NULL), p.market_cap_usd DESC,"
        " (p.change_24h_pct IS NULL), p.change_24h_pct DESC,"
        " a.asset_key").fetchall()
    ranked = [r["asset_key"] for r in rows]
    trending = _trending_keys(db_path)
    if trending:
        front = [k for k in trending if k in set(ranked)]
        rest = [k for k in ranked if k not in set(front)]
        ranked = front + rest
    return ranked


def available_assets(league_id, query=None, type_tag=None, db_path=None,
                     limit=100):
    """The draft-room pool (§9.3): priceable catalogue assets not
    yet drafted in this league, in board order, with display
    prices. Optional search text + type filter (crypto / stock /
    solana-token)."""
    from .catalog import TYPE_TAGS
    conn = dbmod.connect(db_path)
    taken = {r["asset_key"] for r in conn.execute(
        "SELECT asset_key FROM picks WHERE league_id=?"
        " AND active_to_round IS NULL", (league_id,))}
    rows = conn.execute(
        "SELECT a.asset_key, a.kind, a.symbol, a.name, a.image_url,"
        " a.liquidity_usd, p.price_usd, p.change_24h_pct,"
        " p.market_cap_usd FROM assets a"
        " LEFT JOIN catalog_prices p ON p.asset_key=a.asset_key"
        " WHERE a.priceable=1").fetchall()
    by_key = {r["asset_key"]: r for r in rows}
    out = []
    q = (query or "").strip().lower()
    for key in board_order(db_path):
        r = by_key.get(key)
        if r is None or key in taken:
            continue
        tag = TYPE_TAGS.get(r["kind"], r["kind"])
        if type_tag and tag != type_tag:
            continue
        if q and q not in (r["symbol"] or "").lower() \
                and q not in (r["name"] or "").lower() \
                and q not in key.lower():
            continue
        out.append({
            "id": key, "type": tag, "symbol": r["symbol"],
            "name": r["name"], "image": r["image_url"],
            "price": r["price_usd"], "change_24h_pct": r["change_24h_pct"],
            "market_cap_usd": r["market_cap_usd"],
            "liquidity_usd": r["liquidity_usd"],
            "thin_pool": bool(r["kind"] == "sol"
                              and (r["liquidity_usd"] or 0) < 25000),
        })
        if len(out) >= limit:
            break
    return out


def _auto_pick_key(conn, league_id):
    taken = {r["asset_key"] for r in conn.execute(
        "SELECT asset_key FROM picks WHERE league_id=?"
        " AND active_to_round IS NULL", (league_id,))}
    for key in board_order_for_conn(conn):
        if key not in taken:
            return key
    return None


def board_order_for_conn(conn):
    rows = conn.execute(
        "SELECT a.asset_key FROM assets a"
        " LEFT JOIN catalog_prices p ON p.asset_key=a.asset_key"
        " WHERE a.priceable=1"
        " ORDER BY (p.market_cap_usd IS NULL), p.market_cap_usd DESC,"
        " (p.change_24h_pct IS NULL), p.change_24h_pct DESC,"
        " a.asset_key").fetchall()
    ranked = [r["asset_key"] for r in rows]
    row = conn.execute(
        "SELECT response_json FROM cg_cache WHERE cache_key LIKE"
        " '%search/trending%' ORDER BY fetched_at DESC LIMIT 1").fetchone()
    if row:
        try:
            data = json.loads(row["response_json"])
            trending = [f"cg:{(c.get('item') or {}).get('id')}"
                        for c in (data or {}).get("coins", [])
                        if (c.get("item") or {}).get("id")]
            front = [k for k in trending if k in set(ranked)]
            rest = [k for k in ranked if k not in set(front)]
            ranked = front + rest
        except Exception:
            pass
    return ranked


# --- picking -----------------------------------------------------------------------

def _insert_pick(conn, league, draft, wallet, asset_key, auto, now):
    """Insert one pick inside the caller's transaction. Re-checks
    turn + priceability + exclusivity under the write lock; the
    UNIQUE index is the final barrier."""
    players_by_seat = {}
    for p in conn.execute(
            "SELECT wallet, seat FROM league_players WHERE league_id=?",
            (league["id"],)).fetchall():
        players_by_seat[p["seat"]] = p["wallet"]
    turn = _current_turn(draft, {s: {"wallet": w}
                                 for s, w in players_by_seat.items()})
    if turn is None:
        raise DraftError("the draft is complete")
    if turn["wallet"] != wallet:
        raise DraftError("it is not your turn")
    asset = conn.execute(
        "SELECT priceable FROM assets WHERE asset_key=?",
        (asset_key,)).fetchone()
    if asset is None:
        raise DraftError(f"unknown asset {asset_key}")
    if not asset["priceable"]:
        raise DraftError(f"{asset_key} is not priceable, not draftable (§5.4)")
    try:
        conn.execute(
            "INSERT INTO picks(league_id, wallet, asset_key, pick_order,"
            " drafted_at, auto_picked, is_captain, active_from_round,"
            " active_to_round) VALUES (?,?,?,?,?,?,0,1,NULL)",
            (league["id"], wallet, asset_key, turn["pick_number"], now,
             1 if auto else 0))
    except Exception as e:
        if "UNIQUE" in str(e):
            raise DraftError(
                f"{asset_key} has already been drafted in this league"
                " (exclusive ownership)")
        raise
    return turn


def _advance(conn, league, draft, now):
    """Move the draft forward after a pick lands (same txn)."""
    nxt = draft["current_pick"] + 1
    total = len(json.loads(draft["order_json"]))
    if nxt >= total:
        if has_captain(league):
            conn.execute(
                "UPDATE drafts SET current_pick=?, state='CAPTAIN',"
                " turn_deadline=NULL, captain_deadline=?, updated_at=?"
                " WHERE league_id=?",
                (nxt, now + captain_window_seconds(league), now,
                 league["id"]))
            return "CAPTAIN"
        conn.execute(
            "UPDATE drafts SET current_pick=?, state='LOCK_READY',"
            " turn_deadline=NULL, updated_at=? WHERE league_id=?",
            (nxt, now, league["id"]))
        return "LOCK_READY"
    conn.execute(
        "UPDATE drafts SET current_pick=?, turn_deadline=?, updated_at=?"
        " WHERE league_id=?",
        (nxt, now + pick_clock_seconds(league), now, league["id"]))
    return "RUNNING"


def make_pick(league_id, wallet, asset_key, db_path=None, now=None):
    """A player's pick (§3.3 step 2). Server validates: league
    drafting, player's turn, asset on the board + priceable.
    Exactly one of two concurrent attempts on the same asset
    lands (§2.3)."""
    now = int(time.time()) if now is None else int(now)
    league = leagues_mod.get_league(league_id, db_path=db_path)
    if league is None:
        raise DraftError("league not found")
    if league["state"] != "DRAFTING":
        raise DraftError(f"league is {league['state']}, not drafting")
    ensure_draft(league_id, db_path=db_path, now=now)
    conn = dbmod.connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        draft = dict(conn.execute(
            "SELECT * FROM drafts WHERE league_id=?",
            (league_id,)).fetchone())
        if draft["state"] != "RUNNING":
            raise DraftError(f"draft is {draft['state']}, not running")
        turn = _insert_pick(conn, league, draft, wallet, asset_key,
                            auto=False, now=now)
        state = _advance(conn, league, draft, now)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"league_id": league_id, "wallet": wallet,
            "asset_key": asset_key, "pick_number": turn["pick_number"],
            "auto_picked": False, "draft_state": state}


def advance_timeouts(league_id, db_path=None, now=None, sidecar=None,
                     cg_client=None):
    """Run the clock (§3.3 step 3): auto-pick every expired turn,
    and close an expired captain window (default captains, then
    lock). Returns the list of actions taken. Called by the draft
    state endpoint and the jobs loop — a disconnected player's
    draft never stalls the room."""
    now = int(time.time()) if now is None else int(now)
    actions = []
    league = leagues_mod.get_league(league_id, db_path=db_path)
    if league is None or league["state"] != "DRAFTING":
        return actions
    ensure_draft(league_id, db_path=db_path, now=now)
    for _ in range(1000):  # bounded: at most the whole draft + window
        draft = get_draft(league_id, db_path=db_path)
        if draft["state"] == "RUNNING" and draft["turn_deadline"] is not None \
                and now >= draft["turn_deadline"]:
            conn = dbmod.connect(db_path)
            try:
                conn.execute("BEGIN IMMEDIATE")
                draft = dict(conn.execute(
                    "SELECT * FROM drafts WHERE league_id=?",
                    (league_id,)).fetchone())
                if draft["state"] != "RUNNING" \
                        or draft["turn_deadline"] is None \
                        or now < draft["turn_deadline"]:
                    conn.rollback()
                    continue
                players = {p["seat"]: p for p in leagues_mod.list_players(
                    league_id, db_path=db_path)}
                turn = _current_turn(draft, players)
                key = _auto_pick_key(conn, league_id)
                if key is None:
                    conn.rollback()
                    raise DraftError("no priceable asset left on the board")
                _insert_pick(conn, league, draft, turn["wallet"], key,
                             auto=True, now=now)
                state = _advance(conn, league, draft, now)
                conn.commit()
                actions.append({"type": "auto_pick", "wallet": turn["wallet"],
                                "asset_key": key, "draft_state": state})
            except Exception:
                conn.rollback()
                raise
            continue
        if draft["state"] == "CAPTAIN" and draft["captain_deadline"] is not None \
                and now >= draft["captain_deadline"]:
            lock = finalize_and_lock(league_id, db_path=db_path, now=now,
                                     sidecar=sidecar, cg_client=cg_client)
            actions.append({"type": "draft_lock", **lock})
            break
        if draft["state"] == "LOCK_READY":
            lock = finalize_and_lock(league_id, db_path=db_path, now=now,
                                     sidecar=sidecar, cg_client=cg_client)
            actions.append({"type": "draft_lock", **lock})
            break
        break
    return actions


# --- captain -----------------------------------------------------------------------

def set_captain(league_id, wallet, asset_key, db_path=None, now=None,
                sidecar=None, cg_client=None):
    """Name one of your picks as captain (§2.3) during the captain
    window. The captain's paper position is $2,000 — double weight
    (§2.2). When every player has a captain, the draft locks."""
    now = int(time.time()) if now is None else int(now)
    league = leagues_mod.get_league(league_id, db_path=db_path)
    if league is None:
        raise DraftError("league not found")
    if league["state"] != "DRAFTING":
        raise DraftError("the draft has locked, captains are final (§6.1)")
    draft = get_draft(league_id, db_path=db_path)
    if draft is None or draft["state"] != "CAPTAIN":
        raise DraftError("the captain window is not open")
    conn = dbmod.connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        pick = conn.execute(
            "SELECT id FROM picks WHERE league_id=? AND wallet=?"
            " AND asset_key=?", (league_id, wallet, asset_key)).fetchone()
        if pick is None:
            raise DraftError("you can only captain one of your own picks")
        conn.execute(
            "UPDATE picks SET is_captain=0 WHERE league_id=? AND wallet=?",
            (league_id, wallet))
        conn.execute(
            "UPDATE picks SET is_captain=1 WHERE id=?", (pick["id"],))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    # Everyone named? Lock now rather than waiting out the window.
    picks = list_picks(league_id, db_path=db_path)
    players = leagues_mod.list_players(league_id, db_path=db_path)
    captained = {p["wallet"] for p in picks if p["is_captain"]}
    if all(p["wallet"] in captained for p in players):
        return {"league_id": league_id, "wallet": wallet,
                "asset_key": asset_key,
                "lock": finalize_and_lock(league_id, db_path=db_path,
                                          now=now, sidecar=sidecar,
                                          cg_client=cg_client)}
    return {"league_id": league_id, "wallet": wallet,
            "asset_key": asset_key, "lock": None}


def bag_positions(league_id, wallet, db_path=None):
    """One player's CURRENT bag as paper positions (§2.2): $1,000
    per pick, $2,000 for the captain — 11 weight units in total.
    Only active picks count: a swapped-out pick (Day 7, §2.5) has
    left the bag, its replacement is in."""
    positions = []
    for p in list_picks(league_id, db_path=db_path):
        if p["wallet"] != wallet or p["active_to_round"] is not None:
            continue
        captain = bool(p["is_captain"])
        positions.append({
            "asset_key": p["asset_key"], "pick_order": p["pick_order"],
            "is_captain": captain, "auto_picked": bool(p["auto_picked"]),
            "paper_usd": CAPTAIN_PAPER if captain else PAPER_PER_PICK,
            "weight_units": 2 if captain else 1,
        })
    return positions


# --- draft lock (§6.1) ----------------------------------------------------------------

def rules_hash():
    return hashlib.sha256(RULES_PATH.read_bytes()).hexdigest()


def _iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _opening_snapshot(league_id, picks, db_path, now, cg_client=None):
    """Round-1 OPEN snapshot at lock (§3.3 step 5), archived raw +
    hashed (§5.3). Day 5: the price source is the §5.3 settlement
    ladder (app/snapshots.py) whenever a CoinGecko client is
    available — the lock in production and in the hosted games
    always passes one. The catalogue price remains the fallback
    when the ladder cannot run (no client, API down): the source
    step on every row says which source priced it, honestly."""
    if cg_client is not None:
        try:
            from . import snapshots as snap_mod
            snap = snap_mod.take_snapshot(
                cg_client, league_id, "OPEN", 1, now, db_path=db_path)
            return snap["raw_hash"], snap["prices"]
        except Exception:
            # Fall through to the catalogue source below — but
            # never silently. An unlogged ladder failure (API down,
            # or a client bug such as the cross-thread connection
            # error) is indistinguishable from the ladder having
            # priced the snapshot, and the fallback rows would
            # blame the ladder's absence without saying why.
            traceback.print_exc()
    conn = dbmod.connect(db_path)
    prices = {}
    for p in picks:
        key = p["asset_key"]
        if key in prices:
            continue
        row = conn.execute(
            "SELECT price_usd FROM catalog_prices WHERE asset_key=?",
            (key,)).fetchone()
        prices[key] = row["price_usd"] if row else None
    snapshot = {"league_id": league_id, "phase": "OPEN", "round": 1,
                "ts": now, "prices": prices}
    raw = json.dumps(snapshot, sort_keys=True).encode("utf-8")
    raw_hash = hashlib.sha256(raw).hexdigest()
    for key, price in prices.items():
        conn.execute(
            "INSERT OR REPLACE INTO price_snapshots(league_id, phase,"
            " round_no, ts, asset_key, price_usd, source_step, raw_hash,"
            " disputed) VALUES (?,?,?,?,?,?,?,?,0)",
            (league_id, "OPEN", 1, now, key, price,
             "catalogue price at draft lock (ladder unavailable)",
             raw_hash))
    conn.commit()
    base = Path(db_path).parent if db_path else dbmod.DEFAULT_DB_PATH.parent
    archive_dir = base / "snapshots" / league_id
    archive_dir.mkdir(parents=True, exist_ok=True)
    (archive_dir / f"{now}.json").write_bytes(raw)
    return raw_hash, prices


def build_lock_document(league, picks, snapshot_prices_hash, lock_time,
                        db_path=None):
    """The canonical §6.1 document, built from stored rows only —
    the same inputs verify_draft() re-derives from. Only the
    picks that were IN the draft belong here (active_from_round
    = 1): transfer-window swaps (Day 7, §2.5) insert rows with
    active_from_round=3 as post-lock events with their own
    records — they are never part of, and never edits to, the
    locked draft this document commits."""
    picks = [p for p in picks if p.get("active_from_round", 1) == 1]
    players = leagues_mod.list_players(league["id"], db_path=db_path)
    doc = {
        "app": "fantasy-bags",
        "version": 1,
        "league_id": league["id"],
        "rules_version": league["rules_version"],
        "rules_hash": rules_hash(),
        "lock_time": _iso(lock_time),
        "players": [p["wallet"] for p in sorted(
            players, key=lambda p: p["seat"] or 0)],
        "picks": [
            {"wallet": p["wallet"],
             "seat": next(pl["seat"] for pl in players
                          if pl["wallet"] == p["wallet"]),
             "order": p["pick_order"], "asset": p["asset_key"],
             "captain": bool(p["is_captain"])}
            for p in sorted(picks, key=lambda p: p["pick_order"])
        ],
        "open_snapshot_hash": snapshot_prices_hash,
    }
    return doc


def canonical_hash(doc):
    raw = json.dumps(doc, sort_keys=True, separators=(",", ":"),
                     ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest(), raw


def finalize_and_lock(league_id, db_path=None, now=None, sidecar=None,
                      cg_client=None):
    """Close the draft (§3.3 steps 4-5): default captains for
    players who never chose (first pick, §2.3), opening snapshot,
    canonical hash, memo commit via the sidecar, state -> LIVE.
    The picks table is write-locked from here (§6.1)."""
    now = int(time.time()) if now is None else int(now)
    league = leagues_mod.get_league(league_id, db_path=db_path)
    if league is None:
        raise DraftError("league not found")
    if league["state"] != "DRAFTING":
        raise DraftError(f"league is {league['state']}, not drafting")
    draft = get_draft(league_id, db_path=db_path)
    if draft is None or draft["state"] not in ("CAPTAIN", "LOCK_READY"):
        raise DraftError("the draft is not ready to lock")
    players = leagues_mod.list_players(league_id, db_path=db_path)
    picks = list_picks(league_id, db_path=db_path)
    expected = len(players) * picks_per_player(league)
    if len(picks) != expected:
        raise DraftError(f"draft incomplete: {len(picks)}/{expected} picks")

    conn = dbmod.connect(db_path)
    if has_captain(league):
        captained = {p["wallet"] for p in picks if p["is_captain"]}
        for player in players:
            if player["wallet"] in captained:
                continue
            first = min((p for p in picks
                         if p["wallet"] == player["wallet"]),
                        key=lambda p: p["pick_order"])
            conn.execute("UPDATE picks SET is_captain=1 WHERE id=?",
                         (first["id"],))
        conn.commit()
        picks = list_picks(league_id, db_path=db_path)

    snapshot_hash, _prices = _opening_snapshot(league_id, picks,
                                               db_path, now,
                                               cg_client=cg_client)
    doc = build_lock_document(league, picks, snapshot_hash, now,
                              db_path=db_path)
    doc_hash, raw = canonical_hash(doc)
    memo_text = f"FB:v1:{league_id}:{doc_hash}"
    client = sidecar if sidecar is not None else solana_client.SidecarClient()
    result = client.memo(memo_text)
    signature = result.get("signature") if isinstance(result, dict) else None
    if not signature:
        raise DraftError(f"sidecar memo commit failed: {result}")

    conn = dbmod.connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO memo_commits(league_id, doc_hash, doc_json,"
            " memo_tx_sig, locked_at) VALUES (?,?,?,?,?)",
            (league_id, doc_hash, raw.decode("utf-8"), signature, now))
        conn.execute(
            "UPDATE drafts SET state='LOCKED', captain_deadline=NULL,"
            " updated_at=? WHERE league_id=?", (now, league_id))
        conn.execute(
            "UPDATE leagues SET state='LIVE', lock_time=? WHERE id=?",
            (now, league_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    feed.post_system_quiet(
        league_id, "draft_locked",
        "The draft is locked — every pick is hashed and the hash is"
        " committed in a Solana transaction. No pick can change now;"
        " the season is under way.",
        db_path=db_path, now=now, once=True)
    return {"league_id": league_id, "doc_hash": doc_hash,
            "memo_tx_sig": signature, "memo_text": memo_text,
            "locked_at": now}


def verify_draft(league_id, db_path=None):
    """Re-derive the draft hash from stored picks + snapshot and
    compare with the committed document (§6.1, §9.5). Anyone can
    run this check; it trusts nothing but the stored rows and the
    published rules text."""
    league = leagues_mod.get_league(league_id, db_path=db_path)
    if league is None:
        raise DraftError("league not found")
    conn = dbmod.connect(db_path)
    commit = conn.execute(
        "SELECT * FROM memo_commits WHERE league_id=?",
        (league_id,)).fetchone()
    if commit is None:
        return {"league_id": league_id, "locked": False}
    picks = list_picks(league_id, db_path=db_path)
    snap_rows = conn.execute(
        "SELECT raw_hash FROM price_snapshots WHERE league_id=?"
        " AND phase='OPEN' AND round_no=1 LIMIT 1", (league_id,)).fetchone()
    snapshot_hash = snap_rows["raw_hash"] if snap_rows else None
    doc = build_lock_document(league, picks, snapshot_hash,
                              commit["locked_at"], db_path=db_path)
    derived_hash, _ = canonical_hash(doc)
    stored_doc = json.loads(commit["doc_json"])
    return {
        "league_id": league_id,
        "locked": True,
        "committed_hash": commit["doc_hash"],
        "derived_hash": derived_hash,
        "hash_matches": derived_hash == commit["doc_hash"],
        "document_matches": doc == stored_doc,
        "memo_tx_sig": commit["memo_tx_sig"],
        "memo_text": f"FB:v1:{league_id}:{commit['doc_hash']}",
        "explorer_url": solana_client.explorer_tx_url(commit["memo_tx_sig"]),
        "locked_at": commit["locked_at"],
        "document": stored_doc,
    }


def picks_locked(league_id, db_path=None):
    conn = dbmod.connect(db_path)
    return conn.execute(
        "SELECT 1 FROM memo_commits WHERE league_id=?",
        (league_id,)).fetchone() is not None


# --- state for the draft room (§9.3) ---------------------------------------------------

def draft_state(league_id, db_path=None, now=None, sidecar=None,
                cg_client=None):
    """Everything the draft room renders: clock, on-the-clock
    player, board, bags. Runs the clock first (§3.3 step 3) so a
    poll always sees the true state."""
    now = int(time.time()) if now is None else int(now)
    league = leagues_mod.get_league(league_id, db_path=db_path)
    if league is None:
        raise DraftError("league not found")
    actions = []
    if league["state"] == "DRAFTING":
        actions = advance_timeouts(league_id, db_path=db_path, now=now,
                                   sidecar=sidecar, cg_client=cg_client)
        league = leagues_mod.get_league(league_id, db_path=db_path)
    draft = get_draft(league_id, db_path=db_path)
    players = leagues_mod.list_players(league_id, db_path=db_path)
    picks = list_picks(league_id, db_path=db_path)
    by_seat = {p["seat"]: p for p in players}
    turn = None
    seconds_left = None
    if draft and draft["state"] == "RUNNING":
        turn = _current_turn(draft, by_seat)
        seconds_left = max(0, (draft["turn_deadline"] or now) - now)
    captain_seconds_left = None
    if draft and draft["state"] == "CAPTAIN" and draft["captain_deadline"]:
        captain_seconds_left = max(0, draft["captain_deadline"] - now)
    bags = {}
    for player in players:
        bags[player["wallet"]] = bag_positions(league_id, player["wallet"],
                                               db_path=db_path)
    commit = None
    if picks_locked(league_id, db_path=db_path):
        v = verify_draft(league_id, db_path=db_path)
        commit = {"doc_hash": v["committed_hash"],
                  "memo_tx_sig": v["memo_tx_sig"],
                  "explorer_url": v["explorer_url"]}
    return {
        "league_id": league_id,
        "league_state": league["state"],
        "draft": ({"state": draft["state"], "seed": draft["seed"],
                   "order": json.loads(draft["order_json"]),
                   "current_pick": draft["current_pick"]}
                  if draft else None),
        "turn": turn,
        "seconds_left": seconds_left,
        "captain_seconds_left": captain_seconds_left,
        "clock_seconds": pick_clock_seconds(league),
        "picks_per_player": picks_per_player(league),
        "demo_mode": demo_mode(),
        "round_seconds": round_seconds(),
        "players": players,
        "picks": picks,
        "bags": bags,
        "actions": actions,
        "lock": commit,
    }
