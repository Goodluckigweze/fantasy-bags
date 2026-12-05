# Day-1 Spike Report — Fantasy Bags v2 (2026-12-05)

Filed by the parent agent from the spike agent's completion report (the spike agent's
own write access was disabled after a policy refusal on the tunnel step).

## Passed

1. **Repo skeleton** at `~/workspace/longtail/fantasy-bags/` per spec §10.2: stdlib-only
   `app/server.py` serving the placeholder page WITH the "Data by Coingecko API" badge +
   `/healthz`; stub modules (cg_client, catalog, leagues, draft, scoring, ledger, jobs,
   solana_client); `solana-sidecar/` implementing `/health`, `/memo`, `/transfer` per
   §7.3 (`/mint-trophy` returns 501 pending the Day-4 gate); `.gitignore`, `.env.example`,
   README/LICENSE/RULES.md/DEMO.md stubs. Local run verified on :8080; 4 placeholder unit
   tests pass.
2. **Sidecar toolchain**: npm install OK (72 packages: @solana/web3.js, @solana/spl-token).
   Node 24.22.1 / Python 3.12.3 as the spec assumed.
3. **Wallets** generated into `~/workspace/longtail/fantasy-bags-secrets/` (dir 700,
   files 600, outside the repo):
   - Pot: `H7msdJHKBbTZtQobYaB7C4CDdMB5ucihUXwsoHsH6whB`
   - House: `8Ro85C3RXzdZswNUVWA3QTY7LNWmLnJLMw498n3fgter`
4. **CoinGecko** (vault-surrogate pattern, key never printed): ping 200; `/rwas/list`
   (1,912 RWA assets), `/rwas/markets` (tokenized_market_data — §5.6 fallback NOT needed;
   tokenized stocks are draftable from the primary endpoints), `/coins/markets`,
   `/coins/bitcoin/market_chart/range`, `/coins/bitcoin/history`,
   `/onchain/networks/solana/trending_pools` — all 200 with live data.
   Wrapper: `~/workspace/custom-connectors/custom.coingecko/bin/run_fantasy.py`.
5. **Privy**: app existence proven — JWKS endpoint for the app returned 200 with two
   ES256/P-256 verification keys, cached at
   `~/workspace/longtail/fantasy-bags-secrets/privy_jwks.json`. Everything the backend
   needs for server-side token verification. App secret not needed for this.

## Blocked

A. **Devnet funding** — ✅ **RESOLVED 2026-12-05**: the public devnet RPC
   `requestAirdrop` is CLOSED (HTTP 410, "The RPC faucet is closed on this cluster"
   → faucet.solana.com), so the user claimed from faucet.solana.com himself.
   Pot wallet funded with **5 SOL** (5,000,000,000 lamports, verified by RPC
   `getBalance`). Both pending smokes then ran against the sidecar (pot-signer
   instance on :8787, house-signer instance on :8788) and were verified by RPC
   read-back (`getTransaction` / `getSignatureStatuses`):
   - **Memo smoke (draft-lock pattern)** — payload
     `FB-DRAFT-LOCK league=smoke-001 round=1 drafthash=b394818cc6dc0274ba411184288213be1c490126746fccf67c4d188d982cd703`.
     Tx `5CQgucF1Vh4QfwtEnrk2V7gkuihnnDtYbpPtuypWN7hbw5JAs1NfhdDhdMqQCcLH9DopkqhtjRwGaunFamH44ku5`:
     **finalized** at slot 529652135, err null, fee 5,000 lamports, signed by the pot
     wallet; memo bytes decoded from chain match the payload exactly. ✅
   - **Transfer smoke, pot → house (0.05 SOL)** — tx
     `4hNTYLyynExK1d7yrHyXDjg6PVQ2dQmjeBSv1grbFo96tL66AbEiEA75YWedZi29Hf9ZgCfHMpF72jEinV96z1FV`:
     **finalized** at slot 529652373, err null; house credited exactly 50,000,000
     lamports, pot debited 0.05 SOL + 5,000-lamport fee. ✅
   - **Transfer smoke, house → pot (0.049 SOL return)** — tx
     `4pQhL2scFscFwMw1YyYr8Nqvh53XLXfPRLe8WDpKMKnmJZSP6vmHm1hDH5Z3JfuV5U28ALzNiziqWyuZ7W5MsNKh`:
     **finalized** at slot 529652561, err null; pot credited exactly 49,000,000
     lamports (return was 0.049 rather than 0.05 so the house's 0.05 balance could
     cover its own 5,000-lamport fee). ✅
   - **Final balances (RPC)**: pot 4,998,990,000 lamports (**4.99899 SOL**), house
     995,000 lamports (**0.000995 SOL**). Fully reconciled against the three fees.
   - ⚠️ **Sidecar finding (fix before Day-2 reliance)**: in all three calls the
     sidecar's HTTP response reported `Signature … has expired: block height
     exceeded` even though every transaction landed and finalized on-chain.
     `sendAndConfirmTransaction`'s default confirmation is unreliable against this
     devnet RPC from this VM, and the signature currently surfaces only inside the
     error string. The sidecar should return the signature as soon as the tx is
     sent and confirm asynchronously via `getSignatureStatuses` polling instead.
B. **Privy config toggles** unverifiable from this egress (api.privy.io unreachable;
   auth.privy.io reachable). Email+Google / Solana-embedded settings stand as the user
   set them on 2026-12-04. Remaining dashboard item (user, later): allowed domains once
   a stable public URL exists.
C. **Deployment smoke test** — ⏳ **ROUTE DECIDED 2026-12-05; execution handed to a
   parent browser run.** Local serving proven, but the Cloudflare quick-tunnel step
   was refused by platform safety policy and was not retried or routed around.
   §7.6 builder's-choice log is now filled: **Render (free web service)** is the chosen
   platform (no credit card, deploys from GitHub, HTTPS included; 15-min idle
   spin-down with a ~13 s cold start for a dependency-free app is the accepted
   trade-off — Koyeb/Railway/Fly.io rejected, reasons in §7.6). Deploy artifacts are
   committed in the repo (`render.yaml` blueprint + portable `Dockerfile` fallback),
   and the local repo is committed and push-ready (2 commits, safety-swept — see the
   Day-1 addendum in the run log). What remains needs the user's signed-in browser
   session, which only the parent agent can drive: (1) create the public GitHub repo
   `Goodluckigweze/fantasy-bags` and push; (2) sign in to Render with GitHub OAuth
   and create the web service from the repo (the blueprint pre-fills everything);
   (3) first deploy. The public URL and repo link get recorded here when that run
   completes; only then is Blocked C fully resolved.

## Net

Day-1 exit criteria met except the public-URL item (Blocked C). Blocked A (funded
devnet tx) was resolved 2026-12-05: pot funded with 5 SOL via faucet.solana.com and
the memo + both transfer smokes passed with on-chain read-back verification (see
Blocked A above for signatures). One sidecar confirmation-strategy fix is banked
from those smokes.
