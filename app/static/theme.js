// Fantasy Bags theme toggle (Day-9 design pass; Day-10 icon
// refresh).
//
// Presentation only. The saved choice lives in localStorage
// under "fb-theme" and is applied to <html data-theme> before
// first paint by the inline bootstrap in every page's <head>;
// this script only wires the topbar button: it labels the
// button with the theme a click will switch TO, and on click
// flips the attribute and persists the choice. The sun and
// moon SVG icons are both in the markup; the stylesheet shows
// the one matching the target theme, so this script never
// touches the icons. No saved choice means the default dark
// theme.
(function () {
  var KEY = "fb-theme";

  function current() {
    return document.documentElement.getAttribute("data-theme") === "light"
      ? "light"
      : "dark";
  }

  function paint(btn) {
    var next = current() === "light" ? "dark" : "light";
    var label = btn.querySelector(".theme-label");
    if (label) label.textContent = next === "light" ? "Light" : "Dark";
    btn.setAttribute("aria-label", "Switch to " + next + " theme");
  }

  function init() {
    var btn = document.getElementById("theme-toggle");
    if (!btn) return;
    paint(btn);
    btn.addEventListener("click", function () {
      var next = current() === "light" ? "dark" : "light";
      document.documentElement.setAttribute("data-theme", next);
      try {
        localStorage.setItem(KEY, next);
      } catch (e) {
        /* private mode etc. — the flip still applies per-page */
      }
      paint(btn);
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
