#!/usr/bin/env python3
"""Day-5 proof run (spec §12 Day 5, §5.3, §3.4).

A full DEMO_MODE round on the real stack: a fresh 4-player free
league in the production DB, drafted from the real catalogue,
locked through the §5.3 ladder (real CoinGecko range + history
calls) with the memo committed on devnet by the real sidecar,
scored live mid-round, then closed by the boundary settler after
the 60-second demo round elapses — close snapshot pulled at the
true boundary timestamp, round scores frozen, round 2 chained
open from the same pull. Ends with the dead-pick fixture case on
a throwaway DB (an asset whose price vanishes settles at its
last available price, §5.4).

Run it the way the app runs — through the connector wrapper so
the CoinGecko key arrives as the vault surrogate (§5.1), with the
sidecar env sourced:

  source ~/workspace/longtail/fantasy-bags-secrets/fb-env.sh
  python3 ~/workspace/custom-connectors/custom.coingecko/bin/\
      run_fantasy_cmd.py -- python3 scripts/day5_proof.py

Prints a JSON evidence summary on the last line.
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("DEMO_MODE", "1")
os.environ.setdefault("DEMO_ROUND_MINUTES", "1")
os.environ.setdefault("DEMO_PICK_SECONDS", "60")
os.environ.setdefault("DEMO_CAPTAIN_SECONDS", "30")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db as dbmod          # noqa: E402
from app import draft, jobs, leagues, lifecycle, snapshots  # noqa: E402
from app.cg_client import CoinGeckoClient  # noqa: E402
from app.solana_client import SidecarClient, b58encode  # noqa: E402

SECRETS = Path.home() / "workspace" / "longtail" / "fantasy-bags-secrets"


def persona_wallets():
    wallets = []
    for i in range(1, 5):
        raw = json.loads((SECRETS / f"persona-day5-{i}.json").read_text())
        wallets.append(b58encode(bytes(raw[32:])))
    return wallets


def run_dead_pick_fixture():
    """The §5.4 case on a throwaway DB: an asset alive at the open
    snapshot and gone at the close settles at its last price."""
    from app.cg_client import CGError

    class DyingCG:
        def __init__(self):
            self.dead = False

        def market_chart_range(self, cg_id, from_ts, to_ts):
            if self.dead:
                return {"prices": []}
            return {"prices": [[(to_ts - 30) * 1000, 100.0]]}

        def coin_history(self, cg_id, date_str):
            if self.dead:
                raise CGError("gone", status=404)
            return {"market_data": {"current_price": {"usd": 100.0}}}

    tmp = tempfile.mkdtemp()
    db_path = str(Path(tmp) / "fixture.db")
    t0 = int(time.time())
    conn = dbmod.connect(db_path)
    conn.execute(
        "INSERT INTO leagues(id, kind, creator_wallet, name, state,"
        " entry_amount, entry_asset, seed_amount, max_players,"
        " draft_mode, rules_version, season_group, division,"
        " reference_key, invite_code, entry_rate_usd, draft_deadline,"
        " lock_time, created_at) VALUES ('lg-fixture','league','W1',"
        " 'Fixture','LIVE',0,'NONE',0,4,'live','1.0',NULL,NULL,'ref',"
        " NULL,NULL,NULL,?,?)", (t0, t0))
    conn.execute(
        "INSERT INTO league_players(league_id, wallet, seat, paid_tx,"
        " joined_at) VALUES ('lg-fixture','W1',1,NULL,?)", (t0,))
    conn.execute(
        "INSERT INTO assets(asset_key, kind, cg_id, mint, symbol, name,"
        " image_url, liquidity_usd, priceable, updated_at) VALUES"
        " ('cg:alpha','cg','alpha',NULL,'ALP','Alpha',NULL,NULL,1,?)",
        (t0,))
    conn.execute(
        "INSERT INTO picks(league_id, wallet, asset_key, pick_order,"
        " drafted_at, auto_picked, is_captain, active_from_round,"
        " active_to_round) VALUES ('lg-fixture','W1','cg:alpha',1,?,"
        " 0,0,1,NULL)", (t0,))
    conn.commit()
    cg = DyingCG()
    snapshots.take_snapshot(cg, "lg-fixture", "OPEN", 1, t0,
                            db_path=db_path)
    cg.dead = True
    result = lifecycle.close_round("lg-fixture", 1, cg, db_path=db_path,
                                   now=t0 + 60)
    row = snapshots.snapshot_rows("lg-fixture", "CLOSE", 1,
                                  db_path=db_path)[0]
    return {"status": result["status"], "close_price": row["price_usd"],
            "dead_flag": bool(row["dead"]),
            "source_step": row["source_step"]}


def clean_board(client, want=40, scan=160):
    """Pre-flight the board through the ladder (§5.3): the proof
    league drafts assets that price cleanly RIGHT NOW — priced by
    ladder step 1 and inside the 2% cross-check gate. Assets the
    gate flags are exactly the ones a settlement would pause on
    (the first Day-5 league, lg-e30bb0f2, is the live proof of
    that pause), so the completed-round proof drafts the clean
    set. Returns (clean_keys, skipped) where skipped records the
    gate's verdicts for the log."""
    from app import snapshots as snap_mod
    conn = dbmod.connect()
    now = int(time.time())
    clean, skipped = [], []
    for key in draft.board_order()[:scan]:
        row = conn.execute(
            "SELECT kind, cg_id, mint FROM assets WHERE asset_key=?",
            (key,)).fetchone()
        if row is None or row["kind"] not in ("cg", "rwa"):
            skipped.append({"asset": key, "why": "not a listed asset"})
            continue
        price, _step, _cross, disputed, _raw = snap_mod._cg_price_at(
            client, row["cg_id"], now)
        if price is None:
            skipped.append({"asset": key, "why": "unpriced by the ladder"})
        elif disputed:
            skipped.append({"asset": key, "why": "disputed vs cross-check"})
        else:
            clean.append(key)
        if len(clean) >= want:
            break
    return clean, skipped


