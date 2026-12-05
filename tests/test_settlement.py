"""Tests: Day-6 settlement + claim execution + refunds (spec
§3.5, §3.7, §4.3, §4.4, §6.3, §12 Day 6).

The season fixture is the Day-5 lifecycle fixture (same price
series, hand-computable standings) played as a PAID league:
4 players x 5 USDC = 20,000,000 pot -> rake 2,000,000, pool
18,000,000 -> 1st 10,800,000 / 2nd 5,400,000 / 3rd 1,800,000.

Final standings from the series (per-round: P1 +1.50%, P3
+0.3636%, P4 0%, P2 -1.00%; four rounds): P1 +6.00, P3 +1.4545,
P4 0.00, P2 -4.00 — no ties, so P1/P3/P4 take the prizes.

Claim execution is tested through the FULL path: the real
Ed25519 vector signature from test_claims (claim id 1, league
lg-test01) drives request_claim with the production verifier,
then execute_claim against a counting fake sidecar — a second
request, a replay and a second execution must all resolve to
exactly one transfer.
"""
import os
import tempfile
import unittest

from app import claims, db as dbmod, draft, leagues, ledger
from app import lifecycle, settlement
from tests.test_lifecycle import (CAPTAINS, PLAN, PLAYERS, T0,
                                  FixtureCG, FakeSidecar)

P1, P2, P3, P4 = PLAYERS
HOUSE = "HouseWa11et11111111111111111111111111111111"
ENTRY = 5_000_000  # 5 USDC in smallest units

# The real Ed25519 vector (see tests/test_claims.py): a signature
# by WALLET over the canonical message of claim id 1 in lg-test01.
VECTOR_WALLET = "4pz84KGwid1ehVtPyeBZZDMyrArVEfM9YPmpJFob2F2r"
VECTOR_SIG = bytes.fromhex(
    "79cb250b741df5c9bb2ea41611f4a4583fc35c3268f3f1feb2f8ba462b24cc1d"
    "38fb115a4763a65b0c2a5cf8da30df57b2512ab35ca20d64973b258cda33ff08"
)


def always_confirm(signature):
    return True


def never_confirm(signature):
    return False


class MoneySidecar(FakeSidecar):
    """FakeSidecar + the Day-6 write surface, counting every call."""

    def __init__(self):
        super().__init__()
        self.transfers = []
        self.mints = []

    def transfer(self, to, amount, asset, kind=None, memo=None):
        self.transfers.append({"to": to, "amount": amount,
                               "asset": asset, "kind": kind,
                               "memo": memo})
        return {"signature": f"FakeTx{len(self.transfers)}",
                "status": "confirmed"}

    def mint_trophy(self, to, metadata):
        self.mints.append({"to": to, "metadata": metadata})
        return {"signature": "FakeMintTx", "asset_id": "FakeAssetId",
                "standard": "bubblegum-cnft", "status": "finalized"}


