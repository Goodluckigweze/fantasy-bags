#!/usr/bin/env python3
"""Day-7 proof run (spec §12 Day 7, §2.7, §2.5, §2.4).

Four proofs:

(a) DEVNET DUEL, end to end on the real stack: two personas
    stake 2 USDC each from their own wallets (memo + reference,
    recorded only on the poller's verification), draft 5 picks
    each in alternating order (challenger's bag = the clean
    board's top-5 by 24h change, opponent's = the bottom-5),
    lock by memo commit, play one 3-minute demo round, settle —
    rake to the house, the winner's prize CLAIMED with a real
    signature for the exact amount.
(b) NEAR-TIE FIXTURE: two bags engineered 0.005pp apart settle
    as a DRAW — both stakes refunded in full, zero rake, zero
    claims (the tests.test_duels fixture, driven directly).
(c) TRANSFER WINDOW FIXTURE: a DEMO league reaches its window;
    a player swaps (captain included), a third swap is refused,
    the season settles and Verify re-derives fully green.
(d) DIVISIONS FIXTURE: a completed two-division season group
    computes + records promotion/relegation and the next
    season's assignments.

Run it the way the app runs — through the connector wrapper so
the CoinGecko key arrives as the vault surrogate (§5.1), with
the sidecar env sourced:

  source ~/workspace/longtail/fantasy-bags-secrets/fb-env.sh
  python3 ~/workspace/custom-connectors/custom.coingecko/bin/\
      run_fantasy_cmd.py -- python3 scripts/day7_proof.py

Prints a JSON evidence summary on the last line.
"""
import base64
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

os.environ.setdefault("DEMO_MODE", "1")
os.environ.setdefault("DEMO_ROUND_MINUTES", "3")
os.environ.setdefault("DEMO_PICK_SECONDS", "60")
os.environ.setdefault("DEMO_CAPTAIN_SECONDS", "30")

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from app import claims, db as dbmod, divisions, draft, duels  # noqa: E402
from app import leagues, lifecycle, transfers, verify  # noqa: E402
from app.cg_client import CoinGeckoClient  # noqa: E402
from app.solana_client import (SidecarClient, b58encode,  # noqa: E402
                               get_sol_balance, get_token_balance,
                               usdc_mint, wait_for_confirmation)

SECRETS = Path.home() / "workspace" / "longtail" / "fantasy-bags-secrets"
_spec = importlib.util.spec_from_file_location(
    "day5_proof", REPO / "scripts" / "day5_proof.py")
day5 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(day5)  # for clean_board() only


def persona(i):
    path = SECRETS / f"persona-day5-{i}.json"
    raw = json.loads(path.read_text())
    return b58encode(bytes(raw[32:])), str(path)


def node_helper(*args):
    env = dict(os.environ)
    env["NODE_PATH"] = str(REPO / "solana-sidecar" / "node_modules")
    out = subprocess.run(
        ["node", str(REPO / "scripts" / "persona_tx.js"), *args],
        capture_output=True, text=True, env=env, timeout=300)
    if out.returncode != 0:
        raise RuntimeError(f"persona_tx {args[0]} failed: {out.stderr}")
    return json.loads(out.stdout.strip().splitlines()[-1])


def usdc_balance(wallet):
    return get_token_balance(wallet, usdc_mint())


# --- (a) the devnet duel ------------------------------------------------------

