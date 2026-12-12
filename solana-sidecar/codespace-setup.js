/**
 * Fantasy Bags — Codespaces chain setup helper (deployment kit).
 *
 * Owns everything on-chain for a Codespaces deployment, so the bash
 * start script never has to handle keys:
 *
 *   - generates FRESH devnet wallets (pot + house) into the codespace's
 *     gitignored .codespace-secrets/ directory — demo wallets are
 *     disposable by design; real keypairs are never copied here;
 *   - generates the local SIDECAR_TOKEN / SESSION_SECRET once and keeps
 *     them in the same directory (mode 0600);
 *   - creates the house devnet USDC mint (Day-3 pattern: house is the
 *     mint authority, 6 decimals) once either wallet is funded — if
 *     both are empty (a brand-new codespace) the mint is deferred and
 *     USDC_MINT is written empty; re-running after the faucet claim
 *     completes it;
 *   - writes .codespace-secrets/env.sh with every export the app and
 *     the sidecar read.
 *
 * Usage: node codespace-setup.js <secrets-dir>
 * Inputs (env): PRIVY_APP_ID, COINGECKO_API_KEY (already mapped from
 * the CG_API_KEY Codespaces secret by the start script),
 * COINGECKO_API_PLAN, SOLANA_RPC_URL, PORT, SIDECAR_PORT, DEMO_MODE,
 * DEMO_ROUND_MINUTES.
 */
"use strict";

const fs = require("node:fs");
const path = require("node:path");
const crypto = require("node:crypto");
const {
  Connection,
  Keypair,
  SystemProgram,
  Transaction,
  LAMPORTS_PER_SOL,
} = require("@solana/web3.js");
const { createMint, getMint } = require("@solana/spl-token");

const SECRETS_DIR = process.argv[2];
if (!SECRETS_DIR) {
  console.error("usage: node codespace-setup.js <secrets-dir>");
  process.exit(1);
}

const RPC_URL = process.env.SOLANA_RPC_URL || "https://api.devnet.solana.com";
const MINT_FUND_THRESHOLD = 0.02; // SOL the house needs to create the mint
const POT_TOPUP = 0.05; // SOL pot -> house when only the pot is funded
const POT_TOPUP_THRESHOLD = POT_TOPUP + 0.03; // topup + mint rent + fees

