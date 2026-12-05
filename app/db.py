"""Fantasy Bags — SQLite access (spec §7.1, §8.1).

Single-file SQLite under data/ (gitignored). This module owns the
schema — the CoinGecko cache + daily call counter (§5.1), the asset
registry (§8.1), catalogue display prices, users (§8.1), and from
Day 3: leagues, league_players, money_ledger and claims (§8.1) —
created with CREATE TABLE IF NOT EXISTS so later days can extend
the same file.

Money is stored as INTEGER smallest units everywhere (lamports for
SOL, 10^-6 for USDC) so pot accounting reconciles exactly, to the
unit, against the chain (§4.5).
"""
import os
import sqlite3
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = REPO_ROOT / "data" / "fantasy.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS cg_cache (
    cache_key TEXT PRIMARY KEY,
    response_json TEXT NOT NULL,
    fetched_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS cg_calls (
    day TEXT PRIMARY KEY,
    count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS assets (
    asset_key TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    cg_id TEXT,
    mint TEXT,
    symbol TEXT,
    name TEXT,
    image_url TEXT,
    liquidity_usd REAL,
    priceable INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS catalog_prices (
    asset_key TEXT PRIMARY KEY,
    price_usd REAL,
    change_24h_pct REAL,
    market_cap_usd REAL,
    fetched_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
    privy_user_id TEXT PRIMARY KEY,
    wallet TEXT,
    display_name TEXT,
    created_at INTEGER NOT NULL
);
-- Day 3 (§8.1): leagues + entries + ledger + claims.
-- leagues.entry_amount / seed_amount are INTEGER smallest units of
-- entry_asset (USDC 6dp, SOL 9dp lamports); entry_asset NONE = free.
CREATE TABLE IF NOT EXISTS leagues (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT 'league',
    creator_wallet TEXT NOT NULL,
    name TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'LOBBY',
    entry_amount INTEGER NOT NULL DEFAULT 0,
    entry_asset TEXT NOT NULL DEFAULT 'NONE',
    seed_amount INTEGER NOT NULL DEFAULT 0,
    max_players INTEGER NOT NULL DEFAULT 8,
    draft_mode TEXT NOT NULL DEFAULT 'live',
    rules_version TEXT NOT NULL DEFAULT '1.0',
    season_group TEXT,
    division TEXT,
    reference_key TEXT NOT NULL,
    invite_code TEXT,
    entry_rate_usd REAL,
    draft_deadline INTEGER,
    lock_time INTEGER,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS league_players (
    league_id TEXT NOT NULL,
    wallet TEXT NOT NULL,
    seat INTEGER,
    paid_tx TEXT,
    joined_at INTEGER NOT NULL,
    PRIMARY KEY (league_id, wallet)
);
-- Append-only money ledger (§4.5, §8.1). Rows are never updated
-- except the state column (PENDING -> SENT -> CONFIRMED).
CREATE TABLE IF NOT EXISTS money_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    league_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    wallet TEXT,
    amount INTEGER NOT NULL,
    asset TEXT NOT NULL,
    tx_sig TEXT,
    state TEXT NOT NULL DEFAULT 'CONFIRMED',
    ref TEXT,
    created_at INTEGER NOT NULL
);
-- Second exactly-once barrier for prize/rake money (§3.5 step 4,
-- §8.1): at most one PAYOUT and one RAKE row per (league, wallet).
-- Scoped to those kinds so legitimate repeat kinds (e.g. a REFUND
-- followed by a fresh ENTRY after a lobby exit) stay possible.
CREATE UNIQUE INDEX IF NOT EXISTS idx_ledger_once
    ON money_ledger (league_id, wallet, kind)
    WHERE kind IN ('PAYOUT', 'RAKE');
-- Directive 7 (§3.5, §8.1): exactly one claim row per prize.
CREATE TABLE IF NOT EXISTS claims (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    league_id TEXT NOT NULL,
    wallet TEXT NOT NULL,
    place INTEGER,
    amount INTEGER NOT NULL,
    asset TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'CLAIMABLE',
    claim_sig TEXT,
    payout_tx_sig TEXT,
    claimable_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    claimed_at INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_claims_once
    ON claims (league_id, wallet);
-- Day 4 (§8.1, §2.3, §6.1): the draft engine's tables.
-- picks: one row per drafted asset. EXCLUSIVE OWNERSHIP (§2.3) is
-- enforced by the partial unique index below: an asset may be
-- ACTIVELY owned by at most one player per league (rows whose
-- active_to_round IS NULL). Two concurrent picks of the same asset
-- cannot both land. Day 7: a transfer (§2.5) closes the outgoing
-- row (active_to_round=2) and inserts a NEW row for the incoming
-- asset (active_from_round=3) — history is never edited (§6.1),
-- and a swapped-out asset, its row closed, can be picked up again
-- inside the same window. After draft lock the memo_commits row
-- write-locks the draft itself (§6.1).
CREATE TABLE IF NOT EXISTS picks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    league_id TEXT NOT NULL,
    wallet TEXT NOT NULL,
    asset_key TEXT NOT NULL,
    pick_order INTEGER NOT NULL,
    drafted_at INTEGER NOT NULL,
    auto_picked INTEGER NOT NULL DEFAULT 0,
    is_captain INTEGER NOT NULL DEFAULT 0,
    active_from_round INTEGER NOT NULL DEFAULT 1,
    active_to_round INTEGER,
    UNIQUE (league_id, pick_order)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_picks_active_asset
    ON picks (league_id, asset_key) WHERE active_to_round IS NULL;
-- drafts: the engine's per-league state machine (RUNNING ->
-- CAPTAIN -> LOCKED; duels skip CAPTAIN). order_json is the seeded,
-- recorded pick order (seat numbers in pick sequence, §2.3);
-- turn_deadline / captain_deadline are epoch seconds.
CREATE TABLE IF NOT EXISTS drafts (
    league_id TEXT PRIMARY KEY,
    state TEXT NOT NULL DEFAULT 'RUNNING',
    seed TEXT NOT NULL,
    order_json TEXT NOT NULL,
    current_pick INTEGER NOT NULL DEFAULT 0,
    turn_deadline INTEGER,
    captain_deadline INTEGER,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
-- memo_commits (§6.1, §8.1): the draft-lock commitment. doc_json is
-- the full canonical document; doc_hash is its SHA-256; the memo
-- text on chain is "FB:v1:<league_id>:<doc_hash>".
CREATE TABLE IF NOT EXISTS memo_commits (
    league_id TEXT PRIMARY KEY,
    doc_hash TEXT NOT NULL,
    doc_json TEXT NOT NULL,
    memo_tx_sig TEXT NOT NULL,
    locked_at INTEGER NOT NULL
);
-- price_snapshots (§5.3, §8.1): one row per asset per snapshot.
-- Day 4 wrote the round-1 OPEN snapshot at draft lock from the
-- catalogue; Day 5's ladder (app/snapshots.py) is the source:
-- cross_check_usd stores the /coins/history figure alongside the
-- ladder price, and dead marks the dead-pick fallback (§5.4).
-- The two columns arrive via _migrate() for pre-Day-5 databases.
CREATE TABLE IF NOT EXISTS price_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    league_id TEXT NOT NULL,
    phase TEXT NOT NULL,
    round_no INTEGER NOT NULL,
    ts INTEGER NOT NULL,
    asset_key TEXT NOT NULL,
    price_usd REAL,
    source_step TEXT,
    raw_hash TEXT,
    disputed INTEGER NOT NULL DEFAULT 0,
    cross_check_usd REAL,
    dead INTEGER NOT NULL DEFAULT 0,
    UNIQUE (league_id, phase, round_no, asset_key)
);
-- Day 5 (§8.1, §2.4): frozen round scores. One row per player per
-- round, written once at round close by the boundary settler and
-- never edited afterwards — the season standings are the sum of
-- these rows. detail_json carries the per-pick price chain.
CREATE TABLE IF NOT EXISTS scores (
    league_id TEXT NOT NULL,
    wallet TEXT NOT NULL,
    round_no INTEGER NOT NULL,
    score_pct REAL NOT NULL,
    detail_json TEXT,
    PRIMARY KEY (league_id, wallet, round_no)
);
-- Day 5 (§8.1, §2.2): the all-in boost. boosts records the round a
-- boost was armed for; boost_used is the one-per-season guard.
CREATE TABLE IF NOT EXISTS boosts (
    league_id TEXT NOT NULL,
    wallet TEXT NOT NULL,
    round_no INTEGER NOT NULL,
    armed_at INTEGER NOT NULL,
    PRIMARY KEY (league_id, wallet, round_no)
);
CREATE TABLE IF NOT EXISTS boost_used (
    league_id TEXT NOT NULL,
    wallet TEXT NOT NULL,
    PRIMARY KEY (league_id, wallet)
);
-- Day 5 (§2.4, §3.4): per-round lifecycle state. OPEN -> CLOSED,
-- with PAUSED_DISPUTE when a close snapshot fails the §5.3
-- cross-check — settlement never proceeds on a disputed price.
CREATE TABLE IF NOT EXISTS round_states (
    league_id TEXT NOT NULL,
    round_no INTEGER NOT NULL,
    state TEXT NOT NULL DEFAULT 'OPEN',
    opened_at INTEGER,
    closed_at INTEGER,
    note TEXT,
    PRIMARY KEY (league_id, round_no)
);
-- Day 5 (§8.2 live tick): provisional standings computed by the
-- tick job from ONE batched price call set across all live
-- leagues; the league home serves these while they are fresh.
CREATE TABLE IF NOT EXISTS live_scores (
    league_id TEXT NOT NULL,
    wallet TEXT NOT NULL,
    round_no INTEGER NOT NULL,
    score_pct REAL NOT NULL,
    bag_value_usd REAL,
    detail_json TEXT,
    computed_at INTEGER NOT NULL,
    PRIMARY KEY (league_id, wallet, round_no)
);
-- trophies (§6.3, §8.1): one trophy per league, minted at
-- settlement (Day 6); the Day-4 gate proves the mint path.
-- Day 8 (prestige pack): division records the division the
-- championship was won in — a champion's trophy is minted PER
-- DIVISION, and the division is part of the trophy's identity.
CREATE TABLE IF NOT EXISTS trophies (
    league_id TEXT PRIMARY KEY,
    winner_wallet TEXT NOT NULL,
    mint_tx_sig TEXT,
    asset_id TEXT,
    standard TEXT,
    division TEXT,
    created_at INTEGER NOT NULL
);
-- Day 8 (§8.1, §9.4): the league feed — trash-talk posts by the
-- league's players (kind='user') and system events written by
-- the game itself at real state transitions (kind='system',
-- event = the transition key: league_created, player_joined,
-- draft_locked, round_closed, season_settled, trophy_minted,
-- claim_paid, claim_expired, swap_made, lead_change,
-- promoted, relegated, duel_settled). System rows are written
-- by app/feed.py at the moment the transition happens — the
-- feed is a log of real events, never back-filled or invented.
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    league_id TEXT NOT NULL,
    wallet TEXT,
    kind TEXT NOT NULL DEFAULT 'user',
    event TEXT,
    body TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_league
    ON messages (league_id, id);
-- Day 7 (§2.5, §8.1): transfer-window swaps. A swap is a
-- first-class post-lock event with its own record — it never
-- edits the locked draft; the picks rows it closes/opens carry
-- the round windows, and Verify composes a bag as draft + swaps.
-- at_snapshot is the boundary timestamp the swap prices from
-- (the round-3 open). was_captain records that the outgoing pick
-- held the captaincy (the incoming asset takes the slot at
-- SINGLE weight — the double weight is lost, §2.5).
CREATE TABLE IF NOT EXISTS swaps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    league_id TEXT NOT NULL,
    wallet TEXT NOT NULL,
    out_pick_id INTEGER NOT NULL,
    out_asset_key TEXT NOT NULL,
    in_pick_id INTEGER,
    in_asset_key TEXT NOT NULL,
    was_captain INTEGER NOT NULL DEFAULT 0,
    at_snapshot INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    UNIQUE (league_id, wallet, out_pick_id)
);
-- Day 7 (§2.7, §3.6): duel bookkeeping. The duel itself is a
-- leagues row with kind='duel' (2 players, 5 picks, 1 round);
-- this table carries what the shared row does not: the chosen
-- duration, the 48-hour accept window, and the settlement
-- outcome (WIN with the winner + margin, or DRAW under the
-- ≤0.01pp near-tie rule). settled_at makes duel settlement
-- idempotent the same way claim/ledger rows make league
-- settlement idempotent.
CREATE TABLE IF NOT EXISTS duel_meta (
    league_id TEXT PRIMARY KEY,
    duration_days INTEGER NOT NULL DEFAULT 7,
    expires_at INTEGER,
    accepted_at INTEGER,
    outcome TEXT,
    winner_wallet TEXT,
    margin_pp REAL,
    settled_at INTEGER
);
-- Day 7 (§2.4): division promotion/relegation records. One row
-- per player moved between divisions of a season group, with
-- the standings basis it was computed from. after_round=4 rows
-- are the season-end moves that set the NEXT season's group
-- assignments; basis='admin manual swap (§8.3)' marks the
-- fallback path. The UNIQUE key makes re-applying a computed
-- move set a no-op.
CREATE TABLE IF NOT EXISTS division_moves (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    season_group TEXT NOT NULL,
    league_id TEXT NOT NULL,
    wallet TEXT NOT NULL,
    from_division TEXT,
    to_division TEXT,
    direction TEXT NOT NULL,
    after_round INTEGER NOT NULL,
    basis TEXT,
    created_at INTEGER NOT NULL,
    UNIQUE (season_group, league_id, wallet, after_round)
);
"""


def _migrate(conn):
    """Column additions for databases created before Day 5 (the
    CREATE TABLE IF NOT EXISTS above only shapes fresh files)."""
    cols = {r["name"] for r in conn.execute(
        "PRAGMA table_info(price_snapshots)").fetchall()}
    if "cross_check_usd" not in cols:
        conn.execute(
            "ALTER TABLE price_snapshots ADD COLUMN cross_check_usd REAL")
    if "dead" not in cols:
        conn.execute(
            "ALTER TABLE price_snapshots ADD COLUMN dead INTEGER"
            " NOT NULL DEFAULT 0")
    # Day 7: leagues.duration_days (duels carry their chosen
    # duration on the shared row; NULL for leagues).
    league_cols = {r["name"] for r in conn.execute(
        "PRAGMA table_info(leagues)").fetchall()}
    if league_cols and "duration_days" not in league_cols:
        conn.execute(
            "ALTER TABLE leagues ADD COLUMN duration_days INTEGER")
    # Day 8: trophies.division (prestige pack — the champion's
    # trophy is minted per division; pre-Day-8 rows keep NULL).
    trophy_cols = {r["name"] for r in conn.execute(
        "PRAGMA table_info(trophies)").fetchall()}
    if trophy_cols and "division" not in trophy_cols:
        conn.execute("ALTER TABLE trophies ADD COLUMN division TEXT")
    # Lane-1 audit fix (record-before-send pot outflows): every
    # outflow ledger row carries a unique reference that is also
    # written on chain as the transfer memo, so a sent-but-unrecorded
    # transfer is discoverable and adoptable instead of duplicated.
    ledger_cols = {r["name"] for r in conn.execute(
        "PRAGMA table_info(money_ledger)").fetchall()}
    if ledger_cols and "ref" not in ledger_cols:
        conn.execute("ALTER TABLE money_ledger ADD COLUMN ref TEXT")
    if ledger_cols:
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_ledger_ref"
            " ON money_ledger (ref) WHERE ref IS NOT NULL")
    # Day 7: pre-Day-7 picks tables carry a blanket
    # UNIQUE(league_id, asset_key) from the CREATE TABLE text.
    # That forbids a swapped-out asset ever being picked up again
    # (§2.5 returns it to the pool), so rebuild the table without
    # it; exclusivity is then carried by the partial index on
    # active rows (idx_picks_active_asset), which the schema
    # creates for fresh files and the rebuild creates here.
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table'"
        " AND name='picks'").fetchone()
    if row and row["sql"] and "UNIQUE (league_id, asset_key)" in row["sql"]:
        conn.executescript("""
            CREATE TABLE picks_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                league_id TEXT NOT NULL,
                wallet TEXT NOT NULL,
                asset_key TEXT NOT NULL,
                pick_order INTEGER NOT NULL,
                drafted_at INTEGER NOT NULL,
                auto_picked INTEGER NOT NULL DEFAULT 0,
                is_captain INTEGER NOT NULL DEFAULT 0,
                active_from_round INTEGER NOT NULL DEFAULT 1,
                active_to_round INTEGER,
                UNIQUE (league_id, pick_order)
            );
            INSERT INTO picks_new(id, league_id, wallet, asset_key,
                pick_order, drafted_at, auto_picked, is_captain,
                active_from_round, active_to_round)
                SELECT id, league_id, wallet, asset_key, pick_order,
                drafted_at, auto_picked, is_captain,
                active_from_round, active_to_round FROM picks;
            DROP TABLE picks;
            ALTER TABLE picks_new RENAME TO picks;
            CREATE UNIQUE INDEX IF NOT EXISTS idx_picks_active_asset
                ON picks (league_id, asset_key)
                WHERE active_to_round IS NULL;
        """)
    conn.commit()


def db_path() -> Path:
    return Path(os.environ.get("FB_DB_PATH", str(DEFAULT_DB_PATH)))


def connect(path=None, check_same_thread=True) -> sqlite3.Connection:
    # check_same_thread stays at sqlite3's default (True) for every
    # caller except the one documented opt-in: the process-wide
    # CoinGecko client (app/cg_client.py) passes False because the
    # ThreadingHTTPServer uses its connection from request threads
    # other than the one that created it — safe there only because
    # the client serializes every use of that connection through
    # its own lock.
    p = Path(path) if path else db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=30,
                           check_same_thread=check_same_thread)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn
