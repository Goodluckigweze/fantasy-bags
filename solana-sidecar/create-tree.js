/**
 * Fantasy Bags — one-time house operation (spec §6.3): create the
 * Bubblegum Merkle tree for this cluster. The tree address goes in
 * the MERKLE_TREE_ADDRESS env; the sidecar's /mint-trophy mints
 * cNFTs into it. Run once per cluster:
 *
 *   POT_KEYPAIR_PATH=... SOLANA_RPC_URL=... node create-tree.js
 *
 * Prints {tree, signature} as JSON. Tree config: maxDepth 14 /
 * maxBufferSize 64 / canopyDepth 0 = 16,384 leaves — the standard
 * Umi default, far beyond demo needs.
 */
"use strict";

const fs = require("node:fs");
const { createUmi } = require("@metaplex-foundation/umi-bundle-defaults");
const { mplBubblegum, createTree } = require("@metaplex-foundation/mpl-bubblegum");
const { generateSigner, keypairIdentity } = require("@metaplex-foundation/umi");

const B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz";
function b58encode(bytes) {
  const digits = [0];
  for (const byte of bytes) {
    let carry = byte;
    for (let i = 0; i < digits.length; i++) {
      carry += digits[i] << 8;
      digits[i] = carry % 58;
      carry = Math.floor(carry / 58);
    }
    while (carry > 0) { digits.push(carry % 58); carry = Math.floor(carry / 58); }
  }
  let out = "";
  for (const byte of bytes) { if (byte === 0) out += "1"; else break; }
  return out + digits.reverse().map((d) => B58[d]).join("");
}

async function main() {
  const rpc = process.env.SOLANA_RPC_URL || "https://api.devnet.solana.com";
  const umi = createUmi(rpc).use(mplBubblegum());
  const kp = umi.eddsa.createKeypairFromSecretKey(
    Uint8Array.from(JSON.parse(fs.readFileSync(process.env.POT_KEYPAIR_PATH, "utf8")))
  );
  umi.use(keypairIdentity(kp));
  const tree = generateSigner(umi);
  const builder = await createTree(umi, {
    merkleTree: tree,
    maxDepth: 14,
    maxBufferSize: 64,
    canopyDepth: 0,
  });
  // Send + poll getSignatureStatuses: sendAndConfirm's blockhash
  // strategy is unreliable from this VM (Day-2 finding — it
  // reported a finalized tree creation as expired).
  const { Connection } = require("@solana/web3.js");
  const conn = new Connection(rpc, "confirmed");
  const sigBytes = await builder.send(umi);
  const signature = b58encode(sigBytes);
  let status = "sent";
  for (let attempt = 0; attempt < 45; attempt++) {
    const resp = await conn.getSignatureStatuses([signature], {
      searchTransactionHistory: attempt % 10 === 9,
    });
    const st = resp && resp.value && resp.value[0];
    if (st) {
      if (st.err) throw new Error(`tree creation failed: ${JSON.stringify(st.err)}`);
      if (st.confirmationStatus === "confirmed"
          || st.confirmationStatus === "finalized") {
        status = st.confirmationStatus;
        break;
      }
    }
    await new Promise((r) => setTimeout(r, 2000));
  }
  console.log(JSON.stringify({
    tree: String(tree.publicKey),
    signature,
    status,
  }));
}

main().catch((e) => {
  console.error("create-tree failed:", e && e.message ? e.message : e);
  process.exit(1);
});
