"""Fantasy Bags — season settlement + refunds (spec §3.5, §3.7,
§4.3, §4.4, §6.3, §8.2).

Settlement runs when a league's final round has closed and the
league sits in SETTLING (app/lifecycle.py freezes the standings
and makes that transition; a final round PAUSED on a disputed
price never reaches SETTLING, and this module double-checks the
gate — settlement never proceeds on a disputed price, §5.3).

Order of operations (§3.5):
  1. final standings from the frozen scores (§2.8 tie groups);
  2. prizes via scoring.prizes_for_standings();
  3. the RAKE transfer to the house wallet executes via the
     sidecar — it is house revenue, not a prize, so it is NOT
     claimed (Directive 7) — one RAKE ledger row with its tx;
  4. one claim record per prize via claims.create_claim —
     NO prize money moves at settlement; winners claim (§3.5);
  5. the champion's trophy mints (§6.3);
  6. league state -> SETTLED.

Idempotent: every step first checks whether its artifact already
exists (RAKE row, claim rows, trophy row), so re-running
settlement on a SETTLING or SETTLED league fills only what is
missing and never moves money twice. The ledger's partial unique
index on (league, wallet, RAKE|PAYOUT) is the second barrier.

Refunds (§4.4) are the mirror image: automatic, full-amount,
rake-free, executed by the refund runner for CANCELLED leagues —
they return the player's own money and never use the claim flow.
Each refund is keyed to the wallet's single ENTRY row, so a
second runner pass finds the REFUND row and sends nothing.

Lane-1 audit fixes: every outflow here (rake, refunds) is
record-before-send via app.ledger.prepare_outflow/execute_outflow
— the ledger row exists in PENDING state with its on-chain ref
BEFORE the sidecar is instructed, the per-league lock serializes
the money sections, and a transfer whose response was lost is
adopted from the chain by ref instead of being sent twice.
Verified payments that could not be seated are STRANDED rows;
they are never prize money and the refund runner returns them.
"""
import time

from . import claims as claims_mod
from . import db as dbmod
from . import feed
from . import leagues as leagues_mod
from . import ledger, lifecycle, scoring, solana_client


class SettlementError(Exception):
    pass


def _default_confirmer(signature):
    """Poll getSignatureStatuses until confirmed/finalized (the
    Day-2 pattern). True = confirmed; False = not yet (the row
    stays SENT and a later pass finishes it); a failed transaction
    raises SettlementError."""
    try:
        solana_client.wait_for_confirmation(signature)
        return True
    except solana_client.RPCError as e:
        if "failed on chain" in str(e):
            raise SettlementError(str(e))
        return False


def league_pot(league, db_path=None):
    """The pot settlement splits, in smallest units: SEED + ENTRY
    rows in a counted state (§4.5). STRANDED rows are excluded —
    that money sits in the pot wallet but was never seated, so it
    is not prize money; the refund runner returns it to its payer.
    A free league whose seed was recorded only on the league row
    falls back to seed_amount."""
    rows = ledger.list_rows(league["id"], db_path=db_path)
    pot = sum(r["amount"] for r in rows
              if r["kind"] in ("SEED", "ENTRY")
              and r["state"] in ledger.COUNTED_STATES)
    if pot == 0 and league.get("seed_amount"):
        pot = int(league["seed_amount"])
    return pot


# --- settlement -------------------------------------------------------------

