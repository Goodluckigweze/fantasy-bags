/* Fantasy Bags — Privy sign-in wiring (spec §7.1, Directive 3).
 *
 * Loads the Privy JS client SDK (the one client library the spec
 * allows), signs the player in with email or Google, makes sure an
 * embedded Solana wallet exists, then exchanges the Privy access
 * token for our server session via /api/auth/session — the backend
 * verifies the token against the app JWKS before setting a cookie.
 * The wallet is then bound by proof, not by report: the server
 * issues a one-use nonce (/api/auth/bind/nonce), the embedded
 * wallet signs the bind message, and /api/auth/bind stores the
 * binding only when the Ed25519 signature verifies.
 * On a page load with a Privy session already live (reload,
 * reopened tab), restorePrivySession() runs the same wallet /
 * session / bind steps — a restored session never passes through
 * the login handlers, so without it the wallet is never found.
 *
 * SDK surface used (verified against the @privy-io/js-sdk-core
 * 0.82.0 package itself — dist types + bundled source — and
 * Privy's vanilla-JS guide, docs.privy.io/recipes/core-js):
 *   new Privy({appId, storage: new LocalStorage()})
 *   privy.initialize() — must complete before any other call
 *   Secure context (guide §3): the host page MUST mount a hidden
 *     iframe at privy.embeddedWallet.getURLAsync(), pass a message
 *     poster via privy.setMessagePoster(poster), and forward the
 *     iframe's window 'message' events to
 *     privy.embeddedWallet.onMessage(data). The SDK creates its
 *     embedded-wallet proxy ONLY from that poster; without it every
 *     proxy-backed call throws "Embedded wallet proxy not
 *     initialized" — including TEE-wallet signing, which routes
 *     through embeddedWallet.signWithUserSigner.
 *   privy.auth.email.sendCode(email) / .loginWithCode(email, code)
 *     — both resolve to an AuthenticatedUser ({user, token, ...});
 *     the User is on `.user`, never the top-level object.
 *   privy.auth.oauth.generateURL('google', redirectURI)
 *   privy.auth.oauth.loginWithCode(code, state, 'google')
 *   privy.user.get() → {user} — the authoritative, server-refreshed
 *     user; use it instead of trusting login/creation payloads.
 *   privy.embeddedWallet.createSolanaWallet() →
 *     {user: AuthenticatedUser, wallet: LinkedAccountSolanaEmbeddedWallet}
 *     — the created wallet is returned directly on `.wallet`.
 *   privy.embeddedWallet.getSolanaProvider(account, entropyId,
 *     entropyIdVerifier) — the entropy pair is required; the SDK's
 *     getEntropyDetailsFromUser(user) derives it (for a Solana
 *     account: entropyId = the wallet address, verifier =
 *     'solana-address-verifier').
 *   privy.getAccessToken(), privy.auth.logout()
 */

const SDK_URL = "https://esm.sh/@privy-io/js-sdk-core@0.82.0";

const $ = (id) => document.getElementById(id);
const status = (msg) => { $("auth-status").textContent = msg; };

let privy = null;
/* Named helpers exported by the SDK module (present in 0.82.0);
 * captured at load time so the wallet lookups below use the SDK's
 * own account/entropy logic where available. */
let sdkHelpers = {};

function solanaAccountOf(user) {
  if (typeof sdkHelpers.getUserEmbeddedSolanaWallet === "function") {
    const w = sdkHelpers.getUserEmbeddedSolanaWallet(user);
    if (w) return w;
  }
  const accounts = (user && user.linked_accounts) || [];
  return accounts.find(
    (a) => a.type === "wallet" && a.chain_type === "solana" && a.address
  ) || null;
}

function solanaWalletOf(user) {
  const account = solanaAccountOf(user);
  return account ? account.address : null;
}

async function fetchPrivyUser() {
  /* The authoritative user, refreshed from Privy's servers —
   * login and wallet-creation payloads can lag behind the wallet
   * actually provisioned for the account. */
  try {
    const resp = await privy.user.get();
    return (resp && resp.user) || null;
  } catch {
    return null;
  }
}

