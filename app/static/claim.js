/* Fantasy Bags — the winner claim flow (spec §3.5, Directive 7).
 *
 * Loaded on the league page when prizes exist. Clicking Claim:
 *   1. fetches the claim + the canonical message from the server
 *      (GET /api/claims/<id> — the server only serves it to the
 *      prize's own wallet session);
 *   2. shows the confirmation in place: exact amount, asset, and
 *      the destination — the winner's own Privy embedded wallet;
 *   3. on confirm, signs the message OFF-CHAIN with the embedded
 *      Solana wallet through the Privy JS SDK (a signature prompt,
 *      no transaction, no fee for the signer);
 *   4. posts the signature to /api/claims/<id>/request — the
 *      server verifies it, makes the exactly-once transition, and
 *      the claim executor pays the prize from the pot wallet.
 * Abandoning the prompt at any point leaves the prize CLAIMABLE:
 * nothing is locked, the winner just claims again.
 */

const SDK_URL = "https://esm.sh/@privy-io/js-sdk-core@0.82.0";

const result = () => document.getElementById("claim-result");
const say = (msg) => { const el = result(); if (el) el.textContent = msg; };

function solanaAccountOf(user) {
  const accounts = (user && user.linked_accounts) || [];
  return accounts.find(
    (a) => a.type === "wallet" && a.chain_type === "solana" && a.address
  ) || null;
}

async function signWithEmbeddedWallet(message) {
  const cfg = await (await fetch("/api/config")).json();
  if (!cfg.privy_app_id) throw new Error("Privy is not configured");
  const { default: Privy, LocalStorage } = await import(SDK_URL);
  const privy = new Privy({
    appId: cfg.privy_app_id, storage: new LocalStorage(),
  });
  if (typeof privy.initialize === "function") await privy.initialize();
  let user = privy.user || null;
  if (!user && privy.auth && typeof privy.auth.getUser === "function") {
    user = await privy.auth.getUser();
  }
  const account = solanaAccountOf(user);
  if (!account) {
    throw new Error("no embedded Solana wallet found — sign in first");
  }
  const provider = await privy.embeddedWallet.getSolanaProvider(account);
  const messageB64 = btoa(
    String.fromCharCode(...new TextEncoder().encode(message)));
  const resp = await provider.request({
    method: "signMessage",
    params: { message: messageB64 },
  });
  if (!resp || !resp.signature) {
    throw new Error("the wallet returned no signature");
  }
  return resp.signature; // base64, as the server expects
}

async function startClaim(claimId, button) {
  const panel = document.getElementById(`claim-panel-${claimId}`);
  button.disabled = true;
  try {
    const resp = await fetch(`/api/claims/${claimId}`);
    const body = await resp.json();
    if (!resp.ok) throw new Error(body.error || "could not load claim");
    const { claim, message } = body;
    panel.hidden = false;
    panel.innerHTML = "";
    const text = document.createElement("span");
    text.textContent =
      ` Claim ${body.amount_human} ${claim.asset} to your wallet` +
      ` ${claim.wallet}? Signing is free — it is not a transaction,` +
      ` and the network fee is paid by the pot, never deducted. `;
    const go = document.createElement("button");
    go.type = "button";
    go.textContent = "Sign & claim";
    go.addEventListener("click", async () => {
      go.disabled = true;
      say("Waiting for your signature in the Privy prompt…");
      try {
        const signature = await signWithEmbeddedWallet(message);
        say("Signature received — paying your prize from the pot…");
        const post = await fetch(`/api/claims/${claimId}/request`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ signature }),
        });
        const out = await post.json();
        if (!post.ok) throw new Error(out.error || "claim failed");
        const state = out.claim && out.claim.state;
        if (state === "CONFIRMED") {
          say("Prize paid — the payout transaction is on your league"
              + " page. Reloading…");
        } else {
          say(`Claim recorded (${state}). The payout is completing`
              + " on chain — reloading…");
        }
        setTimeout(() => window.location.reload(), 1200);
      } catch (e) {
        // A rejected/abandoned signature leaves the prize
        // CLAIMABLE — nothing is locked (§3.5 step 4).
        say(`Claim not completed: ${e.message || e}. Your prize is`
            + " still waiting — you can claim again.");
        go.disabled = false;
      }
    });
    panel.append(text, go);
  } catch (e) {
    say(`Could not start the claim: ${e.message || e}`);
    button.disabled = false;
  }
}

document.querySelectorAll(".claim-btn").forEach((button) => {
  button.addEventListener("click", () =>
    startClaim(button.dataset.claimId, button));
});
