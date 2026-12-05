"""Regression tests: Lane-1 money/chain audit fixes.

Each test re-runs the audit PoC's scenario shape against the
fixed code and shows it now fails safe:

  1. concurrent claim execution     -> exactly one transfer
  2. lost transfer response / crash -> retry ADOPTS the on-chain
     transfer by its memo reference, never sends a second one
  3. the same send-then-record window in settlement rake, league
     refunds and duel draw refunds
  4. dispute resolution             -> the §5.3 snapshot chain
     stays consistent (next round's OPEN rows re-chained)
  5. sidecar without a token        -> refuses to start; the
     Python client refuses to call unauthenticated
  6. verified payment that cannot be seated -> STRANDED ledger
     row + automatic refund by the runner; reconciliation holds
  7. seat-capacity race             -> never overshoots max_players
  8. reference-key spam             -> the entry poller paginates
     past the 50-signature window (bounded)
  9. transfer-window swap-cap race  -> the cap holds concurrently
  + round-1 boost (product bug)     -> armable during the draft
"""
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from app import (claims, db as dbmod, draft, duels, leagues, ledger,
                 lifecycle, settlement, solana_client, transfers)
from app import verify as verify_mod
from tests.test_duels import DuelTestCase
from tests.test_duels import P1 as DUEL_P1, P2 as DUEL_P2
from tests.test_duels import always_confirm as duel_confirm
from tests.test_lifecycle import (CAPTAINS, FLATS, GROWERS, PLAN,
                                  PLAYERS, T0, FakeSidecar, FixtureCG,
                                  LifecycleTestCase)
from tests.test_settlement import (ENTRY, HOUSE, MoneySidecar,
                                   SettlementTestCase, always_confirm)
from tests.test_solana_verify import LEAGUE as POLL_LEAGUE
from tests.test_solana_verify import PLAYER as POLL_PLAYER
from tests.test_solana_verify import usdc_tx
from tests.test_transfers import EXTRA, TransferTestCase

P1, P2, P3, P4 = PLAYERS
P5 = "P5ayerWa11et1111111111111111111111111111111"


class CrashAfterSendSidecar(MoneySidecar):
    """A sidecar whose transfer lands on its 'chain' but whose
    response is then lost (the audit's crash/timeout window).
    While armed, every transfer raises AFTER recording the send;
    `chain` is what a chain scan by memo ref would find."""

    def __init__(self):
        super().__init__()
        self.chain = []  # (memo, signature) actually sent
        self.armed = True

    def transfer(self, to, amount, asset, kind=None, memo=None):
        result = super().transfer(to, amount, asset, kind=kind,
                                  memo=memo)
        self.chain.append((memo, result["signature"]))
        if self.armed:
            raise solana_client.SidecarError("response lost after send")
        return result


def chain_finder(sidecar):
    """A solana_client.find_outflow_transfer stand-in backed by a
    CrashAfterSendSidecar's record of what actually left the pot."""
    def find(ref, to, amount_base, asset):
        for memo, sig in sidecar.chain:
            if memo == ref:
                return sig
        return None
    return find


def run_concurrently(fn, n):
    barrier = threading.Barrier(n)
    outcomes = []

    def worker(i):
        barrier.wait()
        try:
            outcomes.append(("ok", fn(i)))
        except Exception as e:  # noqa: BLE001 - collected + asserted
            outcomes.append(("err", e))

    threads = [threading.Thread(target=worker, args=(i,))
               for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return outcomes


def requested_claim(db_path, wallet=P1, amount=10_800_000):
    claim = claims.create_claim("lg-audit", wallet, 1, amount, "USDC",
                                db_path=db_path, now=T0)
    claim, transitioned = claims.request_claim(
        claim["id"], wallet, b"sig", verifier=lambda *a: True,
        db_path=db_path, now=T0)
    assert transitioned
    return claim


class AuditTestCase(unittest.TestCase):
    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self._env = dict(os.environ)
        os.environ["HOUSE_WALLET_ADDRESS"] = HOUSE

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self.db_path + suffix)
            except OSError:
                pass


