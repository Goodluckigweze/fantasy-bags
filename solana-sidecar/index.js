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
 *   POST /mint-trophy  -> {to, metadata} -> trophy NFT (spec §6.3):
 *                         Bubblegum cNFT when MERKLE_TREE_ADDRESS is
 *                         set, standard Token-Metadata NFT otherwise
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

// Fail closed (Lane-1 audit finding 5): the sidecar holds the pot
// keypair, so without a shared token it must never serve at all —
// previously an unset SIDECAR_TOKEN silently disabled the request
// auth check and left every signing endpoint open. Checked before
// anything else loads so the refusal is unambiguous. (The
// --render-trophy CLI below is a pure local file render with no
// server and no signing, and stays usable without a token.)
if (!TOKEN && !process.argv.includes("--render-trophy")) {
  console.error(
    "SIDECAR_TOKEN is not set — refusing to start: the sidecar"
      + " never serves unauthenticated"
  );
  process.exit(1);
}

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
    merkle_tree: process.env.MERKLE_TREE_ADDRESS || null,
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
  const { to, amount, asset, memo } = await readBody(req);
  if (!to || amount == null) {
    return send(res, 400, { error: "to and amount required" });
  }
  const dest = new PublicKey(to);
  const tx = new Transaction();
  if (typeof memo === "string" && memo) {
    // The pot-outflow reference (FB-PAY:<claim> / FB-RAKE:<league>
    // / FB-REF:<row>): written on chain so the transfer is
    // discoverable by reference and the executor can ADOPT it
    // after a lost response instead of ever sending it twice.
    tx.add(
      new TransactionInstruction({
        keys: [{ pubkey: pot.publicKey, isSigner: true, isWritable: false }],
        programId: MEMO_PROGRAM_ID,
        data: Buffer.from(memo, "utf8"),
      })
    );
  }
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

// ---------------------------------------------------------------------------
// Trophy mint (spec §6.3, Day-4 tech gate)
//
// Primary path: Metaplex Bubblegum cNFT against the house Merkle
// tree (MERKLE_TREE_ADDRESS). Fallback (the §6.3 [DECISION]): a
// standard Metaplex Token-Metadata NFT. The response always says
// which standard actually minted — the product promise is "a
// trophy NFT lands in the winner's wallet"; compression is the
// optimisation, not the promise.
// ---------------------------------------------------------------------------
const zlib = require("node:zlib");

const B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz";
function b58encode(bytes) {
  const digits = [0];
  for (const byte of bytes) {
    let carry = byte;
    for (let i = 0; i < digits.length; i++) {
      carry += digits[i] << 8;
      digits[i] = carry % 58;
      carry = Math.floor(carry / 58);
    }
    while (carry > 0) {
      digits.push(carry % 58);
      carry = Math.floor(carry / 58);
    }
  }
  let out = "";
  for (const byte of bytes) {
    if (byte === 0) out += "1";
    else break;
  }
  return out + digits.reverse().map((d) => B58_ALPHABET[d]).join("");
}