function shQuote(value) {
  return "'" + String(value).replace(/'/g, "'\\''") + "'";
}

function writeFile0600(file, contents) {
  fs.writeFileSync(file, contents, { mode: 0o600 });
  try {
    fs.chmodSync(file, 0o600);
  } catch {
    /* best effort */
  }
}

function loadOrCreateKeypair(name) {
  const file = path.join(SECRETS_DIR, `${name}-keypair.json`);
  // Ephemeral hosts (Render free, HF Spaces) wipe local disk on restart.
  // Importing the keypair from a host secret keeps the same pot, house
  // and mint across restarts instead of generating fresh unfunded
  // wallets each boot. Set POT_KEYPAIR_JSON / HOUSE_KEYPAIR_JSON in the
  // host secret store only, never in the repo.
  const fromEnv = process.env[`${name.toUpperCase()}_KEYPAIR_JSON`];
  if (fromEnv) {
    const bytes = JSON.parse(fromEnv);
    if (!Array.isArray(bytes) || bytes.length !== 64) {
      throw new Error(`${name.toUpperCase()}_KEYPAIR_JSON must be a 64 byte JSON array`);
    }
    const keypair = Keypair.fromSecretKey(Uint8Array.from(bytes));
    writeFile0600(file, JSON.stringify(Array.from(keypair.secretKey)));
    return { keypair, file, created: false };
  }
  if (fs.existsSync(file)) {
    return {
      keypair: Keypair.fromSecretKey(
        Uint8Array.from(JSON.parse(fs.readFileSync(file, "utf8")))
      ),
      file,
      created: false,
    };
  }
  const keypair = Keypair.generate();
  writeFile0600(file, JSON.stringify(Array.from(keypair.secretKey)));
  return { keypair, file, created: true };
}

function loadOrCreateLocalSecrets() {
  const file = path.join(SECRETS_DIR, "local-secrets.json");
  if (fs.existsSync(file)) {
    return JSON.parse(fs.readFileSync(file, "utf8"));
  }
  const secrets = {
    sidecar_token: crypto.randomBytes(24).toString("hex"),
    session_secret: crypto.randomBytes(32).toString("hex"),
  };
  writeFile0600(file, JSON.stringify(secrets, null, 2));
  return secrets;
}

function loadChainState() {
  const file = path.join(SECRETS_DIR, "chain-state.json");
  if (fs.existsSync(file)) {
    try {
      return JSON.parse(fs.readFileSync(file, "utf8"));
    } catch {
      return {};
    }
  }
  return {};
}

function saveChainState(state) {
  writeFile0600(
    path.join(SECRETS_DIR, "chain-state.json"),
    JSON.stringify(state, null, 2)
  );
}

/** Send a signed transaction and confirm by polling getSignatureStatuses
 * (the Day-2 pattern — sendAndConfirm's blockhash strategy misreports
 * landed transactions from some networks). */
async function sendAndPoll(connection, tx, signers) {
  const { blockhash, lastValidBlockHeight } =
    await connection.getLatestBlockhash("confirmed");
  tx.recentBlockhash = blockhash;
  tx.lastValidBlockHeight = lastValidBlockHeight;
  tx.feePayer = signers[0].publicKey;
  tx.sign(...signers);
  const signature = await connection.sendRawTransaction(tx.serialize());
  for (let attempt = 0; attempt < 45; attempt++) {
    const { value } = await connection.getSignatureStatuses([signature]);
    const status = value && value[0];
    if (status) {
      if (status.err) {
        throw new Error(`tx ${signature} failed: ${JSON.stringify(status.err)}`);
      }
      if (
        status.confirmationStatus === "confirmed" ||
        status.confirmationStatus === "finalized"
      ) {
        return signature;
      }
    }
    await new Promise((resolve) => setTimeout(resolve, 2000));
  }
  throw new Error(`tx ${signature} not confirmed within ~90s`);
}

async function main() {
  fs.mkdirSync(SECRETS_DIR, { recursive: true });
  try {
    fs.chmodSync(SECRETS_DIR, 0o700);
  } catch {
    /* best effort */
  }

  const pot = loadOrCreateKeypair("pot");
  const house = loadOrCreateKeypair("house");
  const localSecrets = loadOrCreateLocalSecrets();
  const state = loadChainState();
  if (process.env.USDC_MINT) state.usdc_mint = process.env.USDC_MINT;

  const connection = new Connection(RPC_URL, "confirmed");
  let potSol = null;
  let houseSol = null;
  let rpcError = null;
  try {
    const [potLamports, houseLamports] = await Promise.all([
      connection.getBalance(pot.keypair.publicKey),
      connection.getBalance(house.keypair.publicKey),
    ]);
    potSol = potLamports / LAMPORTS_PER_SOL;
    houseSol = houseLamports / LAMPORTS_PER_SOL;
  } catch (e) {
    rpcError = e && e.message ? e.message : String(e);
  }

  // --- USDC mint (house-created, Day-3 pattern) -------------------------
  let mintNote = "deferred";
  if (state.usdc_mint) {
    try {
      const { PublicKey } = require("@solana/web3.js");
      await getMint(connection, new PublicKey(state.usdc_mint));
      mintNote = "existing";
    } catch {
      if (process.env.USDC_MINT) {
        mintNote = "from USDC_MINT env, not revalidated this boot";
      } else {
      state.usdc_mint = "";
      mintNote = "recorded mint not found on this cluster; will recreate";
      }
    }
  }
  if (!state.usdc_mint && rpcError === null) {
    try {
      if (houseSol >= MINT_FUND_THRESHOLD) {
        state.usdc_mint = (
          await createMint(
            connection,
            house.keypair,
            house.keypair.publicKey,
            house.keypair.publicKey,
            6
          )
        ).toBase58();
        mintNote = "created (house-funded)";
      } else if (potSol >= POT_TOPUP_THRESHOLD) {
        const topup = new Transaction().add(
          SystemProgram.transfer({
            fromPubkey: pot.keypair.publicKey,
            toPubkey: house.keypair.publicKey,
            lamports: Math.round(POT_TOPUP * LAMPORTS_PER_SOL),
          })
        );
        await sendAndPoll(connection, topup, [pot.keypair]);
        state.usdc_mint = (
          await createMint(
            connection,
            house.keypair,
            house.keypair.publicKey,
            house.keypair.publicKey,
            6
          )
        ).toBase58();
        mintNote = "created (pot topped up the house)";
      } else {
        mintNote =
          "deferred — both wallets are unfunded; claim the devnet faucet to the pot, then re-run scripts/codespace_start.sh";
      }
    } catch (e) {
      mintNote = `deferred — mint creation failed: ${e && e.message ? e.message : e}`;
    }
  }
  if (rpcError !== null) {
    mintNote = `deferred — devnet RPC unreachable from here (${rpcError})`;
  }
  saveChainState(state);

  // --- env.sh ------------------------------------------------------------
  const env = {
    SOLANA_CLUSTER: "devnet",
    SOLANA_RPC_URL: RPC_URL,
    USDC_MINT: state.usdc_mint || "",
    POT_WALLET_ADDRESS: pot.keypair.publicKey.toBase58(),
    HOUSE_WALLET_ADDRESS: house.keypair.publicKey.toBase58(),
    POT_KEYPAIR_PATH: pot.file,
    HOUSE_KEYPAIR_PATH: house.file,
    SIDECAR_TOKEN: localSecrets.sidecar_token,
    SESSION_SECRET: localSecrets.session_secret,
    PRIVY_APP_ID: process.env.PRIVY_APP_ID || "",
    PRIVY_JWKS_PATH: path.join(SECRETS_DIR, "privy_jwks.json"),
    COINGECKO_API_KEY: process.env.COINGECKO_API_KEY || "",
    COINGECKO_API_PLAN: process.env.COINGECKO_API_PLAN || "pro",
    PORT: process.env.PORT || "8080",
    SIDECAR_PORT: process.env.SIDECAR_PORT || "8787",
    DEMO_MODE: process.env.DEMO_MODE || "0",
    DEMO_ROUND_MINUTES: process.env.DEMO_ROUND_MINUTES || "60",
    // Trophy minting (§6.3): the sidecar's /mint-trophy refuses
    // every call without TROPHY_METADATA_BASE_URL (both Metaplex
    // programs cap the metadata URI at 200 bytes, so the metadata
    // JSON must be hosted). Omitting it here silently cost the
    // deployed Staging Cup its trophy on 2026-12-05: settlement
    // completed, trophy_error recorded, no trophies row, Verify
    // 6/7. Default to the same repo-hosted trophies directory the
    // local stack uses; overridable from the environment.
    TROPHY_METADATA_BASE_URL:
      process.env.TROPHY_METADATA_BASE_URL ||
      "https://raw.githubusercontent.com/Goodluckigweze/fantasy-bags/main/trophies",
    // Optional: a Bubblegum Merkle tree for cNFT trophies. Empty
    // keeps the §6.3 Token-Metadata fallback in the same endpoint.
    MERKLE_TREE_ADDRESS: process.env.MERKLE_TREE_ADDRESS || "",
  };
  const lines = [
    "# Fantasy Bags — codespace runtime env (GENERATED by codespace-setup.js).",
    "# Lives in the gitignored .codespace-secrets/ directory. Do not commit.",
    ...Object.entries(env).map(([k, v]) => `export ${k}=${shQuote(v)}`),
    "",
  ];
  writeFile0600(path.join(SECRETS_DIR, "env.sh"), lines.join("\n"));

  // --- status ------------------------------------------------------------
  const fmt = (v) => (v === null ? "unknown (RPC unreachable)" : `${v} SOL`);
  console.log("--- codespace chain setup -----------------------------------");
  console.log(`pot wallet   : ${env.POT_WALLET_ADDRESS}  (${fmt(potSol)})`);
  console.log(`house wallet : ${env.HOUSE_WALLET_ADDRESS}  (${fmt(houseSol)})`);
  console.log(`usdc mint    : ${env.USDC_MINT || "(none yet)"} — ${mintNote}`);
  console.log(
    `coingecko key: ${env.COINGECKO_API_KEY ? "present" : "absent (degraded mode: pages render, catalogue stays empty)"}`
  );
  console.log("--------------------------------------------------------------");
}

main().catch((e) => {
  console.error("codespace-setup failed:", e && e.message ? e.message : e);
  process.exit(1);
});
