"""Fantasy Bags — prize claims (Directive 7; spec §3.5, §4.2, §8.1).

Winners CLAIM their own prizes — nothing is pushed automatically.
Settlement (Day 6) creates one claim row per prize in state
CLAIMABLE with a 30-day window (config default, FB_CLAIM_WINDOW_DAYS).
The winner signs a canonical claim message off-chain with their
Privy embedded wallet (no transaction, no fee for the signer); the
server verifies the Ed25519 signature against the claim's wallet,
and only the single conditional CLAIMABLE -> CLAIM_REQUESTED
transition may instruct a transfer — so a prize is claimable
exactly once, by construction:

- exactly one claim row per (league, wallet) — unique index;
- the transition is one conditional UPDATE that succeeds only
  from CLAIMABLE, so a double-tap / retry / replayed signature /
  concurrent second request finds the row no longer CLAIMABLE and
  is answered with the existing state, never a second transfer;
- the money_ledger partial unique index on (league, wallet,
  PAYOUT) is a second, independent barrier;
- a bad or abandoned signature leaves the row CLAIMABLE — nothing
  is locked, nothing is lost, the winner just claims again.

Refunds never use this flow (§4.4): they are automatic and are
plain ledger rows written by the refund runner.

Ed25519 verification is implemented in pure Python below (stdlib
has no Ed25519; verification only — we never sign). It is tested
against real signatures produced by @noble/curves (the sidecar's
crypto stack) in tests/test_claims.py.
"""
import hashlib
import os
import time

from . import db as dbmod
from . import feed
from . import ledger as ledger_mod
from . import solana_client

CLAIM_STATES = ("CLAIMABLE", "CLAIM_REQUESTED", "SENDING", "SENT",
                "CONFIRMED", "EXPIRED")

# Lane-1 audit fix: execution first moves CLAIM_REQUESTED -> SENDING
# in the same BEGIN IMMEDIATE transaction that writes the PENDING
# PAYOUT ledger row (record-before-send, ref FB-PAY:<claim_id>).
# A SENDING claim whose payout row is younger than this lease may
# have a live executor mid-send and is left alone; an older one is
# recovered by chain adoption (see _recover_sending).
SENDING_LEASE_SECONDS = 300


class ClaimError(Exception):
    pass


def claim_window_seconds():
    days = int(os.environ.get("FB_CLAIM_WINDOW_DAYS", "30"))
    return days * 24 * 3600


# --- Ed25519 verification (pure Python, verification only) -----------------------

