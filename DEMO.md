# Fantasy Bags — Demo production script

Live-walkthrough script per spec §11 / Directive 4: every screen is the real app at its public URL. Written Day 10 (Dec 14) from the Dec 13 recordings.

## Build / gate evidence log

### Day 10 (Dec 5) — design pass round 2: webfonts, geometric mark, dash-free copy

Presentation layer only, same limits as round 1: no route,
handler, game, money, draft or settlement logic changed.
Driven by the user's review of round 1 (the font, a
"vibe-coded" feel, and decorative dashes).

- **Fonts:** the generic system stack is gone. Inter (400–700)
  carries body/UI text and Space Grotesk (600/700) carries
  headings and the wordmark, self-hosted as variable woff2
  (latin subsets, 48 KB + 22 KB) under `app/static/fonts/`
  with `@font-face` + `font-display: swap`; the system stack
  remains as fallback, and the server gained one static
  content-type entry so `.woff2` serves as `font/woff2`.
  Headings get slightly tightened letter-spacing, body copy
  a 1.55 line-height, and standings / bag / ledger tables,
  the draft clock and the sample lists use tabular figures
  so scores and prices line up.
- **De-vibed graphics:** the theme toggle's ☀/☾ unicode
  glyphs are now inline SVG sun and moon icons (1.5px
  stroke, same family as the new verify-page check/cross
  icons, which replace ✓/✗); the draft room's 🔒 is the
  word "Locked" and ★ captain markers are CAPTAIN chips.
  The brand mark was redrawn as a geometric stroke bag
  (knot bar, two cinch ties, trapezoid body, one rising
  chevron) that reads as a logo at 54px and at 16px.
  Borders softened, card shadows are now layered (a soft
  contact shadow + a wide ambient one, plus a subtle inset
  top highlight), one radius scale (6/10/14px via
  variables) applies everywhere, and the hero carries a
  faint radial accent glow, hero only, quiet in both themes.
- **Copy punctuation:** decorative em dashes were removed
  from all rendered copy (headings, hero, sample cards,
  buttons, labels, empty states, page titles) in favour of
  commas, periods, colons or middot separators; the "—"
  placeholder for missing numbers is now "n/a". Five rules
  lines had an em dash swapped for a comma or a period with
  no change in substance (duel rules ×2, league rules ×3);
  API error strings got the same punctuation-only treatment.
  Two deliberate exceptions: `privy.js` / `claim.js` were
  out of bounds for this pass and their strings are
  untouched, and the minus sign in the verify page's
  reconciliation maths ("inflows − outflows") is an
  arithmetic operator, not punctuation.
- **Verification:** `tests/test_design.py` grows by 9 tests
  (23 in the file): the webfont files ship and are
  referenced, the stacks pair Inter with Space Grotesk,
  tabular figures are set, the toggle carries SVG icons,
  no ☀/☾/★/✓/✗/🔒 glyphs and no em dash appear in the
  rendered homepage or shell pages, and the radius scale +
  glow variables exist. Full suite: 291 tests green.
  Screenshots were rendered locally (desktop 1440px and
  mobile 390px, both themes, homepage + a settled league
  page) against the local stack; the sign-in status line in
  local shots shows the known offline-Privy artifact only.

### Day 9 (Dec 5) — design pass: light/dark themes, brand hero, consumer polish

Presentation layer only — no route, handler, game, money, draft
or settlement code changed, and no rules copy was touched.

