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

The remaining §8.2 jobs land with their features (payment poller
Day 3 wiring is in app/leagues.py; claims/refunds Day 6-7; catalog
refresh is app/catalog.py). Run one manually:

    python3 -m app.jobs --run live-tick
    python3 -m app.jobs --run boundary-settler [--league <id>]
"""
import argparse
import json
import sys
import time

from . import db as dbmod
from . import leagues as leagues_mod
from . import lifecycle
from .cg_client import CoinGeckoClient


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
        payload = lifecycle.live_scores(league["id"], client,
                                        db_path=db_path, now=now,
                                        prices=prices)
        lifecycle.store_live_scores(payload, db_path=db_path)
        ticks.append({"league_id": league["id"],
                      "round_no": payload["round_no"],
                      "leader": payload["standings"][0]["wallet"]
                      if payload["standings"] else None})
    return {"leagues": len(ticks), "ticks": ticks,
            "cg_calls_today": client.calls_today()}


def boundary_settler(client, db_path=None, now=None, league_id=None):
    """Close every round whose boundary has passed (§8.2)."""
    return lifecycle.boundary_settler(client, db_path=db_path, now=now,
                                      league_id=league_id)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="app.jobs")
    ap.add_argument("--run", required=True,
                    choices=("live-tick", "boundary-settler"))
    ap.add_argument("--league", default=None)
    args = ap.parse_args(argv)
    client = CoinGeckoClient()
    if args.run == "live-tick":
        result = live_tick(client)
    else:
        result = boundary_settler(client, league_id=args.league)
    print(json.dumps(result, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