class SettlementTestCase(unittest.TestCase):
    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self._env = dict(os.environ)
        os.environ["DEMO_MODE"] = "1"
        os.environ["DEMO_ROUND_MINUTES"] = "1"
        os.environ["DEMO_PICK_SECONDS"] = "5"
        os.environ["DEMO_CAPTAIN_SECONDS"] = "30"
        os.environ["HOUSE_WALLET_ADDRESS"] = HOUSE
        self.cg = FixtureCG()
        self.sidecar = MoneySidecar()
        self._seed_catalogue()
        self.league = self._locked_paid_league()

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self.db_path + suffix)
            except OSError:
                pass

    def _seed_catalogue(self):
        from tests.test_lifecycle import FALLERS, FLATS, GROWERS
        conn = dbmod.connect(self.db_path)
        for i, key in enumerate(GROWERS + FALLERS + FLATS):
            cg_id = key.split(":", 1)[1]
            conn.execute(
                "INSERT INTO assets(asset_key, kind, cg_id, mint, symbol,"
                " name, image_url, liquidity_usd, priceable, updated_at)"
                " VALUES (?,?,?,?,?,?,NULL,NULL,1,?)",
                (key, "cg", cg_id, None, cg_id.upper(), f"Coin {cg_id}",
                 T0))
            conn.execute(
                "INSERT INTO catalog_prices(asset_key, price_usd,"
                " change_24h_pct, market_cap_usd, fetched_at)"
                " VALUES (?,?,?,?,?)",
                (key, 100.0, 0.0, (100 - i) * 1_000_000.0, T0))
        conn.commit()

    def _locked_paid_league(self):
        league = leagues.create_league(
            P1, "Settlement Test", entry_amount=5, entry_asset="USDC",
            max_players=4, db_path=self.db_path, now=T0)
        lid = league["id"]
        for i, w in enumerate(PLAYERS):
            leagues.record_paid_entry(lid, w, f"EntryTx{i}", ENTRY,
                                      db_path=self.db_path, now=T0)
        league = leagues.get_league(lid, db_path=self.db_path)
        self.assertEqual(league["state"], "DRAFTING")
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
        league = leagues.get_league(lid, db_path=self.db_path)
        self.assertEqual(league["state"], "LIVE")
        return league

    def close(self, round_no):
        return lifecycle.close_round(
            self.league["id"], round_no, self.cg, db_path=self.db_path,
            now=T0 + 60 * round_no)

    def play_season(self):
        for rn in (1, 2, 3, 4):
            self.close(rn)
        league = leagues.get_league(self.league["id"],
                                    db_path=self.db_path)
        self.assertEqual(league["state"], "SETTLING")
        return league

    def settle(self):
        return settlement.settle_league(
            self.league["id"], sidecar=self.sidecar,
            db_path=self.db_path, now=T0 + 300, confirmer=always_confirm)


