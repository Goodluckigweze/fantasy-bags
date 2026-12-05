"""Fantasy Bags — the public money ledger (spec §4.5, §8.1).

Append-only: every money movement touching a league's pot share is
a row — SEED, ENTRY, STRANDED, RAKE, PAYOUT, REFUND — plus UNCLAIMED
disclosure rows (no transfer, tx_sig NULL, written when a prize's
claim window expires, §3.5 step 5). STRANDED rows record verified
entry payments that could not be seated (duplicate payer, league
full/closed); the money is in the pot and is returned by the refund
runner. Rows are never deleted and never edited except the state
column (PENDING -> SENT -> CONFIRMED).

Pot OUTFLOWS are record-before-send (Lane-1 audit fix): the ledger
row is written FIRST, in PENDING state, carrying a unique `ref`
(FB-PAY:/FB-RAKE:/FB-REF:) that the sidecar also writes on chain as
the transfer memo. A crash between send and record therefore loses
nothing — on retry the executor searches the chain for the ref and
ADOPTS the transfer that already happened instead of sending again.

All amounts are INTEGER smallest units (USDC 10^-6, SOL lamports),
so a league's pot balance derived from its rows reconciles exactly
against the chain (§4.5). This module also owns the human<->base
unit conversion helpers so no other module does money arithmetic
in floats.
"""
import contextlib
import fcntl
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import db as dbmod

ASSET_DECIMALS = {"USDC": 6, "SOL": 9, "NONE": 0}
INFLOW_KINDS = ("SEED", "ENTRY", "STRANDED")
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
               state="CONFIRMED", db_path=None, now=None, ref=None):
    """Append one ledger row. Returns the row id.

    The partial unique index on (league_id, wallet, kind) for
    PAYOUT/RAKE (§8.1) makes a second prize/rake row for the same
    wallet raise sqlite3.IntegrityError — the second exactly-once
    barrier behind the claims state machine (§3.5 step 4).
    """
    conn = dbmod.connect(db_path)
    cur = conn.execute(
        "INSERT INTO money_ledger(league_id, kind, wallet, amount, asset,"
        " tx_sig, state, ref, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (league_id, kind, wallet, int(amount_base), asset, tx_sig, state,
         ref, int(time.time()) if now is None else int(now)),
    )
    conn.commit()
    return cur.lastrowid


