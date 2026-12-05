# Fantasy Bags — Solana sidecar

Small Node HTTP service (spec §7.3) that holds the pot wallet key and
signs the app's Solana transactions: draft-lock memos, payouts /
rake / refunds, and (from the Day-4 gate) the winner's trophy mint.

## Run

```
npm install
POT_KEYPAIR_PATH=/path/outside/repo/pot-devnet.json \
SOLANA_CLUSTER=devnet \
SIDECAR_TOKEN=<shared secret> \
node index.js
```

Binds to `127.0.0.1:<SIDECAR_PORT>` (default 8787). Every request must
carry the `x-sidecar-token` header when `SIDECAR_TOKEN` is set.

## Endpoints

- `GET /health` — pot wallet SOL (+ USDC if `USDC_MINT` set), cluster.
- `POST /memo` `{memo_text}` — Memo-program transaction from the pot
  wallet; returns `{signature}`. Used at draft lock (spec §6.1).
- `POST /transfer` `{to, amount, asset: SOL|USDC, kind}` — transfer
  from the pot wallet; returns `{signature}`.
- `POST /mint-trophy` — lands at the Day-4 tech gate (spec §6.3).

## Devnet smoke test (Day 1)

With the sidecar running against devnet and a faucet-funded pot
wallet: `GET /health` shows a SOL balance, and `POST /memo` with a
draft-lock-shaped payload returns a signature that reads back on the
devnet RPC / explorer. Recorded in `../SPIKE_DAY1.md`.