class TestSettlement(SettlementTestCase):
    def test_prizes_become_claims_rake_moves_trophy_mints(self):
        self.play_season()
        result = self.settle()
        self.assertEqual(result["pot"], 4 * ENTRY)
        self.assertEqual(result["rake"], 2_000_000)
        # Exactly one money transfer at settlement: the rake.
        self.assertEqual(len(self.sidecar.transfers), 1)
        rake_tx = self.sidecar.transfers[0]
        self.assertEqual(rake_tx["to"], HOUSE)
        self.assertEqual(rake_tx["amount"], "2")
        self.assertEqual(rake_tx["asset"], "USDC")
        self.assertEqual(rake_tx["kind"], "RAKE")
        # Claims: exact §4.3 amounts for the frozen standings.
        by_wallet = {c["wallet"]: c for c in result["claims"]}
        self.assertEqual(set(by_wallet), {P1, P3, P4})
        self.assertEqual((by_wallet[P1]["place"], by_wallet[P1]["amount"]),
                         (1, 10_800_000))
        self.assertEqual((by_wallet[P3]["place"], by_wallet[P3]["amount"]),
                         (2, 5_400_000))
        self.assertEqual((by_wallet[P4]["place"], by_wallet[P4]["amount"]),
                         (3, 1_800_000))
        for c in by_wallet.values():
            self.assertEqual(c["state"], "CLAIMABLE")
        # Ledger: 4 ENTRY + 1 RAKE (CONFIRMED), no PAYOUT yet.
        rows = ledger.list_rows(self.league["id"], db_path=self.db_path)
        kinds = [r["kind"] for r in rows]
        self.assertEqual(kinds.count("ENTRY"), 4)
        self.assertEqual(kinds.count("RAKE"), 1)
        self.assertEqual(kinds.count("PAYOUT"), 0)
        rake_row = next(r for r in rows if r["kind"] == "RAKE")
        self.assertEqual(rake_row["state"], "CONFIRMED")
        self.assertEqual(rake_row["tx_sig"], result["rake_tx"])
        # Trophy to the champion.
        self.assertEqual(len(self.sidecar.mints), 1)
        self.assertEqual(self.sidecar.mints[0]["to"], P1)
        self.assertEqual(result["trophy"]["asset_id"], "FakeAssetId")
        league = leagues.get_league(self.league["id"],
                                    db_path=self.db_path)
        self.assertEqual(league["state"], "SETTLED")
        # Pot accounting: 20 in, 2 out (rake), 18 still in pot.
        acct = ledger.pot_accounting(self.league["id"],
                                     db_path=self.db_path)
        self.assertEqual(acct["balance"], 18_000_000)

    def test_settlement_is_idempotent(self):
        self.play_season()
        first = self.settle()
        rows_before = ledger.list_rows(self.league["id"],
                                       db_path=self.db_path)
        second = self.settle()
        self.assertEqual(len(self.sidecar.transfers), 1)  # no 2nd rake
        self.assertEqual(len(self.sidecar.mints), 1)      # no 2nd mint
        self.assertEqual(len(second["claims"]), 3)
        self.assertEqual([c["id"] for c in second["claims"]],
                         [c["id"] for c in first["claims"]])
        rows_after = ledger.list_rows(self.league["id"],
                                      db_path=self.db_path)
        self.assertEqual(len(rows_after), len(rows_before))

    def test_settlement_refused_before_final_close(self):
        self.close(1)
        with self.assertRaises(settlement.SettlementError):
            self.settle()

    def test_dispute_gate_blocks_settlement(self):
        self.play_season()
        conn = dbmod.connect(self.db_path)
        conn.execute(
            "UPDATE round_states SET state='PAUSED_DISPUTE'"
            " WHERE league_id=? AND round_no=4", (self.league["id"],))
        conn.commit()
        with self.assertRaises(settlement.SettlementError) as ctx:
            self.settle()
        self.assertIn("PAUSED_DISPUTE", str(ctx.exception))

    def test_disputed_final_resolves_then_settles(self):
        for rn in (1, 2, 3):
            self.close(rn)
        # Round-4 close disputes on g00's cross-check (§5.3).
        self.cg.history_override[("g00", "15-11-2023")] = 130.0
        result = lifecycle.close_round(
            self.league["id"], 4, self.cg, db_path=self.db_path,
            now=T0 + 240)
        self.assertEqual(result["status"], "paused_dispute")
        league = leagues.get_league(self.league["id"],
                                    db_path=self.db_path)
        self.assertEqual(league["state"], "LIVE")  # never SETTLING
        with self.assertRaises(settlement.SettlementError):
            self.settle()
        # Admin resolution (§8.3) completes the close -> SETTLING,
        # and settlement then proceeds with no DB surgery.
        done = lifecycle.resolve_dispute(
            self.league["id"], 4, self.cg, choice="crosscheck",
            db_path=self.db_path, now=T0 + 250)
        self.assertEqual(done["status"], "season_closed")
        result = self.settle()
        self.assertEqual(result["state"], "SETTLED")
        self.assertEqual(len(result["claims"]), 3)


