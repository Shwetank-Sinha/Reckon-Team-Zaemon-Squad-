// Run before the stylesheets so a saved choice applies on the first paint.
(() => {
  const key = "reckon.theme";
  const root = document.documentElement;
  const system = matchMedia("(prefers-color-scheme: dark)");
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  let choice, button;
  try { choice = localStorage.getItem(key); } catch { /* Storage is optional. */ }

  function apply() {
    const dark = choice === "dark" || (choice !== "light" && system.matches);
    root.dataset.theme = dark ? "dark" : "light";
    if (!button) return;
    button.setAttribute("aria-checked",String(dark));
    button.title = dark ? "Switch to light mode" : "Switch to dark mode";
  }

  apply();
  system.addEventListener("change",apply);
  addEventListener("storage",event => {
    if (event.key !== key && event.key !== null) return;
    choice = event.newValue;
    apply();
  });
  document.addEventListener("DOMContentLoaded",() => {
    button = document.getElementById("theme-toggle");
    button.innerHTML = `<svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor"
      stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path class="moon" d="M20.9 13.4A9 9 0 0 1 10.6 3.1a7.5 7.5 0 0 0 10.3 10.3Z"/>
      <g class="sun"><circle cx="12" cy="12" r="4.2"/>
        <path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5"/>
      </g></svg>`;
    apply();
    button.addEventListener("click",event => {
      choice = root.dataset.theme === "dark" ? "light" : "dark";
      try { localStorage.setItem(key,choice); } catch { /* Still update this page. */ }
      if (event.detail && document.startViewTransition && !reduced.matches) {
        document.startViewTransition(apply);
      } else apply();
    });
  });
})();
