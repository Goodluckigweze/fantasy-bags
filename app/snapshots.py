"""Fantasy Bags — the snapshot ladder (spec §5.3, §5.4).

A snapshot is the set of prices that settle a league at one
timestamp T: one price per drafted asset, pulled through the
ladder, stored immutably in `price_snapshots`, with the RAW API
responses archived as one JSON file per snapshot under
data/snapshots/<league_id>/ (gitignored) and the archive's SHA-256
recorded on every row (§6.2 — anyone can re-derive a settled
number from the archived responses).

The ladder for a `cg:`/`rwa` asset at T (§5.3):
  1. the last point at or before T from
     /coins/{id}/market_chart/range over [T-3600, T];
  2. the /coins/history daily figure for T's UTC date — also
     fetched and stored alongside as the CROSS-CHECK whenever
     step 1 lands: if the two disagree by > 2%, the asset is
     flagged DISPUTED and the league's settlement path pauses
     (the boundary settler records the pause; an admin resolves
     it, §8.3) — a disputed price never auto-settles;
  3. the asset's most recent prior snapshot price in this league
     — the dead-pick rule (§5.4): the pick settles at its last
     available price, flagged DEAD in the record.

For a `sol:` asset the primary is the close of the top pool's
daily OHLCV candle ending at or before T (top pool = highest
reserve from /onchain .../tokens/{mint}/pools); there is no
/coins/history cross-check for pool-only tokens, so steps 2-3
collapse to the prior-snapshot fallback.

Round chaining (§2.4/§5.3): round k's CLOSE snapshot IS round
k+1's OPEN snapshot — take_snapshot(also_open_round=k+1) writes
the same pull under both phases, same prices, same archive hash.
"""
import hashlib
import json
import time
from pathlib import Path

from . import db as dbmod
from .cg_client import CGError

DISPUTE_THRESHOLD = 0.02  # §5.3 — >2% cross-check gap pauses settlement
DAY_SECONDS = 24 * 3600


class SnapshotError(Exception):
    pass


# --- ladder internals -----------------------------------------------------

def _last_point_at_or_before(points, ts):
    """Last [ms, price] point with ms/1000 <= ts, or None."""
    best = None
    for ms, price in points or []:
        t = ms / 1000.0
        if t <= ts and (best is None or t >= best[0]):
            best = (t, price)
    return best[1] if best else None


def _history_price(resp):
    try:
        return float(resp["market_data"]["current_price"]["usd"])
    except (TypeError, KeyError, ValueError):
        return None


def _cg_price_at(client, cg_id, ts):
    """Ladder steps 1-2 for a listed asset. Returns
    (price, source_step, cross_check, disputed, raw)."""
    raw = {"primary": None, "cross_check": None}
    primary = None
    try:
        resp = client.market_chart_range(cg_id, ts - 3600, ts)
        raw["primary"] = resp
        primary = _last_point_at_or_before((resp or {}).get("prices"), ts)
    except CGError:
        primary = None
    cross = None
    date_str = time.strftime("%d-%m-%Y", time.gmtime(ts))
    try:
        resp = client.coin_history(cg_id, date_str)
        raw["cross_check"] = resp
        cross = _history_price(resp)
    except CGError:
        cross = None
    if primary is not None:
        disputed = bool(
            cross is not None and cross > 0
            and abs(primary - cross) / cross > DISPUTE_THRESHOLD)
        return primary, "ladder-1 market_chart/range", cross, disputed, raw
    if cross is not None:
        return cross, "ladder-2 coins/history", cross, False, raw
    return None, None, cross, False, raw


def _sol_price_at(client, mint, ts):
    """Primary for a pool-only token: close of the top pool's daily
    candle ending at or before ts (§5.3). Returns (price,
    source_step, raw)."""
    raw = {"primary": None, "pools": None}
    pools_resp = client.onchain_token_pools(mint)
    raw["pools"] = pools_resp
    pools = (pools_resp or {}).get("data") or []
    if not pools:
        return None, None, raw
    def _reserve(pool):
        try:
            return float((pool.get("attributes") or {})
                         .get("reserve_in_usd") or 0)
        except (TypeError, ValueError):
            return 0.0
    top = max(pools, key=_reserve)
    pool_id = (top.get("id") or "").replace("solana_", "")
    if not pool_id:
        return None, None, raw
    resp = client.onchain_pool_ohlcv_day(pool_id, before_ts=ts + DAY_SECONDS)
    raw["primary"] = resp
    candles = (((resp or {}).get("data") or {}).get("attributes")
               or {}).get("ohlcv_list") or []
    ended = [c for c in candles if c[0] + DAY_SECONDS <= ts]
    live = [c for c in candles if c[0] <= ts]
    chosen = ended[-1] if ended else (live[-1] if live else None)
    if chosen is None:
        return None, None, raw
    return float(chosen[4]), "ladder-1 onchain pool ohlcv/day", raw


def _prior_price(conn, league_id, asset_key):
    """Ladder step 3 / dead-pick (§5.4): the asset's most recent
    prior snapshot price in this league, or None."""
    row = conn.execute(
        "SELECT price_usd, ts FROM price_snapshots WHERE league_id=?"
        " AND asset_key=? AND price_usd IS NOT NULL"
        " ORDER BY ts DESC, id DESC LIMIT 1",
        (league_id, asset_key)).fetchone()
    if row is None:
        return None, None
    return row["price_usd"], row["ts"]


