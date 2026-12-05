"""Fantasy Bags — scoring + money splits (spec §4.3, §2.8).

Day 3 lands the pure money math: the rake and the 60/30/10 prize
split, with the tie rule. Everything here is a pure function over
INTEGER smallest units (lamports / 10^-6 USDC) — no floats, no DB,
no clock — so the settlement numbers are exactly reproducible and
unit-testable against the spec's worked examples.

Rounding (§4.3): rake = floor(pot x 0.10); the split floors each
share and any sub-unit remainder goes to 1st place, so the parts
always sum back to the pot exactly. Ties (§2.8): players tied for
a paid place split the combined shares of the places they occupy
equally; indivisible remainder units go one each to the tied
players in standing order (deterministic, published).
"""

RAKE_NUM, RAKE_DEN = 10, 100  # 10% — §4.2, fixed, published
PLACE_SHARES = ((60, 100), (30, 100), (10, 100))  # 1st / 2nd / 3rd


def compute_split(pot_base, paid=True):
    """Split a pot into (rake, [1st, 2nd, 3rd]) in smallest units.

    pot_base: total verified entries (paid) or the seed (free).
    Free leagues have no rake (§4.2) — the whole pot is the prize
    pool. The three prizes always sum to pot - rake exactly.
    """
    pot = int(pot_base)
    if pot < 0:
        raise ValueError("pot cannot be negative")
    rake = (pot * RAKE_NUM) // RAKE_DEN if paid else 0
    pool = pot - rake
    second = (pool * PLACE_SHARES[1][0]) // PLACE_SHARES[1][1]
    third = (pool * PLACE_SHARES[2][0]) // PLACE_SHARES[2][1]
    first = pool - second - third  # remainder dust goes to 1st (§4.3)
    return rake, [first, second, third]


def prizes_for_standings(groups, pot_base, paid=True):
    """Assign claimable prize amounts for a finished season.

    groups: final standings as a list of tied groups, best first —
    e.g. [["A"], ["B", "C"], ["D"]] means A won, B and C tied for
    2nd, D was 4th (unpaid). Returns (rake, {wallet: (place,
    amount)}) where place is the best place the group occupies.

    Only the first three places pay (§4.3). A tied group occupying
    places p..p+n-1 splits the combined shares of those places
    (clipped at 3rd) equally (§2.8). The rake is computed on the
    pot before any split, so ties never change the rake.
    """
    rake, shares = compute_split(pot_base, paid=paid)
    prizes = {}
    place = 1
    for group in groups:
        if place > 3:
            break
        span = shares[place - 1 : min(place - 1 + len(group), 3)]
        combined = sum(span)
        each, remainder = divmod(combined, len(group))
        for i, wallet in enumerate(group):
            amount = each + (1 if i < remainder else 0)
            if amount > 0:
                prizes[wallet] = (place, amount)
        place += len(group)
    return rake, prizes
