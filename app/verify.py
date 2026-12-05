"""Fantasy Bags — the Verify re-derivation (spec §6.2, §9.5).

The public promise: anyone can re-derive a settled league's
result from the stored artifacts alone, with no privileged
access and no trust in this server. build_verification() does
exactly that, end to end:

  1. DRAFT LOCK — the canonical document re-hashes to the value
     committed in the Solana memo transaction (§6.1).
  2. SNAPSHOT ARCHIVES — every snapshot's archived raw CoinGecko
     response file hashes (SHA-256) to the raw_hash stored on its
     rows, and the prices inside the archive equal the prices in
     the database rows (a tampered row breaks both this and 3).
  3. ROUND SCORES — every frozen round score is recomputed from
     the two bracketing snapshots + picks + captain/boost through
     the published scoring formula (§2.2) and compared with the
     frozen scores table.
  4. STANDINGS — the recomputed scores sum to the final table and
     group into the §2.8 tie groups.
  5. PRIZES — the pot is re-derived from the ledger's own ENTRY /
     SEED rows and split through §4.3/§2.8; the result must equal
     the RAKE ledger row and every claim record (place + amount).
  6. LEDGER — inflows − outflows = the pot balance; every PAYOUT
     row matches its claim's transaction and amount; every
     UNCLAIMED disclosure matches an EXPIRED claim (§4.5).
  7. TROPHY — a settled league has a trophy row naming the
     recomputed champion (§6.3).

Each check reports green/red independently with a plain-language
detail, so a single tampered record turns exactly the checks it
feeds red.
"""
import hashlib
import json
from pathlib import Path

from . import claims as claims_mod
from . import db as dbmod
from . import draft as draft_mod
from . import leagues as leagues_mod
from . import ledger, lifecycle, scoring, settlement, snapshots


def _check(name, ok, detail):
    return {"name": name, "ok": bool(ok), "detail": detail}


def _duel_expectation(recomputed_totals, pot, rows, problems):
    """The §2.7 expectation for a duel, from recomputed scores:
    returns (rake, {wallet: (place, amount)}) and appends any
    draw-shape problems (missing/extra refunds) to `problems`.
    The claim/rake comparison itself is shared with leagues."""
    from . import duels as duels_mod
    if len(recomputed_totals) != 2:
        problems.append("a duel must recompute to exactly two bags")
        return 0, {}
    (w_a, s_a), (w_b, s_b) = sorted(recomputed_totals.items())
    margin = abs(s_a - s_b)
    if margin <= duels_mod.NEAR_TIE_PP + 1e-9:
        refunds = {r["wallet"]: r["amount"] for r in rows
                   if r["kind"] == "REFUND"
                   and r["state"] in ledger.COUNTED_STATES}
        entries = {r["wallet"]: r["amount"] for r in rows
                   if r["kind"] == "ENTRY"
                   and r["state"] in ledger.COUNTED_STATES}
        if refunds != entries:
            problems.append(
                f"draw refunds {refunds} != stakes {entries}")
        return 0, {}
    winner = w_a if s_a > s_b else w_b
    rake, prize = scoring.duel_prize(pot)
    return rake, {winner: (1, prize)}


def _archive_dir(db_path, league_id):
    base = Path(db_path).parent if db_path \
        else dbmod.DEFAULT_DB_PATH.parent
    return base / "snapshots" / league_id