# --- findings 1 + 2: claim execution ---------------------------------------

class SlowSidecar(MoneySidecar):
    def transfer(self, to, amount, asset, kind=None, memo=None):
        time.sleep(0.25)  # widen the send window for the race
        return super().transfer(to, amount, asset, kind=kind, memo=memo)


class TestClaimOutflowSafety(AuditTestCase):
    def test_concurrent_execute_claim_sends_exactly_once(self):
        claim = requested_claim(self.db_path)
        sidecar = SlowSidecar()
        outcomes = run_concurrently(
            lambda _i: claims.execute_claim(
                claim["id"], sidecar=sidecar, db_path=self.db_path,
                confirmer=always_confirm),
            n=2)
        errors = [o[1] for o in outcomes if o[0] == "err"]
        self.assertEqual(errors, [])
        self.assertEqual(len(sidecar.transfers), 1)
        self.assertEqual(sidecar.transfers[0]["memo"],
                         f"FB-PAY:{claim['id']}")
        final = claims.get_claim(claim["id"], db_path=self.db_path)
        self.assertEqual(final["state"], "CONFIRMED")
        rows = [r for r in ledger.list_rows("lg-audit",
                                            db_path=self.db_path)
                if r["kind"] == "PAYOUT"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["state"], "CONFIRMED")

    def test_lost_response_retry_adopts_instead_of_resending(self):
        claim = requested_claim(self.db_path)
        crash = CrashAfterSendSidecar()
        with self.assertRaises(solana_client.SidecarError):
            claims.execute_claim(claim["id"], sidecar=crash,
                                 db_path=self.db_path,
                                 confirmer=always_confirm)
        # The transfer DID leave the pot; the claim is back to
        # CLAIM_REQUESTED and the PAYOUT row waits PENDING.
        self.assertEqual(len(crash.transfers), 1)
        self.assertEqual(
            claims.get_claim(claim["id"],
                             db_path=self.db_path)["state"],
            "CLAIM_REQUESTED")
        row = ledger.list_rows("lg-audit", db_path=self.db_path)[0]
        self.assertEqual((row["state"], row["tx_sig"]), ("PENDING", None))
        self.assertEqual(row["ref"], f"FB-PAY:{claim['id']}")
        # Retry with a chain finder: adopt, never re-send.
        done = claims.execute_claim(
            claim["id"], sidecar=crash, db_path=self.db_path,
            confirmer=always_confirm, finder=chain_finder(crash))
        self.assertEqual(len(crash.transfers), 1)
        self.assertEqual(done["state"], "CONFIRMED")
        self.assertEqual(done["payout_tx_sig"], crash.chain[0][1])

    def test_sending_claim_within_lease_is_left_alone(self):
        claim = requested_claim(self.db_path)
        ref = ledger.outflow_ref("PAYOUT", claim["id"])
        conn = dbmod.connect(self.db_path)
        conn.execute("UPDATE claims SET state='SENDING' WHERE id=?",
                     (claim["id"],))
        conn.commit()
        ledger.prepare_outflow(ref, "lg-audit", "PAYOUT", P1,
                               claim["amount"], "USDC",
                               db_path=self.db_path, now=T0)
        sidecar = MoneySidecar()
        out = claims.execute_claim(claim["id"], sidecar=sidecar,
                                   db_path=self.db_path,
                                   confirmer=always_confirm, now=T0 + 60)
        self.assertEqual(out["state"], "SENDING")
        self.assertEqual(sidecar.transfers, [])

    def test_stale_sending_claim_adopts_the_chain_transfer(self):
        claim = requested_claim(self.db_path)
        ref = ledger.outflow_ref("PAYOUT", claim["id"])
        conn = dbmod.connect(self.db_path)
        conn.execute("UPDATE claims SET state='SENDING' WHERE id=?",
                     (claim["id"],))
        conn.commit()
        ledger.prepare_outflow(ref, "lg-audit", "PAYOUT", P1,
                               claim["amount"], "USDC",
                               db_path=self.db_path, now=T0)
        sidecar = MoneySidecar()
        done = claims.execute_claim(
            claim["id"], sidecar=sidecar, db_path=self.db_path,
            confirmer=always_confirm,
            finder=lambda ref_, to, amount, asset: "ChainSig1",
            now=T0 + 10_000)
        self.assertEqual(sidecar.transfers, [])  # adopted, not sent
        self.assertEqual(done["state"], "CONFIRMED")
        self.assertEqual(done["payout_tx_sig"], "ChainSig1")


