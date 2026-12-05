"""Tests: the 2026-12-05 deployed trophy failure and its fix.

Root cause (see ~/workspace/longtail/trophy_investigation.md):
the codespace sidecar ran without TROPHY_METADATA_BASE_URL —
`solana-sidecar/codespace-setup.js` never wrote it into the
generated env.sh, while the local stack's fb-env.sh sets it.
`/mint-trophy` therefore returned HTTP 500 on every call,
settlement recorded `trophy_error` and completed without a
trophies row, and Verify showed exactly one red check
("no trophy row for the champion") on an otherwise perfect
season — the live Staging Cup (lg-f280ba52) symptom, 6/7 green.

These tests pin three things:

  1. A mint failure at settlement reproduces the live symptom
     exactly: money settles, the league lands SETTLED, no trophy
     row exists, and Verify's trophy check is the ONLY red check.
  2. The backfill path works: re-running settlement on the
     SETTLED league with a working mint records the trophy and
     turns the check green, without moving money twice.
  3. The codespace env generator writes TROPHY_METADATA_BASE_URL
     (the config regression that caused the failure).
"""
import os
import unittest

from app import db as dbmod, solana_client, verify
from tests.test_settlement import MoneySidecar, SettlementTestCase
from tests.test_verify import VerifyTestCase, check

REPO = os.path.join(os.path.dirname(__file__), "..")

# What SidecarClient._call raises when the sidecar answers the
# /mint-trophy POST with the HTTP 500 the missing variable causes.
DEPLOYED_MINT_ERROR = (
    "sidecar POST /mint-trophy failed:"
    " HTTP Error 500: Internal Server Error")


class FlakyMintSidecar(MoneySidecar):
    """MoneySidecar whose trophy mint fails (the deployed 500)
    until `fail_mints` is cleared — the env fix arriving."""

    def __init__(self):
        super().__init__()
        self.fail_mints = True
        self.mint_attempts = 0

    def mint_trophy(self, to, metadata):
        self.mint_attempts += 1
        if self.fail_mints:
            raise solana_client.SidecarError(DEPLOYED_MINT_ERROR)
        return super().mint_trophy(to, metadata)


class TrophyFailureTestCase(VerifyTestCase):
    def setUp(self):
        super().setUp()
        # Swap in the failing mint after the league is locked;
        # every other sidecar surface behaves normally.
        self.sidecar = FlakyMintSidecar()


class TestMintFailureReproducesLiveSymptom(TrophyFailureTestCase):
    def test_failed_mint_settles_money_but_no_trophy(self):
        self.play_season()
        result = self.settle()
        # Settlement completes and the money is exactly right.
        league = self._league_row()
        self.assertEqual(league["state"], "SETTLED")
        self.assertEqual(result["rake"], 2_000_000)
        self.assertEqual(len(result["claims"]), 3)
        # The trophy is missing, and the failure is on the record.
        self.assertIsNone(result["trophy"])
        self.assertIn("/mint-trophy", result["trophy_error"])
        self.assertEqual(self.sidecar.mint_attempts, 1)
        conn = dbmod.connect(self.db_path)
        rows = conn.execute(
            "SELECT * FROM trophies WHERE league_id=?",
            (self.league["id"],)).fetchall()
        self.assertEqual(rows, [])

    def test_verify_shows_only_the_trophy_check_red(self):
        report = self.settled_report()
        self.assertFalse(report["ok"])
        red = [c["name"] for c in report["checks"] if not c["ok"]]
        self.assertEqual(red, ["trophy"])
        trophy_check = check(report, "trophy")
        self.assertEqual(trophy_check["detail"],
                         "no trophy row for the champion")
        self.assertIsNone(report["trophy"])

    def _league_row(self):
        from app import leagues
        return leagues.get_league(self.league["id"],
                                  db_path=self.db_path)


class TestTrophyBackfillOnResettle(TrophyFailureTestCase):
    def test_resettle_after_fix_records_trophy(self):
        self.play_season()
        first = self.settle()
        self.assertIsNone(first["trophy"])
        # The env fix lands; settlement re-runs on the SETTLED
        # league (settle_league's fill-missing-pieces contract).
        self.sidecar.fail_mints = False
        second = self.settle()
        self.assertIsNotNone(second["trophy"])
        self.assertEqual(second["trophy"]["asset_id"], "FakeAssetId")
        conn = dbmod.connect(self.db_path)
        rows = conn.execute(
            "SELECT * FROM trophies WHERE league_id=?",
            (self.league["id"],)).fetchall()
        self.assertEqual(len(rows), 1)
        # Money did not move twice: still exactly one rake transfer.
        self.assertEqual(len(self.sidecar.transfers), 1)
        report = verify.build_verification(
            self.league["id"], db_path=self.db_path)
        self.assertTrue(check(report, "trophy")["ok"])


class TestCodespaceTrophyEnv(unittest.TestCase):
    """The config regression guard: the codespace env generator
    must write TROPHY_METADATA_BASE_URL into env.sh, or the
    deployed sidecar refuses every trophy mint (HTTP 500)."""

    def test_codespace_setup_writes_trophy_metadata_base_url(self):
        with open(os.path.join(
                REPO, "solana-sidecar", "codespace-setup.js")) as f:
            source = f.read()
        env_block = source[source.index("const env = {"):]
        env_block = env_block[:env_block.index("};")]
        self.assertIn("TROPHY_METADATA_BASE_URL", env_block)
        self.assertIn("raw.githubusercontent.com/Goodluckigweze/"
                      "fantasy-bags/main/trophies", env_block)


if __name__ == "__main__":
    unittest.main()
