# Fantasy Bags

Fantasy football, but you draft the market.

Draft ten crypto assets, tokenized stocks, or Solana tokens. Lock the draft with a hash committed in a Solana memo transaction. Let CoinGecko prices settle four rounds. Finish in the top three and claim your share of the pot.

**Data by Coingecko API**

Live demo: https://crispy-doodle-qggwp65rqgjh959j-8080.app.github.dev/

Repository: https://github.com/Goodluckigweze/fantasy-bags

## Submission status

Fantasy Bags was built for the Consumer track of the Superteam Earn and CoinGecko Long Tail hackathon.

The submitted demo runs end to end on **Solana devnet**. It uses devnet SOL and a house created devnet USDC mint. The mechanics are the real game mechanics: entry verification, draft lock, price settlement, rake, claims, refunds, trophies, and public verification all run against devnet.

The application can be configured for another Solana cluster and token mint. This submission does not claim a mainnet deployment.

Submitted deployment facts:

| Item | Value |
| --- | --- |
| Network | Solana devnet |
| Pot wallet | `A7oKT7KjW3ASf2dCTj1sftyR46H1vyM1i7TSFduLxTmk` |
| House created devnet USDC mint | `882a1BYBLi4VbgLTvRdMJtYLf1XJr7YsLJzYdQad3axD` |
| Sign in and player wallet | Privy embedded Solana wallet |
| Test suite | 291 automated tests |

## The idea in plain words

A group of friends often disagrees about which coin, stock, or token will perform best. Fantasy Bags turns that disagreement into a fair game.

Every player drafts a different bag. No two players in the same league can own the same asset. CoinGecko prices decide the score. The draft and the settlement evidence stay public, so the winner is not decided by a private spreadsheet.

## Two kinds of money

Fantasy Bags keeps two ideas separate.

### Pretend draft money

Each player receives a paper bag worth 10,000 dollars. Each of the ten picks receives 1,000 paper dollars. The captain receives another 1,000 paper dollars of scoring weight, for a total of eleven scoring units.

Paper money is only for scoring. It is not a deposit and it cannot be withdrawn.

### Real entry money

In a paid league, each player pays the same real entry into the pot. That entry is the only real money a player puts in.

The creator chooses the entry amount. The minimum is 1 dollar in USDC terms and there is no maximum. A league can use USDC or SOL. A SOL entry is priced from the CoinGecko rate recorded at league creation.

Free leagues use the same game without a paid entry. A house seeded free league uses its seed as the prize pool and charges no rake.

## How to play

1. Sign in with Privy. The app creates an embedded Solana wallet for the player. There is no seed phrase to store and no wallet extension to install.
2. Create a league or open an invite link.
3. Read the rules on the league page. The entry, split, rake, draft mode, season length, claim rule, refund rule, and tie rule are shown before payment.
4. Join the league. In a paid league, pay the entry to the pot wallet. The server verifies the transaction on chain before it records the seat as paid.
5. Draft ten assets in a snake draft. An asset leaves the board when any player drafts it.
6. Name one pick as captain. The captain counts twice.
7. Play four rounds. Scores update from CoinGecko prices during each round and become final from the stored snapshot at the round boundary.
8. Use the transfer window if needed. Each player can make up to two swaps between rounds two and three.
9. At settlement, the top three players receive claimable prizes.
10. Tap Claim, confirm the amount and wallet, and sign the claim message. The pot wallet pays the exact prize after the signature is verified.

## Game rules

### Leagues

- A league holds 4 to 12 players.
- Each player drafts 10 assets.
- Ownership is exclusive inside the league.
- A live draft gives each turn 60 seconds.
- An asynchronous draft gives each turn 12 hours.
- A missed turn receives an automatic pick.
- A season has four rounds.
- A standard round lasts seven days.
- Demo mode can compress round lengths for a shorter demonstration. The public demo labels demo games.

### Scoring

For each pick:

```text
pick return = close price / open price - 1
```

The captain return is added one extra time:

```text
round score = (sum of ten pick returns + captain return) / 11
```

Each player has one all in boost per season. If the boost is armed before a round opens, that round score is doubled.

The close of one round is the open of the next round. The same snapshot serves both sides of the boundary.

### Transfers

The transfer window opens at the boundary between rounds two and three.

- Each player may make at most two swaps.
- The incoming asset must not be owned by another player in the league.
- The outgoing asset returns to the available pool.
- The incoming asset starts from the boundary price. It does not inherit earlier gains or losses.
- If the captain is swapped out, the replacement occupies the slot at single weight. The double weight is lost, and the app warns before the swap.

### Duels

A duel is the head to head form of the game.