# --- finding 3: rake + refunds ----------------------------------------------

class TestRakeAdoption(SettlementTestCase):
    def test_rake_crash_after_send_is_adopted_not_resent(self):
        self.play_season()
        crash = CrashAfterSendSidecar()
        with self.assertRaises(solana_client.SidecarError):
            settlement.settle_league(
                self.league["id"], sidecar=crash, db_path=self.db_path,
                now=T0 + 300, confirmer=always_confirm)
        self.assertEqual(len(crash.transfers), 1)
        self.assertEqual(crash.transfers[0]["kind"], "RAKE")
        self.assertEqual(crash.transfers[0]["memo"],
                         f"FB-RAKE:{self.league['id']}")
        row = [r for r in ledger.list_rows(self.league["id"],
                                           db_path=self.db_path)
               if r["kind"] == "RAKE"][0]
        self.assertEqual(row["state"], "PENDING")
        crash.armed = False
        result = settlement.settle_league(
            self.league["id"], sidecar=crash, db_path=self.db_path,
            now=T0 + 400, confirmer=always_confirm,
            finder=chain_finder(crash))
        self.assertEqual(len(crash.transfers), 1)  # adopted
        self.assertEqual(result["rake_state"], "CONFIRMED")
        self.assertEqual(result["rake_tx"], crash.chain[0][1])
        self.assertEqual(result["state"], "SETTLED")
        self.assertEqual(len(result["claims"]), 3)


class TestRefundAdoption(AuditTestCase):
    def _paid_lobby(self, players=3):
        league = leagues.create_league(
            P1, "Refund Audit", entry_amount=5, entry_asset="USDC",
            max_players=8, db_path=self.db_path, now=T0)
        for i, w in enumerate(PLAYERS[:players]):
            leagues.record_paid_entry(league["id"], w, f"EntryTx{i}",
                                      ENTRY, db_path=self.db_path,
                                      now=T0)
        return league

    def test_refund_crash_after_send_is_adopted_not_resent(self):
        league = self._paid_lobby()
        leagues.cancel_league(league["id"], P1, db_path=self.db_path)
        crash = CrashAfterSendSidecar()
        with self.assertRaises(solana_client.SidecarError):
            settlement.refund_league(
                league["id"], sidecar=crash, db_path=self.db_path,
                now=T0 + 10, confirmer=always_confirm)
        self.assertEqual(len(crash.transfers), 1)
        crash.armed = False
        result = settlement.refund_league(
            league["id"], sidecar=crash, db_path=self.db_path,
            now=T0 + 20, confirmer=always_confirm,
            finder=chain_finder(crash))
        self.assertEqual(len(result["refunds"]), 3)
        self.assertEqual(len(crash.transfers), 3)  # 1 adopted + 2 sent
        rows = ledger.list_rows(league["id"], db_path=self.db_path)
        refunds = [r for r in rows if r["kind"] == "REFUND"]
        self.assertEqual(len(refunds), 3)
        self.assertTrue(all(r["state"] == "CONFIRMED" for r in refunds))
        self.assertTrue(all(r["ref"] for r in refunds))
        acct = ledger.pot_accounting(league["id"], db_path=self.db_path)
        self.assertEqual(acct["balance"], 0)


