# Fantasy Bags — Published Rules

Rules version 1.0. This is the pre-entry contract (spec §2.9): the
same text is shown on every league's Rules screen before any
payment. The version is recorded on each league and its hash is
committed in the draft-lock document (§6.1).

## The game

Fantasy football, but you draft the market. Each player drafts a
bag of 10 assets in a snake draft — an asset can be drafted by
only one player in a league (exclusive ownership). Each pick is
weighted equally ($1,000 of pretend draft money per pick); your
captain pick counts double ($2,000). You also get one all-in boost
per season. A season is 4 rounds of 7 days. At the round 2/3
boundary a transfer window opens: up to 2 swaps.

## Entry and the pot (paid leagues)

- The entry amount and asset are shown on the league page before
  you join. The minimum entry is $1; there is no maximum.
- Everyone pays the same entry into the league's pot, including
  the creator — no free seats.
- The house takes a rake of exactly 10% of the pot, only at
  settlement, only in paid leagues and duels. There are no other
  fees anywhere: no entry fee on top, no withdrawal fee, no
  charge to claim.
- The remaining prize pool splits 60% / 30% / 10% to 1st / 2nd /
  3rd. Any rounding dust goes to 1st place.
- Ties: players tied for a paid place split the combined shares
  of the places they occupy, equally.
- Duels: two players, 5 picks, winner takes the pot minus the
  10% rake. If the two bags finish within 0.01 percentage points,
  the duel is a draw and both stakes are returned in full, no
  rake.

## Draft

- 60-second pick clock in live mode. If your clock runs out, an
  auto-pick is made for you. If you disconnect, auto-pick
  continues and you can rejoin at any time.
- After the draft, the picks are locked: the draft is hashed and
  the hash is committed in a Solana transaction. Picks cannot be
  edited after the lock.
- Dead picks: if an asset cannot be priced at a round close, it
  settles at its last available price.

## Prizes are claimed, not sent (Directive 7)

Prizes are not sent automatically. If you win, your prize waits
for you in the app: tap Claim, sign with your wallet, and it is
paid to that wallet. You have 30 days from settlement to claim. A
prize not claimed in 30 days stays in the pot wallet and is shown
as unclaimed on the league's public ledger. Claiming costs you
nothing — the signature is off-chain and the network fee is paid
by the pot, never deducted from your prize.

## Refunds

Refunds are automatic and always in full, with no rake: a league
that fails to reach 4 paid players by its draft deadline is
cancelled and every entry is refunded; you can leave a league
before the draft starts and get your entry back; a duel that is
never accepted refunds the creator's stake. After the draft
locks, there are no refunds.

## The ledger

Every money movement for a league — entries, the rake, payouts,
refunds — is listed on the league's public ledger with a link to
the transaction on a Solana explorer. If a number is on the
league page, its transaction is one tap away.

## Divisions

Leagues can play inside a division group (for example, a
Division 1 and a Division 2 in the same group). When a season
ends, the top 2 players of the lower division move up and the
bottom 2 of the higher division move down, for the next season.

Divisions are prestige only. Moving up or down never changes
your money: entry amounts, pots, the rake, and prizes work
exactly the same in every division. What you earn is standing —
a division badge beside your name in the tables, a permanent
public record of every season you played in each division on
your profile page, and a champion's trophy that names the
division you won it in.