_Q = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _Q - 2, _Q)) % _Q
_I = pow(2, (_Q - 1) // 4, _Q)


def _xrecover(y):
    xx = (y * y - 1) * pow(_D * y * y + 1, _Q - 2, _Q) % _Q
    x = pow(xx, (_Q + 3) // 8, _Q)
    if (x * x - xx) % _Q != 0:
        x = (x * _I) % _Q
    if x % 2 != 0:
        x = _Q - x
    return x


_BY = (4 * pow(5, _Q - 2, _Q)) % _Q
_BX = _xrecover(_BY)
_B = (_BX % _Q, _BY)


def _edwards(P, Q):
    x1, y1 = P
    x2, y2 = Q
    denom = pow(1 + _D * x1 * x2 * y1 * y2, _Q - 2, _Q)
    x3 = (x1 * y2 + x2 * y1) * denom % _Q
    denom2 = pow(1 - _D * x1 * x2 * y1 * y2, _Q - 2, _Q)
    y3 = (y1 * y2 + x1 * x2) * denom2 % _Q
    return x3, y3


def _scalarmult(P, e):
    if e == 0:
        return (0, 1)
    Q = _scalarmult(P, e // 2)
    Q = _edwards(Q, Q)
    if e & 1:
        Q = _edwards(Q, P)
    return Q


def _decode_point(raw):
    if len(raw) != 32:
        raise ClaimError("bad point length")
    y = int.from_bytes(raw, "little") & ((1 << 255) - 1)
    sign = (raw[31] >> 7) & 1
    x = _xrecover(y)
    if (x & 1) != sign:
        x = _Q - x
    return (x, y)


def _encode_point(P):
    x, y = P
    bits = [(y >> i) & 1 for i in range(255)] + [x & 1]
    out = bytearray(32)
    for i, bit in enumerate(bits):
        if bit:
            out[i // 8] |= 1 << (i % 8)
    return bytes(out)


def verify_ed25519(pubkey_b58, message: bytes, signature: bytes) -> bool:
    """Verify an Ed25519 signature (e.g. from a Privy embedded
    wallet's signMessage) against a Solana wallet address."""
    try:
        pubkey = solana_client.b58decode(pubkey_b58)
        if len(pubkey) != 32 or len(signature) != 64:
            return False
        r_bytes, s_bytes = signature[:32], signature[32:]
        s = int.from_bytes(s_bytes, "little")
        if s >= _L:
            return False
        a_point = _decode_point(pubkey)
        r_point = _decode_point(r_bytes)
        h = int.from_bytes(
            hashlib.sha512(r_bytes + pubkey + message).digest(), "little")
        check = _edwards(r_point, _scalarmult(a_point, h))
        return _encode_point(check) == _encode_point(_scalarmult(_B, s))
    except Exception:
        return False


# --- claim records -----------------------------------------------------------------

def canonical_claim_message(claim):
    """The exact text a winner signs (§3.5 step 3). Any change here
    changes what every signature means — treat as versioned."""
    return (
        "Fantasy Bags prize claim\n"
        f"league_id: {claim['league_id']}\n"
        f"claim_id: {claim['id']}\n"
        f"wallet: {claim['wallet']}\n"
        f"amount: {claim['amount']} {claim['asset']}"
    )


def create_claim(league_id, wallet, place, amount_base, asset, db_path=None,
                 now=None):
    """Create the single claim row for one prize (settlement, Day 6,
    calls this). The (league_id, wallet) unique index makes a
    second row for the same prize impossible."""
    now = int(time.time()) if now is None else int(now)
    conn = dbmod.connect(db_path)
    try:
        cur = conn.execute(
            "INSERT INTO claims(league_id, wallet, place, amount, asset,"
            " state, claimable_at, expires_at) VALUES (?,?,?,?,?,?,?,?)",
            (league_id, wallet, place, int(amount_base), asset,
             "CLAIMABLE", now, now + claim_window_seconds()),
        )
        conn.commit()
    except Exception:
        # Roll back on failure — on a settlement re-run the UNIQUE
        # (league_id, wallet) index makes every existing prize raise
        # here, and an un-rolled-back failed INSERT leaves this
        # connection holding the database write lock. The next
        # writer in the process then dies with "database is
        # locked": on 2026-12-05 that was settlement's trophy
        # INSERT on the backfill pass, minting a trophy on chain
        # that was never recorded.
        conn.rollback()
        raise
    return get_claim(cur.lastrowid, db_path=db_path)


def get_claim(claim_id, db_path=None):
    conn = dbmod.connect(db_path)
    row = conn.execute(
        "SELECT * FROM claims WHERE id=?", (claim_id,)).fetchone()
    return dict(row) if row else None


def list_claims(league_id=None, wallet=None, db_path=None):
    conn = dbmod.connect(db_path)
    sql = "SELECT * FROM claims"
    where, args = [], []
    if league_id:
        where.append("league_id=?")
        args.append(league_id)
    if wallet:
        where.append("wallet=?")
        args.append(wallet)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY id"
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def request_claim(claim_id, wallet, signature, verifier=None, db_path=None,
                  now=None):
    """The claim request (§3.5 step 3-4). `signature` is the raw
    64-byte Ed25519 signature over canonical_claim_message; the
    verifier is injectable for tests and defaults to the real
    Ed25519 check against the claim's wallet.

    Returns (claim, transitioned). When the row is no longer
    CLAIMABLE the existing claim is returned with transitioned
    False — "already claimed" is an answer, not an error, and it
    never instructs a second transfer. A wrong wallet or a bad
    signature raises ClaimError and leaves the row CLAIMABLE.
    """
    now = int(time.time()) if now is None else int(now)
    claim = get_claim(claim_id, db_path=db_path)
    if claim is None:
        raise ClaimError("claim not found")
    if claim["wallet"] != wallet:
        raise ClaimError("this prize belongs to a different wallet")
    if claim["state"] != "CLAIMABLE":
        return claim, False
    if now > claim["expires_at"]:
        raise ClaimError("the 30-day claim window has closed")
    verify = verifier or (
        lambda w, msg, sig: verify_ed25519(w, msg, sig))
    message = canonical_claim_message(claim).encode("utf-8")
    if not verify(wallet, message, signature):
        raise ClaimError("signature does not verify for this wallet")
    conn = dbmod.connect(db_path)
    cur = conn.execute(
        "UPDATE claims SET state='CLAIM_REQUESTED', claim_sig=?, claimed_at=?"
        " WHERE id=? AND state='CLAIMABLE'",
        (_sig_text(signature), now, claim_id),
    )
    conn.commit()
    if cur.rowcount != 1:
        # A concurrent request won the transition first.
        return get_claim(claim_id, db_path=db_path), False
    return get_claim(claim_id, db_path=db_path), True


def _sig_text(signature):
    if isinstance(signature, (bytes, bytearray)):
        return solana_client.b58encode(bytes(signature))
    return str(signature)


def mark_sent(claim_id, tx_sig, db_path=None):
    """Claim executor (Day 6): the sidecar transfer was sent. Moves
    CLAIM_REQUESTED (or SENDING, when the record-before-send gate
    already ran) -> SENT and settles the PAYOUT ledger row — one
    public ledger entry per claim (§4.5). When the executor's
    PENDING row already exists it is reused and stamped SENT with
    the signature; a row carrying a DIFFERENT signature raises
    instead of double-paying."""
    claim = get_claim(claim_id, db_path=db_path)
    if claim is None:
        raise ClaimError("claim not found")
    if claim["state"] not in ("CLAIM_REQUESTED", "SENDING"):
        raise ClaimError("claim is not in CLAIM_REQUESTED state")
    ref = ledger_mod.outflow_ref("PAYOUT", claim_id)
    conn = dbmod.connect(db_path)
    conn.execute("BEGIN IMMEDIATE")
    try:
        cur = conn.execute(
            "UPDATE claims SET state='SENT', payout_tx_sig=?"
            " WHERE id=? AND state IN ('CLAIM_REQUESTED', 'SENDING')",
            (tx_sig, claim_id),
        )
        if cur.rowcount != 1:
            conn.rollback()
            raise ClaimError("claim is not in CLAIM_REQUESTED state")
        row, _created = ledger_mod.prepare_outflow_on(
            conn, ref, claim["league_id"], "PAYOUT", claim["wallet"],
            claim["amount"], claim["asset"], int(time.time()))
        if row["tx_sig"] and row["tx_sig"] != tx_sig:
            conn.rollback()
            raise ClaimError(
                "a different payout transfer is already recorded"
                " for this claim")
        conn.execute(
            "UPDATE money_ledger SET state='SENT', tx_sig=? WHERE id=?",
            (tx_sig, row["id"]))
        conn.commit()
    except ClaimError:
        raise
    except Exception:
        conn.rollback()
        raise
    return get_claim(claim_id, db_path=db_path)


def mark_confirmed(claim_id, db_path=None):
    """SENT -> CONFIRMED once the payout tx confirms on chain; the
    PAYOUT ledger row follows to CONFIRMED."""
    conn = dbmod.connect(db_path)
    cur = conn.execute(
        "UPDATE claims SET state='CONFIRMED' WHERE id=? AND state='SENT'",
        (claim_id,),
    )
    if cur.rowcount != 1:
        conn.rollback()
        raise ClaimError("claim is not in SENT state")
    claim = get_claim(claim_id, db_path=db_path)
    conn.execute(
        "UPDATE money_ledger SET state='CONFIRMED' WHERE league_id=?"
        " AND wallet=? AND kind='PAYOUT'",
        (claim["league_id"], claim["wallet"]),
    )
    conn.commit()
    # The feed (§9.4, Day 8): the prize landing is a system event.
    # mark_confirmed is the single CONFIRMED funnel (executor and
    # confirmation sweep alike), and its state guard means this
    # runs exactly once per claim.
    feed.post_system_quiet(
        claim["league_id"], "claim_paid",
        f"{feed.display_name(claim['wallet'], db_path=db_path)}"
        f" claimed their prize of"
        f" {ledger_mod.format_amount(claim['amount'], claim['asset'])}"
        f" {claim['asset']} — paid to their wallet.",
        wallet=claim["wallet"], db_path=db_path, once=True)
    return get_claim(claim_id, db_path=db_path)


# --- claim execution (Day 6, §3.5 step 3) ---------------------------------------

def _default_confirmer(signature):
    """Poll the cluster until the payout tx is confirmed/finalized
    (app.solana_client.wait_for_confirmation — the Day-2 pattern).
    True = confirmed; False = not yet (the claim stays SENT and a
    later sweep finishes it); a transaction that FAILED on chain
    raises ClaimError — that must never be mistaken for success."""
    try:
        solana_client.wait_for_confirmation(signature)
        return True
    except solana_client.RPCError as e:
        if "failed on chain" in str(e):
            raise ClaimError(str(e))
        return False


def _revert_sending(claim_id, db_path=None):
    """Release a SENDING claim back to CLAIM_REQUESTED when the
    send provably never happened (no signature recorded)."""
    conn = dbmod.connect(db_path)
    conn.execute(
        "UPDATE claims SET state='CLAIM_REQUESTED' WHERE id=?"
        " AND state='SENDING'", (claim_id,))
    conn.commit()


def _mirror_payout(claim_id, row, db_path=None):
    """Reflect a PAYOUT ledger row's outcome onto its claim:
    SENDING -> SENT with the row's signature, then CONFIRMED when
    the row is CONFIRMED."""
    if not row or not row["tx_sig"]:
        return get_claim(claim_id, db_path=db_path)
    conn = dbmod.connect(db_path)
    conn.execute(
        "UPDATE claims SET state='SENT', payout_tx_sig=? WHERE id=?"
        " AND state='SENDING'", (row["tx_sig"], claim_id))
    conn.commit()
    if row["state"] == "CONFIRMED":
        return mark_confirmed(claim_id, db_path=db_path)
    return get_claim(claim_id, db_path=db_path)


def _execute_requested(claim, client, confirm, finder, db_path, now):
    """The CLAIM_REQUESTED path: gate + record, then send.

    The conditional CLAIM_REQUESTED -> SENDING update and the
    PENDING PAYOUT row are written in ONE BEGIN IMMEDIATE
    transaction — a concurrent second executor fails the gate and
    returns None before any transfer is instructed (Lane-1 audit
    finding 1). The transfer itself carries memo=FB-PAY:<claim_id>
    so it is discoverable on chain (finding 2).
    """
    claim_id = claim["id"]
    ref = ledger_mod.outflow_ref("PAYOUT", claim_id)
    conn = dbmod.connect(db_path)
    conn.execute("BEGIN IMMEDIATE")
    try:
        cur = conn.execute(
            "UPDATE claims SET state='SENDING' WHERE id=?"
            " AND state='CLAIM_REQUESTED'", (claim_id,))
        if cur.rowcount != 1:
            conn.rollback()
            return None
        row, created = ledger_mod.prepare_outflow_on(
            conn, ref, claim["league_id"], "PAYOUT", claim["wallet"],
            claim["amount"], claim["asset"], now)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    try:
        out = ledger_mod.execute_outflow(
            row["id"], ref, client, confirm, finder=finder,
            scan_first=not created, db_path=db_path)
    except Exception:
        current = ledger_mod.get_outflow_row(row["id"], db_path=db_path)
        if current is not None and current["tx_sig"]:
            _mirror_payout(claim_id, current, db_path=db_path)
        else:
            _revert_sending(claim_id, db_path=db_path)
        raise
    return _mirror_payout(claim_id, out, db_path=db_path)


def _recover_sending(claim, client, confirm, finder, db_path, now):
    """Recover a claim left in SENDING by a crashed/interrupted
    executor. Returns the claim when handled, or None after
    reverting it to CLAIM_REQUESTED for a fresh attempt.

    - Payout row carries a signature: mirror it and run only the
      confirmation leg — never a second transfer.
    - No signature and the row is younger than the lease: another
      executor may be mid-send; leave the claim untouched.
    - No signature and the row is stale: take over via
      execute_outflow with a chain scan first, so a transfer that
      did leave before the crash is ADOPTED, not duplicated.
    """
    claim_id = claim["id"]
    ref = ledger_mod.outflow_ref("PAYOUT", claim_id)
    conn = dbmod.connect(db_path)
    row = conn.execute(
        "SELECT * FROM money_ledger WHERE ref=?", (ref,)).fetchone()
    if row is None:
        row = conn.execute(
            "SELECT * FROM money_ledger WHERE league_id=? AND wallet=?"
            " AND kind='PAYOUT'",
            (claim["league_id"], claim["wallet"])).fetchone()
    if row is None:
        # The gate commits the row with the transition, so this is
        # unreachable by construction; release defensively.
        _revert_sending(claim_id, db_path=db_path)
        return None
    row = dict(row)
    if row["tx_sig"]:
        _mirror_payout(claim_id, row, db_path=db_path)
        out = ledger_mod.execute_outflow(
            row["id"], ref, client, confirm, db_path=db_path)
        if out["state"] == "CONFIRMED":
            return mark_confirmed(claim_id, db_path=db_path)
        return get_claim(claim_id, db_path=db_path)
    if now - int(row["created_at"]) < SENDING_LEASE_SECONDS:
        return claim
    try:
        out = ledger_mod.execute_outflow(
            row["id"], ref, client, confirm, finder=finder,
            scan_first=True, db_path=db_path)
    except Exception:
        current = ledger_mod.get_outflow_row(row["id"], db_path=db_path)
        if current is not None and current["tx_sig"]:
            _mirror_payout(claim_id, current, db_path=db_path)
        else:
            _revert_sending(claim_id, db_path=db_path)
        raise
    return _mirror_payout(claim_id, out, db_path=db_path)


def execute_claim(claim_id, sidecar=None, db_path=None, confirmer=None,
                  finder=None, now=None):
    """The claim executor (§8.2): for a CLAIM_REQUESTED claim,
    instruct the pot sidecar to transfer the exact claim amount to
    the winner's wallet, then mark SENT (PAYOUT ledger row) and
    CONFIRMED once the tx confirms. The network fee is paid from
    the pot wallet's SOL float by the sidecar — the transfer is
    for the full claim amount, never amount-minus-fee (§4.2).

    Exactly once, record-before-send (Lane-1 audit findings 1-2):
    execution moves CLAIM_REQUESTED -> SENDING and writes the
    PENDING PAYOUT row in one BEGIN IMMEDIATE transaction, so a
    concurrent executor never reaches the send; the transfer
    carries the row's ref as its on-chain memo, so a send whose
    response was lost is found by ref on retry and ADOPTED —
    never sent twice. Re-running the executor on a SENT claim
    only polls for confirmation; on a CONFIRMED claim it is a
    no-op. `finder` (ref, to, amount_base, asset) -> signature is
    injectable for tests and defaults to the chain scan.
    """
    now = int(time.time()) if now is None else int(now)
    claim = get_claim(claim_id, db_path=db_path)
    if claim is None:
        raise ClaimError("claim not found")
    if claim["state"] in ("CONFIRMED", "EXPIRED"):
        return claim
    if claim["state"] == "CLAIMABLE":
        raise ClaimError(
            "claim has not been requested — the winner must sign"
            " the claim message first (§3.5)")
    confirm = confirmer or _default_confirmer
    client = sidecar if sidecar is not None \
        else solana_client.SidecarClient()
    if claim["state"] == "SENT":
        if claim.get("payout_tx_sig") and confirm(claim["payout_tx_sig"]):
            claim = mark_confirmed(claim_id, db_path=db_path)
        return claim
    if claim["state"] == "SENDING":
        handled = _recover_sending(claim, client, confirm, finder,
                                   db_path, now)
        if handled is not None:
            return handled
        claim = get_claim(claim_id, db_path=db_path)
    result = _execute_requested(claim, client, confirm, finder,
                                db_path, now)
    if result is None:
        # A concurrent executor won the SENDING gate.
        return get_claim(claim_id, db_path=db_path)
    return result


def confirm_pending_claims(db_path=None, confirmer=None):
    """Sweep: finish SENT claims whose payout tx has since
    confirmed on chain (§8.2 claim executor, confirmation leg).
    Returns the claims this run moved to CONFIRMED."""
    confirm = confirmer or _default_confirmer
    done = []
    for claim in list_claims(db_path=db_path):
        if claim["state"] != "SENT" or not claim.get("payout_tx_sig"):
            continue
        try:
            if confirm(claim["payout_tx_sig"]):
                done.append(mark_confirmed(claim["id"], db_path=db_path))
        except ClaimError:
            continue  # failed tx: surfaced by the health job, not here
    return done


def expire_claims(db_path=None, now=None):
    """Claim-expiry job (§8.2): CLAIMABLE claims past their window
    flip to EXPIRED and an UNCLAIMED disclosure row lands on the
    league's public ledger (§3.5 step 5). The money stays in the
    pot wallet — it is never swept to house revenue (§4.7).
    Returns the list of claims expired by this run."""
    now = int(time.time()) if now is None else int(now)
    conn = dbmod.connect(db_path)
    rows = conn.execute(
        "SELECT * FROM claims WHERE state='CLAIMABLE' AND expires_at<?",
        (now,),
    ).fetchall()
    expired = []
    for row in rows:
        claim = dict(row)
        cur = conn.execute(
            "UPDATE claims SET state='EXPIRED' WHERE id=? AND state='CLAIMABLE'",
            (claim["id"],),
        )
        if cur.rowcount != 1:
            continue
        conn.execute(
            "INSERT INTO money_ledger(league_id, kind, wallet, amount,"
            " asset, tx_sig, state, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (claim["league_id"], "UNCLAIMED", claim["wallet"],
             claim["amount"], claim["asset"], None, "CONFIRMED", now),
        )
        expired.append(claim)
    conn.commit()
    for claim in expired:
        feed.post_system_quiet(
            claim["league_id"], "claim_expired",
            f"{feed.display_name(claim['wallet'], db_path=db_path)}"
            f" did not claim their prize of"
            f" {ledger_mod.format_amount(claim['amount'], claim['asset'])}"
            f" {claim['asset']} inside the 30-day window. It stays in"
            " the pot wallet and is disclosed as UNCLAIMED on the"
            " public ledger.",
            wallet=claim["wallet"], db_path=db_path, now=now)
    return expired
