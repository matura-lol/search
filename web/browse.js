/* matura.lol — /browse filter.
   Narrows the subject / qualification chips and the grouped paper list as you
   type, opening the groups that still have matches. Plain DOM, no deps. */
(function () {
  "use strict";

  const input = document.getElementById("browse-filter");
  if (!input) return;
  const clear = document.getElementById("browse-clear");
  const empty = document.getElementById("browse-empty");
  const chips = Array.prototype.slice.call(document.querySelectorAll(".browse-chip[data-search]"));
  const items = Array.prototype.slice.call(document.querySelectorAll("#browse-papers .paper-item"));
  const groups = Array.prototype.slice.call(document.querySelectorAll(".browse-group"));

  /* Same folding as the backend search, so "zadania" matches "zadań". */
  function fold(value) {
    return String(value || "")
      .toLowerCase()
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .replace(/ł/g, "l");
  }

  /* Opening groups while filtering is only a search aid: clearing the filter
     must restore which groups were open before the filter was touched.
     Captured lazily on the first run() so a manual open before filtering
     is respected. */
  let openBefore = null;
  function restoreGroups() {
    groups.forEach(function (g) {
      g.open = openBefore.indexOf(g) !== -1;
    });
  }

  function run() {
    if (openBefore === null)
      openBefore = groups.filter(function (g) {
        return g.open;
      });
    const q = fold(input.value.trim());
    let anyChip = false;
    let anyItem = false;

    chips.forEach(function (chip) {
      const hit = !q || fold(chip.getAttribute("data-search")).indexOf(q) !== -1;
      chip.hidden = !hit;
      if (hit) anyChip = true;
    });
    items.forEach(function (item) {
      const hit = !q || fold(item.getAttribute("data-search")).indexOf(q) !== -1;
      item.hidden = !hit;
      if (hit) anyItem = true;
    });
    groups.forEach(function (group) {
      const hits = group.querySelectorAll(
        ".browse-chip:not([hidden]), .paper-item:not([hidden])",
      ).length;
      group.hidden = Boolean(q) && hits === 0;
      if (q) group.open = hits > 0;
    });

    if (clear) clear.hidden = !q;
    if (empty) empty.hidden = !q || anyChip || anyItem;
  }

  input.addEventListener("input", run);
  if (clear)
    clear.addEventListener("click", function () {
      input.value = "";
      run();
      restoreGroups();
      input.focus();
    });

  /* Same shortcuts as the app: "/" focuses the filter, Escape clears it. */
  document.addEventListener("keydown", function (e) {
    const typing = ["INPUT", "TEXTAREA", "SELECT"].indexOf(document.activeElement.tagName) !== -1;
    if (e.key === "/" && !typing && !e.ctrlKey && !e.metaKey && !e.altKey) {
      e.preventDefault();
      input.focus();
    } else if (e.key === "Escape" && input.value) {
      input.value = "";
      run();
      restoreGroups();
      input.focus();
    }
  });
})();
