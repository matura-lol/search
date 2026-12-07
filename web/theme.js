/* Apply the saved theme before first paint to avoid a flash of the wrong
   theme. Dark is the default (dark-first site); only an explicit saved
   choice switches to light. Loaded synchronously in <head>; CSP-safe
   (script-src 'self'). */
(function () {
  try {
    const saved = localStorage.getItem("matura-lol-theme");
    document.documentElement.dataset.theme = saved || "dark";
  } catch {
    document.documentElement.dataset.theme = "dark";
  }
  // A saved/manual choice also drives the address-bar colour, overriding the
  // per-OS media metas baked into the HTML.
  const dark = document.documentElement.dataset.theme === "dark";
  const metas = document.querySelectorAll('meta[name="theme-color"]');
  for (let i = 0; i < metas.length; i += 1) metas[i].parentNode.removeChild(metas[i]);
  const meta = document.createElement("meta");
  meta.name = "theme-color";
  meta.content = dark ? "#14161a" : "#ffffff";
  document.head.appendChild(meta);
})();