// Trophy artwork, generated at mint time from this in-repo template
// (§6.3): a gold-gradient plaque with a simple cup silhouette,
// PNG-encoded with node:zlib only (no image dependencies).
const CRC_TABLE = (() => {
  const table = new Int32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    table[n] = c;
  }
  return table;
})();
function crc32(buf) {
  let c = 0xffffffff;
  for (const b of buf) c = CRC_TABLE[(c ^ b) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}
function pngChunk(type, data) {
  const len = Buffer.alloc(4);
  len.writeUInt32BE(data.length);
  const body = Buffer.concat([Buffer.from(type, "ascii"), data]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(body));
  return Buffer.concat([len, body, crc]);
}
function trophyPng() {
  // 96x96, FLAT colours only: a Bubblegum mint transaction has a
  // hard 1232-byte ceiling, so the artwork must deflate to a few
  // hundred bytes to ride inside a data-URI metadata document.
  const W = 96, H = 96;
  const raw = Buffer.alloc((W * 3 + 1) * H);
  const inCup = (x, y) => {
    if (y >= 26 && y <= 52) {
      const half = 21 - Math.floor(((y - 26) / 26) * 9);
      if (Math.abs(x - 48) <= half) return true;
      if (y >= 31 && y <= 44 && Math.abs(x - 48) >= 22
          && Math.abs(x - 48) <= 25) return true; // handles
    }
    if (y > 52 && y <= 65 && x >= 44 && x <= 52) return true; // stem
    if (y > 65 && y <= 71 && x >= 35 && x <= 61) return true;  // base
    return false;
  };
  for (let y = 0; y < H; y++) {
    const row = y * (W * 3 + 1);
    raw[row] = 0;
    for (let x = 0; x < W; x++) {
      const off = row + 1 + x * 3;
      const border = x < 3 || y < 3 || x >= W - 3 || y >= H - 3;
      if (border) {
        raw[off] = 60; raw[off + 1] = 42; raw[off + 2] = 8;
      } else if (inCup(x, y)) {
        raw[off] = 255; raw[off + 1] = 215; raw[off + 2] = 64;
      } else {
        raw[off] = 178; raw[off + 1] = 132; raw[off + 2] = 26;
      }
    }
  }
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(W, 0);
  ihdr.writeUInt32BE(H, 4);
  ihdr[8] = 8; // bit depth
  ihdr[9] = 2; // colour type RGB
  return Buffer.concat([
    Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
    pngChunk("IHDR", ihdr),
    pngChunk("IDAT", zlib.deflateSync(raw)),
    pngChunk("IEND", Buffer.alloc(0)),
  ]);
}

/**
 * Send an Umi builder and confirm by polling getSignatureStatuses
 * — the same pattern as sendAndTrack above. Umi's sendAndConfirm
 * uses the blockhash confirmation strategy that this VM's devnet
 * egress breaks (Day-2 finding: it reported "block height
 * exceeded" for the tree-creation transaction that had in fact
 * finalized). Returns {signature, sigBytes, status}.
 */
async function umiSendAndPoll(builder, u) {
  const sigBytes = await builder.send(u);
  const signature = b58encode(sigBytes);
  for (let attempt = 0; attempt < 45; attempt++) {
    try {
      const resp = await connection.getSignatureStatuses([signature], {
        searchTransactionHistory: attempt % 10 === 9,
      });
      const st = resp && resp.value && resp.value[0];
      if (st) {
        if (st.err) {
          throw new Error(`transaction failed on chain: ${JSON.stringify(st.err)}`);
        }
        if (st.confirmationStatus === "confirmed"
            || st.confirmationStatus === "finalized") {
          return { signature, sigBytes, status: st.confirmationStatus };
        }
      }
    } catch (e) {
      if (String(e.message || e).includes("failed on chain")) throw e;
    }
    await new Promise((r) => setTimeout(r, 2000));
  }
  return { signature, sigBytes, status: "sent" };
}

/** Truncate a string to at most `max` UTF-8 bytes (both Metaplex
 * programs cap the on-chain name at 32 bytes; the full name lives
 * in the metadata JSON the URI points to). */
function truncateBytes(str, max) {
  let out = "";
  for (const ch of String(str)) {
    if (Buffer.byteLength(out + ch, "utf8") > max) break;
    out += ch;
  }
  return out;
}

let _umi = null;
function umi() {
  if (_umi) return _umi;
  const { createUmi } = require("@metaplex-foundation/umi-bundle-defaults");
  const { mplBubblegum } = require("@metaplex-foundation/mpl-bubblegum");
  const { mplTokenMetadata } = require("@metaplex-foundation/mpl-token-metadata");
  const { keypairIdentity } = require("@metaplex-foundation/umi");
  const u = createUmi(RPC_URL).use(mplBubblegum()).use(mplTokenMetadata());
  const kp = u.eddsa.createKeypairFromSecretKey(
    Uint8Array.from(JSON.parse(fs.readFileSync(process.env.POT_KEYPAIR_PATH, "utf8")))
  );
  u.use(keypairIdentity(kp));
  _umi = u;
  return u;
}

function trophySlug(leagueName) {
  return String(leagueName || "league").toLowerCase()
    .replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "") || "league";
}

function trophyMetadataUri(meta) {
  // Both Metaplex programs cap the on-chain metadata URI at 200
  // bytes (Bubblegum: MetadataUriTooLong; Token-Metadata:
  // MAX_URI_LENGTH) — a data URI can NEVER be a trophy URI. The
  // metadata JSON must be hosted at a short public URL:
  // TROPHY_METADATA_BASE_URL is the directory the per-league
  // <slug>.json files live under (the app serves them in
  // production; the Day-4 gate hosts them from this repo).
  const base = process.env.TROPHY_METADATA_BASE_URL || "";
  if (!base) return null;
  return `${base.replace(/\/$/, "")}/${trophySlug(meta.league_name)}.json`;
}

