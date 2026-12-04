// Shared preference is applied before paint on both sign-in and workspace pages.
(() => {
  const root = document.documentElement, key = "ndc-theme";
  const system = matchMedia("(prefers-color-scheme: dark)");
  let preference;
  try { preference = localStorage.getItem(key); } catch (_) {}
  function apply() {
    const dark = preference === "dark" || (preference !== "light" && system.matches);
    root.dataset.theme = dark ? "dark" : "light";
    root.style.colorScheme = root.dataset.theme;
    const button = document.getElementById("theme");
    if (!button) return;
    button.setAttribute("aria-label", dark ? "Switch to light" : "Switch to dark");
    button.title = dark ? "Switch to light" : "Switch to dark";
    button.querySelector(".icon-moon").hidden = dark;
    button.querySelector(".icon-sun").hidden = !dark;
  }
  apply();
  document.addEventListener("DOMContentLoaded", () => {
    apply();
    document.getElementById("theme")?.addEventListener("click", () => {
      preference = root.dataset.theme === "dark" ? "light" : "dark";
      try { localStorage.setItem(key, preference); } catch (_) {}
      root.classList.add("theme-switching");
      apply();
      requestAnimationFrame(() => requestAnimationFrame(() => root.classList.remove("theme-switching")));
    });
  });
  system.addEventListener("change", apply);
  window.addEventListener("storage", event => {
    if (event.key === key || event.key === null) { preference = event.newValue; apply(); }
  });
})();
