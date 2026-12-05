#!/usr/bin/env python3
"""Day-6 proof run (spec §12 Day 6, §3.5, §4.4, §6.3, §9.5).

One complete DEMO_MODE paid league on devnet, end to end on the
real stack: personas funded from the pot wallet, entries paid
from the personas' own wallets (memo + reference key, verified by
the payment poller — never on trust), a 40-pick draft locked by
memo commit, four 60-second rounds closed by the settler, then
season settlement: rake transferred to the house wallet, prize
claims created (no prize money moves), the champion's trophy
minted. The 1st- and 3rd-place personas then CLAIM — sign the
canonical message with their own keys (scripts/persona_tx.js),
server verifies the real Ed25519 signature, the pot pays the
exact prize — while the 2nd-place claim is left unclaimed and
force-expired by the expiry job to produce the UNCLAIMED ledger
disclosure. Balances reconcile against the ledger to the unit,
and the Verify re-derivation must come back fully green.

Run it the way the app runs — through the connector wrapper so
the CoinGecko key arrives as the vault surrogate (§5.1), with the
sidecar env sourced:

  source ~/workspace/longtail/fantasy-bags-secrets/fb-env.sh
  python3 ~/workspace/custom-connectors/custom.coingecko/bin/\
      run_fantasy_cmd.py -- python3 scripts/day6_proof.py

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
os.environ.setdefault("DEMO_ROUND_MINUTES", "1")
os.environ.setdefault("DEMO_PICK_SECONDS", "60")
os.environ.setdefault("DEMO_CAPTAIN_SECONDS", "30")

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from app import claims, draft, jobs, leagues, lifecycle  # noqa: E402
from app import ledger, settlement, verify  # noqa: E402
from app.cg_client import CoinGeckoClient  # noqa: E402
from app.solana_client import (SidecarClient, b58encode,  # noqa: E402
                               get_sol_balance, get_token_balance,
                               usdc_mint, wait_for_confirmation)

SECRETS = Path.home() / "workspace" / "longtail" / "fantasy-bags-secrets"
_spec = importlib.util.spec_from_file_location(
    "day5_proof", REPO / "scripts" / "day5_proof.py")
day5 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(day5)  # for clean_board() only; main() not run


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


def main():
    sidecar = SidecarClient()
    client = CoinGeckoClient()
    personas = [persona(i) for i in range(1, 5)]
    wallets = [w for w, _ in personas]
    pot = os.environ["POT_WALLET_ADDRESS"]
    house = os.environ["HOUSE_WALLET_ADDRESS"]
    evidence = {"personas": wallets}

    # Fund the personas from the pot wallet (their entry money +
    # a little SOL for their own entry tx fees).
    for w, _path in personas:
        for amount, asset in (("6", "USDC"), ("0.02", "SOL")):
            sent = sidecar.transfer(w, amount, asset, kind="PROOF_FUND")
            wait_for_confirmation(sent["signature"])
    evidence["pot_usdc_after_funding"] = usdc_balance(pot)
    evidence["house_usdc_before"] = usdc_balance(house)
    pot_usdc0 = evidence["pot_usdc_after_funding"]

    # Pre-flight the draft board through the §5.3 ladder.
    board, skipped = day5.clean_board(client)
    evidence["preflight_skipped"] = skipped
    assert len(board) >= 40, f"only {len(board)} clean assets"

    # The paid league: 4 x 5 USDC.
    league = leagues.create_league(
        wallets[0], "Day 6 Proof — Settlement & Claims",
        entry_amount=5, entry_asset="USDC", max_players=4)
    lid = league["id"]
    evidence["league_id"] = lid

    # Entries: each persona pays from its own wallet; the seat is
    # recorded only after the poller's on-chain verification.
    entry_txs = {}
    for w, path in personas:
        paid = node_helper("pay-entry", path, lid,
                           league["reference_key"], "5")
        entry_txs[w] = paid["signature"]
        deadline = time.time() + 120
        entry = None
        while time.time() < deadline:
            entry = leagues.verify_and_record_entry(lid, w)
            if entry:
                break
            time.sleep(5)
        assert entry, f"entry for {w} never verified"
    evidence["entry_txs"] = entry_txs
    acct = ledger.pot_accounting(lid)
    assert acct["inflows"] == 20_000_000, acct
    evidence["pot_after_entries"] = acct

    # Draft + lock (real sidecar memo commit).
    draft.ensure_draft(lid)
    plan = {w: [] for w in wallets}
    for i, key in enumerate(board[:40]):
        plan[wallets[i % 4]].append(key)
    made = 0
    while made < 40:
        state = draft.draft_state(lid, sidecar=sidecar)
        wallet = state["turn"]["wallet"]
        draft.make_pick(lid, wallet, plan[wallet].pop(0))
        made += 1
    for w in wallets:
        bag = draft.bag_positions(lid, w)
        draft.set_captain(lid, w, bag[0]["asset_key"], sidecar=sidecar,
                          cg_client=client)
    league = leagues.get_league(lid)
    assert league["state"] == "LIVE", league["state"]
    lock_time = league["lock_time"]
    evidence["lock_time"] = lock_time
    evidence["memo_tx_sig"] = draft.verify_draft(lid)["memo_tx_sig"]

    # Season: drive the settle job until SETTLED. A dispute pause
    # is resolved through the admin path (§8.3) and the loop
    # continues — settlement follows resolution with no DB surgery.
    settle_result = None
    deadline = lock_time + 4 * 60 + 900
    disputes = []
    while time.time() < deadline:
        res = jobs.settle(client, league_id=lid, sidecar=sidecar)
        for action in res["boundary"]:
            if action.get("status") == "paused_dispute":
                disputes.append(action["round_no"])
                lifecycle.resolve_dispute(
                    lid, action["round_no"], client, choice="crosscheck")
        for s in res["settled"]:
            if "error" not in s:
                settle_result = s
        if leagues.get_league(lid)["state"] == "SETTLED":
            break
        time.sleep(20)
    league = leagues.get_league(lid)
    assert league["state"] == "SETTLED", league["state"]
    assert settle_result is not None
    evidence["disputes_resolved"] = disputes
    evidence["settlement"] = {
        "pot": settle_result["pot"], "rake": settle_result["rake"],
        "rake_tx": settle_result.get("rake_tx"),
        "prizes": {w: list(p) for w, p in settle_result["prizes"].items()},
        "trophy": settle_result["trophy"],
        "trophy_error": settle_result["trophy_error"],
    }
    house_delta = usdc_balance(house) - evidence["house_usdc_before"]
    evidence["house_usdc_delta"] = house_delta
    assert house_delta == settle_result["rake"], house_delta

    # Claims: 1st and 3rd claim for real; 2nd is left to expire.
    by_place = {c["place"]: c for c in claims.list_claims(league_id=lid)}
    keypair_of = {w: p for w, p in personas}
    claim_evidence = {}
    for place in (1, 3):
        claim = by_place[place]
        w = claim["wallet"]
        before = usdc_balance(w)
        message = claims.canonical_claim_message(claim)
        signed = node_helper("sign", keypair_of[w], message)
        signature = base64.b64decode(signed["signature"])
        claim, transitioned = claims.request_claim(claim["id"], w,
                                                   signature)
        assert transitioned
        done = claims.execute_claim(claim["id"], sidecar=sidecar)
        after = usdc_balance(w)
        assert done["state"] == "CONFIRMED", done
        assert after - before == claim["amount"], \
            (place, before, after, claim["amount"])
        claim_evidence[place] = {
            "wallet": w, "amount": claim["amount"],
            "payout_tx_sig": done["payout_tx_sig"],
            "balance_delta_exact": after - before == claim["amount"],
        }
    evidence["claims_executed"] = claim_evidence

    second = by_place[2]
    expired = claims.expire_claims(now=second["expires_at"] + 1)
    assert [c["id"] for c in expired] == [second["id"]], expired
    evidence["expired_claim"] = {
        "wallet": second["wallet"], "amount": second["amount"],
        "note": "expiry job run with a test clock past the window",
    }

    # Trophy + Verify + final reconciliation.
    trophy = settle_result["trophy"]
    assert trophy and trophy["mint_tx_sig"], settle_result
    report = verify.build_verification(lid)
    evidence["verify"] = {
        "ok": report["ok"],
        "checks": {c["name"]: c["ok"] for c in report["checks"]},
        "trophy_asset_id": (report["trophy"] or {}).get("asset_id"),
    }
    assert report["ok"], [c for c in report["checks"] if not c["ok"]]
    acct = ledger.pot_accounting(lid)
    p1 = by_place[1]["amount"]
    p3 = by_place[3]["amount"]
    expected_pot = pot_usdc0 + 20_000_000 - settle_result["rake"] - p1 - p3
    evidence["final_reconciliation"] = {
        "ledger": acct,
        "pot_usdc_chain": usdc_balance(pot),
        "pot_usdc_expected": expected_pot,
        "unclaimed_still_in_pot": acct["unclaimed"] == by_place[2]["amount"],
    }
    assert evidence["final_reconciliation"]["pot_usdc_chain"] \
        == expected_pot
    assert acct["balance"] == by_place[2]["amount"]  # only the
    # unclaimed 2nd prize remains as this league's pot share
    evidence["pot_sol_final"] = get_sol_balance(pot)
    evidence["cg_calls_today"] = client.calls_today()
    print(json.dumps(evidence, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
