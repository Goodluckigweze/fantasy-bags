# Fantasy Bags — Demo production script

Live-walkthrough script per spec §11 / Directive 4: every screen is the real app at its public URL. Written Day 10 (Dec 14) from the Dec 13 recordings.

## Build / gate evidence log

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
