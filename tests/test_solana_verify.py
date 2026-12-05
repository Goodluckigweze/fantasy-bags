"""Tests: entry-payment verification (§3.2 step 4) against
fabricated jsonParsed transactions in the exact shape the devnet
RPC returns — the same parser the payment poller runs live.
"""
import os
import unittest

os.environ.setdefault("POT_WALLET_ADDRESS",
                      "PotWa11et11111111111111111111111111111111111")
os.environ.setdefault("USDC_MINT",
                      "MintUSDC111111111111111111111111111111111111")

from app import solana_client

POT = os.environ["POT_WALLET_ADDRESS"]
MINT = os.environ["USDC_MINT"]
PLAYER = "P1ayerWa11et1111111111111111111111111111111"
REF = "RefKey111111111111111111111111111111111111111"
LEAGUE = {"id": "lg-cafe01", "reference_key": REF,
          "entry_amount": 10_000_000, "entry_asset": "USDC"}


def usdc_tx(pot_delta=10_000_000, player_delta=-10_000_000, memo=True,
            ref=True, err=None):
    keys = [PLAYER, POT] + ([REF] if ref else [])
    instructions = []
    if memo:
        instructions.append({
            "programId": solana_client.MEMO_PROGRAM_ID,
            "parsed": "FB:lg-cafe01",
            "program": "spl-memo",
        })
    instructions.append({
        "program": "spl-token", "programId": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
        "parsed": {"type": "transferChecked",
                   "info": {"amount": "10000000"}},
    })
    return {
        "transaction": {
            "signatures": ["sig-usdc-1"],
            "message": {
                "accountKeys": [{"pubkey": k} for k in keys],
                "instructions": instructions,
            },
        },
        "meta": {
            "err": err,
            "preTokenBalances": [
                {"accountIndex": 1, "mint": MINT, "owner": POT,
                 "uiTokenAmount": {"amount": "0"}},
                {"accountIndex": 0, "mint": MINT, "owner": PLAYER,
                 "uiTokenAmount": {"amount": "50000000"}},
            ],
            "postTokenBalances": [
                {"accountIndex": 1, "mint": MINT, "owner": POT,
                 "uiTokenAmount": {"amount": str(pot_delta)}},
                {"accountIndex": 0, "mint": MINT, "owner": PLAYER,
                 "uiTokenAmount": {"amount": str(50_000_000 + player_delta)}},
            ],
        },
    }


def sol_tx(lamports=250_000_000, dest=POT, source=PLAYER, memo=True):
    league_memo = "FB:lg-cafe01" if memo else "hello"
    return {
        "transaction": {
            "signatures": ["sig-sol-1"],
            "message": {
                "accountKeys": [{"pubkey": k} for k in (source, dest, REF)],
                "instructions": [
                    {"program": "system",
                     "programId": "11111111111111111111111111111111",
                     "parsed": {"type": "transfer",
                                "info": {"source": source,
                                         "destination": dest,
                                         "lamports": lamports}}},
                    {"programId": solana_client.MEMO_PROGRAM_ID,
                     "parsed": league_memo, "program": "spl-memo"},
                ],
            },
        },
        "meta": {"err": None, "preTokenBalances": [], "postTokenBalances": []},
    }


class TestVerifyUsdc(unittest.TestCase):
    def test_valid_entry_verifies(self):
        out = solana_client.verify_entry_tx(usdc_tx(), LEAGUE, PLAYER)
        self.assertEqual(out["amount_base"], 10_000_000)
        self.assertEqual(out["signature"], "sig-usdc-1")

    def test_wrong_amount_rejected(self):
        self.assertIsNone(solana_client.verify_entry_tx(
            usdc_tx(pot_delta=9_000_000, player_delta=-9_000_000),
            LEAGUE, PLAYER))

    def test_missing_memo_rejected(self):
        self.assertIsNone(solana_client.verify_entry_tx(
            usdc_tx(memo=False), LEAGUE, PLAYER))

    def test_missing_reference_key_rejected(self):
        self.assertIsNone(solana_client.verify_entry_tx(
            usdc_tx(ref=False), LEAGUE, PLAYER))

    def test_failed_tx_rejected(self):
        self.assertIsNone(solana_client.verify_entry_tx(
            usdc_tx(err={"InstructionError": [0, "Custom"]}), LEAGUE, PLAYER))

    def test_other_player_rejected(self):
        self.assertIsNone(solana_client.verify_entry_tx(
            usdc_tx(), LEAGUE, "SomeoneElse1111111111111111111111111111"))


class TestVerifySol(unittest.TestCase):
    LEAGUE_SOL = {"id": "lg-cafe01", "reference_key": REF,
                  "entry_amount": 250_000_000, "entry_asset": "SOL"}

    def test_valid_sol_entry_verifies(self):
        out = solana_client.verify_entry_tx(sol_tx(), self.LEAGUE_SOL, PLAYER)
        self.assertEqual(out["amount_base"], 250_000_000)

    def test_wrong_recipient_rejected(self):
        self.assertIsNone(solana_client.verify_entry_tx(
            sol_tx(dest="NotThePot11111111111111111111111111111111"),
            self.LEAGUE_SOL, PLAYER))

    def test_wrong_amount_rejected(self):
        self.assertIsNone(solana_client.verify_entry_tx(
            sol_tx(lamports=1), self.LEAGUE_SOL, PLAYER))


class TestBase58(unittest.TestCase):
    def test_round_trip(self):
        raw = bytes(range(32))
        self.assertEqual(solana_client.b58decode(solana_client.b58encode(raw)),
                         raw)

    def test_known_keypair_pubkey(self):
        # The Day-1 devnet pot wallet, derived from its keypair file.
        path = os.path.expanduser(
            "~/workspace/longtail/fantasy-bags-secrets/pot-devnet.json")
        if not os.path.exists(path):
            self.skipTest("devnet secrets not present on this machine")
        self.assertEqual(
            solana_client.pubkey_from_keypair_file(path),
            "H7msdJHKBbTZtQobYaB7C4CDdMB5ucihUXwsoHsH6whB")


if __name__ == "__main__":
    unittest.main()