async function initEmbeddedWalletProxy() {
  /* Guide §3 "Connect to the secure context": mount the hidden
   * embedded-wallet iframe and wire bidirectional message passing.
   * Until a poster is set, the SDK has no proxy and every embedded
   * wallet operation fails with "Embedded wallet proxy not
   * initialized". */
  const iframe = document.createElement("iframe");
  iframe.id = "privy-embedded-wallet-iframe";
  const url = typeof privy.embeddedWallet.getURLAsync === "function"
    ? await privy.embeddedWallet.getURLAsync()
    : privy.embeddedWallet.getURL();
  iframe.src = url;
  iframe.style.display = "none";
  document.body.appendChild(iframe);
  const poster = {
    postMessage: (message, targetOrigin) => {
      if (iframe.contentWindow) {
        iframe.contentWindow.postMessage(message, targetOrigin);
      }
    },
    reload: () => { iframe.src = url; },
  };
  privy.setMessagePoster(poster);
  window.addEventListener("message", (e) => {
    if (e.source !== iframe.contentWindow) return;
    let data = e.data;
    if (typeof data === "string") {
      try { data = JSON.parse(data); } catch { return; }
    }
    try { privy.embeddedWallet.onMessage(data); } catch { /* not ours */ }
  });
}

async function solanaProviderFor(user, account) {
  let entropyId = account.address;
  let entropyIdVerifier = "solana-address-verifier";
  if (typeof sdkHelpers.getEntropyDetailsFromUser === "function" && user) {
    const det = sdkHelpers.getEntropyDetailsFromUser(user, account);
    if (det && det.entropyId === account.address && det.entropyIdVerifier) {
      entropyId = det.entropyId;
      entropyIdVerifier = det.entropyIdVerifier;
    }
  }
  return privy.embeddedWallet.getSolanaProvider(
    account, entropyId, entropyIdVerifier);
}

async function signBindMessage(user, message) {
  /* Sign with the embedded Solana wallet (same provider pattern
   * as claim.js): the server only binds a wallet whose key
   * produced this signature — an address alone proves nothing. */
  let account = solanaAccountOf(user);
  if (!account) {
    const fresh = await fetchPrivyUser();
    if (fresh) { user = fresh; account = solanaAccountOf(user); }
  }
  if (!account) throw new Error("no embedded Solana wallet to sign with");
  const provider = await solanaProviderFor(user, account);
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

async function bindWallet(user, wallet) {
  const nresp = await fetch("/api/auth/bind/nonce", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ wallet }),
  });
  const nbody = await nresp.json().catch(() => ({}));
  if (!nresp.ok) {
    throw new Error(nbody.error || "could not start wallet binding");
  }
  status("Confirm in your wallet that it belongs to this account…");
  const signature = await signBindMessage(user, nbody.message);
  const bresp = await fetch("/api/auth/bind", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ wallet, nonce: nbody.nonce, signature }),
  });
  const bbody = await bresp.json().catch(() => ({}));
  if (!bresp.ok) {
    throw new Error(bbody.error || "wallet binding failed");
  }
  return bbody.user;
}