def main():
    wallets = persona_wallets()
    creator = wallets[0]
    client = CoinGeckoClient()
    sidecar = SidecarClient()
    evidence = {}

    # Pre-flight BEFORE the draft exists: the draft clock starts
    # at ensure_draft, and the ladder checks take real seconds —
    # run them first so no turn can expire mid-flight (§2.3).
    board, skipped = clean_board(client)
    evidence["preflight_skipped"] = skipped
    league = leagues.create_league(creator, "Day 5 Proof — Live Round",
                                   max_players=4)
    lid = league["id"]
    evidence["league_id"] = lid
    for w in wallets:
        leagues.join_free(lid, w)
    draft.ensure_draft(lid)
    assert len(board) >= 40, f"only {len(board)} clean assets found"
    plan = {w: [] for w in wallets}
    for i, key in enumerate(board[:40]):
        plan[wallets[i % 4]].append(key)
    picks_made = 0
    while picks_made < 40:
        state = draft.draft_state(lid, sidecar=sidecar)
        wallet = state["turn"]["wallet"]
        draft.make_pick(lid, wallet, plan[wallet].pop(0))
        picks_made += 1
    for w in wallets:
        bag = draft.bag_positions(lid, w)
        draft.set_captain(lid, w, bag[0]["asset_key"], sidecar=sidecar,
                          cg_client=client)
    league = leagues.get_league(lid)
    assert league["state"] == "LIVE", league["state"]
    lock_time = league["lock_time"]
    evidence["lock_time"] = lock_time
    verify = draft.verify_draft(lid)
    evidence["draft_hash"] = verify["committed_hash"]
    evidence["memo_tx_sig"] = verify["memo_tx_sig"]
    evidence["hash_matches"] = verify["hash_matches"]
    open_rows = snapshots.snapshot_rows(lid, "OPEN", 1)
    evidence["open_snapshot"] = {
        "assets": len(open_rows),
        "source_steps": sorted({r["source_step"] for r in open_rows
                                if r["source_step"]}),
        "disputed": sum(r["disputed"] for r in open_rows),
        "priced": sum(1 for r in open_rows if r["price_usd"] is not None),
        "raw_hash": open_rows[0]["raw_hash"] if open_rows else None,
        "archive": str(Path(dbmod.DEFAULT_DB_PATH.parent) / "snapshots"
                       / lid),
    }

    live = lifecycle.live_scores(lid, client)
    evidence["live_mid_round"] = {
        "round_no": live["round_no"],
        "leader": live["standings"][0]["wallet"],
        "leader_bag_value_usd": live["standings"][0]["bag_value_usd"],
    }

    close_at = lock_time + draft.round_seconds()
    wait = close_at + 5 - int(time.time())
    if wait > 0:
        print(f"waiting {wait}s for the round-1 boundary…", flush=True)
        time.sleep(wait)
    actions = jobs.boundary_settler(client, league_id=lid)
    evidence["settler_actions"] = [
        {"round_no": a["round_no"], "status": a["status"]}
        for a in actions]
    frozen = lifecycle.frozen_rounds(lid)
    evidence["round1_scores"] = {
        w: round(s, 4) for w, (s, _d) in frozen.get(1, {}).items()}
    states = {r["round_no"]: r["state"]
              for r in lifecycle.round_states(lid)}
    evidence["round_states"] = states
    close_rows = snapshots.snapshot_rows(lid, "CLOSE", 1)
    open2_rows = snapshots.snapshot_rows(lid, "OPEN", 2)
    evidence["close_snapshot"] = {
        "assets": len(close_rows),
        "source_steps": sorted({r["source_step"] for r in close_rows
                                if r["source_step"]}),
        "disputed": sum(r["disputed"] for r in close_rows),
        "chained_open_round2": (
            {r["asset_key"]: r["price_usd"] for r in close_rows}
            == {r["asset_key"]: r["price_usd"] for r in open2_rows}),
        "raw_hash": close_rows[0]["raw_hash"] if close_rows else None,
    }
    payload = lifecycle.standings_payload(lid, client=client)
    evidence["cumulative"] = {
        w: round(s, 4) for w, s in payload["cumulative"].items()}
    evidence["dead_pick_fixture"] = run_dead_pick_fixture()
    evidence["cg_calls_today"] = client.calls_today()
    print(json.dumps(evidence, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
