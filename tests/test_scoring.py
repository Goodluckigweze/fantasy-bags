"""Tests: scoring maths (spec §2.2, §2.8, §10.4).

Hand-computed fixtures only — every expected number below is
worked out in the comment beside it, never derived from the code
under test.
"""
import unittest

from app import scoring


def entries(returns_weights):
    return [{"return": r, "weight": w} for r, w in returns_weights]


class TestPickReturn(unittest.TestCase):
    def test_basic(self):
        self.assertAlmostEqual(scoring.pick_return(100.0, 110.0), 0.10)
        self.assertAlmostEqual(scoring.pick_return(100.0, 90.0), -0.10)
        self.assertAlmostEqual(scoring.pick_return(50.0, 50.0), 0.0)

    def test_missing_or_bad_prices_are_none(self):
        self.assertIsNone(scoring.pick_return(None, 100.0))
        self.assertIsNone(scoring.pick_return(100.0, None))
        self.assertIsNone(scoring.pick_return(0.0, 100.0))
        self.assertIsNone(scoring.pick_return(-5.0, 100.0))


class TestBagScore(unittest.TestCase):
    def test_captain_double_weight(self):
        # 10 picks all +10%, one of them captain (weight 2):
        # (9 x 0.10 + 2 x 0.10) / 11 = 1.10 / 11 = +10.00%.
        bag = entries([(0.10, 1)] * 9 + [(0.10, 2)])
        self.assertAlmostEqual(scoring.bag_score(bag), 10.0)

    def test_mixed_bag_hand_computed(self):
        # Captain +20% (w2), one pick +10%, one pick -10%, seven flat:
        # (2x0.20 + 0.10 - 0.10 + 0) / 11 = 0.40/11 = +3.6363...%.
        bag = entries([(0.20, 2), (0.10, 1), (-0.10, 1)] + [(0.0, 1)] * 7)
        self.assertAlmostEqual(scoring.bag_score(bag), 0.40 / 11 * 100)

    def test_bag_value_usd(self):
        # Same bag: 1000 x (2x1.20 + 1.10 + 0.90 + 7x1.00) = $11,400.
        bag = entries([(0.20, 2), (0.10, 1), (-0.10, 1)] + [(0.0, 1)] * 7)
        self.assertAlmostEqual(scoring.bag_value_usd(bag), 11400.0)
        # A flat 11-unit bag is worth exactly its $11,000 of paper.
        flat = entries([(0.0, 1)] * 9 + [(0.0, 2)])
        self.assertAlmostEqual(scoring.bag_value_usd(flat), 11000.0)

    def test_duel_bag_is_plain_mean(self):
        # Duels: 5 picks, no captain — (0.10+0.20+0-0.10+0.05)/5 = 5%.
        bag = entries([(0.10, 1), (0.20, 1), (0.0, 1), (-0.10, 1),
                       (0.05, 1)])
        self.assertAlmostEqual(scoring.bag_score(bag), 5.0)

    def test_empty_bag_rejected(self):
        with self.assertRaises(ValueError):
            scoring.bag_score([])


class TestStandingsGroups(unittest.TestCase):
    def test_ties_group_at_two_decimals(self):
        scores = {"A": 10.001, "B": 10.004, "C": 5.0, "D": 5.0,
                  "E": -1.0}
        groups = scoring.standings_groups(scores)
        # A and B tie at 10.00 (B first on the unrounded score);
        # C and D tie at 5.00; E alone.
        self.assertEqual(groups, [["B", "A"], ["C", "D"], ["E"]])

    def test_groups_feed_the_split_rule(self):
        # §2.8 through prizes_for_standings: pot 40 USDC, paid.
        # rake 4.00; shares 21.60 / 10.80 / 3.60.
        # B+A tied 1st: split (21.60+10.80)/2 = 16.20 each.
        # C+D tied for 3rd (places 3-4, clipped at 3rd): 3.60/2 = 1.80.
        groups = [["B", "A"], ["C", "D"], ["E"]]
        rake, prizes = scoring.prizes_for_standings(groups, 40_000_000)
        self.assertEqual(rake, 4_000_000)
        self.assertEqual(prizes["B"], (1, 16_200_000))
        self.assertEqual(prizes["A"], (1, 16_200_000))
        self.assertEqual(prizes["C"], (3, 1_800_000))
        self.assertEqual(prizes["D"], (3, 1_800_000))
        self.assertNotIn("E", prizes)
        total = rake + sum(a for _p, a in prizes.values())
        self.assertEqual(total, 40_000_000)


if __name__ == "__main__":
    unittest.main()