def build_verification(league_id, db_path=None):
    league = leagues_mod.get_league(league_id, db_path=db_path)
    if league is None:
        raise ValueError("league not found")
    checks = []
    report = {"league_id": league_id, "state": league["state"],
              "checks": checks}

    # 1. Draft lock (§6.1).
    draft_v = draft_mod.verify_draft(league_id, db_path=db_path)
    report["draft"] = draft_v
    if draft_v.get("locked"):
        checks.append(_check(
            "draft_lock",
            draft_v["hash_matches"] and draft_v["document_matches"],
            "draft document re-hashes to the memo-committed SHA-256"
            if draft_v["hash_matches"] and draft_v["document_matches"]
            else "MISMATCH — stored picks do not reproduce the"
                 " committed draft hash"))
    else:
        checks.append(_check("draft_lock", False,
                             "draft has not locked yet"))

    # Price chain + 2. Snapshot archives (§5.3, §6.2).
    conn = dbmod.connect(db_path)
    snap_keys = conn.execute(
        "SELECT DISTINCT phase, round_no, ts, raw_hash FROM"
        " price_snapshots WHERE league_id=? ORDER BY round_no, phase",
        (league_id,)).fetchall()
    chain = []
    archive_ok, archive_detail = True, []
    # Index the league's archive files by content hash: a chained
    # snapshot (round k's CLOSE is round k+1's OPEN, §5.3) is one
    # archived pull under the CLOSE name, so the raw_hash — not
    # the filename — is an archive's identity.
    archive_by_hash = {}
    snap_dir = _archive_dir(db_path, league_id)
    if snap_dir.is_dir():
        for f in sorted(snap_dir.glob("*.json")):
            archive_by_hash[hashlib.sha256(f.read_bytes()).hexdigest()] \
                = f
    for key in snap_keys:
        # Rows are checked against THEIR OWN archive: one (phase,
        # round) can hold several archived pulls — the chained
        # boundary snapshot plus, e.g., a transfer-window price
        # pull for a swapped-in asset (Day 7, §2.5) — told apart
        # by raw_hash, which is an archive's identity (§6.2).
        rows = [r for r in snapshots.snapshot_rows(
            league_id, key["phase"], key["round_no"], db_path=db_path)
            if r["raw_hash"] == key["raw_hash"]]
        entry = {"phase": key["phase"], "round_no": key["round_no"],
                 "ts": key["ts"], "raw_hash": key["raw_hash"],
                 "archive_file":
                     f"{key['ts']}-{key['phase']}-r{key['round_no']}.json",
                 "assets": [{
                     "asset_key": r["asset_key"],
                     "price_usd": r["price_usd"],
                     "source_step": r["source_step"],
                     "cross_check_usd": r["cross_check_usd"],
                     "disputed": bool(r["disputed"]),
                     "dead": bool(r["dead"]),
                 } for r in rows]}
        chain.append(entry)
        path = archive_by_hash.get(key["raw_hash"])
        if path is None:
            archive_ok = False
            archive_detail.append(
                f"round {key['round_no']} {key['phase']}: no archived"
                f" response hashes to the stored raw_hash"
                f" {key['raw_hash'][:12]}…")
            continue
        entry["archive_file"] = path.name
        raw = path.read_bytes()
        try:
            doc = json.loads(raw.decode("utf-8"))
            archived = doc.get("assets") or {}
            for r in rows:
                a = archived.get(r["asset_key"]) or {}
                if a.get("price") == r["price_usd"]:
                    continue
                # The one legitimate divergence: an admin dispute
                # resolution (§8.3) adopts the cross-check figure —
                # recorded on the row's source_step — so the stored
                # price must then equal the ARCHIVE's cross-check
                # value exactly. Anything else is tampering.
                if "admin resolution" in (r["source_step"] or "") \
                        and a.get("cross_check") is not None \
                        and a.get("cross_check") == r["price_usd"]:
                    continue
                archive_ok = False
                archive_detail.append(
                    f"{entry['archive_file']}: {r['asset_key']}"
                    " price differs from the archived response")
                break
        except Exception as e:
            archive_ok = False
            archive_detail.append(f"{entry['archive_file']}: {e}")
    report["price_chain"] = chain
    checks.append(_check(
        "snapshot_archives", archive_ok and bool(chain),
        "every snapshot archive hashes to its stored SHA-256 and"
        " its prices match the database rows"
        if archive_ok and chain else
        "; ".join(archive_detail) or "no snapshots stored"))

    # 3 + 4. Round scores and standings, recomputed (§2.2, §2.8).
    frozen = lifecycle.frozen_rounds(league_id, db_path=db_path)
    recomputed_totals = {}
    scores_ok, scores_detail = True, []
    for rn in sorted(frozen):
        try:
            recomputed = lifecycle.compute_round_scores(
                league_id, rn, db_path=db_path)
        except lifecycle.LifecycleError as e:
            scores_ok = False
            scores_detail.append(f"round {rn}: {e}")
            continue
        for wallet, (score, _d) in recomputed.items():
            recomputed_totals[wallet] = \
                recomputed_totals.get(wallet, 0.0) + score
            frozen_score = frozen[rn].get(wallet, (None, None))[0]
            if frozen_score is None or abs(frozen_score - score) > 1e-9:
                scores_ok = False
                scores_detail.append(
                    f"round {rn}: {wallet} frozen {frozen_score}"
                    f" != recomputed {score}")
    checks.append(_check(
        "round_scores", scores_ok and bool(frozen),
        "every frozen round score recomputes from its two"
        " bracketing snapshots" if scores_ok and frozen else
        "; ".join(scores_detail) or "no frozen rounds"))
    recomputed_groups = scoring.standings_groups(recomputed_totals)
    frozen_groups = lifecycle.final_standings(
        league_id, db_path=db_path)["groups"]
    standings_ok = recomputed_groups == frozen_groups
    checks.append(_check(
        "standings", standings_ok,
        "recomputed totals group into the published final table"
        if standings_ok else
        f"recomputed groups {recomputed_groups} != frozen"
        f" {frozen_groups}"))
    report["standings"] = [
        {"wallet": w, "total_pct": recomputed_totals.get(w)}
        for group in recomputed_groups for w in group]
    report["groups"] = recomputed_groups

    # 5. Prizes from the ledger's own inflows (§4.3, §2.8).
    pot = settlement.league_pot(league, db_path=db_path)
    paid = league["entry_asset"] != "NONE"
    rows = ledger.list_rows(league_id, db_path=db_path)
    claim_rows = claims_mod.list_claims(league_id=league_id,
                                        db_path=db_path)
    prize_problems = []
    if league.get("kind") == "duel":
        # Duels (§2.7): winner takes pot − 10% rake as ONE claim,
        # or — margin ≤ 0.01pp — a draw: no rake, no claims, and
        # a full REFUND row for each stake. Recomputed from the
        # re-derived round-1 scores, never from duel_meta.
        rake, prizes = _duel_expectation(recomputed_totals, pot, rows,
                                         prize_problems)
    else:
        rake, prizes = scoring.prizes_for_standings(
            recomputed_groups, pot, paid=paid)
    rake_rows = [r for r in rows if r["kind"] == "RAKE"]
    if paid and rake > 0:
        if len(rake_rows) != 1 or rake_rows[0]["amount"] != rake:
            prize_problems.append(
                f"RAKE rows {[r['amount'] for r in rake_rows]}"
                f" != recomputed rake {rake}")
    claim_by_wallet = {c["wallet"]: c for c in claim_rows}
    for wallet, (place, amount) in prizes.items():
        c = claim_by_wallet.get(wallet)
        if c is None:
            prize_problems.append(f"no claim record for {wallet}")
        elif c["place"] != place or c["amount"] != amount:
            prize_problems.append(
                f"{wallet}: claim place {c['place']} amount"
                f" {c['amount']} != recomputed place {place}"
                f" amount {amount}")
    for wallet in claim_by_wallet:
        if wallet not in prizes:
            prize_problems.append(f"claim for non-prize wallet {wallet}")
    checks.append(_check(
        "prize_split", not prize_problems,
        f"pot {pot} {league['entry_asset']} splits to rake {rake}"
        " and the recorded claims" if not prize_problems else
        "; ".join(prize_problems)))
    report["pot"] = pot
    report["rake"] = rake
    report["prizes"] = [
        {"wallet": w, "place": p, "amount": a}
        for w, (p, a) in sorted(prizes.items(), key=lambda kv: kv[1][0])]
    report["claims"] = claim_rows

    # 6. Ledger reconciliation (§4.5).
    accounting = ledger.pot_accounting(league_id, db_path=db_path)
    ledger_problems = []
    if accounting["balance"] != accounting["inflows"] \
            - accounting["outflows"]:
        ledger_problems.append("inflows − outflows != pot balance")
    payout_rows = {r["wallet"]: r for r in rows if r["kind"] == "PAYOUT"}
    for c in claim_rows:
        if c["state"] in ("SENT", "CONFIRMED"):
            r = payout_rows.get(c["wallet"])
            if r is None or r["tx_sig"] != c["payout_tx_sig"] \
                    or r["amount"] != c["amount"]:
                ledger_problems.append(
                    f"PAYOUT row for {c['wallet']} does not match"
                    " its claim")
    unclaimed_rows = [r for r in rows if r["kind"] == "UNCLAIMED"]
    expired = [c for c in claim_rows if c["state"] == "EXPIRED"]
    if sorted(r["amount"] for r in unclaimed_rows) \
            != sorted(c["amount"] for c in expired):
        ledger_problems.append(
            "UNCLAIMED disclosures do not match the EXPIRED claims")
    if accounting["unclaimed"] != sum(c["amount"] for c in expired):
        ledger_problems.append(
            "unclaimed-still-in-pot does not equal the expired"
            " prizes")
    checks.append(_check(
        "ledger_reconciliation", not ledger_problems,
        "inflows − outflows = pot balance; payouts and unclaimed"
        " disclosures match the claim records"
        if not ledger_problems else "; ".join(ledger_problems)))
    report["accounting"] = accounting
    report["ledger_rows"] = rows

    # 7. Trophy (§6.3).
    trophy = conn.execute(
        "SELECT * FROM trophies WHERE league_id=?",
        (league_id,)).fetchone()
    report["trophy"] = dict(trophy) if trophy else None
    if league["state"] == "SETTLED" and league.get("kind") != "duel":
        champion = recomputed_groups[0][0] \
            if recomputed_groups and recomputed_groups[0] else None
        checks.append(_check(
            "trophy",
            bool(trophy) and trophy["winner_wallet"] == champion
            and bool(trophy["mint_tx_sig"]),
            f"trophy minted to the champion {champion}"
            if trophy and champion and
            trophy["winner_wallet"] == champion else
            "no trophy row for the champion"))
    report["ok"] = all(c["ok"] for c in checks)
    return report