def list_rows(league_id, db_path=None):
    """All rows for a league, in time order (§4.5 Ledger view)."""
    conn = dbmod.connect(db_path)
    rows = conn.execute(
        "SELECT id, league_id, kind, wallet, amount, asset, tx_sig, state,"
        " ref, created_at FROM money_ledger WHERE league_id=? ORDER BY id",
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
    refunded_refs = {r["ref"] for r in rows
                     if r["kind"] == "REFUND"
                     and r["state"] in COUNTED_STATES and r["ref"]}
    stranded = sum(r["amount"] for r in rows
                   if r["kind"] == "STRANDED"
                   and r["state"] in COUNTED_STATES
                   and outflow_ref("REFUND", r["id"]) not in refunded_refs)
    return {
        "inflows": inflows,
        "outflows": outflows,
        "unclaimed": unclaimed,
        "stranded": stranded,
        "balance": inflows - outflows,
        "rows": len(rows),
    }


# ---------------------------------------------------------------------------
# Record-before-send pot outflows (Lane-1 audit findings 1-3).
#
# Every pot outflow (prize PAYOUT, RAKE, REFUND incl. duel draw
# refunds) goes through prepare_outflow + execute_outflow:
#
#   1. prepare_outflow writes the ledger row in PENDING state with a
#      unique ref, inside a BEGIN IMMEDIATE transaction — a second
#      concurrent executor finds the same row (or loses the state
#      guard race) and never reaches the send.
#   2. execute_outflow sends through the sidecar with memo=ref, so
#      the transfer is discoverable on chain by its reference.
#   3. If a previous attempt may have sent (the row pre-existed, or
#      the send call raised after the transfer left), execute_outflow
#      first searches the chain for the ref and ADOPTS the existing
#      transfer instead of sending a second one.
# ---------------------------------------------------------------------------

_REF_PREFIX = {"PAYOUT": "FB-PAY", "RAKE": "FB-RAKE", "REFUND": "FB-REF"}


def outflow_ref(kind, key):
    """The deterministic on-chain reference for an outflow.

    PAYOUT is keyed by claim id, RAKE by league id, REFUND by the
    id of the inflow ledger row (ENTRY/STRANDED) being returned.
    """
    return f"{_REF_PREFIX[kind]}:{key}"


@contextlib.contextmanager
def league_lock(league_id, db_path=None):
    """Serialize money-moving sections per league across processes.

    The jobs runner and the API server are separate processes; the
    ledger's BEGIN IMMEDIATE guards single statements, this flock
    guards a whole prepare+send sequence for one league.
    """
    base = Path(db_path) if db_path else dbmod.db_path()
    lock_dir = base.parent / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    safe = "".join(c if c.isalnum() or c in "-_" else "_"
                   for c in str(league_id))
    with open(lock_dir / f"{safe}.lock", "a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _row_dict(row):
    return dict(row) if row is not None else None


def prepare_outflow_on(conn, ref, league_id, kind, wallet, amount_base,
                       asset, now):
    """Insert-or-reuse the PENDING outflow row on an open connection.

    The caller owns the transaction (BEGIN IMMEDIATE) so the insert
    can share it with a state-transition guard (e.g. the claim's
    CLAIM_REQUESTED -> SENDING update). Returns (row, created).
    Rows written before refs existed (ref NULL) are found by the
    (league, wallet, kind) barrier and backfilled with the ref.
    """
    row = conn.execute(
        "SELECT * FROM money_ledger WHERE ref=?", (ref,)).fetchone()
    if row is None and kind in ("PAYOUT", "RAKE"):
        row = conn.execute(
            "SELECT * FROM money_ledger WHERE league_id=? AND wallet=?"
            " AND kind=?", (league_id, wallet, kind)).fetchone()
        if row is not None and row["ref"] is None:
            conn.execute(
                "UPDATE money_ledger SET ref=? WHERE id=?",
                (ref, row["id"]))
            row = conn.execute(
                "SELECT * FROM money_ledger WHERE id=?",
                (row["id"],)).fetchone()
    if row is not None:
        return _row_dict(row), False
    cur = conn.execute(
        "INSERT INTO money_ledger(league_id, kind, wallet, amount, asset,"
        " tx_sig, state, ref, created_at) VALUES (?,?,?,?,?,NULL,"
        " 'PENDING',?,?)",
        (league_id, kind, wallet, int(amount_base), asset, ref,
         int(now)))
    row = conn.execute(
        "SELECT * FROM money_ledger WHERE id=?",
        (cur.lastrowid,)).fetchone()
    return _row_dict(row), True


def prepare_outflow(ref, league_id, kind, wallet, amount_base, asset,
                    db_path=None, now=None):
    """prepare_outflow_on in its own BEGIN IMMEDIATE transaction."""
    now = int(time.time()) if now is None else int(now)
    conn = dbmod.connect(db_path)
    conn.execute("BEGIN IMMEDIATE")
    try:
        row, created = prepare_outflow_on(
            conn, ref, league_id, kind, wallet, amount_base, asset, now)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return row, created


def get_outflow_row(row_id, db_path=None):
    conn = dbmod.connect(db_path)
    return _row_dict(conn.execute(
        "SELECT * FROM money_ledger WHERE id=?", (row_id,)).fetchone())


def _set_outflow_state(row_id, state, tx_sig=None, db_path=None):
    conn = dbmod.connect(db_path)
    if tx_sig is None:
        conn.execute("UPDATE money_ledger SET state=? WHERE id=?",
                     (state, row_id))
    else:
        conn.execute(
            "UPDATE money_ledger SET state=?, tx_sig=? WHERE id=?",
            (state, tx_sig, row_id))
    conn.commit()


def execute_outflow(row_id, ref, client, confirm, finder=None,
                    scan_first=False, db_path=None):
    """Send (or adopt) the transfer for a prepared outflow row.

    - Row already carries a tx_sig: only the confirmation leg runs.
    - scan_first (the row pre-existed this call, so a previous
      attempt may have sent): search the chain for `ref` and adopt
      the transfer if it exists; send only when it does not.
    - The send itself fails: when a `finder` was injected, try one
      adoption scan before giving up — the transfer may have left
      before the error surfaced. The row stays PENDING and the
      error propagates; nothing is ever sent twice for one ref.
    Returns the final row dict.
    """
    row = get_outflow_row(row_id, db_path=db_path)
    if row is None:
        raise LedgerError(f"outflow row {row_id} does not exist")

    def _adopt(sig):
        _set_outflow_state(row_id, "SENT", tx_sig=sig, db_path=db_path)
        if confirm(sig):
            _set_outflow_state(row_id, "CONFIRMED", db_path=db_path)
        return get_outflow_row(row_id, db_path=db_path)

    if row["tx_sig"]:
        if row["state"] == "SENT" and confirm(row["tx_sig"]):
            _set_outflow_state(row_id, "CONFIRMED", db_path=db_path)
        return get_outflow_row(row_id, db_path=db_path)

    find = finder
    if scan_first and find is None:
        from . import solana_client
        find = solana_client.find_outflow_transfer
    if scan_first and find is not None:
        sig = find(ref, row["wallet"], row["amount"], row["asset"])
        if sig:
            return _adopt(sig)
    try:
        result = client.transfer(
            row["wallet"], format_amount(row["amount"], row["asset"]),
            row["asset"], kind=row["kind"], memo=ref)
    except Exception:
        if finder is not None:
            sig = finder(ref, row["wallet"], row["amount"],
                         row["asset"])
            if sig:
                return _adopt(sig)
        raise
    sig = result.get("signature") if isinstance(result, dict) else None
    if not sig:
        raise LedgerError(f"sidecar transfer failed: {result!r}")
    return _adopt(sig)