def price_asset_at(client, conn, league_id, asset, ts):
    """Run the ladder for one asset. Returns a record dict:
    {asset_key, price, source_step, cross_check, disputed, dead,
    raw}. price is None only when the asset has never been priced
    in this league and the ladder found nothing — the caller
    decides what that means (at draft lock it is fatal; at a round
    close the pick is frozen at no price and scores 0, flagged)."""
    key = asset["asset_key"]
    raw = {}
    cross = None
    disputed = False
    try:
        if asset["kind"] in ("cg", "rwa"):
            price, step, cross, disputed, raw = _cg_price_at(
                client, asset["cg_id"], ts)
        elif asset["kind"] == "sol":
            price, step, raw = _sol_price_at(client, asset["mint"], ts)
        else:
            price, step = None, None
    except CGError:
        price, step = None, None
    dead = False
    if price is None:
        prior, prior_ts = _prior_price(conn, league_id, key)
        if prior is not None:
            price = prior
            step = (f"ladder-3 dead-pick: last available price"
                    f" (snapshot ts {prior_ts})")
            dead = True
    return {"asset_key": key, "price": price, "source_step": step,
            "cross_check": cross, "disputed": disputed, "dead": dead,
            "raw": raw}


# --- snapshot capture -----------------------------------------------------

def drafted_assets(league_id, db_path=None):
    """Distinct assets drafted in a league, with registry rows."""
    conn = dbmod.connect(db_path)
    rows = conn.execute(
        "SELECT DISTINCT a.* FROM picks p JOIN assets a"
        " ON a.asset_key = p.asset_key WHERE p.league_id=?"
        " ORDER BY a.asset_key", (league_id,)).fetchall()
    return [dict(r) for r in rows]


def snapshot_rows(league_id, phase, round_no, db_path=None):
    conn = dbmod.connect(db_path)
    rows = conn.execute(
        "SELECT * FROM price_snapshots WHERE league_id=? AND phase=?"
        " AND round_no=? ORDER BY asset_key",
        (league_id, phase, round_no)).fetchall()
    return [dict(r) for r in rows]


def _archive(db_path, league_id, phase, round_no, ts, records):
    doc = {
        "league_id": league_id, "phase": phase, "round": round_no,
        "ts": ts,
        "assets": {
            r["asset_key"]: {
                "price": r["price"], "source_step": r["source_step"],
                "cross_check": r["cross_check"],
                "disputed": r["disputed"], "dead": r["dead"],
                "raw": r["raw"],
            } for r in records
        },
    }
    raw = json.dumps(doc, sort_keys=True).encode("utf-8")
    raw_hash = hashlib.sha256(raw).hexdigest()
    base = Path(db_path).parent if db_path else dbmod.DEFAULT_DB_PATH.parent
    archive_dir = base / "snapshots" / league_id
    archive_dir.mkdir(parents=True, exist_ok=True)
    path = archive_dir / f"{ts}-{phase}-r{round_no}.json"
    if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() \
            != raw_hash:
        # A second, distinct pull exists for the same (ts, phase,
        # round) — e.g. a transfer-window boundary price for one
        # swapped-in asset (Day 7, §2.5), or a dispute re-pull of a
        # subset (§8.3). Archives are identified by content hash
        # (§6.2), never by name, so the later pull takes a
        # hash-suffixed name instead of overwriting the first.
        path = archive_dir / f"{ts}-{phase}-r{round_no}-{raw_hash[:8]}.json"
    path.write_bytes(raw)
    return raw_hash, str(path)


def take_snapshot(client, league_id, phase, round_no, ts, db_path=None,
                  asset_keys=None, also_open_round=None):
    """Pull one snapshot through the ladder and store it (§5.3).

    also_open_round: round chaining — the same pull is also
    written as that round's OPEN snapshot (same prices, same
    archive, same hash). Returns a summary dict with per-asset
    prices and the disputed/dead asset lists.
    """
    ts = int(ts)
    assets = drafted_assets(league_id, db_path=db_path)
    if asset_keys is not None:
        wanted = set(asset_keys)
        assets = [a for a in assets if a["asset_key"] in wanted]
    if not assets:
        raise SnapshotError(f"league {league_id} has no drafted assets")
    conn = dbmod.connect(db_path)
    records = [price_asset_at(client, conn, league_id, a, ts)
               for a in assets]
    raw_hash, archive_path = _archive(db_path, league_id, phase,
                                      round_no, ts, records)
    phases = [(phase, round_no)]
    if also_open_round is not None:
        phases.append(("OPEN", also_open_round))
    for ph, rn in phases:
        for r in records:
            conn.execute(
                "INSERT OR REPLACE INTO price_snapshots(league_id, phase,"
                " round_no, ts, asset_key, price_usd, source_step,"
                " raw_hash, disputed, cross_check_usd, dead)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (league_id, ph, rn, ts, r["asset_key"], r["price"],
                 r["source_step"], raw_hash, 1 if r["disputed"] else 0,
                 r["cross_check"], 1 if r["dead"] else 0))
    conn.commit()
    return {
        "league_id": league_id, "phase": phase, "round_no": round_no,
        "ts": ts,
        "prices": {r["asset_key"]: r["price"] for r in records},
        "disputed": [r["asset_key"] for r in records if r["disputed"]],
        "dead": [r["asset_key"] for r in records if r["dead"]],
        "unpriced": [r["asset_key"] for r in records
                     if r["price"] is None],
        "raw_hash": raw_hash, "archive_path": archive_path,
    }
