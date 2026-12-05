"""Fantasy Bags — the public money ledger (spec §4.5, §8.1).

Append-only: every money movement touching a league's pot share is
a row — SEED, ENTRY, RAKE, PAYOUT, REFUND — plus UNCLAIMED
disclosure rows (no transfer, tx_sig NULL, written when a prize's
claim window expires, §3.5 step 5). Rows are never deleted and
never edited except the state column (PENDING -> SENT ->
CONFIRMED).

All amounts are INTEGER smallest units (USDC 10^-6, SOL lamports),
so a league's pot balance derived from its rows reconciles exactly
against the chain (§4.5). This module also owns the human<->base
unit conversion helpers so no other module does money arithmetic
in floats.
"""
import time
from decimal import Decimal, InvalidOperation

from . import db as dbmod

ASSET_DECIMALS = {"USDC": 6, "SOL": 9, "NONE": 0}
INFLOW_KINDS = ("SEED", "ENTRY")
OUTFLOW_KINDS = ("RAKE", "PAYOUT", "REFUND")
COUNTED_STATES = ("SENT", "CONFIRMED")  # PENDING rows never count


class LedgerError(Exception):
    pass


def to_base(amount_human, asset):
    """Human amount (str/int/float/Decimal) -> integer smallest units.

    Rejects amounts with more precision than the asset supports —
    money is never silently rounded.
    """
    if asset not in ASSET_DECIMALS:
        raise LedgerError(f"unknown asset: {asset!r}")
    try:
        dec = Decimal(str(amount_human))
    except InvalidOperation:
        raise LedgerError(f"bad amount: {amount_human!r}")
    scaled = dec * (10 ** ASSET_DECIMALS[asset])
    if scaled != scaled.to_integral_value():
        raise LedgerError(
            f"amount {amount_human!r} has more precision than {asset} allows"
        )
    return int(scaled)


def to_human(amount_base, asset):
    """Integer smallest units -> Decimal human amount."""
    if asset not in ASSET_DECIMALS:
        raise LedgerError(f"unknown asset: {asset!r}")
    return Decimal(int(amount_base)) / (10 ** ASSET_DECIMALS[asset])


def format_amount(amount_base, asset):
    """Human display string, e.g. 10000000 USDC-base -> '10' / '10.5'."""
    human = to_human(amount_base, asset)
    text = format(human, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def append_row(league_id, kind, wallet, amount_base, asset, tx_sig=None,
               state="CONFIRMED", db_path=None, now=None):
    """Append one ledger row. Returns the row id.

    The partial unique index on (league_id, wallet, kind) for
    PAYOUT/RAKE (§8.1) makes a second prize/rake row for the same
    wallet raise sqlite3.IntegrityError — the second exactly-once
    barrier behind the claims state machine (§3.5 step 4).
    """
    conn = dbmod.connect(db_path)
    cur = conn.execute(
        "INSERT INTO money_ledger(league_id, kind, wallet, amount, asset,"
        " tx_sig, state, created_at) VALUES (?,?,?,?,?,?,?,?)",
        (league_id, kind, wallet, int(amount_base), asset, tx_sig, state,
         int(time.time()) if now is None else int(now)),
    )
    conn.commit()
    return cur.lastrowid


def list_rows(league_id, db_path=None):
    """All rows for a league, in time order (§4.5 Ledger view)."""
    conn = dbmod.connect(db_path)
    rows = conn.execute(
        "SELECT id, league_id, kind, wallet, amount, asset, tx_sig, state,"
        " created_at FROM money_ledger WHERE league_id=? ORDER BY id",
        (league_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def pot_accounting(league_id, db_path=None):
    """Derive a league's pot position from its own ledger rows.

    Returns dict with inflows, outflows, unclaimed (expired prizes
    still sitting in the pot, §3.5 step 5) and balance, all in
    smallest units of the league's asset. Reconciliation (§4.5):
    balance == inflows - outflows, and `unclaimed` is the part of
    that balance which is expired-prize money still in the pot.
    """
    rows = list_rows(league_id, db_path=db_path)
    inflows = sum(r["amount"] for r in rows
                  if r["kind"] in INFLOW_KINDS and r["state"] in COUNTED_STATES)
    outflows = sum(r["amount"] for r in rows
                   if r["kind"] in OUTFLOW_KINDS and r["state"] in COUNTED_STATES)
    unclaimed = sum(r["amount"] for r in rows if r["kind"] == "UNCLAIMED")
    return {
        "inflows": inflows,
        "outflows": outflows,
        "unclaimed": unclaimed,
        "balance": inflows - outflows,
        "rows": len(rows),
    }