- Two players pay the same stake.
- Each player drafts five assets in alternating order.
- A duel lasts three or seven days.
- There is no captain, boost, transfer, or division in a duel.
- The winner receives the pot after rake and claims it through the normal claim flow.
- If the final returns differ by no more than 0.01 percentage points, the duel is a draw. Both stakes are refunded in full and no rake is charged.
- An unaccepted duel expires after 48 hours and refunds the creator.

### Divisions

A league can belong to a season group with two or more divisions.

At season end:

- The top two players in the lower division are promoted.
- The bottom two players in the higher division are relegated.
- A tied group at the cut moves as a whole.

Divisions are prestige only. They do not change entries, pots, rake, prizes, or claims.

The prestige is public and permanent:

- A division badge appears beside the player's name.
- The player profile keeps a season by season division history.
- The profile records the finish, score, and move for each season.
- A champion's trophy is minted for the division title and names that division.

## Money rules

### Pot and rake

All paid entries go to the pot wallet for the deployment. Each league also has a reference key so its entries can be separated from entries for other leagues.

The house rake is exactly 10 percent of a paid pot. It is charged only at settlement.

There are no other product fees:

- No extra entry fee.
- No claim fee.
- No withdrawal fee.
- No deduction from a prize for the payout network fee.

The pot wallet pays the network fee for a claim payout from its SOL balance.

### Prize split

After rake, the remaining prize pool is split:

| Place | Share |
| --- | ---: |
| 1st | 60 percent |
| 2nd | 30 percent |
| 3rd | 10 percent |

Example:

| Item | Amount |
| --- | ---: |
| Ten players at 10 dollars each | 100 dollars |
| Rake at 10 percent | 10 dollars |
| First prize at 60 percent of 90 dollars | 54 dollars |
| Second prize at 30 percent of 90 dollars | 27 dollars |
| Third prize at 10 percent of 90 dollars | 9 dollars |

Amounts are calculated in the token's smallest unit. Split dust goes to first place. Tied players split the combined shares of the places they occupy.

### Winners claim their prizes

Prizes are not pushed automatically.

Settlement creates one claim record for each prize. The winner has 30 days to claim it.

The claim flow is:

1. The winner taps the Claim button on the league page or the player profile.
2. The app shows the exact amount, asset, and destination wallet.
3. The winner signs a canonical message with the Privy embedded wallet.
4. The signature is off chain. It is not a transaction and costs the winner nothing.
5. The server verifies the signature and the claim state.
6. The pot wallet sends the exact prize.
7. The claim and payout transaction appear in the public record.

The state machine and payment reference make a prize payable exactly once. A rejected or abandoned signature leaves the prize claimable. A retry cannot create a second payout.

If a prize is not claimed in 30 days, it stays in the pot wallet. It is not swept to the house. The league ledger discloses it as unclaimed.

### Refunds

Refunds return a player's own money and are automatic:

- A league that fails to reach four paid players by its draft deadline is cancelled and all entries are refunded.
- A player who leaves before the draft starts is refunded.
- An unaccepted duel refunds the creator.
- A drawn duel refunds both players.
- Refunds are paid in full and carry no rake.

After the draft locks, entries are not refundable.

### Public ledger

Every league has a public ledger. It lists entries, seeds, rake, payouts, refunds, and unclaimed prize disclosures in time order.

When money moves, the ledger links to the Solana transaction. A prize that has not yet been claimed is shown as awaiting claim rather than as a payout, because no transfer has happened yet.

## Integrity

Fantasy Bags is designed so a player does not have to trust the operator's word for the draft or the result.

### Draft lock

At draft lock, the server creates a canonical document containing:

- The application and document version.
- The league identifier.
- The rules version and the hash of the published rules.
- The lock time.
- The player wallets.
- Every ordered pick and its captain flag.
- The hash of the opening price snapshot archive.

The server hashes the document with SHA 256. The hash is placed in a Solana Memo program transaction from the pot wallet in this form:

```text
FB:v1:<league_id>:<sha256hex>
```

The full document stays available from the league's Verify page. Anyone can hash the document and compare the result with the memo transaction.

After lock, the draft record is write locked. A later transfer creates a new pick record for later rounds. It does not rewrite the draft.

### Settlement snapshots

A settlement price is never selected by hand.

For a listed asset at time T, the app uses this ladder:

1. Take the last price at or before T from the CoinGecko market chart range response for the hour ending at T.
2. Store the CoinGecko daily history figure for the same date as a cross check.
3. Pause settlement for review if the two prices differ by more than 2 percent.
4. If no current price exists, use the last available price under the dead pick rule.

For a Solana pool only token:

1. Find the token's leading pool through CoinGecko Onchain.
2. Use the daily candle that closes at or before T.
3. Use the last available price if the token cannot be priced at the close.

Raw API responses are archived with each snapshot. The archive hash is stored with the snapshot.

### Verify page

Every league has a public Verify page. It recomputes the result from stored material, including:

- The draft document and its hash.
- The Solana memo commitment.
- Every round's price chain.
- The archived CoinGecko response for each snapshot.
- Each pick's open and close price.
- The scoring formula.
- Final standings.
- Pot, rake, and prize split.
- Claim states and payout transactions.
- Ledger reconciliation.
- The trophy mint.

The same full report is available as JSON from the league verification API.

## CoinGecko usage

CoinGecko is not a decorative data source. It is the catalogue, the live price source, and the settlement referee.

**Data by Coingecko API** appears in the footer of the homepage and the server rendered application pages, including priced and price derived screens.

### Catalogue

The submitted deployment's catalogue build contains 16,957 assets.

The catalogue combines:

| Source | CoinGecko endpoint | Use |
| --- | --- | --- |
| Listed coins | `GET /coins/markets` | Names, symbols, images, market prices, 24 hour change, and market capitalisation |
| Tokenized stocks and real world assets | `GET /rwas/list` | The real world asset registry |
| Tokenized stocks and real world assets | `GET /rwas/markets` | Prices and market data for the registry |
| Solana long tail discovery | `GET /onchain/networks/solana/trending_pools` | Pool seeds for Solana tokens |
| Solana token detail | `GET /onchain/networks/solana/tokens/{address}` | Token name, symbol, image, price, and reserve data |

An asset becomes draftable only when a current dollar price resolves. A Solana pool only asset must also pass the app's minimum pool liquidity rule.

The draft room searches the stored catalogue. Its filters separate crypto, stocks, and Solana tokens.

### Live prices

| Purpose | CoinGecko endpoint |
| --- | --- |
| Batched listed asset prices | `GET /coins/markets` with selected identifiers |
| Batched Solana token prices | `GET /onchain/simple/networks/solana/token_price/{addresses}` |
| SOL price for a SOL entry or stake at creation | `GET /simple/price` |

Live prices drive the provisional table. They do not replace the boundary snapshots that settle a round.

### Settlement prices

| Asset type | CoinGecko endpoint |
| --- | --- |
| Listed coin or tokenized asset, primary price | `GET /coins/{id}/market_chart/range` |
| Listed coin or tokenized asset, cross check | `GET /coins/{id}/history` |
| Solana token pool discovery | `GET /onchain/networks/solana/tokens/{address}/pools` |
| Solana pool only settlement price | `GET /onchain/networks/solana/pools/{pool_address}/ohlcv/day` |

### Client discipline

All CoinGecko calls pass through one Python client module. It provides:

- In memory and SQLite caching.
- A self imposed rate limit of 100 requests per minute.
- Backoff on HTTP 429 responses.
- A persisted daily call counter.
- No caching for settlement snapshot pulls, because each snapshot must be the pull made for its timestamp.

The API key is read from `COINGECKO_API_KEY` in the environment. It must never be committed to the repository.

## Solana usage

Solana is used for actions, not only for display.

### Identity and entry

Privy gives each player an embedded Solana wallet. The server verifies the Privy access token against the app's JSON Web Key Set. Before a wallet is bound to the account, the wallet signs a one time server issued message. This prevents a client from attaching a wallet it does not control.

A paid entry is a Solana transfer to the pot wallet. It carries the league reference key and memo information. A background poller finds the transaction and verifies the sender, recipient, amount, token, and reference before a seat is recorded as paid.

### Draft commitment

The draft hash is committed through the Solana Memo program, as described in the Integrity section.

### Settlement transfers

The Node sidecar signs Solana transactions for the pot wallet. It handles:

- Draft lock memo transactions.
- The settlement rake transfer.
- Automatic refunds.
- Claim executed prize payouts.
- Trophy mints.

Each prize payout carries a claim payment reference. If a transfer was sent but its response was lost, the executor searches for the existing referenced transfer and adopts it instead of paying again.

### Trophy

The champion receives a Solana trophy. When a Merkle tree is configured, the sidecar mints a Metaplex Bubblegum compressed NFT. If no tree is configured, the same endpoint mints a standard Metaplex Token Metadata NFT.

For a division league, the trophy name and attributes include the division and season group.

### Honest limit

This hackathon build does not use a custom Solana program to hold each league's escrow. The pot is operated by the house server through the sidecar.

That means players can verify every recorded movement, but they are still trusting the operator not to move pot funds outside the published flow. The public ledger makes an unexpected movement visible. A program held escrow design is the production roadmap item.

## Architecture

```text
Browser
  |
  | HTML, CSS, JavaScript, Privy sign in and signing prompts
  v
Python application server
  |
  |-- SQLite: users, leagues, picks, snapshots, claims, ledger, feed
  |-- CoinGecko client: catalogue, live prices, settlement snapshots
  |-- Game modules: draft, scoring, lifecycle, settlement, duels,
  |                 transfers, divisions, claims, verification
  |
  | authenticated local HTTP
  v
Node Solana sidecar
  |
  |-- Memo transactions
  |-- SPL and SOL transfers
  |-- Bubblegum or Token Metadata trophy mints
  v
Solana devnet
```