async function establishSession(user) {
  let wallet = solanaWalletOf(user);
  if (!wallet) {
    /* The login payload can predate the wallet provisioned for
     * the account (create-on-login) — re-read the authoritative
     * user before concluding there is no wallet. */
    const fresh = await fetchPrivyUser();
    if (fresh) {
      user = fresh;
      wallet = solanaWalletOf(user);
    }
  }
  if (!wallet) {
    status("Creating your embedded Solana wallet…");
    const created = await privy.embeddedWallet.createSolanaWallet();
    /* 0.82.0 resolves to {user: AuthenticatedUser, wallet}: the
     * created wallet is on `.wallet` directly, and `.user` is a
     * session object whose own `.user` is the User — neither is
     * the User itself, so searching `.user.linked_accounts` finds
     * nothing. Prefer the returned wallet, then re-read the
     * authoritative user for the binding step. */
    if (created && created.wallet && created.wallet.address) {
      wallet = created.wallet.address;
    }
    const fresh = await fetchPrivyUser();
    if (fresh) {
      user = fresh;
      wallet = wallet || solanaWalletOf(user);
    } else if (created && created.user && created.user.user) {
      user = created.user.user;
      wallet = wallet || solanaWalletOf(user);
    }
  }
  if (!wallet) throw new Error("no Solana wallet on the Privy user");
  const token = await privy.getAccessToken();
  if (!token) throw new Error("Privy returned no access token");
  const resp = await fetch("/api/auth/session", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token }),
  });
  const body = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(body.error || `session failed (${resp.status})`);
  }
  /* Sign-to-bind: the session alone does not bind the wallet.
   * If the server has no binding for us — or holds a different
   * wallet — prove control of this wallet by signing the bind
   * message. An abandoned signature just leaves the account
   * wallet-less; wallet actions will ask again. */
  if (!body.user || body.user.wallet !== wallet) {
    await bindWallet(user, wallet);
  }
  await refreshMe();
}

async function restorePrivySession() {
  /* Session restore: a page load with a live Privy session
   * (reload, reopened tab) never passes through the login
   * handlers, so without this the Privy user is never read, an
   * existing embedded wallet is never found, and sign-to-bind
   * never runs — refreshMe() alone can only show whatever
   * binding the server already has. Detect the session and run
   * the same establishSession flow as a fresh sign-in. */
  const token = await privy.getAccessToken();
  if (!token) return; // no Privy session to restore
  const privyUser = await fetchPrivyUser();
  if (!privyUser) {
    throw new Error("Privy session found but the account could not be loaded");
  }
  const wallet = solanaWalletOf(privyUser);
  if (wallet) {
    /* Skip the work when the server already holds this exact
     * binding — establishSession would only re-confirm it. If
     * the server user is missing or bound to another wallet,
     * fall through and let establishSession repair it. */
    const resp = await fetch("/api/me").catch(() => null);
    if (resp && resp.ok) {
      const { user } = await resp.json().catch(() => ({}));
      if (user && user.wallet === wallet) return;
    }
  }
  await establishSession(privyUser);
}

async function refreshMe() {
  const resp = await fetch("/api/me");
  if (resp.ok) {
    const { user } = await resp.json();
    $("me-name").textContent = user.display_name || user.privy_user_id;
    $("me-wallet").textContent = user.wallet || "—";
    const profileLink = $("me-profile");
    if (profileLink && user.wallet) {
      profileLink.href = `/players/${user.wallet}`;
      profileLink.hidden = false;
    }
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
    const mod = await import(SDK_URL);
    ({ default: Privy, LocalStorage } = mod);
    sdkHelpers = {
      getUserEmbeddedSolanaWallet: mod.getUserEmbeddedSolanaWallet,
      getEntropyDetailsFromUser: mod.getEntropyDetailsFromUser,
    };
  } catch (e) {
    status("Sign-in library failed to load (network needed for Privy).");
    return;
  }
  privy = new Privy({ appId: cfg.privy_app_id, storage: new LocalStorage() });
  try {
    await privy.initialize();
  } catch (e) {
    status(`Sign-in unavailable: ${e.message || e}`);
    return;
  }
  try {
    await initEmbeddedWalletProxy();
  } catch (e) {
    status(`Wallet setup failed: ${e.message || e}`);
    return;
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
  /* Restored Privy session: recover the wallet and binding the
   * login handlers would have produced. A failure must not sign
   * the user out or break the plain signed-in view, so the error
   * is surfaced only after refreshMe() has rendered it. */
  let restoreError = null;
  try {
    await restorePrivySession();
  } catch (e) {
    restoreError = e;
  }
  await refreshMe();
  if (restoreError) {
    status(
      `Wallet setup did not finish: ${restoreError.message || restoreError}` +
      " — reload the page to try again.");
  }
}

init();
