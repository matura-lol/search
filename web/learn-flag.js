/* Re-enable opt-in UI from the docs page: the study mode and the recap /
   "podobne zadania" panels. Kept tiny and dependency-free so /docs does not
   have to load the whole app. Keys match app.js / learn.js. */
(function () {
  "use strict";

  function flag(key, btnId, onLabel, offLabel) {
    const btn = document.getElementById(btnId);
    if (!btn) return;
    function off() {
      try {
        return localStorage.getItem(key) === "1";
      } catch {
        return false;
      }
    }
    function refresh() {
      const isOff = off();
      btn.textContent = isOff ? onLabel : offLabel;
      btn.disabled = !isOff;
    }
    btn.addEventListener("click", function () {
      try {
        localStorage.removeItem(key);
      } catch {
        /* private mode */
      }
      refresh();
    });
    refresh();
  }

  flag(
    "matura-lol-learn-disabled",
    "enable-learn",
    "Włącz tryb nauki",
    "Tryb nauki jest już włączony",
  );
  flag("matura-lol-recap-off", "enable-recap", "Włącz recap", "Recap jest już włączony");
  flag(
    "matura-lol-related-off",
    "enable-related",
    "Włącz podobne zadania",
    "Podobne zadania są już włączone",
  );
  flag(
    "matura-lol-stats-off",
    "enable-stats",
    "Włącz statystyki ruchu",
    "Statystyki ruchu są już włączone",
  );
})();