class TestClaimExecution(unittest.TestCase):
    """The full claim path with the REAL signature vector."""

    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.sidecar = MoneySidecar()
        self.claim = claims.create_claim(
            "lg-test01", VECTOR_WALLET, 1, 54_000_000, "USDC",
            db_path=self.db_path, now=1_800_000_000)
        self.assertEqual(self.claim["id"], 1)  # the vector's claim

    def tearDown(self):
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self.db_path + suffix)
            except OSError:
                pass

    def test_full_execution_exactly_once(self):
        claim, transitioned = claims.request_claim(
            1, VECTOR_WALLET, VECTOR_SIG, db_path=self.db_path,
            now=1_800_000_100)
        self.assertTrue(transitioned)
        done = claims.execute_claim(1, sidecar=self.sidecar,
                                    db_path=self.db_path,
                                    confirmer=always_confirm)
        self.assertEqual(done["state"], "CONFIRMED")
        self.assertEqual(done["payout_tx_sig"], "FakeTx1")
        # Exactly one transfer, of the EXACT prize, to the winner.
        self.assertEqual(len(self.sidecar.transfers), 1)
        tx = self.sidecar.transfers[0]
        self.assertEqual((tx["to"], tx["amount"], tx["asset"]),
                         (VECTOR_WALLET, "54", "USDC"))
        rows = ledger.list_rows("lg-test01", db_path=self.db_path)
        payouts = [r for r in rows if r["kind"] == "PAYOUT"]
        self.assertEqual(len(payouts), 1)
        self.assertEqual(payouts[0]["state"], "CONFIRMED")
        # Replay the signature + re-run the executor: no 2nd move.
        claim, transitioned = claims.request_claim(
            1, VECTOR_WALLET, VECTOR_SIG, db_path=self.db_path,
            now=1_800_000_200)
        self.assertFalse(transitioned)
        claims.execute_claim(1, sidecar=self.sidecar,
                             db_path=self.db_path,
                             confirmer=always_confirm)
        self.assertEqual(len(self.sidecar.transfers), 1)

    def test_bad_signature_leaves_claimable_then_good_one_works(self):
        bad = bytearray(VECTOR_SIG)
        bad[0] ^= 1
        with self.assertRaises(claims.ClaimError):
            claims.request_claim(1, VECTOR_WALLET, bytes(bad),
                                 db_path=self.db_path, now=1_800_000_100)
        claim = claims.get_claim(1, db_path=self.db_path)
        self.assertEqual(claim["state"], "CLAIMABLE")
        # Executing an unrequested claim is refused, no transfer.
        with self.assertRaises(claims.ClaimError):
            claims.execute_claim(1, sidecar=self.sidecar,
                                 db_path=self.db_path,
                                 confirmer=always_confirm)
        self.assertEqual(self.sidecar.transfers, [])
        # The winner just claims again (S12).
        _claim, transitioned = claims.request_claim(
            1, VECTOR_WALLET, VECTOR_SIG, db_path=self.db_path,
            now=1_800_000_200)
        self.assertTrue(transitioned)

    def test_unconfirmed_payout_resumes_without_second_transfer(self):
        claims.request_claim(1, VECTOR_WALLET, VECTOR_SIG,
                             db_path=self.db_path, now=1_800_000_100)
        sent = claims.execute_claim(1, sidecar=self.sidecar,
                                    db_path=self.db_path,
                                    confirmer=never_confirm)
        self.assertEqual(sent["state"], "SENT")
        done = claims.execute_claim(1, sidecar=self.sidecar,
                                    db_path=self.db_path,
                                    confirmer=always_confirm)
        self.assertEqual(done["state"], "CONFIRMED")
        self.assertEqual(len(self.sidecar.transfers), 1)

    def test_confirmation_sweep_finishes_sent_claims(self):
        claims.request_claim(1, VECTOR_WALLET, VECTOR_SIG,
                             db_path=self.db_path, now=1_800_000_100)
        sent = claims.execute_claim(1, sidecar=self.sidecar,
                                    db_path=self.db_path,
                                    confirmer=never_confirm)
        self.assertEqual(sent["state"], "SENT")
        done = claims.confirm_pending_claims(
            db_path=self.db_path, confirmer=always_confirm)
        self.assertEqual([c["id"] for c in done], [1])
        claim = claims.get_claim(1, db_path=self.db_path)
        self.assertEqual(claim["state"], "CONFIRMED")
        self.assertEqual(len(self.sidecar.transfers), 1)


