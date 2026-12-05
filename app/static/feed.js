// Fantasy Bags — league feed (§9.4, Day 8): polls the feed API
// and renders system events + player posts in chat order. The
// server renders the same list into the page, so the feed reads
// fine before (and without) this script; polling just keeps it
// live while a draft or a round close lands.
const leagueId = window.FB_LEAGUE_ID;
const list = document.getElementById("feed-list");

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function shortWallet(w) {
  return w && w.length > 12 ? w.slice(0, 6) + "…" + w.slice(-4) : (w || "");
}
function when(ts) {
  const d = new Date(ts * 1000);
  return d.toLocaleString("en-GB", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", timeZone: "UTC" }) + " UTC";
}

function renderMessages(messages) {
  if (!list) return;
  if (!messages.length) {
    list.innerHTML = '<li class="feed-msg"><p>Nothing yet — the first event lands here.</p></li>';
    return;
  }
  list.innerHTML = messages.map(m => {
    if (m.kind === "system") {
      return `<li class="feed-msg feed-system"><p class="feed-meta">${when(m.created_at)} · game</p><p>${esc(m.body)}</p></li>`;
    }
    return `<li class="feed-msg"><p class="feed-meta">${when(m.created_at)} · <a href="/players/${esc(m.wallet)}"><code>${esc(shortWallet(m.wallet))}</code></a></p><p>${esc(m.body)}</p></li>`;
  }).join("");
  list.scrollTop = list.scrollHeight;
}

let lastId = null;
async function refreshFeed() {
  if (!list || !leagueId) return;
  try {
    const resp = await fetch(`/api/leagues/${leagueId}/feed`);
    if (!resp.ok) return;
    const data = await resp.json();
    const msgs = data.messages || [];
    const newest = msgs.length ? msgs[msgs.length - 1].id : 0;
    if (newest !== lastId) {
      lastId = newest;
      renderMessages(msgs);
    }
  } catch (e) { /* keep the last rendered feed */ }
}

if (list) {
  refreshFeed();
  setInterval(refreshFeed, 15000);
}

const form = document.getElementById("feed-form");
if (form) {
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const out = document.getElementById("feed-result");
    const box = document.getElementById("feed-body");
    try {
      const resp = await fetch(`/api/leagues/${leagueId}/feed`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ body: box.value }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "could not post");
      box.value = "";
      out.textContent = "";
      lastId = null;
      refreshFeed();
    } catch (e) {
      out.textContent = e.message;
    }
  });
}
