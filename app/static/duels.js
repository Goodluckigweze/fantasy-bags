// Fantasy Bags — duel creation (§9.6). Creates the duel via the
// API, then sends the creator to the duel page to stake.
const form = document.getElementById("duel-form");
if (form) {
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const out = document.getElementById("duel-result");
    try {
      const resp = await fetch("/api/duels", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: document.getElementById("d-name").value || null,
          stake_amount: document.getElementById("d-amount").value,
          stake_asset: document.getElementById("d-asset").value,
          duration_days: Number(document.getElementById("d-days").value),
          draft_mode: document.getElementById("d-draft").value,
        }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "could not create the duel");
      out.textContent = "Duel created — opening it so you can stake…";
      window.location.href = `/league/${data.duel.id}`;
    } catch (err) {
      out.textContent = err.message;
    }
  });
}
