// Fantasy Bags — league home (§9.4): live standings polling,
// round tabs, boost arming. The live table refreshes from the
// standings API; the server-side tick refreshes prices every
// 15 minutes (§8.2), so a 30s poll always shows the latest tick.
const leagueId = window.FB_LEAGUE_ID;

function pct(v) {
  if (v === null || v === undefined) return "n/a";
  return (v >= 0 ? "+" : "") + v.toFixed(2) + "%";
}
function usd(v) {
  if (v === null || v === undefined) return "n/a";
  return "$" + v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}
function price(v) {
  if (v === null || v === undefined) return "n/a";
  return "$" + v.toLocaleString("en-US", { minimumFractionDigits: v < 10 ? 4 : 2, maximumFractionDigits: v < 10 ? 4 : 2 });
}
function shortWallet(w) {
  return w && w.length > 12 ? w.slice(0, 6) + "…" + w.slice(-4) : (w || "");
}
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function pickRows(picks, field) {
  return (picks || []).map(p => {
    const cap = p.is_captain ? ' <span class="cap-chip">CAPTAIN ×2</span>' : "";
    const dead = p.dead ? ' <span class="dead-chip">DEAD, settled at last price</span>' : "";
    const stale = p.stale ? ' <span class="stale-chip">last known price</span>' : "";
    const ret = p.return === null || p.return === undefined ? null : p.return * 100;
    return `<tr><td>${esc(p.symbol || p.asset_key)}${cap}${dead}${stale}</td>` +
      `<td>${price(p.open)}</td><td>${price(p[field])}</td><td>${pct(ret)}</td>` +
      `<td>${p.weight} unit${p.weight !== 1 ? "s" : ""}</td></tr>`;
  }).join("");
}

function divBadge(division) {
  return division ? ` <span class="div-badge">${esc(division)}</span>` : "";
}

function standingsBlock(standings, field, heading, division) {
  if (!standings || !standings.length) return "";
  const badge = divBadge(division);
  const rows = standings.map(s => {
    const boost = s.boost ? ' <span class="boost-chip">BOOST ×2</span>' : "";
    return `<tr><td>${s.rank ?? ""}</td><td><a href="/players/${esc(s.wallet)}"><code title="${esc(s.wallet)}">${esc(shortWallet(s.wallet))}</code></a>${badge}${boost}</td>` +
      `<td>${usd(s.bag_value_usd)}</td><td>${pct(s.round_score_pct)}</td><td>${pct(s.cumulative_pct)}</td></tr>`;
  }).join("");
  const cards = standings.map(s => {
    const boost = s.boost ? ' <span class="boost-chip">BOOST ×2</span>' : "";
    return `<article class="standing-card"><p><strong>#${s.rank ?? ""} <code>${esc(shortWallet(s.wallet))}</code></strong>${badge}${boost}</p>` +
      `<p class="meta">Bag ${usd(s.bag_value_usd)} · Round ${pct(s.round_score_pct)} · Season ${pct(s.cumulative_pct)}</p></article>`;
  }).join("");
  const drills = standings.map(s =>
    `<details class="bag-drill"><summary>Bag: <code>${esc(shortWallet(s.wallet))}</code> (seat ${esc(s.seat ?? "")})</summary>` +
    `<table class="bag-table"><thead><tr><th>Pick</th><th>Open</th><th>Now / close</th><th>Return</th><th>Weight</th></tr></thead>` +
    `<tbody>${pickRows(s.picks, field)}</tbody></table></details>`).join("");
  return `<h2>${esc(heading)}</h2>` +
    `<p class="fineprint">Provisional. This round is still running; scores freeze at the round close.</p>` +
    `<table class="standings"><thead><tr><th>#</th><th>Player</th><th>Bag value</th><th>Round</th><th>Season</th></tr></thead><tbody>${rows}</tbody></table>` +
    `<div class="standing-cards">${cards}</div>${drills}`;
}

async function refreshLive() {
  const box = document.getElementById("standings-live");
  if (!box || !leagueId) return;
  try {
    const resp = await fetch(`/api/leagues/${leagueId}/standings`);
    if (!resp.ok) return;
    const data = await resp.json();
    if (data.live && data.live.standings && data.live.standings.length) {
      box.innerHTML = standingsBlock(data.live.standings, "current",
        `Round ${data.live.round_no}: live table`, data.division);
    } else if (data.state !== "LIVE") {
      window.location.reload();  // season moved on (settled etc.)
    }
  } catch (e) { /* keep the last rendered table */ }
}

if (document.getElementById("standings-live")) {
  refreshLive();
  setInterval(refreshLive, 30000);
}

// Round tabs (§9.4): switch the visible frozen-round section.
document.querySelectorAll(".round-tab").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".round-tab").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    document.querySelectorAll(".round-section").forEach(sec => {
      sec.hidden = sec.dataset.round !== btn.dataset.round;
    });
  });
});

// Boost arming (§2.2): the server rejects late/double arms.
document.querySelectorAll(".boost-btn").forEach(btn => {
  btn.addEventListener("click", async () => {
    const out = document.getElementById("boost-result");
    try {
      const resp = await fetch(`/api/leagues/${leagueId}/boost`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ round_no: Number(btn.dataset.round) }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "could not arm the boost");
      out.textContent = `Boost armed for round ${data.boost.round_no}. That round's score will double.`;
      btn.disabled = true;
    } catch (e) {
      out.textContent = e.message;
    }
  });
});