def settle_league(league_id, sidecar=None, db_path=None, now=None,
                  confirmer=None, finder=None):
    """Settle one league (§3.5). Works on SETTLING leagues; on a
    SETTLED league it fills any missing piece (e.g. a trophy mint
    that failed on the first pass) and otherwise changes nothing.
    """
    now = int(time.time()) if now is None else int(now)
    league = leagues_mod.get_league(league_id, db_path=db_path)
    if league is None:
        raise SettlementError("league not found")
    if league.get("kind") == "duel":
        raise SettlementError(
            "duels settle through app.duels.settle_duel — the"
            " winner-take-all split and the ≤0.01pp draw rule"
            " (§2.7) are not the league 60/30/10 split")
    if league["state"] not in ("SETTLING", "SETTLED"):
        raise SettlementError(
            f"league is {league['state']} — settlement needs the"
            " final round closed (SETTLING)")
    # Dispute gate (§5.3): every round CLOSED, the final round in
    # particular — a PAUSED_DISPUTE final must be resolved through
    # lifecycle.resolve_dispute (§8.3) before money moves.
    total = lifecycle.rounds_total(league)
    states = {r["round_no"]: r["state"]
              for r in lifecycle.round_states(league_id, db_path=db_path)}
    for rn in range(1, total + 1):
        if states.get(rn) == "PAUSED_DISPUTE":
            raise SettlementError(
                f"round {rn} is PAUSED_DISPUTE — resolve it via the"
                " admin path (§8.3) before settlement")
        if states.get(rn) != "CLOSED":
            raise SettlementError(f"round {rn} is not closed yet")
    confirm = confirmer or _default_confirmer
    client = sidecar if sidecar is not None \
        else solana_client.SidecarClient()
    asset = league["entry_asset"]
    paid = asset != "NONE"
    standings = lifecycle.final_standings(league_id, db_path=db_path)
    groups = standings["groups"]
    pot = league_pot(league, db_path=db_path)
    rake, prizes = scoring.prizes_for_standings(groups, pot, paid=paid)
    result = {"league_id": league_id, "pot": pot, "asset": asset,
              "rake": rake, "prizes": {}, "claims": [],
              "trophy": None, "trophy_error": None}

    # 3. Rake — automatic transfer to the house wallet (paid only).
    # Record-before-send under the per-league lock: the PENDING
    # RAKE row (ref FB-RAKE:<league_id>) exists before the sidecar
    # is instructed and the transfer carries the ref as its memo,
    # so a lost response is recovered by adoption, never re-sent.
    if paid and rake > 0:
        house = solana_client.house_wallet_address()
        if not house:
            raise SettlementError("house wallet is not configured")
        ref = ledger.outflow_ref("RAKE", league_id)
        with ledger.league_lock(league_id, db_path=db_path):
            row, created = ledger.prepare_outflow(
                ref, league_id, "RAKE", house, rake, asset,
                db_path=db_path, now=now)
            out = ledger.execute_outflow(
                row["id"], ref, client, confirm, finder=finder,
                scan_first=not created, db_path=db_path)
        result["rake_tx"] = out["tx_sig"]
        result["rake_state"] = out["state"]

    # 4. Prize claims — records only; no money moves (Directive 7).
    for wallet, (place, amount) in prizes.items():
        try:
            claim = claims_mod.create_claim(
                league_id, wallet, place, amount, asset,
                db_path=db_path, now=now)
        except Exception:
            claim = next(
                (c for c in claims_mod.list_claims(league_id=league_id,
                                                  db_path=db_path)
                 if c["wallet"] == wallet), None)
            if claim is None:
                raise
        result["prizes"][wallet] = (place, amount)
        result["claims"].append(claim)

    # 5. Trophy for the champion (§6.3) — not money, not claimed.
    champion = groups[0][0] if groups and groups[0] else None
    if champion:
        conn = dbmod.connect(db_path)
        existing = conn.execute(
            "SELECT * FROM trophies WHERE league_id=?",
            (league_id,)).fetchone()
        if existing:
            result["trophy"] = dict(existing)
        else:
            players = leagues_mod.list_players(league_id, db_path=db_path)
            lock_time = league.get("lock_time") or now
            season = "%s → %s" % (
                time.strftime("%Y-%m-%d", time.gmtime(lock_time)),
                time.strftime("%Y-%m-%d", time.gmtime(now)))
            # Prestige pack (Day 8): the champion's trophy is
            # minted PER DIVISION — a division league's trophy
            # carries the division in its name, its attributes
            # and the trophies row, so the championship is
            # permanently recorded as a Division championship.
            division = league.get("division")
            trophy_name = f"Fantasy Bags Champion — {league['name']}"
            if division:
                trophy_name += f" ({division})"
            attributes = [
                {"trait_type": "league", "value": league["name"]},
                {"trait_type": "season", "value": season},
                {"trait_type": "final_score",
                 "value": f"{standings['totals'].get(champion, 0.0):+.2f}%"},
                {"trait_type": "players", "value": str(len(players))},
            ]
            if division:
                attributes.append(
                    {"trait_type": "division", "value": division})
            if league.get("season_group"):
                attributes.append(
                    {"trait_type": "season_group",
                     "value": league["season_group"]})
            metadata = {
                "name": trophy_name,
                "league_name": league["name"],
                "division": division,
                "season_group": league.get("season_group"),
                "season": season,
                "final_score": f"{standings['totals'].get(champion, 0.0):+.2f}%",
                "players": len(players),
                "attributes": attributes,
            }
            try:
                mint = client.mint_trophy(champion, metadata)
                conn.execute(
                    "INSERT INTO trophies(league_id, winner_wallet,"
                    " mint_tx_sig, asset_id, standard, division,"
                    " created_at) VALUES (?,?,?,?,?,?,?)",
                    (league_id, champion, mint.get("signature"),
                     mint.get("asset_id"), mint.get("standard"),
                     division, now))
                conn.commit()
                result["trophy"] = {
                    "league_id": league_id, "winner_wallet": champion,
                    "mint_tx_sig": mint.get("signature"),
                    "asset_id": mint.get("asset_id"),
                    "standard": mint.get("standard"),
                    "division": division,
                    "created_at": now}
                feed.post_system_quiet(
                    league_id, "trophy_minted",
                    f"Trophy minted: {feed.display_name(champion, db_path=db_path)}"
                    + (f" is the {division} champion"
                       if division else " is the champion")
                    + " — the trophy NFT is in their wallet.",
                    wallet=champion, db_path=db_path, now=now,
                    once=True)
            except Exception as e:
                # The trophy is retried on the next settlement pass;
                # it never blocks the money (§6.3: the promise is
                # the trophy lands — settlement records the failure
                # loudly instead of hiding it).
                result["trophy_error"] = str(e)

    # 6. State -> SETTLED.
    if league["state"] != "SETTLED":
        conn = dbmod.connect(db_path)
        conn.execute("UPDATE leagues SET state='SETTLED' WHERE id=?",
                     (league_id,))
        conn.commit()
        # The feed (§9.4, Day 8): the settlement event is written
        # once, at the transition, from the settled numbers.
        winners = sorted(prizes.items(), key=lambda kv: kv[1][0])
        summary = " · ".join(
            f"{place}. {feed.display_name(w, db_path=db_path)} —"
            f" {ledger.format_amount(amount, asset)} {asset}"
            for w, (place, amount) in winners)
        feed.post_system_quiet(
            league_id, "season_settled",
            "Final whistle — the season is settled. Prizes are"
            " ready for the winners to claim: " + summary + ".",
            db_path=db_path, now=now)
    result["state"] = "SETTLED"
    return result


