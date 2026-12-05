"""Tests: rake + 60/30/10 split math (spec §4.3) and the tie rule
(§2.8). All amounts are integer smallest units (USDC 10^-6 here),
and every case checks the parts sum back to the pot exactly.
"""
import unittest

from app import scoring

USDC = 1_000_000


class TestComputeSplit(unittest.TestCase):
    def test_spec_worked_example_ten_by_ten(self):
        # §4.3 via the Day-3 brief: 10 players x $10 -> $100 pot ->
        # $10 rake -> $54 / $27 / $9.
        rake, prizes = scoring.compute_split(100 * USDC)
        self.assertEqual(rake, 10 * USDC)
        self.assertEqual(prizes, [54 * USDC, 27 * USDC, 9 * USDC])
        self.assertEqual(rake + sum(prizes), 100 * USDC)

    def test_spec_demo_league_example(self):
        # §4.3: 8 players x $5 = $40 pot -> $4 rake -> $21.60/$10.80/$3.60.
        rake, prizes = scoring.compute_split(40 * USDC)
        self.assertEqual(rake, 4 * USDC)
        self.assertEqual(
            prizes,
            [21_600_000, 10_800_000, 3_600_000],
        )

    def test_three_player_minimum_league(self):
        # Smallest payable league: 3 x $1 = $3 pot.
        rake, prizes = scoring.compute_split(3 * USDC)
        self.assertEqual(rake, 300_000)
        self.assertEqual(sum(prizes), 3 * USDC - 300_000)
        self.assertTrue(all(p > 0 for p in prizes))
        self.assertEqual(prizes[0] > prizes[1] > prizes[2], True)

    def test_free_league_no_rake(self):
        rake, prizes = scoring.compute_split(50 * USDC, paid=False)
        self.assertEqual(rake, 0)
        self.assertEqual(sum(prizes), 50 * USDC)

    def test_rounding_remainder_goes_to_first(self):
        # A pot that does not divide cleanly: parts still sum exactly
        # and 1st absorbs the dust (§4.3).
        pot = 100 * USDC + 7
        rake, prizes = scoring.compute_split(pot)
        self.assertEqual(rake + sum(prizes), pot)
        pool = pot - rake
        self.assertEqual(prizes[1], pool * 30 // 100)
        self.assertEqual(prizes[2], pool * 10 // 100)
        self.assertEqual(prizes[0], pool - prizes[1] - prizes[2])

    def test_zero_and_negative(self):
        rake, prizes = scoring.compute_split(0)
        self.assertEqual((rake, prizes), (0, [0, 0, 0]))
        with self.assertRaises(ValueError):
            scoring.compute_split(-1)


class TestTieSplits(unittest.TestCase):
    def test_two_way_tie_for_second(self):
        # §2.8 example: two players tied 2nd split the 30% + 10%
        # shares = 20% of the prize pool each.
        rake, prizes = scoring.prizes_for_standings(
            [["A"], ["B", "C"], ["D"]], 100 * USDC)
        self.assertEqual(rake, 10 * USDC)
        self.assertEqual(prizes["A"], (1, 54 * USDC))
        self.assertEqual(prizes["B"], (2, 18 * USDC))
        self.assertEqual(prizes["C"], (2, 18 * USDC))
        self.assertNotIn("D", prizes)
        self.assertEqual(sum(a for _, a in prizes.values()), 90 * USDC)

    def test_two_way_tie_for_first(self):
        rake, prizes = scoring.prizes_for_standings(
            [["A", "B"], ["C"], ["D"]], 100 * USDC)
        # Combined 60% + 30% = 90% of the $90 pool = $81 -> $40.50 each.
        self.assertEqual(prizes["A"], (1, 40_500_000))
        self.assertEqual(prizes["B"], (1, 40_500_000))
        self.assertEqual(prizes["C"], (3, 9 * USDC))
        self.assertEqual(rake, 10 * USDC)

    def test_three_way_tie_for_first(self):
        rake, prizes = scoring.prizes_for_standings(
            [["A", "B", "C"], ["D"]], 100 * USDC)
        # Whole pool split three ways: $30 each.
        for w in ("A", "B", "C"):
            self.assertEqual(prizes[w], (1, 30 * USDC))
        self.assertNotIn("D", prizes)

    def test_tie_remainder_units_deterministic(self):
        # Pool with indivisible units: total paid out still equals
        # the pool exactly, dust goes in standing order.
        pot = 10 * USDC + 3
        rake, prizes = scoring.prizes_for_standings(
            [["A"], ["B", "C"]], pot)
        self.assertEqual(rake + sum(a for _, a in prizes.values()), pot)

    def test_ties_never_change_rake(self):
        rake_plain, _ = scoring.prizes_for_standings(
            [["A"], ["B"], ["C"]], 77 * USDC)
        rake_tied, _ = scoring.prizes_for_standings(
            [["A", "B", "C"]], 77 * USDC)
        self.assertEqual(rake_plain, rake_tied)


if __name__ == "__main__":
    unittest.main()
