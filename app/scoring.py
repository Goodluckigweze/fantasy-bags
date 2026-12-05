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


# --- price maths (§2.2) ---------------------------------------------------
# Pure functions over floats, deliberately separate from the integer
# money math below: prices are floats by nature, prizes are not.
# A bag is a list of entries {"return": r, "weight": w} where the
# weight is in paper units — 1 per pick, 2 for the captain (§2.2),
# so a league bag totals 11 units and a duel bag 5. The round score
# is the weight-averaged return, in percent:
#     score = (Σ w_i x r_i) / (Σ w_i) x 100
# which for a league bag is exactly (Σ r_i + r_captain) / 11 x 100.

def pick_return(open_price, close_price):
    """One pick's return for a period: close/open - 1 (§2.2).
    None when either price is missing or the open is not positive —
    the caller resolves None through the dead-pick rule (§5.4)
    before scoring, never by inventing a number here."""
    if open_price is None or close_price is None:
        return None
    if open_price <= 0:
        return None
    return close_price / open_price - 1.0


def bag_score(entries):
    """Round score in percent for one bag (§2.2).

    entries: [{"return": float, "weight": int}] with every return
    already resolved (dead picks arrive as 0.0 via §5.4)."""
    total_weight = sum(e["weight"] for e in entries)
    if total_weight <= 0:
        raise ValueError("a bag has no weight")
    weighted = sum(e["weight"] * e["return"] for e in entries)
    return weighted / total_weight * 100.0


def bag_value_usd(entries):
    """Current paper value of a bag: $1,000 per weight unit times
    (1 + return), summed (§2.2 — an 11-unit league bag opens at
    $11,000 of paper: 10 x $1,000 picks + the captain's extra
    $1,000 of weight). entries carry "return" resolved as above."""
    return sum(1000.0 * e["weight"] * (1.0 + e["return"]) for e in entries)


def standings_groups(scores):
    """Group wallets by final standing for the tie rule (§2.8).

    scores: {wallet: cumulative_pct}. Returns a list of tied
    groups, best first — [["A"], ["B", "C"]] means A won and B/C
    tied. Equality is at 2 decimals, the published display
    precision (§2.8). Within a group, wallets are ordered by their
    unrounded score then wallet, so the order is deterministic.
    This is the exact input shape prizes_for_standings() takes.
    """
    ordered = sorted(scores.items(), key=lambda kv: (-round(kv[1], 2),
                                                      -kv[1], kv[0]))
    groups = []
    for wallet, score in ordered:
        if groups and round(groups[-1][1], 2) == round(score, 2):
            groups[-1][0].append(wallet)
        else:
            groups.append(([wallet], score))
    return [g for g, _ in groups]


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


def duel_prize(pot_base):
    """A duel's money (§2.7): the winner takes the pot minus the
    10% rake — there are no place shares in a two-player game.
    Returns (rake, winner_prize) in smallest units; the two sum
    back to the pot exactly. The draw case (§2.7, margin
    ≤ 0.01pp) never reaches this function: both stakes are
    refunded in full and the rake is zero."""
    pot = int(pot_base)
    if pot < 0:
        raise ValueError("pot cannot be negative")
    rake = (pot * RAKE_NUM) // RAKE_DEN
    return rake, pot - rake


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