class TestDuelDrawRefundAdoption(DuelTestCase):
    def test_draw_refund_crash_after_send_is_adopted(self):
        did, _t, _l = self._locked_duel(
            {DUEL_P1: FLATS[0:5], DUEL_P2: FLATS[5:10]})
        lifecycle.close_round(did, 1, self.cg, db_path=self.db_path,
                              now=T0 + 60)
        crash = CrashAfterSendSidecar()
        with self.assertRaises(solana_client.SidecarError):
            duels.settle_duel(did, sidecar=crash, db_path=self.db_path,
                              now=T0 + 120, confirmer=duel_confirm)
        self.assertEqual(len(crash.transfers), 1)
        crash.armed = False
        result = duels.settle_duel(
            did, sidecar=crash, db_path=self.db_path, now=T0 + 180,
            confirmer=duel_confirm, finder=chain_finder(crash))
        self.assertEqual(result["outcome"], "DRAW")
        self.assertEqual(len(crash.transfers), 2)  # 1 adopted + 1 sent
        acct = ledger.pot_accounting(did, db_path=self.db_path)
        self.assertEqual(acct["balance"], 0)


# --- finding 4: dispute chain -------------------------------------------------

class TestDisputeChainConsistency(LifecycleTestCase):
    def test_crosscheck_resolution_rechains_next_round_open(self):
        lid = self.league["id"]
        # Dispute the round-1 close (the Day-6 Stellar pattern):
        # primary 101.5 vs cross-check 110.0.
        self.cg.history_override[("g00", "14-11-2023")] = 110.0
        result = self.close(1)
        self.assertEqual(result["status"], "paused_dispute")
        self.assertEqual(result["disputed"], ["cg:g00"])
        open2 = {r["asset_key"]: r for r in
                 lifecycle.snapshots.snapshot_rows(
                     lid, "OPEN", 2, db_path=self.db_path)}
        self.assertAlmostEqual(open2["cg:g00"]["price_usd"], 101.5)
        done = lifecycle.resolve_dispute(
            lid, 1, self.cg, choice="crosscheck",
            db_path=self.db_path, now=T0 + 70)
        self.assertEqual(done["status"], "closed")
        close1 = {r["asset_key"]: r for r in
                  lifecycle.snapshots.snapshot_rows(
                      lid, "CLOSE", 1, db_path=self.db_path)}
        open2 = {r["asset_key"]: r for r in
                 lifecycle.snapshots.snapshot_rows(
                     lid, "OPEN", 2, db_path=self.db_path)}
        self.assertEqual(close1["cg:g00"]["price_usd"], 110.0)
        # The chain holds: round 2 is measured from the ADOPTED
        # close, not the stale pre-dispute base.
        self.assertEqual(open2["cg:g00"]["price_usd"], 110.0)
        self.assertEqual(open2["cg:g00"]["disputed"], 0)
        self.assertIn("admin resolution",
                      open2["cg:g00"]["source_step"])
        self.close(2)
        report = verify_mod.build_verification(lid, db_path=self.db_path)
        checks = {c["name"]: c["ok"] for c in report["checks"]}
        self.assertTrue(checks["snapshot_archives"], checks)
        self.assertTrue(report["ok"],
                        [c for c in report["checks"] if not c["ok"]])


# --- finding 5: sidecar fails closed ------------------------------------------

class TestSidecarFailsClosed(unittest.TestCase):
    def test_sidecar_refuses_to_start_without_a_token(self):
        sidecar_js = Path(__file__).resolve().parent.parent \
            / "solana-sidecar" / "index.js"
        env = {k: v for k, v in os.environ.items()
               if k != "SIDECAR_TOKEN"}
        proc = subprocess.run(
            ["node", str(sidecar_js)], env=env, capture_output=True,
            text=True, timeout=30)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("SIDECAR_TOKEN", proc.stderr)

    def test_client_refuses_to_call_without_a_token(self):
        client = solana_client.SidecarClient(token="")
        with self.assertRaises(solana_client.SidecarError):
            client.transfer(P1, "1", "USDC", kind="PAYOUT",
                            memo="FB-PAY:1")


