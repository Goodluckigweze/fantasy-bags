"""Fantasy Bags — scheduled jobs (spec §8.2).

Day 5 lands the two season jobs:

- live tick (every 15 min): ONE batched price call set across ALL
  live leagues (§5.2 — a single /coins/markets for every cg: id in
  play, batched onchain token_price for the sol: mints), then
  provisional standings per league stored in live_scores for the
  league home to serve.
- boundary settler (every 60 s check): closes any round whose
  boundary timestamp has passed — snapshot, frozen scores, round
  chaining, dispute pauses (app/lifecycle.py).

Day 6 lands the money jobs (§8.2):

- settle: the boundary settler, then season settlement for every
  league in SETTLING (app/settlement.py — rake transfer, prize
  claims created, trophy) and the claim-confirmation sweep. A
  final round resolved from PAUSED_DISPUTE lands in SETTLING, so
  the next settle pass completes it — no manual DB surgery.
- resolve-dispute: the §8.3 admin path for a PAUSED_DISPUTE round
  (choice: crosscheck | repull); when the resolved round was the
  final one, settlement runs immediately after.
- claim-expiry: flips claims past their window to EXPIRED and
  writes the UNCLAIMED ledger disclosures (§3.5 step 5).
- refund-runner: §3.7 deadline cancellations + automatic refunds
  for CANCELLED leagues (§4.4).
- execute-claim / confirm-claims: run or finish one claim's
  payout (§3.5 step 3).

Day 7 lands the duel + division jobs (§8.2):

- duel-settler: expire unaccepted duels past their 48-hour
  window (creator's stake refunded, §2.7), then settle every
  duel in SETTLING (app/duels.py — winner's prize claimable, or
  the ≤0.01pp draw refund). It also runs inside `settle`.
- division-moves: once every league in a season group is
  SETTLED, compute + record the promotion/relegation moves for
  the next season (app/divisions.py). Also runs inside `settle`.

Run one manually:

    python3 -m app.jobs --run live-tick
    python3 -m app.jobs --run boundary-settler [--league <id>]
    python3 -m app.jobs --run settle [--league <id>]
    python3 -m app.jobs --run resolve-dispute --league <id> \
        --round <n> [--choice crosscheck|repull]
    python3 -m app.jobs --run claim-expiry
    python3 -m app.jobs --run refund-runner
    python3 -m app.jobs --run execute-claim --claim <id>
    python3 -m app.jobs --run duel-settler
    python3 -m app.jobs --run division-moves [--group <name>]
"""
import argparse
import json
import sys
import time

from . import claims as claims_mod
from . import db as dbmod
from . import divisions, duels, feed
from . import leagues as leagues_mod
from . import lifecycle, settlement
from .cg_client import CoinGeckoClient


def _stored_leader(league_id, round_no, db_path=None):
    """The previous tick's leader for a league+round, from the
    stored live_scores rows (cumulative score decides, matching
    the standings sort). None before the first tick."""
    conn = dbmod.connect(db_path)
    rows = conn.execute(
        "SELECT wallet, detail_json FROM live_scores WHERE"
        " league_id=? AND round_no=?",
        (league_id, round_no)).fetchall()
    best = None
    for r in rows:
        cum = json.loads(r["detail_json"] or "{}").get("cumulative_pct")
        if cum is not None and (best is None or cum > best[1]):
            best = (r["wallet"], cum)
    return best


def live_tick(client, db_path=None, now=None):
    """One tick across all LIVE leagues (§8.2): collect every
    drafted asset in play, fetch prices in one batched call set,
    compute + store each league's provisional standings."""
    now = int(time.time()) if now is None else int(now)
    live = [lg for lg in leagues_mod.list_leagues(db_path=db_path)
            if lg["state"] == "LIVE"]
    if not live:
        return {"leagues": 0, "ticks": []}
    all_keys = set()
    per_league = {}
    for league in live:
        round_no = lifecycle.current_round_no(league, now=now)
        if round_no is None:
            continue
        picks = lifecycle.active_picks(league["id"], round_no,
                                       db_path=db_path)
        keys = sorted({p["asset_key"] for p in picks})
        per_league[league["id"]] = (round_no, picks)
        all_keys.update(keys)
    prices = lifecycle.batched_current_prices(client, sorted(all_keys),
                                              db_path=db_path)
    ticks = []
    for league in live:
        if league["id"] not in per_league:
            continue
        round_no = per_league[league["id"]][0]
        previous = _stored_leader(league["id"], round_no,
                                  db_path=db_path)
        payload = lifecycle.live_scores(league["id"], client,
                                        db_path=db_path, now=now,
                                        prices=prices)
        lifecycle.store_live_scores(payload, db_path=db_path)
        leader = payload["standings"][0] if payload["standings"] \
            else None
        # §8.2: a lead change on the tick is a feed post.
        if leader and previous and previous[0] != leader["wallet"]:
            feed.post_system_quiet(
                league["id"], "lead_change",
                f"{feed.display_name(leader['wallet'], db_path=db_path)}"
                f" takes the lead in round {payload['round_no']} at"
                f" {leader['cumulative_pct']:+.2f}% (provisional —"
                " the round is still running).",
                wallet=leader["wallet"], db_path=db_path, now=now)
        ticks.append({"league_id": league["id"],
                      "round_no": payload["round_no"],
                      "leader": leader["wallet"] if leader else None})
    return {"leagues": len(ticks), "ticks": ticks,
            "cg_calls_today": client.calls_today()}


