// Live homepage ticker: current token prices from /api/ticker
// (CoinGecko via the server, 60s cache). Refreshes each minute.
// On any failure the placeholder copy stays; no stale or sample
// numbers are ever shown as live.
(function () {
  var track = document.getElementById("ticker-track");
  if (!track) return;
  function fmtPrice(v) {
    if (v >= 1000) return "$" + v.toLocaleString("en-US",
      {maximumFractionDigits: 0});
    if (v >= 1) return "$" + v.toLocaleString("en-US",
      {minimumFractionDigits: 2, maximumFractionDigits: 2});
    return "$" + v.toFixed(4);
  }
  function render(prices) {
    var items = prices.map(function (p) {
      var ch = p.change_24h;
      var arrow = ch == null ? "" :
        (ch >= 0 ? " ▲" : " ▼") + Math.abs(ch).toFixed(2) + "%";
      return p.symbol + " " + fmtPrice(p.price_usd) + arrow;
    }).concat(["Draft ten", "Captain counts double",
               "Winner takes 60%"]);
    // Duplicate the run so the -50% loop is seamless.
    track.textContent = "";
    items.concat(items).forEach(function (text) {
      var span = document.createElement("span");
      span.textContent = text;
      track.appendChild(span);
    });
  }
  function load() {
    fetch("/api/ticker").then(function (r) {
      if (!r.ok) throw new Error(r.status);
      return r.json();
    }).then(function (d) {
      if (d.prices && d.prices.length) render(d.prices);
    }).catch(function () { /* keep placeholder copy */ });
  }
  load();
  setInterval(load, 60000);
})();