def settle_ready_leagues(sidecar=None, db_path=None, now=None,
                         confirmer=None, finder=None):
    """The settlement leg of the boundary settler (§8.2): settle
    every league sitting in SETTLING. A league whose final round
    is dispute-paused never reaches SETTLING, so it is not seen
    here; a resolved dispute lands in SETTLING via
    lifecycle.resolve_dispute and the next pass settles it — no
    manual DB surgery. Returns one entry per league attempted."""
    out = []
    for league in leagues_mod.list_leagues(db_path=db_path):
        if league["state"] != "SETTLING":
            continue
        if league.get("kind") == "duel":
            continue  # duels: app.duels.settle_ready_duels (§2.7)
        try:
            out.append(settle_league(
                league["id"], sidecar=sidecar, db_path=db_path,
                now=now, confirmer=confirmer, finder=finder))
        except (SettlementError, solana_client.SidecarError) as e:
            out.append({"league_id": league["id"], "error": str(e)})
    return out


# --- refunds (§4.4) -----------------------------------------------------------

def _refund_source_rows(league_id, rows, client, confirm, finder,
                        db_path, now, kinds=("ENTRY", "STRANDED")):
    """Refund each source row of `kinds` in `rows` (the league's
    full ledger) that has no counted REFUND yet,
    record-before-send: the REFUND row is prepared PENDING with
    ref FB-REF:<source row id> before the sidecar is instructed,
    and the transfer carries the ref as its memo. Returns (sent,
    already_refunded_wallets)."""
    refunded_refs = {r["ref"] for r in rows
                     if r["kind"] == "REFUND"
                     and r["state"] in ledger.COUNTED_STATES
                     and r["ref"]}
    sent, already = [], []
    for row in rows:
        if row["kind"] not in kinds:
            continue
        if row["state"] not in ledger.COUNTED_STATES:
            continue
        ref = ledger.outflow_ref("REFUND", row["id"])
        if ref in refunded_refs:
            already.append(row["wallet"])
            continue
        orow, created = ledger.prepare_outflow(
            ref, league_id, "REFUND", row["wallet"], row["amount"],
            row["asset"], db_path=db_path, now=now)
        out = ledger.execute_outflow(
            orow["id"], ref, client, confirm, finder=finder,
            scan_first=not created, db_path=db_path)
        sent.append({"wallet": row["wallet"], "amount": row["amount"],
                     "asset": row["asset"], "tx_sig": out["tx_sig"],
                     "state": out["state"]})
    return sent, already