- **Theme system (`app/static/style.css`, `app/static/theme.js`):**
  every colour in the stylesheet now reads from a CSS custom
  property. The dark theme remains the default (`:root`); a
  designed light theme (`[data-theme="light"]`) swaps the whole
  palette — warm off-white page, white cards, near-black ink,
  and the brand green darkened to #437a10 so it stays readable
  on white (≈5.2:1, vs the dark theme's #9fd356). A toggle in
  the topbar of every page (☀ Light / ☾ Dark) flips the theme
  and persists the choice in `localStorage` (`fb-theme`); an
  inline bootstrap in each page's `<head>` applies the saved
  choice before first paint, so there is no flash. No saved
  choice → dark.
- **Homepage hero (`HOME_HTML`):** the page gains the shared
  topbar, a brand lockup (inline-SVG money-bag mark with a
  rising market line — no external assets), real CTA buttons
  (primary "Browse leagues", secondary "Create a league"), and
  a static sample of the game built from the live card styles:
  a sample bag (Bitcoin as captain +6.42%, Ethereum, Solana,
  NVIDIA, Tesla; bag score +3.37% — the captain-double maths
  checks out) beside a sample standings card. The Privy
  sign-in block below is byte-for-byte the same structure and
  ids as before; it is now styled as a card like the rest.
- **Polish:** unified primary/secondary button styles, subtle
  card hover lift + shadow, row hover on standings / bag /
  ledger tables, visible `:focus-visible` rings, theme flips
  cross-fade, and the lobby seat list now truncates wallet
  addresses (first 6…last 4, full address in the `title`
  attribute — display only).
- **Verification:** new `tests/test_design.py` (14 tests)
  asserts the toggle + bootstrap on shell pages and the
  homepage, both palettes' completeness, the accent contrast
  split, the hero contents, the untouched Privy ids, and the
  seat truncation. Rendered screenshots were verified locally
  at desktop (1440px) and mobile (390px) sizes in BOTH themes
  — homepage, leagues board, and a settled league page —
  against the local stack with the Days 1–7 data; the toggle
  was exercised end-to-end (a saved light choice re-rendered
  later pages in light without any server state). The one
  local-only artifact: the Privy library cannot load from this
  sandbox (no external network), so the sign-in status line
  shows its offline message in local shots only — the deployed
  site loads it normally, as proven on Day 8.

### Day 8 (Dec 5) — activity feed, divisions prestige pack, polish, dress rehearsal

- **Activity feed (`app/feed.py`, §8.1 `messages`, §9.4):** the
  table the spec listed but no code had created. Every system row
  is written by the module performing the transition, at the
  moment it happens — league created, player joined, duel
  created/settled, draft locked, round closed (naming the
  leader), lead change on the live tick, swap made, season
  settled, trophy minted, claim paid, claim expired into the
  UNCLAIMED ledger, promoted, relegated. Exactly-once is
  structural: deduplicated posts on (league, event, wallet) for
  transition events, and the claim/expiry/division hooks sit on
  the single funnel or the inserted-row count of each flow, so
  idempotent re-runs stay silent. Feed writes are quiet hooks —
  a feed failure can never break a money or draft path. Players
  holding a seat can post (1–280 chars, 1 per 5 s, 20/hour per
  wallet per league); reads are public; the league page renders
  the feed in a sticky side column and polls it every 15 s; the
  leagues index shows a cross-league "Latest activity" strip.
- **Divisions prestige pack (user decision 2026-12-05:
  PRESTIGE-ONLY — no stake bands, no rake bonus, money rules
  unchanged):** (a) division badge beside player names in
  standings tables AND mobile cards, the league meta line, the
  group page, claims, and profiles; (b) a public player profile
  page (`/players/<wallet>`) with the per-player division
  history season by season (division, finish, score, champion
  mark, recorded move), the current division, trophies, prizes
  waiting to be claimed (with the same Claim buttons), and
  leagues played; (c) the champion's trophy minted PER DIVISION
  — the division is in the trophy's name
  (`… (<Division>)`), its `division`/`season_group` attributes,
  and the `trophies.division` column. Spec §2.4 + §6.3 and
  RULES.md now state the prestige-only rule in words; the §2.4
  alignment note also records that the shipped engine applies
  moves at season end (the mid-season variant is not
  implemented). Friendly state labels replace raw state codes
  ("Open for entries", "Live — season running", "Final whistle
  — settling", …).
- **Polish (§9.0, Directive 1):** the league home is a
  two-column season grid at desktop widths (standings
  two-thirds, feed one-third, sticky) stacking to one column
  below 1024px; the draft room stacks clock/bag-first below
  1024px; standings keep their table→cards switch at 767px; the
  promotion/relegation table stays a scrollable table on mobile
  instead of vanishing under the cards rule; the topbar wraps.
- **Dress rehearsal (`scripts/day8_rehearsal.py`, re-runnable):**
  the real server booted locally in DEMO_MODE; four persona
  wallets signed in through the real sign-to-bind flow over
  HTTP; a free league was created, joined, drafted (40 picks),
  captained and locked over the public HTTP endpoints; rounds
  were closed and the league settled through the same job-runner
  entry points the deployed stack uses; the feed told the whole
  story (created → 4 joins → locked → 4 round closes → trophy →
  settled) and a seated persona posted to it. **23/23 checks
  passed.** Level of the checks, stated plainly: there is no
  browser in this environment, so NOTHING here is a
  rendered-pixel check — the games ran at HTTP level (the same
  endpoints the browser calls), the §9 screens were asserted on
  the served HTML, and the two viewports (1440×900 desktop,
  390×844 mobile) were asserted on the served stylesheet's
  breakpoint rules plus the table+cards markup both layouts
  switch between. Two honest substitutions: the Node sidecar
  was replaced by a 40-line stub of its HTTP contract (the real
  sidecar path was proven on devnet Days 4/6 and is re-proven
  on the deployed stack), and the season's prices came from a
  rehearsal CG double anchored on the real clock (the Day-5
  fixture CG is anchored at its fixed T0). Rendered-viewport
  verification happens on the deployed site before filming.
- **Stress matrix (§13.4): S1–S9 + S11–S13 all green.** New
  this day: S1 (3 leagues + 2 duels in five different states in
  one database — one tick + one boundary pass serve every live
  game, no cross-league bleed in scores/picks/ledger/messages,
  every pot reconciles independently) and S2 (a full 8-player,
  80-pick draft under the clock: snake order asserted pick by
  pick against the committed order, two turns deliberately
  expired into auto-picks for a "disconnected" seat who then
  rejoins and finishes by hand, lock + hash verify) in
  `tests/test_stress.py`. The rest are the earlier days' suites
  re-run, not rewritten: S3 transfers, S4 lifecycle/scoring,
  S5 dead pick, S6 duels, S7 settlement deadline refunds,
  S8 verify + settlement, S9 dispute lifecycle/settlement,
  S11 audit fixes (double-claim), S12 signing failure/retry,
  S13 unclaimed expiry. S10 is excluded by the user's
  directives (it is the mainnet-funding case).
- **Tests:** the full suite is green — see the Day-8 commit for
  the count (241 at the Day-7/audit baseline + new feed,
  prestige, stress and API tests).

### Day 7 (Dec 5) — duels, transfer window, divisions

- **Duels (`app/duels.py`, §2.7, §3.6):** a duel is a
  `kind='duel'` league row (2 seats, 5 picks, 1 round) reusing
  entries, the draft engine, the ladder and the Directive-7
  claim flow. Stake set by the challenger ($1 floor, no maximum
  — Directive 8; SOL stakes checked at the creation-time
  CoinGecko rate, recorded on the row), duration 3 or 7 days.
  Draft is alternating with the challenger first (seeded order
  `[1,2]×5`, asserted in tests). Settlement: margin > 0.01pp →
  rake executes to the house, winner's prize (pot − rake)
  becomes one CLAIMABLE claim; margin ≤ 0.01pp → a DRAW: both
  stakes refunded in full automatically, no rake row, no claims.
  Unaccepted duels expire at 48h with the creator's stake
  refunded by the same runner. One bug found + fixed en route:
  `accepted_at` was stamped only on the direct-record path —
  it now stamps in the shared LOBBY→DRAFTING transition, so the
  payment poller's path stamps it identically (regression test
  covers both paths).
- **Transfer window (`app/transfers.py`, §2.5):** open while
  round 2 is CLOSED and round 3 is not; max 2 swaps per player;
  exclusive ownership enforced inside the window (a swapped-out
  asset returns to the pool and can be re-taken — the picks
  table's blanket UNIQUE was replaced by a partial unique index
  on ACTIVE rows, with a table-rebuild migration for existing
  DBs; all 167 production pick rows preserved). A swap closes
  the outgoing row at round 2, inserts the incoming row from
  round 3, and writes a `swaps` record priced from the boundary
  snapshot — the incoming asset gets its own ladder pull at the
  boundary when the chained snapshot doesn't carry it.
  Swapping your captain passes the slot at SINGLE weight (the
  double weight is lost; the record flags it and the UI warns).
  The draft-lock document is built from draft rows only, so the
  hash story stays honest: Verify composes bags as draft +
  swaps and stays green (see fixture proof below). Verify also
  learned to check each snapshot archive against exactly its
  own raw_hash group (chained + per-swap pulls share a
  (phase, round)), and snapshot archives no longer overwrite
  each other (hash-suffixed names for subset pulls).
- **Divisions (`app/divisions.py`, §2.4):** season groups with
  named divisions; at season end the top 2 of each lower
  division are promoted and the bottom 2 of the division above
  relegated, computed from FINAL standings and recorded in
  `division_moves` with their basis, setting the next season's
  assignments (the settle job applies them automatically once
  every league in a group is SETTLED; `jobs --run
  division-moves` runs it standalone; the §8.3 admin manual
  swap is the fallback). Tie rule at the cut: standings are the
  §2.8 groups, and a cut landing inside a tied group moves the
  WHOLE group — level players are never split by a tiebreak.
  Pots never move; each league settled its own season.
- **UI (§9.6, §9.4, §9.0):** `/duels` board (open challenges /
  in flight / settled), `/duels/new` create form, duel detail
  on the shared league page (duel rules incl. the draw rule,
  outcome banner, winner's claim state), the transfer panel on
  the league home (window-gated, swaps remaining, captain
  warning, swap history), `/groups/<name>` division tables +
  moves, and a division block on grouped league pages. Badge
  on every priced screen.
- **END-TO-END PROOFS** (`scripts/day7_proof.py`):
  (a) **Devnet duel, decisive** (`lg-53ea2e23`): personas 1+2
  staked 2 USDC each from their own wallets (entry txs
  `25VciceQ…`, `jNFVxEf2…`, poller-verified), alternating
  draft, memo lock `5SkxnuMD…` (hash `c83aa07a2192dd51…`).
  One §5.3 dispute at the close was admin-resolved via the
  cross-check path. Margin **0.168pp** → rake 0.4 USDC to the
  house (tx `669Ls4Er…`, CONFIRMED) and the winner (persona 1)
  **claimed exactly 3.6 USDC** — real signature, payout tx
  `TtkH9p2vwtDRvrFQdz9kRQpP4BPsG6ne2YrSaoNPudD963DDzAWWwr1LQF2dacFWc1yiuUd5hSXeTdpWK1AS8W4`,
  wallet delta exactly +3,600,000. Verify: all checks green.
  (a′) **Devnet duel, draw** (`lg-6c896565`, the proof's own
  run): both bags priced identically at open and close
  (margin 0.0pp) → the draw rule fired on devnet for real:
  both 2 USDC stakes refunded in full (txs `3Y3hWUnN…`,
  `2rzBw3uJ…`, CONFIRMED), zero rake rows, zero claims, pot
  balance 0, Verify green.
  (b) **Near-tie fixture:** bags engineered 0.005pp apart →
  DRAW, both 5 USDC stakes refunded, 0 rake transfers, 0
  claims; the 0.02pp twin case settles as a WIN (both covered
  in `tests/test_duels.py`).
  (c) **Transfer-window fixture:** window opened at the
  round 2/3 boundary; P2 swapped their captain (record flags
  `was_captain`; round 3 scored over 10 units at −0.90%
  instead of −1.00%), P1 made 2 swaps and the **third was
  refused** ("you have used your 2 swaps for this season");
  season settled and **Verify re-derived fully green with the
  draft hash matching** — bags compose as draft + swaps.
  (d) **Divisions fixture:** a completed two-division group
  (standings +6.00 / +1.4545 / 0.00 / −4.00 in both) produced
  exactly 4 moves — B1+B2 promoted to Division 1, A3+A4
  relegated to Division 2 — and the next-season assignments
  reflect them; re-applying records nothing new.
- **Tests:** 193 green (160 pre-Day-7 + 33 new): duel creation
  rules (floor/no-max/durations/SOL rate), alternating order,
  in-duel exclusivity, winner-claim exactly-once, league
  settlement refusing duels, no-boost/no-transfers in duels,
  equal-bag + engineered near-tie draws, the 0.02pp win side
  of the line, 48h expiry refunds, window shape, captain-swap
  weight loss, the 2-swap cap, ownership inside the window,
  pool re-entry, boundary pricing, divisions incl. the
  boundary-tie whole-group rule and the admin fallback, plus
  the HTTP surface (duel create/accept, swap endpoint).
  Housekeeping: the first proof attempt left duel
  `lg-42a6cba0` in DRAFTING on devnet (two stakes paid, never
  drafted — the accepted_at bug above, fixed before the
  successful runs).

### Day 6 (Dec 5) — settlement, claim execution, Verify

- **Settlement pipeline (`app/settlement.py`, §3.5):** a league
  in SETTLING settles in order — final standings from the frozen
  scores → `prizes_for_standings` (§2.8) → RAKE transfer to the
  house wallet via the sidecar (automatic; it is revenue) → one
  claim record per prize via `claims.create_claim` (Directive 7:
  **no prize money moves at settlement**) → champion's trophy →
  SETTLED. Every step checks for its artifact first, so
  re-running settlement changes nothing (idempotency is tested).
  The dispute gate is double-checked inside settlement: a
  PAUSED_DISPUTE round blocks it, and the admin
  `resolve_dispute` path (§8.3) lands the league in SETTLING,
  from where the settle job (`python3 -m app.jobs --run settle`)
  completes it — no manual DB surgery.
- **Claim execution (§3.5 step 3):** the winner fetches their
  claim + canonical message (`GET /api/claims/<id>`, own-wallet
  session only), signs off-chain with the Privy embedded wallet
  (`/static/claim.js`), and `POST /api/claims/<id>/request`
  verifies the Ed25519 signature, makes the single
  CLAIMABLE → CLAIM_REQUESTED transition, and the executor
  (`claims.execute_claim`) instructs the pot sidecar transfer of
  the **exact** prize — fee from the pot's SOL float, never
  deducted — then SENT → CONFIRMED by `getSignatureStatuses`
  polling (the Day-2 pattern). A failed or abandoned signature
  leaves the claim CLAIMABLE; a SENT claim resumes without a
  second transfer (the executor adopts an existing PAYOUT row).
- **Expiry + refunds:** the claim-expiry job flips overdue
  claims to EXPIRED and writes the UNCLAIMED disclosure (funds
  stay in the pot — never swept to house); the refund runner
  auto-cancels LOBBY leagues that miss their draft deadline
  under 4 players (§3.7) and refunds every verified entry of a
  CANCELLED league in full, exactly once per entry (§4.4).
- **Verify completed (§9.5, `app/verify.py`):** the public page
  re-derives EVERYTHING from stored artifacts — draft hash from
  picks, every snapshot archive's SHA-256 + prices, round scores
  from the bracketing snapshots through the §2.2 formula,
  standings, the prize split from the ledger's own inflows, the
  ledger reconciliation (PAYOUT ↔ claim txs, UNCLAIMED ↔ EXPIRED
  claims), and the trophy — each check green/red on the page, as
  JSON at `/api/leagues/<id>/verify-full`, with the archived raw
  responses downloadable. One legitimate divergence is modelled
  exactly: a price adopted by an §8.3 dispute resolution must
  equal the archive's stored cross-check figure. Tamper tests
  (frozen score, snapshot price, claim amount) turn the fed
  checks red.
- **END-TO-END PROOF on devnet** (`scripts/day6_proof.py`,
  league `lg-e1a8a205`, DEMO_MODE, 4 personas × 5 USDC):
  entries paid from the personas' own wallets with memo +
  reference key and recorded only on the poller's on-chain
  verification (entry txs `3tcKkfE9…`, `4Prv6tqt…`, `3CJMyn3Z…`,
  `2vWrPDzi…`); draft locked, memo tx
  `4rrc3LNWNuMhy9SLoxKUYJzRQ8HYRGuir7soeyDEuFzDMmJWYB5uWKrG5dmtcf7n7Zz5pv1iAtTzRJs4zDAJEwYj`,
  draft hash `9e480185ce0bed144e…`. **Stellar disputed at all
  four round closes** (daily history figure vs the price at T —
  the known §5.3 behaviour) and was admin-resolved via the
  cross-check path each time; the season then settled. Pot
  20 USDC → rake 2.0 USDC to the house (tx
  `5ajjY8aZQjkpZnTz92tHJPVyrenwYNbhGLPjVwmnG2y1noCm6A22CocTgBJahxgFtVS2NuEQuqjWf8oeFR6jYWs8`),
  house balance delta exactly +2,000,000. 1st place (persona 2)
  claimed 10.8 USDC — signed with its own key, paid by tx
  `342BV868fH4dQD7DoPAH4A8ybgTr6gVcrmU1mTydmpeAAD24XKpXGBemVm6sCZZuKX1ih3m6g7PGfFUHRBgjDPCR`,
  wallet delta exactly +10,800,000 (fee not deducted); 3rd
  claimed 1.8 USDC (tx `3czaZAAR…`). 2nd place (5.4 USDC) was
  left unclaimed and force-expired in a test run of the expiry
  job → EXPIRED + UNCLAIMED disclosure row; the money remains in
  the pot. Trophy: Bubblegum cNFT asset
  `ChyrjjjvYotV3at89dmfYyabHsqdJrDaEg9ASyFiuCyd`, mint tx
  `5HnfWFNHZk4xkYK81cTsx1WBBbqQDRQL6ZPeic6XxXtpLzhxAN6JNE1TAJ9JHqDnKxryLkyKamK3NXDrM6DDj4en`.
  Final reconciliation to the unit: pot wallet USDC
  991,400,000 == pre-proof balance − funding + entries − rake −
  both payouts; the league ledger reads inflows 20,000,000 −
  outflows 14,600,000 = balance 5,400,000 == the unclaimed prize
  still in the pot. Verify on the settled league: **all 7 checks
  green**.
- **Tests:** 160 green (142 pre-Day-6 + 18 new): settlement
  amounts/rake/trophy, settlement idempotency, dispute-gated
  settlement + resolve-then-settle, claim execution exactly-once
  through the full path with the real Ed25519 vector (replay +
  re-execution + SENT resume), expiry disclosure written once,
  refund exactly-once + deadline auto-cancel, and the Verify
  green/tamper matrix.

### Day 5 (Dec 5) — snapshot ladder, live scoring, round lifecycle

- **The §5.3 ladder is the price source now.** Draft lock and
  every round boundary pull through `app/snapshots.py`:
  `market_chart/range` bracket point ≤ T, `/coins/history`
  cross-check stored alongside, raw responses archived per
  snapshot under `data/snapshots/<league>/` with the archive
  SHA-256 on every row. The Day-4 catalogue source remains only
  as the labelled fallback when no CoinGecko client is present.
- **The dispute gate fired on real data — and held.** The first
  Day-5 league, `lg-e30bb0f2` (top-40 board assets, locked via
  the ladder, memo tx
  `48uR2RB92SYtMtKGtArCKNLwswpJ8XZPaa8r62S1WAJ67dqnxtmN2XfFjjGFizgd48ErDuNLrhLTTbNE4oP8bA23`),
  priced 39/40 at lock (one asset, `cg:gold`, is unpriceable via
  the range/history endpoints despite a catalogue price — the
  ladder records it unpriced rather than inventing a number).
  At the round-1 boundary the boundary settler pulled the close
  snapshot and **paused the round**: 11 of 40 assets disagreed
  with the `/coins/history` daily figure by >2% (e.g. Zcash:
  range 841.14 vs history 912.25). Round state
  `PAUSED_DISPUTE` with the reason on the record, **zero scores
  frozen** — a disputed price never auto-settles (§5.3). Build
  note: the history endpoint's daily figure is not the price at
  T (it sits apart from both the day-start and current range
  prints), so on volatile assets the gate trips by design and
  the §8.3 admin resolution (adopt cross-check / re-pull) is
  the path through; `resolve_dispute` is implemented and
  unit-tested. The league stays paused in the demo DB as the
  standing example; the full S9 drill runs at the Dec 12
  rehearsal (§13.4).
- **Completed live round (60-second demo round).** League
  `lg-9f1e9884`, 4 persona players × 10 picks from the real
  catalogue (pre-flighted through the ladder: drafted assets
  are the ones that price cleanly inside the cross-check gate;
  10 board assets were skipped as disputed, listed in the run
  log). Draft hash
  `706fe8e6df1c6479ce1252df7aa6b38dfa00b93c76b203aa932249a5652058c3`,
  memo tx
  `oWXSxBWP2HUeG4Eufn4Th49UezKojreHGVyxr51f9k3ahCQerXn9buL462c4EzN73xh1iNdtb8Fz7tNGf6GGjD2`
  (re-derivation matches). Open snapshot: 40/40 priced, all
  ladder-1, archive hash
  `539c7699a1008a494fe6b63fa220e4f4bf077d1f2151d8b3f9d42955dfe6b649`.
  The boundary settler closed round 1 at the true boundary
  timestamp: close snapshot 40/40 ladder-1 (archive hash
  `e4acaed65d176f8f32a4c7698901b6a32963720ce7f397250c233fb9491b4c31`),
  chained as round 2's open from the same pull (verified equal),
  round states 1=CLOSED / 2=OPEN, scores frozen for all four
  players. Honest note: all four round scores are 0.00% — a
  60-second round sits inside a single CoinGecko price point,
  so open and close bracket to the same print. The scoring
  maths is proven to hand-computed fixtures in the unit tests;
  the 15-minute league below is the live-movement proof.
- **Completed live round (15-minute demo round).**
  League `lg-d1b8d937`, same construction (draft hash
  `3b21b6ad77939194fabd601f49047dc23aa97413e040b03b0db808e8f860d185`,
  memo tx
  `2BBQ19bFFYY5uKi7qFHoM8WKuwcKavM1YP6Tn6k2qWWXLrcEBzf8TP21JKxFtqKLZzKsKEeq5TSY7vhFPTckoBBS`,
  open snapshot 40/40 ladder-1, 0 disputed, archive hash
  `93773dee2c9bde1a903fe59d3df5aa4431c8de6eb22a42d861dc296e754ed090`;
  15 board assets skipped at pre-flight, 14 disputed + `cg:gold`
  unpriced). Mid-round live table: leader's bag at $11,007.68 of
  paper. The settler closed round 1 at the boundary: close
  snapshot 40/40 ladder-1, 0 disputed, archive hash
  `841107a0c584f98b61e1ca60838ad2eccc6a68abd5ee0f62c514cf052bcc`,
  chained as round 2's open (verified equal), and the frozen
  round-1 standings are real market movement, distinct per
  player: **+0.2257%** (persona 3, `5weL8z…TsCh2`), **+0.1656%**
  (persona 2, `AAffzh…A55gK`), **+0.0974%** (persona 4,
  `64GofD…nsEXLP`), **+0.0474%** (persona 1, `DGgowx…FnJBEwW`).
  Raw responses for both snapshots are archived under
  `data/snapshots/lg-d1b8d937/`.
- **Dead pick (§5.4), fixture case.** An asset priced 100.0 at
  the open and gone at the close (empty range + history 404)
  settled at its last available price: close row price 100.0,
  `dead=1`, source step "ladder-3 dead-pick: last available
  price", round score contribution 0% — the pick stays in the
  record, flagged, never dropped (also covered live-shaped in
  `tests/test_deadpick.py`).
- **League home (§9.4) verified against the real DB:** the
  `lg-9f1e9884` page renders the demo label, live table,
  finished-round tab with per-pick price chains, season
  standings and the badge; `GET /api/leagues/<id>/standings`
  returns frozen rounds + the live provisional table.
- **Tests:** 142 green (113 pre-Day-5 + 29 new): scoring maths
  (captain weighting, bag value, tie groups into the §2.8
  split), the ladder (bracket selection, both sides of the 2%
  gate, step-2 fallback, sol: OHLCV candle rule, archive hash,
  close=open chaining), dead-pick, and a full fixture season
  (hand-computed round scores, boost doubling + late/double-arm
  rejection, single batched tick call, dispute pause +
  cross-check resolution, season freeze into SETTLING).

### Day 4 (Dec 5) — draft engine, draft lock, trophy gate

- **Draft lock end-to-end on devnet** (real catalogue, real sidecar):
  league `lg-86812f74`, 4 players × 10 picks, captains named, lock
  committed. Draft hash
  `5f11daa3cba983d67cb1ba146042652c7f42714ad88ee8520aa2c87b9cfa262e`;
  memo tx
  `51TGvpsGWjbVbLNCc8EEkM9KkWh9d3mdiSbsYzerRCh6ENJRu5yjbSZZdXQmudeQxejXoeUksBUGQ7L2tXANCEen`
  (err null). Re-derivation from the stored picks matches the
  committed hash, and the memo text read back from the chain
  (`FB:v1:lg-86812f74:5f11…262e`) matches the commit exactly.
- **Trophy gate (§6.3): Bubblegum GREEN.** House Merkle tree
  `2T98v7vxZs5pDb9wfekEKpvAnZA1fVtmPKeGearb61hS` (create tx
  `2PmDtfdphViBHXuoLWtheWpixUZHYXJ5S92HyYbJqtYKtqie4gRV3EPnojccr8iruu6pNeEK6ngCz8fKanBJKSot`,
  finalized). Test cNFT minted to the pot wallet via
  `POST /mint-trophy`: tx
  `4sA9N3737kZmzFj1eDXakrj3VE8CLBUqBs8witu53gZZeD5TRbHbAXcNevkhMj4axKidq45p3GAbbGMcxo4kMtKQ`
  (finalized), leaf asset ID
  `6Wkzio2SnemT7tmPiB2dArEPwvPEvL6MJ7QqsmSKADXx` (confirmed in the
  Bubblegum program log). Gate metadata: `trophies/` in this repo.
  Full decision record: spec §7.6.
