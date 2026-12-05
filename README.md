# Fantasy Bags

Fantasy football, but you draft the market. Ten players draft ten
assets each — blue chips, Solana long-tail tokens, tokenized stocks —
with pretend money; the draft is locked with a hash committed in a
Solana memo; CoinGecko prices settle every round; the winners split a
real pot, minus a published rake, paid out on Solana. Nobody can
change a pick after the lock, and anybody can re-derive the result.

**Data by Coingecko API** — every price in the app comes from the
CoinGecko API (see the endpoint table in the full README, landing
with the build).

> Status: Day-3 build (Dec 7, 2026) — leagues, entries and the
> public ledger are in: create a league, pay the entry on devnet,
> and the payment is verified on chain before a seat exists.
> Winners claim their own prizes (30-day window, Directive 7). The full README — quickstart, endpoint table,
> snapshot ladder, money rules, live-demo link and the devnet
> honesty statement (spec §10.3) — lands on Day 10 (Dec 14).
> Build spec: `fantasy_bags_v2_SPEC.md` (kept with the project,
> published with the final repo).

## Quickstart (scaffold)

```
cp .env.example .env        # fill in your keys (CoinGecko + Privy)
cd solana-sidecar && npm install && cd ..
python3 -m app.server       # http://localhost:8080
```

## Licence

MIT
