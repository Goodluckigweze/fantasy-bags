// Fantasy Bags — draft room (spec §9.3).
// Server-driven state, WebSocket-free: poll the draft state every
// 2s and the pool whenever it changes. The server is the only
// authority on turns, the clock and the board — this file renders.

const leagueId = window.FB_LEAGUE_ID;
const $ = (id) => document.getElementById(id);

let state = null;
let poolType = "";
let poolQuery = "";
let poolCache = [];

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

function shortWallet(w) {
  return w ? `${w.slice(0, 4)}…${w.slice(-4)}` : "";
}

async function fetchState() {
  const resp = await fetch(`/api/leagues/${leagueId}/draft`);
  if (!resp.ok) return;
  state = await resp.json();
  render();
}

async function fetchPool() {
  const params = new URLSearchParams();
  if (poolQuery) params.set("q", poolQuery);
  if (poolType) params.set("type", poolType);
  params.set("limit", "100");
  const resp = await fetch(`/api/leagues/${leagueId}/catalog?${params}`);
  if (!resp.ok) return;
  poolCache = (await resp.json()).assets || [];
  renderPool();
}

function myTurn() {
  return state && state.turn && state.me && state.turn.wallet === state.me;
}

function renderPool() {
  const list = $("pool-list");
  if (!list) return;
  if (!poolCache.length) {
    list.innerHTML = "<li>No assets match.</li>";
    return;
  }
  const canPick = state && state.draft && state.draft.state === "RUNNING" && myTurn();
  list.innerHTML = poolCache.map((a) => `
    <li class="pool-row">
      <span class="pool-name">${a.image ? `<img src="${esc(a.image)}" alt="" width="18" height="18">` : ""}
      <strong>${esc(a.symbol || "?")}</strong> ${esc(a.name || "")}
      ${a.thin_pool ? '<span class="thin">thin pool</span>' : ""}</span>
      <span class="pool-price">${a.price != null ? "$" + Number(a.price).toLocaleString(undefined, { maximumFractionDigits: 6 }) : "n/a"}
      ${a.change_24h_pct != null ? `(${Number(a.change_24h_pct).toFixed(2)}%)` : ""}</span>
      ${canPick ? `<button type="button" class="pick-btn" data-asset="${esc(a.id)}">Pick</button>` : ""}
    </li>`).join("");
  list.querySelectorAll(".pick-btn").forEach((btn) => {
    btn.addEventListener("click", () => pick(btn.dataset.asset));
  });
}

function render() {
  if (!state) return;
  const d = state.draft;
  const status = $("draft-status");
  const onClock = $("on-clock");
  const clock = $("clock");
  if (!d) {
    status.textContent = "The draft has not started yet.";
    return;
  }
  if (d.state === "RUNNING" && state.turn) {
    onClock.innerHTML = `Pick ${state.turn.pick_number}, seat ${state.turn.seat}: <code>${esc(shortWallet(state.turn.wallet))}</code>${myTurn() ? ", <strong>your turn</strong>" : ""}`;
    clock.textContent = state.seconds_left != null ? `${state.seconds_left}s` : "";
    status.textContent = "";
  } else if (d.state === "CAPTAIN") {
    onClock.textContent = "Draft complete, captain window";
    clock.textContent = state.captain_seconds_left != null ? `${state.captain_seconds_left}s to name captains` : "";
    status.textContent = "Tap one of your picks in your bag to name your captain. No captain chosen = your first pick is captain.";
  } else if (state.league_state === "LIVE" || d.state === "LOCKED") {
    onClock.textContent = "Draft locked";
    clock.textContent = "Locked";
    status.innerHTML = state.lock
      ? `Hash <code>${esc(state.lock.doc_hash.slice(0, 16))}…</code> committed in <a href="${esc(state.lock.explorer_url)}">this Solana transaction</a>.`
      : "";
  }
  // Board: picks grouped by round (10 seats per round is wrong for
  // small leagues — group by picks_per_player count of seats).
  const per = state.picks_per_player;
  const seats = state.players.length;
  const board = $("board");
  if (!state.picks.length) {
    board.innerHTML = "<p>No picks yet.</p>";
  } else {
    let html = "";
    for (let r = 0; r < per; r++) {
      const roundPicks = state.picks.filter(
        (p) => Math.floor((p.pick_order - 1) / seats) === r);
      if (!roundPicks.length) continue;
      html += `<h3>Round ${r + 1}</h3><ol class="board-round">` +
        roundPicks.map((p) => `<li>#${p.pick_order} seat ${esc(seatOf(p.wallet))} · <strong>${esc(p.asset_key)}</strong>${p.auto_picked ? " (auto-pick)" : ""}${p.is_captain ? ' <span class="cap-chip">CAPTAIN</span>' : ""}</li>`).join("") +
        "</ol>";
    }
    board.innerHTML = html;
  }
  // My bag.
  const bag = $("my-bag");
  const mine = state.me ? (state.bags[state.me] || []) : [];
  if (!mine.length) {
    bag.innerHTML = "<li>Nothing drafted yet.</li>";
  } else {
    const inCaptain = d.state === "CAPTAIN";
    bag.innerHTML = mine.map((p) => `
      <li>${esc(p.asset_key)} · $${p.paper_usd.toLocaleString()} paper${p.is_captain ? ' <span class="cap-chip">CAPTAIN</span>' : ""}
      ${inCaptain && !p.is_captain ? `<button type="button" class="captain-btn" data-asset="${esc(p.asset_key)}">Make captain</button>` : ""}</li>`).join("");
    bag.querySelectorAll(".captain-btn").forEach((btn) => {
      btn.addEventListener("click", () => captain(btn.dataset.asset));
    });
  }
  renderPool();
}

function seatOf(wallet) {
  const p = (state.players || []).find((pl) => pl.wallet === wallet);
  return p ? p.seat : "?";
}

async function pick(assetKey) {
  $("draft-error").textContent = "";
  const resp = await fetch(`/api/leagues/${leagueId}/draft/pick`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ asset_key: assetKey }),
  });
  const data = await resp.json();
  if (!resp.ok) {
    $("draft-error").textContent = data.error || "pick failed";
    return;
  }
  await fetchState();
  await fetchPool();
}

async function captain(assetKey) {
  $("draft-error").textContent = "";
  const resp = await fetch(`/api/leagues/${leagueId}/draft/captain`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ asset_key: assetKey }),
  });
  const data = await resp.json();
  if (!resp.ok) {
    $("draft-error").textContent = data.error || "captain failed";
    return;
  }
  await fetchState();
}

$("pool-search").addEventListener("input", (e) => {
  poolQuery = e.target.value;
  fetchPool();
});
$("pool-chips").querySelectorAll(".chip").forEach((chip) => {
  chip.addEventListener("click", () => {
    $("pool-chips").querySelectorAll(".chip").forEach((c) => c.classList.remove("active"));
    chip.classList.add("active");
    poolType = chip.dataset.type;
    fetchPool();
  });
});

fetchState();
fetchPool();
setInterval(fetchState, 2000);
