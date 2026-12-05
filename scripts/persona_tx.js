#!/usr/bin/env node
/* Fantasy Bags — persona wallet helper for the proof runs.
 *
 * The app sidecar signs ONLY as the pot wallet (§7.3), so proof
 * personas (Day-5 keypairs in the secrets dir) need their own
 * signer for the two things a real player does with their own
 * wallet:
 *
 *   pay-entry <keypair.json> <league_id> <reference_key> <usdc>
 *     Send a league entry: an SPL transfer to the pot wallet
 *     carrying the league memo "FB:<league_id>" and the league's
 *     Solana Pay reference key (§3.2, §4.1) — exactly the shape
 *     the payment poller verifies on chain.
 *   sign <keypair.json> <message>
 *     Sign an off-chain message (the §3.5 prize-claim message)
 *     with the persona's Ed25519 key (@noble/curves — the same
 *     stack that produced the test_claims vector). Prints the
 *     base64 signature.
 *
 * Run with NODE_PATH=<repo>/solana-sidecar/node_modules and the
 * runtime env sourced (SOLANA_RPC_URL, USDC_MINT,
 * POT_WALLET_ADDRESS). Prints one JSON object on the last line.
 * Confirmation follows the Day-2 pattern: send, then poll
 * getSignatureStatuses — never trust the send call's own report.
 */
const fs = require("fs");

const RPC = process.env.SOLANA_RPC_URL || "https://api.devnet.solana.com";
const USDC_MINT = process.env.USDC_MINT || "";
const POT = process.env.POT_WALLET_ADDRESS || "";
const MEMO_PROGRAM = "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr";

function loadKeypair(path, web3) {
  const raw = JSON.parse(fs.readFileSync(path, "utf8"));
  return web3.Keypair.fromSecretKey(Uint8Array.from(raw));
}

async function pollConfirmed(connection, signature, timeoutMs = 120000) {
  const { getSignatureStatuses } = connection;
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const resp = await connection.getSignatureStatuses([signature], {
      searchTransactionHistory: true,
    });
    const st = resp && resp.value && resp.value[0];
    if (st) {
      if (st.err) throw new Error(`tx failed on chain: ${JSON.stringify(st.err)}`);
      if (st.confirmationStatus === "confirmed" ||
          st.confirmationStatus === "finalized") {
        return st.confirmationStatus;
      }
    }
    await new Promise((r) => setTimeout(r, 2000));
  }
  throw new Error(`tx ${signature} not confirmed within ${timeoutMs}ms`);
}

async function payEntry(keypairPath, leagueId, referenceKey, amountUsdc) {
  const web3 = require("@solana/web3.js");
  const spl = require("@solana/spl-token");
  const connection = new web3.Connection(RPC, "confirmed");
  const payer = loadKeypair(keypairPath, web3);
  const mint = new web3.PublicKey(USDC_MINT);
  const pot = new web3.PublicKey(POT);
  const srcAta = await spl.getAssociatedTokenAddress(mint, payer.publicKey);
  const dstAta = await spl.getAssociatedTokenAddress(mint, pot);
  const amount = BigInt(Math.round(Number(amountUsdc) * 1_000_000));
  const transferIx = spl.createTransferInstruction(
    srcAta, dstAta, payer.publicKey, amount);
  // Solana Pay reference key (§4.1): a read-only, non-signer key
  // on the transfer so the poller can attribute the payment.
  transferIx.keys.push({
    pubkey: new web3.PublicKey(referenceKey),
    isSigner: false, isWritable: false,
  });
  const memoIx = new web3.TransactionInstruction({
    keys: [],
    programId: new web3.PublicKey(MEMO_PROGRAM),
    data: Buffer.from(`FB:${leagueId}`, "utf8"),
  });
  const tx = new web3.Transaction().add(memoIx, transferIx);
  const { blockhash } = await connection.getLatestBlockhash("finalized");
  tx.recentBlockhash = blockhash;
  tx.feePayer = payer.publicKey;
  tx.sign(payer);
  const signature = await connection.sendRawTransaction(tx.serialize());
  const status = await pollConfirmed(connection, signature);
  return { signature, status, from: payer.publicKey.toBase58() };
}

function signMessage(keypairPath, message) {
  const { ed25519 } = require("@noble/curves/ed25519.js");
  const raw = JSON.parse(fs.readFileSync(keypairPath, "utf8"));
  const seed = Uint8Array.from(raw.slice(0, 32));
  const sig = ed25519.sign(Buffer.from(message, "utf8"), seed);
  return { signature: Buffer.from(sig).toString("base64") };
}

async function main() {
  const [cmd, ...args] = process.argv.slice(2);
  let out;
  if (cmd === "pay-entry") {
    out = await payEntry(args[0], args[1], args[2], args[3]);
  } else if (cmd === "sign") {
    out = signMessage(args[0], args[1]);
  } else {
    console.error("usage: persona_tx.js pay-entry|sign ...");
    process.exit(2);
  }
  console.log(JSON.stringify(out));
}

main().catch((e) => {
  console.error(e && e.message ? e.message : String(e));
  process.exit(1);
});