def refund_league(league_id, sidecar=None, db_path=None, now=None,
                  confirmer=None, finder=None):
    """Refund every verified entry of a CANCELLED league, in full,
    automatically (§4.4) — including STRANDED payments recorded
    against the league. Exactly once per source row: each refund
    is keyed by FB-REF:<source row id>, its ledger row is written
    BEFORE the transfer is sent, and a later pass finds the
    counted REFUND row and sends nothing."""
    now = int(time.time()) if now is None else int(now)
    league = leagues_mod.get_league(league_id, db_path=db_path)
    if league is None:
        raise SettlementError("league not found")
    if league["state"] != "CANCELLED":
        raise SettlementError(
            f"league is {league['state']} — refunds run on"
            " CANCELLED leagues only")
    confirm = confirmer or _default_confirmer
    client = sidecar if sidecar is not None \
        else solana_client.SidecarClient()
    with ledger.league_lock(league_id, db_path=db_path):
        rows = ledger.list_rows(league_id, db_path=db_path)
        sent, already = _refund_source_rows(
            league_id, rows, client, confirm, finder, db_path, now)
    return {"league_id": league_id, "refunds": sent,
            "already_refunded": sorted(set(already))}


def refund_stranded_payments(sidecar=None, db_path=None, now=None,
                             confirmer=None, finder=None):
    """Return verified payments that could not be seated (Lane-1
    audit finding 6): every STRANDED ledger row without a counted
    REFUND is paid back to its payer automatically, whatever state
    its league is in — the money was never the league's to settle,
    so it does not wait for a cancellation."""
    now = int(time.time()) if now is None else int(now)
    confirm = confirmer or _default_confirmer
    client = sidecar if sidecar is not None \
        else solana_client.SidecarClient()
    actions = []
    for league in leagues_mod.list_leagues(db_path=db_path):
        league_id = league["id"]
        rows = ledger.list_rows(league_id, db_path=db_path)
        if not any(r["kind"] == "STRANDED"
                   and r["state"] in ledger.COUNTED_STATES
                   for r in rows):
            continue
        try:
            with ledger.league_lock(league_id, db_path=db_path):
                rows = ledger.list_rows(league_id, db_path=db_path)
                sent, _already = _refund_source_rows(
                    league_id, rows, client, confirm, finder,
                    db_path, now, kinds=("STRANDED",))
            if sent:
                actions.append({"league_id": league_id,
                                "action": "stranded_refunded",
                                "refunds": sent})
        except (SettlementError, solana_client.SidecarError) as e:
            actions.append({"league_id": league_id,
                            "action": "refund_error", "error": str(e)})
    return actions


def run_pending_refunds(sidecar=None, db_path=None, now=None,
                        confirmer=None, finder=None):
    """The §8.2 refund runner: first the §3.7 deadline exit — a
    LOBBY league past its draft deadline with fewer than
    MIN_PAID_TO_START players is cancelled by the system — then
    refunds for every CANCELLED league, then the stranded-payment
    sweep (verified payments that could not be seated are returned
    immediately, whatever state their league is in). Returns the
    actions."""
    now = int(time.time()) if now is None else int(now)
    actions = []
    for league in leagues_mod.list_leagues(db_path=db_path):
        if league["state"] == "LOBBY" \
                and league.get("draft_deadline") \
                and now > league["draft_deadline"] \
                and leagues_mod.player_count(league["id"],
                                             db_path=db_path) \
                < leagues_mod.MIN_PAID_TO_START:
            conn = dbmod.connect(db_path)
            conn.execute(
                "UPDATE leagues SET state='CANCELLED' WHERE id=?",
                (league["id"],))
            conn.commit()
            actions.append({"league_id": league["id"],
                            "action": "deadline_cancelled"})
    for league in leagues_mod.list_leagues(db_path=db_path):
        if league["state"] != "CANCELLED":
            continue
        try:
            result = refund_league(
                league["id"], sidecar=sidecar, db_path=db_path,
                now=now, confirmer=confirmer, finder=finder)
            if result["refunds"]:
                actions.append({"league_id": league["id"],
                                "action": "refunded",
                                "refunds": result["refunds"]})
        except (SettlementError, solana_client.SidecarError) as e:
            actions.append({"league_id": league["id"],
                            "action": "refund_error", "error": str(e)})
    actions.extend(refund_stranded_payments(
        sidecar=sidecar, db_path=db_path, now=now,
        confirmer=confirmer, finder=finder))
    return actions
