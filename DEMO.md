# Fantasy Bags — Demo production script

Live-walkthrough script per spec §11 / Directive 4: every screen is the real app at its public URL. Written Day 10 (Dec 14) from the Dec 13 recordings.

## Build / gate evidence log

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
