/* Fantasy Bags — Privy sign-in wiring (spec §7.1, Directive 3).
 *
 * Loads the Privy JS client SDK (the one client library the spec
 * allows), signs the player in with email or Google, makes sure an
 * embedded Solana wallet exists, then exchanges the Privy access
 * token for our server session via /api/auth/session — the backend
 * verifies the token against the app JWKS before setting a cookie.
 *
 * SDK surface used (verified against @privy-io/js-sdk-core 0.82.0):
 *   new Privy({appId, storage: new LocalStorage()})
 *   privy.auth.email.sendCode(email) / .loginWithCode(email, code)
 *   privy.auth.oauth.generateURL('google', redirectURI)
 *   privy.auth.oauth.loginWithCode(code, state, 'google')
 *   privy.embeddedWallet.createSolanaWallet()
 *   privy.getAccessToken(), privy.auth.logout()
 */

const SDK_URL = "https://esm.sh/@privy-io/js-sdk-core@0.82.0";

const $ = (id) => document.getElementById(id);
const status = (msg) => { $("auth-status").textContent = msg; };

let privy = null;

function solanaWalletOf(user) {
  const accounts = (user && user.linked_accounts) || [];
  const w = accounts.find(
    (a) => a.type === "wallet" && a.chain_type === "solana" && a.address
  );
  return w ? w.address : null;
}

async function establishSession(user) {
  let wallet = solanaWalletOf(user);
  if (!wallet) {
    status("Creating your embedded Solana wallet…");
    const created = await privy.embeddedWallet.createSolanaWallet();
    user = (created && created.user) || user;
    wallet = solanaWalletOf(user);
  }
  if (!wallet) throw new Error("no Solana wallet on the Privy user");
  const token = await privy.getAccessToken();
  if (!token) throw new Error("Privy returned no access token");
  const resp = await fetch("/api/auth/session", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token, wallet }),
  });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({}));
    throw new Error(err.error || `session failed (${resp.status})`);
  }
  await refreshMe();
}

async function refreshMe() {
  const resp = await fetch("/api/me");
  if (resp.ok) {
    const { user } = await resp.json();
    $("me-name").textContent = user.display_name || user.privy_user_id;
    $("me-wallet").textContent = user.wallet || "—";
    $("auth-signed-out").hidden = true;
    $("auth-signed-in").hidden = false;
    status("Signed in.");
  } else {
    $("auth-signed-out").hidden = false;
    $("auth-signed-in").hidden = true;
    status("Sign in to play — email or Google, wallet included.");
  }
}

async function handleOAuthReturn() {
  const params = new URLSearchParams(window.location.search);
  const code =
    params.get("privy_oauth_code") || params.get("code");
  const state =
    params.get("privy_oauth_state") ||
    params.get("state") ||
    sessionStorage.getItem("fb_privy_oauth_state");
  const provider =
    params.get("privy_oauth_provider") || "google";
  if (!code) return false;
  status("Finishing Google sign-in…");
  const user = await privy.auth.oauth.loginWithCode(code, state, provider);
  window.history.replaceState({}, "", window.location.pathname);
  await establishSession((user && user.user) || user);
  return true;
}

async function init() {
  let cfg;
  try {
    cfg = await (await fetch("/api/config")).json();
  } catch {
    status("Could not load app config.");
    return;
  }
  if (!cfg.privy_app_id) {
    status("Privy app ID is not configured on the server.");
    return;
  }
  let Privy, LocalStorage;
  try {
    ({ default: Privy, LocalStorage } = await import(SDK_URL));
  } catch (e) {
    status("Sign-in library failed to load (network needed for Privy).");
    return;
  }
  privy = new Privy({ appId: cfg.privy_app_id, storage: new LocalStorage() });
  if (typeof privy.initialize === "function") {
    try { await privy.initialize(); } catch { /* first call will surface errors */ }
  }

  $("email-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const email = $("email-input").value.trim();
    try {
      status("Sending code…");
      await privy.auth.email.sendCode(email);
      $("code-form").hidden = false;
      status(`Code sent to ${email}. Enter it below.`);
    } catch (e) {
      status(`Could not send code: ${e.message || e}`);
    }
  });

  $("code-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const email = $("email-input").value.trim();
    const code = $("code-input").value.trim();
    try {
      status("Verifying…");
      const user = await privy.auth.email.loginWithCode(email, code);
      await establishSession((user && user.user) || user);
    } catch (e) {
      status(`Sign-in failed: ${e.message || e}`);
    }
  });

  $("google-btn").addEventListener("click", async () => {
    try {
      status("Redirecting to Google…");
      const redirectURI = window.location.origin + window.location.pathname;
      const resp = await privy.auth.oauth.generateURL("google", redirectURI);
      const state = resp && (resp.state_code || resp.state);
      if (state) sessionStorage.setItem("fb_privy_oauth_state", state);
      window.location.assign(resp.url);
    } catch (e) {
      status(`Google sign-in failed to start: ${e.message || e}`);
    }
  });

  $("signout-btn").addEventListener("click", async () => {
    try { await privy.auth.logout(); } catch { /* server cookie is what matters */ }
    await fetch("/api/auth/logout", { method: "POST" });
    await refreshMe();
  });

  try {
    if (await handleOAuthReturn()) return;
  } catch (e) {
    status(`Google sign-in failed: ${e.message || e}`);
  }
  await refreshMe();
}

init();