class TestExpiry(SettlementTestCase):
    def test_expiry_writes_unclaimed_disclosure_once(self):
        self.play_season()
        self.settle()
        claim = next(c for c in claims.list_claims(
            league_id=self.league["id"], db_path=self.db_path)
            if c["wallet"] == P3)
        expired = claims.expire_claims(
            db_path=self.db_path, now=claim["expires_at"] + 1)
        self.assertEqual([c["id"] for c in expired],
                         [c["id"] for c in claims.list_claims(
                             league_id=self.league["id"],
                             db_path=self.db_path)])
        rows = ledger.list_rows(self.league["id"], db_path=self.db_path)
        unclaimed = [r for r in rows if r["kind"] == "UNCLAIMED"]
        self.assertEqual(len(unclaimed), 3)  # all three were CLAIMABLE
        self.assertIsNone(unclaimed[0]["tx_sig"])  # disclosure, no tx
        again = claims.expire_claims(
            db_path=self.db_path, now=claim["expires_at"] + 2)
        self.assertEqual(again, [])
        rows = ledger.list_rows(self.league["id"], db_path=self.db_path)
        self.assertEqual(
            len([r for r in rows if r["kind"] == "UNCLAIMED"]), 3)
        acct = ledger.pot_accounting(self.league["id"],
                                     db_path=self.db_path)
        self.assertEqual(acct["unclaimed"], 18_000_000)
        self.assertEqual(acct["balance"], 18_000_000)  # stays in pot


class TestRefunds(unittest.TestCase):
    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self._env = dict(os.environ)
        os.environ["HOUSE_WALLET_ADDRESS"] = HOUSE
        self.sidecar = MoneySidecar()

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self.db_path + suffix)
            except OSError:
                pass

    def _paid_lobby(self, players=3, now=T0):
        league = leagues.create_league(
            P1, "Refund Test", entry_amount=5, entry_asset="USDC",
            max_players=8, db_path=self.db_path, now=now)
        for i, w in enumerate(PLAYERS[:players]):
            leagues.record_paid_entry(league["id"], w, f"EntryTx{i}",
                                      ENTRY, db_path=self.db_path,
                                      now=now)
        return league

    def test_cancelled_league_refunds_every_entry_exactly_once(self):
        league = self._paid_lobby()
        leagues.cancel_league(league["id"], P1, db_path=self.db_path)
        result = settlement.refund_league(
            league["id"], sidecar=self.sidecar, db_path=self.db_path,
            now=T0 + 10, confirmer=always_confirm)
        self.assertEqual(len(result["refunds"]), 3)
        self.assertEqual(len(self.sidecar.transfers), 3)
        for tx in self.sidecar.transfers:
            self.assertEqual((tx["amount"], tx["asset"], tx["kind"]),
                             ("5", "USDC", "REFUND"))
        self.assertEqual({tx["to"] for tx in self.sidecar.transfers},
                         set(PLAYERS[:3]))
        again = settlement.refund_league(
            league["id"], sidecar=self.sidecar, db_path=self.db_path,
            now=T0 + 20, confirmer=always_confirm)
        self.assertEqual(again["refunds"], [])
        self.assertEqual(len(self.sidecar.transfers), 3)
        rows = ledger.list_rows(league["id"], db_path=self.db_path)
        self.assertEqual(
            len([r for r in rows if r["kind"] == "REFUND"]), 3)
        acct = ledger.pot_accounting(league["id"], db_path=self.db_path)
        self.assertEqual(acct["balance"], 0)

    def test_refund_refused_for_live_league(self):
        league = self._paid_lobby()
        with self.assertRaises(settlement.SettlementError):
            settlement.refund_league(
                league["id"], sidecar=self.sidecar,
                db_path=self.db_path, confirmer=always_confirm)

    def test_deadline_runner_cancels_and_refunds(self):
        league = self._paid_lobby(players=2)
        deadline = leagues.get_league(
            league["id"], db_path=self.db_path)["draft_deadline"]
        actions = settlement.run_pending_refunds(
            sidecar=self.sidecar, db_path=self.db_path,
            now=deadline + 1, confirmer=always_confirm)
        kinds = [a["action"] for a in actions]
        self.assertIn("deadline_cancelled", kinds)
        self.assertIn("refunded", kinds)
        self.assertEqual(len(self.sidecar.transfers), 2)
        league = leagues.get_league(league["id"], db_path=self.db_path)
        self.assertEqual(league["state"], "CANCELLED")


if __name__ == "__main__":
    unittest.main()