### Main components

| Path | Purpose |
| --- | --- |
| `app/server.py` | HTTP server, routes, homepage, and API |
| `app/pages/render.py` | Server rendered pages |
| `app/cg_client.py` | The only module that calls the CoinGecko API |
| `app/catalog.py` | Catalogue build and stored catalogue search |
| `app/snapshots.py` | Settlement price ladder and raw response archives |
| `app/draft.py` | Snake draft, clock, automatic picks, captains, and draft lock |
| `app/scoring.py` | Bag scores and prize split mathematics |
| `app/settlement.py` | Final standings, rake, claims, and trophy flow |
| `app/claims.py` | Claim state machine and exactly once payout execution |
| `app/verify.py` | Full result recomputation |
| `app/divisions.py` | Season groups, promotion, and relegation |
| `app/feed.py` | League activity and player posts |
| `solana-sidecar/index.js` | Local Solana signing service |
| `tests/` | Automated test suite |

### Technology choices

- Python 3.12 standard library for the application server. There are no Python packages to install.
- Vanilla HTML, CSS, and JavaScript for the frontend. There is no frontend build step.
- SQLite for a single file application database.
- Node for the Solana sidecar, using Solana Web3.js, SPL Token, Metaplex UMI, Metaplex Bubblegum, and Metaplex Token Metadata.
- Privy for email sign in and embedded Solana wallets.
- GitHub Codespaces for the submitted public deployment.

The interface is responsive. Desktop draft rooms show the available pool, pick board, clock, and player bag together. Mobile layouts stack the same functions. The app includes light and dark themes.

## Run it locally

### Option 1: GitHub Codespaces

The repository includes a Codespaces setup. See `CODESPACES.md` for the complete deployment notes.

The short version is:

1. Create a Codespace from the repository's main branch.
2. Let the start script install the sidecar dependencies and start both services.
3. Fund the generated devnet pot wallet from the Solana devnet faucet if paid devnet games are required.
4. Run the start script again so it can create the house devnet USDC mint.
5. Set port 8080 visibility to Public.
6. Add the CoinGecko key as the `CG_API_KEY` Codespaces secret.
7. Add the Codespace origin to the Privy app's allowed domains.
8. Build the catalogue with `python3 -m app.catalog`.

### Option 2: Local processes

Prerequisites:

- Python 3.12.
- Node and npm.
- A CoinGecko API key.
- A Privy app.
- A Solana devnet pot wallet keypair stored outside the repository.
- A Solana devnet USDC mint and the related wallet addresses for paid USDC games.

Create the environment file:

```bash
cp .env.example .env
```

Fill in `.env`. Never commit a real key, app secret, session secret, sidecar token, or wallet keypair.

For a plain HTTP local run at `http://localhost:8080`, also set `FB_DEV_HTTP=1`. This tells the app to allow its session cookie on the local HTTP origin. Do not set it for a public HTTPS deployment.

The application reads values from the process environment. Load the file into your shell before starting either process:

```bash
set -a
. ./.env
set +a
```

Install and start the sidecar in one terminal:

```bash
cd solana-sidecar
npm install
node index.js
```

The sidecar listens on `127.0.0.1:8787` by default and refuses to start without `SIDECAR_TOKEN`.

Build the catalogue once from the repository root in a second terminal:

```bash
python3 -m app.catalog
```

Start the application:

```bash
python3 -m app.server
```

Open the app at `http://localhost:8080`.

For sign in to work from a local or public origin, that exact origin must be allowed in the Privy app configuration.

## Tests

Run the full suite from the repository root:

```bash
python3 -m unittest discover -s tests -p 'test_*.py'
```

Current suite: **291 tests**.

The tests cover the CoinGecko client and catalogue, Privy authentication and wallet binding, league creation, entry verification, the ledger, draft order and clock, scoring, snapshots and disputes, settlement, claims and exactly once payout behaviour, refunds, duels, transfers, divisions, profiles, activity feed, result verification, security hardening, stress cases, and the design system.

## Project documents

- `RULES.md`: the published player rules.
- `DEMO.md`: build evidence and the demo production record.
- `CODESPACES.md`: deployment notes for the submitted hosting route.
- `SPIKE_DAY1.md`: the first day technical spike record.
- `solana-sidecar/README.md`: sidecar endpoints and operation.

## Roadmap

The next production step is a Solana program that holds escrow for each league and releases funds only against the settlement state. Other production work includes a mainnet deployment review, independent security review of the money flow, and operational monitoring for the price dispute queue.

Those items are roadmap items. They are not presented as features of this hackathon build.

## Licence

MIT