def proof_devnet_duel():
    sidecar = SidecarClient()
    client = CoinGeckoClient()
    (w1, path1), (w2, path2) = persona(1), persona(2)
    pot = os.environ["POT_WALLET_ADDRESS"]
    house = os.environ["HOUSE_WALLET_ADDRESS"]
    ev = {"challenger": w1, "opponent": w2}

    # Top up the personas if the earlier proofs drained them.
    for w in (w1, w2):
        if usdc_balance(w) < 2_500_000:
            sent = sidecar.transfer(w, "3", "USDC", kind="PROOF_FUND")
            wait_for_confirmation(sent["signature"])
        if get_sol_balance(w) < 10_000_000:
            sent = sidecar.transfer(w, "0.02", "SOL",
                                    kind="PROOF_FUND")
            wait_for_confirmation(sent["signature"])
    ev["house_usdc_before"] = usdc_balance(house)
    ev["winner_usdc_before"] = {}

    # Bags from the clean board, ranked by 24h change: momentum
    # vs laggards, to make a decisive margin the honest outcome.
    board, skipped = day5.clean_board(client, want=40)
    ev["preflight_skipped"] = len(skipped)
    conn = dbmod.connect()
    changes = {}
    for key in board:
        row = conn.execute(
            "SELECT change_24h_pct FROM catalog_prices"
            " WHERE asset_key=?", (key,)).fetchone()
        changes[key] = row["change_24h_pct"] if row else None
    ranked = sorted((k for k in board if changes.get(k) is not None),
                    key=lambda k: changes[k])
    assert len(ranked) >= 10, f"only {len(ranked)} ranked assets"
    bag_challenger = ranked[-5:][::-1]
    bag_opponent = ranked[:5]
    ev["bags"] = {
        w1: {k: changes[k] for k in bag_challenger},
        w2: {k: changes[k] for k in bag_opponent},
    }

    duel = duels.create_duel(w1, 2, "USDC", duration_days=7)
    did = duel["id"]
    ev["duel_id"] = did
    entry_txs = {}
    for w, path in ((w1, path1), (w2, path2)):
        paid = node_helper("pay-entry", path, did,
                           duel["reference_key"], "2")
        entry_txs[w] = paid["signature"]
        deadline = time.time() + 120
        entry = None
        while time.time() < deadline:
            entry = leagues.verify_and_record_entry(did, w)
            if entry:
                break
            time.sleep(5)
        assert entry, f"stake for {w} never verified"
        ev["winner_usdc_before"][w] = usdc_balance(w)
    ev["entry_txs"] = entry_txs
    meta = duels.get_duel(did)["duel"]
    assert meta["accepted_at"] is not None

    # Alternating draft, challenger first (§2.7).
    draft.ensure_draft(did)
    queues = {w1: list(bag_challenger), w2: list(bag_opponent)}
    turns = []
    made = 0
    while made < 10:
        state = draft.draft_state(did, sidecar=sidecar)
        wallet = state["turn"]["wallet"]
        turns.append(wallet)
        draft.make_pick(did, wallet, queues[wallet].pop(0))
        made += 1
    assert turns == [w1, w2] * 5, turns
    ev["turns_alternate_challenger_first"] = True
    lock = draft.finalize_and_lock(did, sidecar=sidecar,
                                   cg_client=client)
    ev["memo_tx_sig"] = lock["memo_tx_sig"]
    ev["draft_hash"] = lock["doc_hash"]
    league = leagues.get_league(did)
    assert league["state"] == "LIVE"
    lock_time = league["lock_time"]

    # One 3-minute demo round, then settle (resolving any §5.3
    # dispute through the admin cross-check path, as Day 6 did).
    settle_result = None
    deadline = lock_time + 180 + 900
    disputes = []
    while time.time() < deadline:
        from app import jobs
        res = jobs.settle(client, league_id=did, sidecar=sidecar)
        for action in res["boundary"]:
            if action.get("status") == "paused_dispute":
                disputes.append(action["round_no"])
                lifecycle.resolve_dispute(
                    did, action["round_no"], client,
                    choice="crosscheck")
        for s in res["settled"] + res["duels"]["settled"]:
            if "error" not in s and "outcome" in s:
                settle_result = s
        if leagues.get_league(did)["state"] == "SETTLED":
            break
        time.sleep(20)
    assert settle_result is not None, "duel never settled"
    ev["disputes_resolved"] = disputes
    ev["outcome"] = settle_result["outcome"]
    ev["margin_pp"] = settle_result["margin_pp"]
    ev["scores"] = settle_result["scores"]
    ev["pot"] = settle_result["pot"]
    if settle_result["outcome"] == "DRAW":
        ev["note"] = ("the bags landed inside 0.01pp — the draw"
                      " rule fired on devnet; refunds verified"
                      " in the fixture proof (b) and the ledger")
        ev["refunds"] = settle_result["refunds"]
        return ev
    winner = settle_result["winner"]
    loser = w2 if winner == w1 else w1
    ev["winner"] = winner
    ev["rake"] = settle_result["rake"]
    ev["rake_tx"] = settle_result.get("rake_tx")
    ev["prize"] = settle_result["prize"]
    house_delta = usdc_balance(house) - ev["house_usdc_before"]
    ev["house_usdc_delta"] = house_delta
    assert house_delta == settle_result["rake"], house_delta

    # The winner claims: real signature, exact prize, once.
    claim = claims.list_claims(league_id=did)[0]
    assert claim["wallet"] == winner
    keypair_of = {w1: path1, w2: path2}
    before = usdc_balance(winner)
    message = claims.canonical_claim_message(claim)
    signed = node_helper("sign", keypair_of[winner], message)
    signature = base64.b64decode(signed["signature"])
    claim, transitioned = claims.request_claim(claim["id"], winner,
                                               signature)
    assert transitioned
    done = claims.execute_claim(claim["id"], sidecar=sidecar)
    after = usdc_balance(winner)
    assert done["state"] == "CONFIRMED", done
    assert after - before == claim["amount"], \
        (before, after, claim["amount"])
    ev["claim"] = {"amount": claim["amount"],
                   "payout_tx_sig": done["payout_tx_sig"],
                   "balance_delta_exact": after - before
                   == claim["amount"]}
    ev["loser_claims"] = claims.list_claims(league_id=did,
                                            wallet=loser)
    assert ev["loser_claims"] == []
    report = verify.build_verification(did)
    ev["verify_ok"] = report["ok"]
    ev["verify_checks"] = {c["name"]: c["ok"]
                            for c in report["checks"]}
    assert report["ok"], [c for c in report["checks"] if not c["ok"]]
    ev["duel_record_winner"] = duels.duel_record(winner)
    return ev


