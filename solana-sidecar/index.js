/**
 * Fantasy Bags — Solana sidecar (spec §7.3).
 *
 * Express-free Node HTTP service (node:http + @solana/web3.js), bound to
 * 127.0.0.1:<SIDECAR_PORT>, authenticated with the shared SIDECAR_TOKEN.
 * Loads the signer keypair from POT_KEYPAIR_PATH (a JSON keypair file
 * OUTSIDE the repo, spec §7.4). Signs nothing it wasn't asked to sign by
 * the app, and the app asks only through the flows in spec §3.
 *
 * Endpoints:
 *   GET  /health       -> signer wallet balances (SOL + USDC), cluster
 *   POST /memo         -> {memo_text} -> Memo-program tx from the signer
 *   POST /transfer     -> {to, amount, asset: SOL|USDC, kind} -> transfer
 *   GET  /tx-status?signature=<sig> -> last known confirmation state
 *   POST /mint-trophy  -> Day-4 tech gate (spec §6.3); 501 until then
 *
 * Confirmation strategy (Day-2 fix, from the Day-1 spike finding):
 * sendAndConfirmTransaction's default blockhash-based confirmation is
 * unreliable against the devnet RPC from this VM — it reported
 * "block height exceeded" for transactions that had in fact landed and
 * finalized. So: we send the raw transaction, return the signature
 * IMMEDIATELY, and confirm asynchronously by polling
 * getSignatureStatuses. An HTTP response therefore reports the true
 * state — a sent signature plus its current confirmation status —
 * and never an error for a transaction that landed.
 */
"use strict";

const http = require("node:http");
const fs = require("node:fs");
const {
  Connection,
  Keypair,
  PublicKey,
  SystemProgram,
  Transaction,
  TransactionInstruction,
  LAMPORTS_PER_SOL,
} = require("@solana/web3.js");
const {
  getAssociatedTokenAddress,
  createAssociatedTokenAccountInstruction,
  createTransferInstruction,
  getAccount,
} = require("@solana/spl-token");

const MEMO_PROGRAM_ID = new PublicKey(
  "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr"
);

const PORT = parseInt(process.env.SIDECAR_PORT || "8787", 10);
const RPC_URL = process.env.SOLANA_RPC_URL || "https://api.devnet.solana.com";
const CLUSTER = process.env.SOLANA_CLUSTER || "devnet";
const TOKEN = process.env.SIDECAR_TOKEN || "";
const USDC_MINT = process.env.USDC_MINT || "";

function loadKeypair() {
  const path = process.env.POT_KEYPAIR_PATH;
  if (!path) throw new Error("POT_KEYPAIR_PATH not set");
  const raw = JSON.parse(fs.readFileSync(path, "utf8"));
  return Keypair.fromSecretKey(Uint8Array.from(raw));
}

const connection = new Connection(RPC_URL, "confirmed");
let pot;
try {
  pot = loadKeypair();
} catch (e) {
  console.error("sidecar: cannot load signer keypair:", e.message);
  process.exit(1);
}

// ---------------------------------------------------------------------------
// Async confirmation tracking: signature -> {confirmation_status, err, slot}
// ---------------------------------------------------------------------------
const txStates = new Map();
const POLL_INTERVAL_MS = 2000;
const POLL_MAX_ATTEMPTS = 90; // ~3 minutes of polling per signature

function statusRank(s) {
  return { processed: 1, confirmed: 2, finalized: 3 }[s] || 0;
}

async function pollSignature(signature) {
  for (let attempt = 0; attempt < POLL_MAX_ATTEMPTS; attempt++) {
    try {
      const resp = await connection.getSignatureStatuses([signature], {
        searchTransactionHistory: attempt % 10 === 9,
      });
      const st = resp && resp.value && resp.value[0];
      if (st) {
        const prev = txStates.get(signature) || {};
        const merged = {
          confirmation_status:
            statusRank(st.confirmationStatus) >=
            statusRank(prev.confirmation_status)
              ? st.confirmationStatus
              : prev.confirmation_status,
          err: st.err ? String(st.err) : null,
          slot: st.slot || prev.slot || null,
          seen_at: new Date().toISOString(),
        };
        txStates.set(signature, merged);
        if (st.err || st.confirmationStatus === "finalized") return;
      }
    } catch {
      // transient RPC failure — keep polling; the tx may still land
    }
    await new Promise((r) => setTimeout(r, POLL_INTERVAL_MS));
  }
}

/**
 * Sign + send a transaction, return its signature immediately, and start
 * background confirmation polling. One immediate status check is folded
 * into the response so callers often see "confirmed" right away — but the
 * response never waits for finalization and never errors on a landed tx.
 */
async function sendAndTrack(tx) {
  tx.feePayer = pot.publicKey;
  const { blockhash } = await connection.getLatestBlockhash("confirmed");
  tx.recentBlockhash = blockhash;
  tx.sign(pot);
  const signature = await connection.sendRawTransaction(tx.serialize(), {
    skipPreflight: false,
    preflightCommitment: "confirmed",
  });
  txStates.set(signature, {
    confirmation_status: null,
    err: null,
    slot: null,
    seen_at: new Date().toISOString(),
  });
  // One quick status probe (single RPC call, no waiting loop).
  try {
    const resp = await connection.getSignatureStatuses([signature]);
    const st = resp && resp.value && resp.value[0];
    if (st) {
      txStates.set(signature, {
        confirmation_status: st.confirmationStatus,
        err: st.err ? String(st.err) : null,
        slot: st.slot || null,
        seen_at: new Date().toISOString(),
      });
    }
  } catch {
    // ignore — background poller will pick it up
  }
  pollSignature(signature); // fire-and-forget background confirmation
  const state = txStates.get(signature);
  return {
    signature,
    status: state.confirmation_status || "sent",
    confirmation_status: state.confirmation_status,
    err: state.err,
  };
}