# --- finding 6: stranded payments ----------------------------------------------

class TestStrandedPayments(AuditTestCase):
    def _mock_payment(self, signature):
        return mock.patch.object(
            solana_client, "find_entry_payment",
            return_value={"signature": signature,
                          "amount_base": ENTRY, "asset": "USDC"})

    def test_unseatable_payment_is_recorded_and_refunded(self):
        league = leagues.create_league(
            P1, "Stranded Audit", entry_amount=5, entry_asset="USDC",
            max_players=4, db_path=self.db_path, now=T0)
        lid = league["id"]
        for i, w in enumerate(PLAYERS):
            leagues.record_paid_entry(lid, w, f"EntryTx{i}", ENTRY,
                                      db_path=self.db_path, now=T0)
        # League filled and left LOBBY; a fifth verified payment
        # still arrives in the pot.
        with self._mock_payment("StrandedTx1"):
            result = leagues.verify_and_record_entry(
                lid, P5, db_path=self.db_path)
        self.assertTrue(result["stranded"])
        rows = ledger.list_rows(lid, db_path=self.db_path)
        stranded = [r for r in rows if r["kind"] == "STRANDED"]
        self.assertEqual(len(stranded), 1)
        self.assertEqual(stranded[0]["wallet"], P5)
        # Reconciliation (§4.5) holds with the stranded money in.
        acct = ledger.pot_accounting(lid, db_path=self.db_path)
        self.assertEqual(acct["inflows"], 5 * ENTRY)
        self.assertEqual(acct["balance"], 5 * ENTRY)
        self.assertEqual(acct["stranded"], ENTRY)
        # ...but stranded money is never prize money.
        league = leagues.get_league(lid, db_path=self.db_path)
        self.assertEqual(settlement.league_pot(league,
                                               db_path=self.db_path),
                         4 * ENTRY)
        # Re-polling the same payment does not duplicate the row.
        with self._mock_payment("StrandedTx1"):
            again = leagues.verify_and_record_entry(
                lid, P5, db_path=self.db_path)
        self.assertTrue(again["stranded"])
        self.assertEqual(
            len([r for r in ledger.list_rows(lid, db_path=self.db_path)
                 if r["kind"] == "STRANDED"]), 1)
        # The refund runner returns it automatically.
        sidecar = MoneySidecar()
        actions = settlement.refund_stranded_payments(
            sidecar=sidecar, db_path=self.db_path, now=T0 + 100,
            confirmer=always_confirm)
        self.assertEqual([a["action"] for a in actions],
                         ["stranded_refunded"])
        self.assertEqual(len(sidecar.transfers), 1)
        tx = sidecar.transfers[0]
        self.assertEqual((tx["to"], tx["amount"], tx["kind"]),
                         (P5, "5", "REFUND"))
        self.assertEqual(tx["memo"],
                         ledger.outflow_ref("REFUND", stranded[0]["id"]))
        acct = ledger.pot_accounting(lid, db_path=self.db_path)
        self.assertEqual(acct["balance"], 4 * ENTRY)
        self.assertEqual(acct["stranded"], 0)
        # A second sweep sends nothing.
        actions = settlement.refund_stranded_payments(
            sidecar=sidecar, db_path=self.db_path, now=T0 + 200,
            confirmer=always_confirm)
        self.assertEqual(actions, [])
        self.assertEqual(len(sidecar.transfers), 1)

    def test_duplicate_payment_from_a_seated_wallet_is_stranded(self):
        league = leagues.create_league(
            P1, "Stranded Dup", entry_amount=5, entry_asset="USDC",
            max_players=8, db_path=self.db_path, now=T0)
        lid = league["id"]
        leagues.record_paid_entry(lid, P1, "EntryTx0", ENTRY,
                                  db_path=self.db_path, now=T0)
        with self._mock_payment("DupTx9"):
            result = leagues.verify_and_record_entry(
                lid, P1, db_path=self.db_path)
        self.assertTrue(result["stranded"])
        rows = ledger.list_rows(lid, db_path=self.db_path)
        self.assertEqual(
            len([r for r in rows if r["kind"] == "ENTRY"]), 1)
        self.assertEqual(
            len([r for r in rows if r["kind"] == "STRANDED"]), 1)