async function handleMintTrophy(req, res) {
  const { to, metadata } = await readBody(req);
  if (!to) return send(res, 400, { error: "to required" });
  const metaIn = metadata || {};
  const name = metaIn.name
    || `Fantasy Bags Champion — ${metaIn.league_name || "League"}`;
  const meta = {
    name,
    league_name: metaIn.league_name || "",
    attributes: metaIn.attributes || [
      { trait_type: "league", value: String(metaIn.league_name || "") },
      { trait_type: "season", value: String(metaIn.season || "") },
      { trait_type: "final_score", value: String(metaIn.final_score ?? "") },
      { trait_type: "players", value: String(metaIn.players ?? "") },
    ],
  };
  const uri = trophyMetadataUri(meta);
  if (!uri) {
    return send(res, 500, {
      error: "TROPHY_METADATA_BASE_URL is not set: both Metaplex"
        + " programs cap the metadata URI at 200 bytes, so trophy"
        + " metadata must be hosted at a short public URL",
    });
  }
  const u = umi();
  const { publicKey, percentAmount, none, generateSigner } =
    require("@metaplex-foundation/umi");
  const tree = process.env.MERKLE_TREE_ADDRESS || "";
  const errors = [];
  if (tree) {
    try {
      const { mintV1, parseLeafFromMintV1Transaction } =
        require("@metaplex-foundation/mpl-bubblegum");
      const builder = await mintV1(u, {
        leafOwner: publicKey(to),
        merkleTree: publicKey(tree),
        metadata: {
          name: truncateBytes(meta.name, 32),
          uri,
          sellerFeeBasisPoints: percentAmount(0),
          collection: none(),
          creators: [{ address: u.identity.publicKey, verified: false, share: 100 }],
        },
      });
      const sent = await umiSendAndPoll(builder, u);
      const signature = sent.signature;
      let assetId = null;
      try {
        const leaf = await parseLeafFromMintV1Transaction(u, sent.sigBytes);
        assetId = String(leaf.id);
      } catch (e) {
        errors.push(`leaf parse: ${e.message || e}`);
      }
      return send(res, 200, {
        signature, standard: "bubblegum-cnft", asset_id: assetId,
        tree, to, name: meta.name,
        status: sent.status, warnings: errors,
      });
    } catch (e) {
      errors.push(`bubblegum: ${e.message || e}`);
    }
  } else {
    errors.push("bubblegum: MERKLE_TREE_ADDRESS not set");
  }
  // §6.3 fallback: standard Metaplex Token-Metadata NFT (same
  // hosted URI — it satisfies the 200-byte cap by construction).
  try {
    const { createNft } = require("@metaplex-foundation/mpl-token-metadata");
    const mint = generateSigner(u);
    const builder = await createNft(u, {
      mint, name: truncateBytes(meta.name, 32), uri,
      sellerFeeBasisPoints: percentAmount(0),
    });
    const sent = await umiSendAndPoll(builder, u);
    return send(res, 200, {
      signature: sent.signature, standard: "token-metadata",
      asset_id: String(mint.publicKey), mint: String(mint.publicKey),
      tree: tree || null, to, name: meta.name,
      status: sent.status, warnings: errors,
    });
  } catch (e) {
    return send(res, 500, {
      error: `trophy mint failed on both paths: ${e.message || e}`,
      warnings: errors,
    });
  }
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

// CLI: render the trophy artwork template to a PNG file and exit
// (used to produce the artwork files the metadata JSON points
// at):  node index.js --render-trophy <out.png>
if (process.argv[2] === "--render-trophy") {
  const out = process.argv[3];
  if (!out) {
    console.error("usage: node index.js --render-trophy <out.png>");
    process.exit(2);
  }
  fs.writeFileSync(out, trophyPng());
  console.log(`trophy artwork written to ${out}`);
  process.exit(0);
}

const server = http.createServer(async (req, res) => {
  try {
    if (req.headers["x-sidecar-token"] !== TOKEN) {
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
      return await handleMintTrophy(req, res);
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
