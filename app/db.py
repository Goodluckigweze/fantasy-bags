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
-- picks: one row per drafted asset. The UNIQUE(league_id, asset_key)
-- index is the transactional backbone of EXCLUSIVE OWNERSHIP (§2.3):
-- two concurrent picks of the same asset cannot both land. After
-- draft lock the data layer write-locks this table (§6.1) — the
-- memo_commits row is the lock; transfers (Day 7) insert NEW rows
-- with active_from_round=3 instead of editing history.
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
    UNIQUE (league_id, asset_key),
    UNIQUE (league_id, pick_order)
);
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
-- Day 4 writes the round-1 OPEN snapshot at draft lock from the
-- catalogue; Day 5 replaces the source with the settlement ladder.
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
    UNIQUE (league_id, phase, round_no, asset_key)
);
-- trophies (§6.3, §8.1): one trophy per league, minted at
-- settlement (Day 6); the Day-4 gate proves the mint path.
CREATE TABLE IF NOT EXISTS trophies (
    league_id TEXT PRIMARY KEY,
    winner_wallet TEXT NOT NULL,
    mint_tx_sig TEXT,
    asset_id TEXT,
    standard TEXT,
    created_at INTEGER NOT NULL
);
"""


def db_path() -> Path:
    return Path(os.environ.get("FB_DB_PATH", str(DEFAULT_DB_PATH)))


def connect(path=None) -> sqlite3.Connection:
    p = Path(path) if path else db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    return conn