# --- finding 7: seat-capacity race ----------------------------------------------

class TestSeatRace(AuditTestCase):
    def test_concurrent_paid_entries_never_overshoot_capacity(self):
        league = leagues.create_league(
            P1, "Seat Race", entry_amount=5, entry_asset="USDC",
            max_players=4, db_path=self.db_path, now=T0)
        lid = league["id"]
        outcomes = run_concurrently(
            lambda i: leagues.record_paid_entry(
                lid, f"RaceWallet{i}", f"RaceTx{i}", ENTRY,
                db_path=self.db_path, now=T0),
            n=8)
        oks = [o for o in outcomes if o[0] == "ok"]
        errs = [o[1] for o in outcomes if o[0] == "err"]
        self.assertEqual(len(oks), 4)
        self.assertEqual(len(errs), 4)
        self.assertTrue(all(isinstance(e, leagues.LeagueError)
                            for e in errs))
        self.assertEqual(leagues.player_count(lid, db_path=self.db_path),
                         4)

    def test_concurrent_free_joins_never_overshoot_capacity(self):
        league = leagues.create_league(
            P1, "Free Seat Race", max_players=4, db_path=self.db_path,
            now=T0)
        lid = league["id"]
        outcomes = run_concurrently(
            lambda i: leagues.join_free(lid, f"FreeWallet{i}",
                                        db_path=self.db_path, now=T0),
            n=8)
        oks = [o for o in outcomes if o[0] == "ok"]
        self.assertEqual(len(oks), 4)
        self.assertEqual(leagues.player_count(lid, db_path=self.db_path),
                         4)


# --- finding 8: entry-poller pagination ------------------------------------------

class TestEntryPollerPagination(unittest.TestCase):
    def test_poller_paginates_past_reference_key_spam(self):
        spam = [f"spam{i}" for i in range(50)]
        txs = {s: usdc_tx(memo=False) for s in spam}
        txs["real-payment"] = usdc_tx()

        def fake_sigs(address, limit=50, url=None, before=None):
            if before is None:
                return [{"signature": s, "err": None} for s in spam]
            if before == spam[-1]:
                return [{"signature": "real-payment", "err": None}]
            return []

        with mock.patch.object(solana_client,
                               "get_signatures_for_address", fake_sigs), \
                mock.patch.object(
                    solana_client, "get_transaction",
                    lambda sig, url=None: txs[sig]):
            found = solana_client.find_entry_payment(POLL_LEAGUE,
                                                     POLL_PLAYER)
        self.assertIsNotNone(found)
        self.assertEqual(found["amount_base"], 10_000_000)

    def test_poller_scan_is_bounded(self):
        calls = {"tx": 0}
        counter = {"page": 0}

        def fake_sigs(address, limit=50, url=None, before=None):
            counter["page"] += 1
            base = counter["page"] * 1000
            return [{"signature": f"spam{base + i}", "err": None}
                    for i in range(limit)]

        def fake_tx(sig, url=None):
            calls["tx"] += 1
            return usdc_tx(memo=False)

        with mock.patch.object(solana_client,
                               "get_signatures_for_address", fake_sigs), \
                mock.patch.object(solana_client, "get_transaction",
                                  fake_tx):
            found = solana_client.find_entry_payment(POLL_LEAGUE,
                                                     POLL_PLAYER)
        self.assertIsNone(found)
        self.assertLessEqual(calls["tx"], 500)


