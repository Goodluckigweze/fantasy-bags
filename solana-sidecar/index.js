/**
 * Fantasy Bags — Solana sidecar (spec §7.3).
 *
 * Express-free Node HTTP service (node:http + @solana/web3.js), bound to
 * 127.0.0.1:<SIDECAR_PORT>, authenticated with the shared SIDECAR_TOKEN.
 * Loads the pot wallet keypair from POT_KEYPAIR_PATH (a JSON keypair file
 * OUTSIDE the repo, spec §7.4). Signs nothing it wasn't asked to sign by
 * the app, and the app asks only through the flows in spec §3.
 *
 * Endpoints:
 *   GET  /health       -> pot wallet balances (SOL + USDC), cluster
 *   POST /memo         -> {memo_text} -> Memo-program tx from pot wallet
 *   POST /transfer     -> {to, amount, asset: SOL|USDC, kind} -> transfer
 *   POST /mint-trophy  -> Day-4 tech gate (spec §6.3); 501 until then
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
  sendAndConfirmTransaction,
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
  console.error("sidecar: cannot load pot keypair:", e.message);
  process.exit(1);
}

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
  const signature = await sendAndConfirmTransaction(connection, tx, [pot]);
  send(res, 200, { signature });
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
  const signature = await sendAndConfirmTransaction(connection, tx, [pot]);
  send(res, 200, { signature });
}

const server = http.createServer(async (req, res) => {
  try {
    if (TOKEN && req.headers["x-sidecar-token"] !== TOKEN) {
      return send(res, 401, { error: "bad sidecar token" });
    }
    if (req.method === "GET" && req.url === "/health") {
      return await handleHealth(res);
    }
    if (req.method === "POST" && req.url === "/memo") {
      return await handleMemo(req, res);
    }
    if (req.method === "POST" && req.url === "/transfer") {
      return await handleTransfer(req, res);
    }
    if (req.method === "POST" && req.url === "/mint-trophy") {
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