def boundary_settler(client, db_path=None, now=None, league_id=None):
    """Close every round whose boundary has passed (§8.2)."""
    return lifecycle.boundary_settler(client, db_path=db_path, now=now,
                                      league_id=league_id)


def duel_settler(db_path=None, now=None, sidecar=None):
    """The §8.2 duel settler (Day 7): expire unaccepted duels
    past 48 hours (stake refunded in full), then settle every
    duel whose round has closed — winner's prize CLAIMABLE or
    the near-tie draw refund (§2.7)."""
    expired = duels.expire_unaccepted_duels(
        sidecar=sidecar, db_path=db_path, now=now)
    settled = duels.settle_ready_duels(
        sidecar=sidecar, db_path=db_path, now=now)
    return {"expired": expired, "settled": settled}


def division_moves(db_path=None, now=None, group=None):
    """Season-end promotion/relegation (§2.4, Day 7): for every
    season group whose leagues are ALL settled, compute + record
    the moves for next season. Groups still playing are reported
    as pending, never half-applied."""
    groups = [group] if group else sorted({
        lg["season_group"] for lg in leagues_mod.list_leagues(
            db_path=db_path) if lg.get("season_group")})
    out = []
    for name in groups:
        try:
            moves = divisions.apply_season_moves(
                name, db_path=db_path, now=now)
            out.append({"season_group": name, "moves": moves})
        except divisions.DivisionError as e:
            out.append({"season_group": name, "pending": str(e)})
    return out


def settle(client, db_path=None, now=None, league_id=None, sidecar=None):
    """Boundary settler + season settlement + claim sweep (§8.2):
    close due rounds, settle every SETTLING league (rake, claims,
    trophy), then finish any SENT claims that have confirmed.
    Day 7: the same pass runs the duel settler (expiry +
    settlement) and applies division moves for any season group
    that just completed."""
    actions = lifecycle.boundary_settler(
        client, db_path=db_path, now=now, league_id=league_id)
    if league_id:
        league = leagues_mod.get_league(league_id, db_path=db_path)
        settled = []
        if league and league["state"] == "SETTLING":
            if league.get("kind") == "duel":
                settled = [duels.settle_duel(
                    league_id, sidecar=sidecar, db_path=db_path,
                    now=now)]
            else:
                settled = [settlement.settle_league(
                    league_id, sidecar=sidecar, db_path=db_path,
                    now=now)]
        duel_result = {"expired": [], "settled": []}
    else:
        settled = settlement.settle_ready_leagues(
            sidecar=sidecar, db_path=db_path, now=now)
        duel_result = duel_settler(db_path=db_path, now=now,
                                   sidecar=sidecar)
    confirmed = claims_mod.confirm_pending_claims(db_path=db_path)
    moves = [] if league_id else division_moves(db_path=db_path,
                                                now=now)
    return {"boundary": actions, "settled": settled,
            "duels": duel_result, "division_moves": moves,
            "claims_confirmed": [c["id"] for c in confirmed]}


def resolve_dispute(client, league_id, round_no, choice="crosscheck",
                    db_path=None, now=None, sidecar=None):
    """Admin dispute resolution (§8.3) via lifecycle.resolve_dispute;
    when the resolved round was the season's last, the league lands
    in SETTLING and settlement runs in the same pass."""
    result = lifecycle.resolve_dispute(
        league_id, round_no, client, choice=choice, db_path=db_path,
        now=now)
    out = {"resolution": result}
    league = leagues_mod.get_league(league_id, db_path=db_path)
    if league and league["state"] == "SETTLING":
        out["settlement"] = settlement.settle_league(
            league_id, sidecar=sidecar, db_path=db_path, now=now)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="app.jobs")
    ap.add_argument("--run", required=True,
                    choices=("live-tick", "boundary-settler", "settle",
                             "resolve-dispute", "claim-expiry",
                             "refund-runner", "execute-claim",
                             "confirm-claims", "duel-settler",
                             "division-moves"))
    ap.add_argument("--league", default=None)
    ap.add_argument("--round", type=int, default=None)
    ap.add_argument("--choice", default="crosscheck",
                    choices=("crosscheck", "repull"))
    ap.add_argument("--claim", type=int, default=None)
    ap.add_argument("--group", default=None)
    args = ap.parse_args(argv)
    client = CoinGeckoClient()
    if args.run == "live-tick":
        result = live_tick(client)
    elif args.run == "boundary-settler":
        result = boundary_settler(client, league_id=args.league)
    elif args.run == "settle":
        result = settle(client, league_id=args.league)
    elif args.run == "resolve-dispute":
        if not args.league or not args.round:
            ap.error("resolve-dispute needs --league and --round")
        result = resolve_dispute(client, args.league, args.round,
                                 choice=args.choice)
    elif args.run == "claim-expiry":
        result = {"expired": claims_mod.expire_claims()}
    elif args.run == "refund-runner":
        result = {"actions": settlement.run_pending_refunds()}
    elif args.run == "execute-claim":
        if not args.claim:
            ap.error("execute-claim needs --claim <id>")
        result = {"claim": claims_mod.execute_claim(args.claim)}
    elif args.run == "duel-settler":
        result = duel_settler()
    elif args.run == "division-moves":
        result = {"groups": division_moves(group=args.group)}
    else:  # confirm-claims
        result = {"confirmed": claims_mod.confirm_pending_claims()}
    print(json.dumps(result, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
