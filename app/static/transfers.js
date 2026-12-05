// Fantasy Bags — transfer window (§2.5, §9.4): the swap form on
// the league home. The server enforces the window, the 2-swap
// cap and exclusive ownership; this only wires the form and the
// captain warning.
const form = document.getElementById("swap-form");
if (form) {
  const outSel = document.getElementById("swap-out");
  const warn = document.getElementById("swap-captain-warn");
  const syncWarn = () => {
    const opt = outSel.selectedOptions[0];
    warn.hidden = !(opt && opt.dataset.captain === "1");
  };
  outSel.addEventListener("change", syncWarn);
  syncWarn();
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const out = document.getElementById("swap-result");
    try {
      const resp = await fetch(`/api/leagues/${window.FB_LEAGUE_ID}/swap`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          out_asset_key: outSel.value,
          in_asset_key: document.getElementById("swap-in").value,
        }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "swap failed");
      out.textContent = "Swap recorded — reloading…";
      window.location.reload();
    } catch (err) {
      out.textContent = err.message;
    }
  });
}
