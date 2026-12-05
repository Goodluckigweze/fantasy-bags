/* Fantasy Bags — league page actions (Day 3, spec §9).
   Plain fetch calls against the JSON API; the server verifies
   everything (a seat is never granted on the client's word). */

async function postJSON(url, payload) {
  const resp = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload || {}),
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
  return data;
}

function setText(id, text) {
  const el = document.getElementById(id);
  if (el) el.textContent = text;
}

// --- sign out (league pages) ------------------------------------------
const signout = document.getElementById("nav-signout");
if (signout) {
  signout.addEventListener("click", async (e) => {
    e.preventDefault();
    await postJSON("/api/auth/logout");
    window.location = "/";
  });
}

// --- create league ------------------------------------------------------
const createForm = document.getElementById("create-form");
if (createForm) {
  const kindSel = document.getElementById("f-kind");
  const paidFields = document.getElementById("paid-fields");
  kindSel.addEventListener("change", () => {
    paidFields.hidden = kindSel.value === "free";
  });
  createForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const free = kindSel.value === "free";
    const payload = {
      name: document.getElementById("f-name").value,
      entry_asset: free ? "NONE" : document.getElementById("f-asset").value,
      entry_amount: free ? null : document.getElementById("f-amount").value,
      max_players: parseInt(document.getElementById("f-max").value, 10),
      draft_mode: document.getElementById("f-draft").value,
      private: document.getElementById("f-private").checked,
    };
    try {
      const data = await postJSON("/api/leagues", payload);
      const lg = data.league;
      setText(
        "create-result",
        `League created: /league/${lg.id}` +
          (lg.invite_code ? ` — invite code: ${lg.invite_code}` : "") +
          (lg.entry_rate_usd
            ? ` — SOL price at creation: $${lg.entry_rate_usd}`
            : "")
      );
      window.location = `/league/${lg.id}`;
    } catch (err) {
      setText("create-result", `Could not create: ${err.message}`);
    }
  });
}

// --- join (free) ---------------------------------------------------------
const joinFree = document.getElementById("join-free-form");
if (joinFree) {
  joinFree.addEventListener("submit", async (e) => {
    e.preventDefault();
    const codeEl = document.getElementById("j-code");
    try {
      await postJSON(`/api/leagues/${window.FB_LEAGUE_ID}/join`, {
        invite_code: codeEl ? codeEl.value : null,
      });
      window.location.reload();
    } catch (err) {
      setText("join-result", `Could not join: ${err.message}`);
    }
  });
}

// --- join (paid): instructions + verify ----------------------------------
const payBtn = document.getElementById("pay-info-btn");
if (payBtn) {
  payBtn.addEventListener("click", async () => {
    const codeEl = document.getElementById("j-code");
    try {
      const data = await postJSON(`/api/leagues/${window.FB_LEAGUE_ID}/join`, {
        invite_code: codeEl ? codeEl.value : null,
      });
      const ins = data.instructions;
      setText("pi-to", ins.to);
      setText("pi-memo", ins.memo);
      setText("pi-ref", ins.reference_key);
      document.getElementById("pay-info").hidden = false;
    } catch (err) {
      setText("join-result", `Could not join: ${err.message}`);
    }
  });
}
const verifyBtn = document.getElementById("verify-btn");
if (verifyBtn) {
  verifyBtn.addEventListener("click", async () => {
    setText("join-result", "Checking the chain for your payment…");
    try {
      const data = await postJSON(
        `/api/leagues/${window.FB_LEAGUE_ID}/verify-entry`
      );
      setText(
        "join-result",
        `Entry verified — you are seat ${data.entry.seat}. Reloading…`
      );
      window.location.reload();
    } catch (err) {
      setText("join-result", `Not verified yet: ${err.message}`);
    }
  });
}