// ---------------------------------------------------------------------------
// HTTP plumbing
// ---------------------------------------------------------------------------
function readBody(req) {
  return new Promise((resolve, reject) => {
    let data = "";
    req.on("data", (c) => (data += c));
    req.on("end", () => {
      try {
        resolve(data ? JSON.parse(data) : {});
      } catch (e) {
        reject(e);
      }
    });
    req.on("error", reject);
  });
}

function send(res, code, obj) {
  const body = JSON.stringify(obj);
  res.writeHead(code, { "Content-Type": "application/json" });
  res.end(body);
}

async function handleHealth(res) {
  const sol = await connection.getBalance(pot.publicKey);
  let usdc = null;
  if (USDC_MINT) {
    try {
      const ata = await getAssociatedTokenAddress(
        new PublicKey(USDC_MINT),
        pot.publicKey
      );
      const acct = await getAccount(connection, ata);
      usdc = Number(acct.amount);
    } catch {
      usdc = 0;
    }
  }
  send(res, 200, {
    ok: true,
    cluster: CLUSTER,
    rpc: RPC_URL,
    pot_wallet: pot.publicKey.toBase58(),
    sol_lamports: sol,
    sol: sol / LAMPORTS_PER_SOL,
    usdc_raw: usdc,
  });
}

async function handleMemo(req, res) {
  const { memo_text } = await readBody(req);
  if (!memo_text || typeof memo_text !== "string") {
    return send(res, 400, { error: "memo_text required" });
  }
  const ix = new TransactionInstruction({
    keys: [{ pubkey: pot.publicKey, isSigner: true, isWritable: false }],
    programId: MEMO_PROGRAM_ID,
    data: Buffer.from(memo_text, "utf8"),
  });
  const tx = new Transaction().add(ix);
  const result = await sendAndTrack(tx);
  send(res, 200, result);
}

async function handleTransfer(req, res) {
  const { to, amount, asset } = await readBody(req);
  if (!to || amount == null) {
    return send(res, 400, { error: "to and amount required" });
  }
  const dest = new PublicKey(to);
  const tx = new Transaction();
  if ((asset || "SOL").toUpperCase() === "SOL") {
    tx.add(
      SystemProgram.transfer({
        fromPubkey: pot.publicKey,
        toPubkey: dest,
        lamports: Math.round(Number(amount) * LAMPORTS_PER_SOL),
      })
    );
  } else if ((asset || "").toUpperCase() === "USDC") {
    if (!USDC_MINT) return send(res, 400, { error: "USDC_MINT not set" });
    const mint = new PublicKey(USDC_MINT);
    const srcAta = await getAssociatedTokenAddress(mint, pot.publicKey);
    const dstAta = await getAssociatedTokenAddress(mint, dest);
    try {
      await getAccount(connection, dstAta);
    } catch {
      tx.add(
        createAssociatedTokenAccountInstruction(
          pot.publicKey,
          dstAta,
          dest,
          mint
        )
      );
    }
    tx.add(
      createTransferInstruction(
        srcAta,
        dstAta,
        pot.publicKey,
        BigInt(Math.round(Number(amount) * 1_000_000))
      )
    );
  } else {
    return send(res, 400, { error: "asset must be SOL or USDC" });
  }
  const result = await sendAndTrack(tx);
  send(res, 200, result);
}

async function handleTxStatus(req, res) {
  const url = new URL(req.url, "http://127.0.0.1");
  const signature = url.searchParams.get("signature");
  if (!signature) return send(res, 400, { error: "signature required" });
  // Refresh live from RPC so callers always get the freshest truth.
  try {
    const resp = await connection.getSignatureStatuses([signature], {
      searchTransactionHistory: true,
    });
    const st = resp && resp.value && resp.value[0];
    if (st) {
      txStates.set(signature, {
        confirmation_status: st.confirmationStatus,
        err: st.err ? String(st.err) : null,
        slot: st.slot || null,
        seen_at: new Date().toISOString(),
      });
    }
  } catch {
    // fall through to last known state
  }
  const state = txStates.get(signature);
  if (!state) {
    return send(res, 404, { signature, status: "unknown" });
  }
  send(res, 200, {
    signature,
    status: state.confirmation_status || "sent",
    confirmation_status: state.confirmation_status,
    err: state.err,
    slot: state.slot,
  });
}

const server = http.createServer(async (req, res) => {
  try {
    if (TOKEN && req.headers["x-sidecar-token"] !== TOKEN) {
      return send(res, 401, { error: "bad sidecar token" });
    }
    const path = req.url.split("?")[0];
    if (req.method === "GET" && path === "/health") {
      return await handleHealth(res);
    }
    if (req.method === "GET" && path === "/tx-status") {
      return await handleTxStatus(req, res);
    }
    if (req.method === "POST" && path === "/memo") {
      return await handleMemo(req, res);
    }
    if (req.method === "POST" && path === "/transfer") {
      return await handleTransfer(req, res);
    }
    if (req.method === "POST" && path === "/mint-trophy") {
      return send(res, 501, {
        error: "trophy mint lands at the Day-4 tech gate (spec §6.3)",
      });
    }
    send(res, 404, { error: "not found" });
  } catch (e) {
    send(res, 500, { error: String(e && e.message ? e.message : e) });
  }
});

server.listen(PORT, "127.0.0.1", () => {
  console.log(
    `fantasy-bags sidecar on 127.0.0.1:${PORT} cluster=${CLUSTER} pot=${pot.publicKey.toBase58()}`
  );
});