# --- finding 9: swap-cap race ------------------------------------------------------

class TestSwapCapRace(TransferTestCase):
    def test_concurrent_swaps_cannot_exceed_the_cap(self):
        self.open_window()
        lid = self.league["id"]
        transfers.make_swap(lid, P1, GROWERS[5], EXTRA[0],
                            cg_client=self.cg, db_path=self.db_path,
                            now=T0 + 130)
        attempts = [(GROWERS[6], EXTRA[1]), (GROWERS[7], EXTRA[2])]
        outcomes = run_concurrently(
            lambda i: transfers.make_swap(
                lid, P1, attempts[i][0], attempts[i][1],
                cg_client=self.cg, db_path=self.db_path, now=T0 + 140),
            n=2)
        oks = [o for o in outcomes if o[0] == "ok"]
        errs = [o[1] for o in outcomes if o[0] == "err"]
        self.assertEqual(len(oks), 1)
        self.assertEqual(len(errs), 1)
        self.assertIsInstance(errs[0], transfers.SwapError)
        self.assertEqual(
            len(transfers.list_swaps(lid, wallet=P1,
                                     db_path=self.db_path)), 2)


# --- product bug: round-1 boost ------------------------------------------------------

class TestRoundOneBoost(LifecycleTestCase):
    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self._env = dict(os.environ)
        os.environ["DEMO_MODE"] = "1"
        os.environ["DEMO_ROUND_MINUTES"] = "1"
        os.environ["DEMO_PICK_SECONDS"] = "5"
        os.environ["DEMO_CAPTAIN_SECONDS"] = "30"
        self.cg = FixtureCG()
        self.sidecar = FakeSidecar()
        self._seed_catalogue()

    def test_round_one_boost_arms_during_the_draft(self):
        league = leagues.create_league(PLAYERS[0], "Boost Audit",
                                       max_players=4,
                                       db_path=self.db_path, now=T0)
        lid = league["id"]
        # Still LOBBY (one player): too early to arm.
        with self.assertRaises(lifecycle.LifecycleError):
            lifecycle.arm_boost(lid, P1, 1, db_path=self.db_path, now=T0)
        for w in PLAYERS:
            leagues.join_free(lid, w, db_path=self.db_path, now=T0)
        self.assertEqual(
            leagues.get_league(lid, db_path=self.db_path)["state"],
            "DRAFTING")
        # The draft is running and round 1 has not opened: arming
        # works (this was impossible before the fix).
        armed = lifecycle.arm_boost(lid, P1, 1, db_path=self.db_path,
                                    now=T0)
        self.assertEqual(armed["round_no"], 1)
        draft.ensure_draft(lid, db_path=self.db_path, now=T0)
        plan = {w: list(keys) for w, keys in PLAN.items()}
        for _ in range(40):
            state = draft.draft_state(lid, db_path=self.db_path, now=T0,
                                      sidecar=self.sidecar)
            wallet = state["turn"]["wallet"]
            draft.make_pick(lid, wallet, plan[wallet].pop(0),
                            db_path=self.db_path, now=T0)
        for w in PLAYERS:
            draft.set_captain(lid, w, CAPTAINS[w], db_path=self.db_path,
                              now=T0, sidecar=self.sidecar,
                              cg_client=self.cg)
        result = lifecycle.close_round(lid, 1, self.cg,
                                       db_path=self.db_path, now=T0 + 60)
        # P1's unboosted round-1 score is +1.50%; armed -> +3.00%.
        self.assertAlmostEqual(result["scores"][P1], 3.0, places=6)
        self.assertAlmostEqual(result["scores"][P2], -1.0, places=6)


if __name__ == "__main__":
    unittest.main()