# --- (b) + (c) + (d): the fixture proofs --------------------------------------

def proof_fixtures():
    from tests.test_duels import TestNearTieBoundary
    from tests.test_transfers import TransferTestCase
    from tests.test_divisions import DivisionTestCase
    from tests.test_lifecycle import FALLERS, GROWERS, PLAYERS
    extra = [f"cg:x{i:02d}" for i in range(10)]
    out = {}

    # (b) near-tie -> draw.
    case = TestNearTieBoundary("test_margin_0005pp_is_a_draw")
    case.setUp()
    try:
        did, _t, _l = case._locked_duel(case.plan)
        result = case._settle(did)
        out["near_tie"] = {
            "margin_pp": result["margin_pp"],
            "outcome": result["outcome"],
            "refunds": result["refunds"],
            "rake_transfers": len([t for t in case.sidecar.transfers
                                   if t["kind"] == "RAKE"]),
            "claims": len(claims.list_claims(
                league_id=did, db_path=case.db_path)),
        }
        assert result["outcome"] == "DRAW"
        assert len(result["refunds"]) == 2
        assert out["near_tie"]["rake_transfers"] == 0
        assert out["near_tie"]["claims"] == 0
    finally:
        case.tearDown()

    # (c) transfer window.
    case = TransferTestCase()
    case.setUp()
    try:
        lid = case.league["id"]
        case.open_window()
        p1, p2 = PLAYERS[0], PLAYERS[1]
        s1 = transfers.make_swap(lid, p2, FALLERS[0], extra[0],
                                 cg_client=case.cg,
                                 db_path=case.db_path,
                                 now=1700006410)
        transfers.make_swap(lid, p1, GROWERS[5], extra[1],
                            cg_client=case.cg, db_path=case.db_path,
                            now=1700006411)
        refused = None
        transfers.make_swap(lid, p1, GROWERS[6], extra[2],
                            cg_client=case.cg, db_path=case.db_path,
                            now=1700006412)
        try:
            transfers.make_swap(lid, p1, GROWERS[7], extra[3],
                                cg_client=case.cg,
                                db_path=case.db_path, now=1700006413)
        except transfers.SwapError as e:
            refused = str(e)
        case.close(3)
        case.close(4)
        from app import settlement as settlement_mod
        from tests.test_settlement import MoneySidecar
        settlement_mod.settle_league(lid, sidecar=MoneySidecar(),
                                     db_path=case.db_path,
                                     now=1700006700,
                                     confirmer=lambda s: True)
        report = verify.build_verification(lid, db_path=case.db_path)
        out["transfer_window"] = {
            "captain_swap_was_captain": bool(s1["was_captain"]),
            "third_swap_refused": refused,
            "swaps_recorded": len(transfers.list_swaps(
                lid, db_path=case.db_path)),
            "verify_ok": report["ok"],
            "draft_hash_matches": report["draft"]["hash_matches"],
        }
        assert refused is not None
        assert report["ok"]
    finally:
        case.tearDown()

    # (d) divisions.
    case = DivisionTestCase()
    case.setUp()
    try:
        case._play_group()
        moves = divisions.apply_season_moves("Test Group",
                                             db_path=case.db_path,
                                             now=1700007000)
        out["divisions"] = {
            "moves": [{k: m[k] for k in
                       ("wallet", "direction", "from_division",
                        "to_division")} for m in moves],
            "assignments": divisions.next_season_assignments(
                "Test Group", db_path=case.db_path),
        }
        assert len(moves) == 4
    finally:
        case.tearDown()
    return out


def main():
    evidence = {"devnet_duel": proof_devnet_duel()}
    evidence.update(proof_fixtures())
    print(json.dumps(evidence, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
