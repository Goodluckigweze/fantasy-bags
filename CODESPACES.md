# Fantasy Bags on GitHub Codespaces

The deployed demo runs in a GitHub Codespace: free hours on the owner's
GitHub account, no card, and the full stack — the Python app server plus
the Node Solana sidecar — in one machine with a public forwarded URL.

## Create it (one time)

1. Open the repo on github.com → **Code** → **Codespaces** →
   **Create codespace on main**.
2. Wait. The devcontainer's `postStartCommand` runs
   `scripts/codespace_start.sh` automatically on every start: it
   installs the sidecar's dependencies (first run), generates fresh
   devnet wallets, and starts both services. When the terminal shows
   **FANTASY BAGS STACK IS UP**, the stack is live.
3. Make the site public: open the **Ports** tab, right-click port
   **8080** → **Port Visibility** → **Public**. The forwarded address
   (of the form `https://<codespace-name>-8080.app.github.dev`) is the
   public site URL. Anyone with the link can open it.

## The fresh pot wallet — faucet step (one time)

A codespace gets **brand-new devnet wallets** (in the gitignored
`.codespace-secrets/` directory — demo wallets are disposable; the
project's real keypairs are never copied in). The start script prints
the pot address in a banner. A new pot holds 0 SOL, so before paid
games can run:

1. Go to <https://faucet.solana.com>, choose **Devnet**, paste the pot
   address, and claim. (The RPC airdrop endpoint is closed on devnet —
   the web faucet is the route, and it needs a human at the browser.)
2. Re-run the start script (below). Once the pot is funded it tops up
   the house wallet and **creates the house USDC mint automatically**;
   the mint address is recorded in `.codespace-secrets/env.sh`.

## Restarting the stack

- **Codespace stop/start:** nothing to do — the start script re-runs
  itself via `postStartCommand`, and it is idempotent (pidfile-guarded,
  existing wallets/secrets/mint are reused).
- **Manual restart:** from the repo root, `bash scripts/codespace_start.sh`.
  Processes run under `nohup`; logs live in `.codespace-run/logs/`
  (`app.log`, `sidecar.log`), pidfiles in `.codespace-run/`.

## Where the demo data lives

The app's SQLite database is `data/fantasy.db` inside the workspace,
and the snapshot archives live under `data/` too. Codespace workspaces
**persist across stops**, so leagues, drafts and settled results
survive restarts of the same codespace. Two cautions:

- The forwarded URL changes if the codespace is deleted and recreated.
- GitHub auto-deletes codespaces idle beyond the account's retention
  window (30 days by default) — export anything precious before then.

For filmed demo games, set `DEMO_MODE=1` in `.codespace-secrets/env.sh`
(compressed rounds) and re-run the start script.

## Two dashboard follow-ups

1. **CoinGecko key (for live prices and the draft catalogue).**
   Repo → **Settings** → **Secrets and variables** → **Codespaces** →
   **New repository secret**: name `CG_API_KEY`, value the CoinGecko
   Analyst key. Never commit the key to the repo. The start script maps
   it to the app automatically; after adding it, restart the codespace
   (or re-run the start script) and build the catalogue once with
   `python3 -m app.catalog`. Without the key the site still runs —
   pages render, the catalogue stays empty (degraded mode).
2. **Privy allowed domains (for sign-in on the public URL).**
   In the Privy dashboard for the Fantasy Bags app
   (`cmx9gzuz200yk0gi6tiqy1593`), add the codespace's forwarded origin
   (`https://<codespace-name>-8080.app.github.dev`) to the allowed
   domains, or embedded-wallet sign-in will refuse to run there.

## What the kit is made of

| File | Job |
| --- | --- |
| `.devcontainer/devcontainer.json` | Universal image (Python 3.12 + Node 20), forwards port 8080, runs the start script on every start |
| `scripts/codespace_start.sh` | Idempotent orchestrator: deps → wallets/mint/env → sidecar + app → health waits → status banner |
| `solana-sidecar/codespace-setup.js` | Chain state: fresh wallets, local secrets, house USDC mint, generated `env.sh` |
| `.codespace-secrets/` (generated, gitignored) | Keypairs, `env.sh`, local secrets, chain state, cached Privy JWKS |
