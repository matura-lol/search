/* matura.lol — topbar chrome for server-rendered pages.
   The interactive SPA wires these in app.js; rendered pages are plain HTML
   without it, so this small script gives them the same topbar behaviour:
   theme toggle + the 3-dot menu. Same logic as app.js (applyThemeButton /
   initTheme / wireMenus). */
(function () {
  "use strict";

  const root = document.documentElement;

  function applyThemeButton() {
    const dark = root.dataset.theme === "dark";
    const btn = document.getElementById("theme-toggle");
    if (btn) {
      const glyph = btn.querySelector(".theme-glyph") || btn;
      glyph.textContent = dark ? "🌙" : "🌞";
      btn.setAttribute("aria-pressed", String(dark));
      btn.setAttribute("aria-label", dark ? "Włącz tryb jasny" : "Włącz tryb ciemny");
    }
    // A manual choice also drives the browser chrome (address bar).
    document.querySelectorAll('meta[name="theme-color"]').forEach(function (m) {
      m.remove();
    });
    const meta = document.createElement("meta");
    meta.name = "theme-color";
    meta.content = dark ? "#14161a" : "#ffffff";
    document.head.appendChild(meta);
  }

  function initTheme() {
    if (!root.dataset.theme) root.dataset.theme = "dark";
    applyThemeButton();
    const btn = document.getElementById("theme-toggle");
    if (!btn) return;
    btn.addEventListener("click", function () {
      const next = root.dataset.theme === "dark" ? "light" : "dark";
      root.dataset.theme = next;
      try {
        localStorage.setItem("matura-lol-theme", next);
      } catch {
        /* storage unavailable */
      }
      applyThemeButton();
      btn.classList.remove("spin");
      void btn.offsetWidth;
      btn.classList.add("spin");
    });
  }

  function wireMenus() {
    document.querySelectorAll(".menu").forEach(function (menu) {
      const btn = menu.querySelector(".menu-btn");
      const list = menu.querySelector(".menu-list");
      if (!btn || !list) return;
      const DUR = 280;
      const set = function (open) {
        const wasOpen = menu.classList.contains("open");
        btn.setAttribute("aria-expanded", open ? "true" : "false");
        clearTimeout(menu._openTimer);
        clearTimeout(menu._closeTimer);
        clearTimeout(menu._revealTimer);
        clearTimeout(menu._hideTimer);
        if (open) {
          if (wasOpen) return;
          list.classList.remove("rise");
          menu.classList.remove("closing");
          menu.classList.add("open");
          menu._openTimer = setTimeout(function () {
            list.hidden = false;
            list.classList.remove("reveal");
            void list.offsetWidth;
            list.classList.add("reveal");
            menu._revealTimer = setTimeout(function () {
              list.classList.remove("reveal");
            }, DUR);
            const first = list.querySelector('a[role="menuitem"]');
            if (first) first.focus();
          }, DUR);
        } else if (wasOpen) {
          menu.classList.remove("open");
          void menu.offsetWidth;
          menu.classList.add("closing");
          list.classList.remove("reveal");
          menu._closeTimer = setTimeout(function () {
            void list.offsetWidth;
            list.classList.add("rise");
            menu._hideTimer = setTimeout(function () {
              list.hidden = true;
              list.classList.remove("rise");
              menu.classList.remove("closing");
            }, DUR);
          }, DUR);
          btn.focus();
        }
      };
      btn.addEventListener("click", function (e) {
        e.stopPropagation();
        set(list.hidden);
      });
      document.addEventListener("click", function (e) {
        if (!menu.contains(e.target)) set(false);
      });
      document.addEventListener("keydown", function (e) {
        if (e.key === "Escape" && menu.classList.contains("open")) {
          set(false);
          e.stopImmediatePropagation();
        }
      });
      list.addEventListener("keydown", function (e) {
        const items = Array.prototype.slice.call(list.querySelectorAll('a[role="menuitem"]'));
        if (!items.length) return;
        const i = items.indexOf(document.activeElement);
        if (e.key === "ArrowDown") {
          e.preventDefault();
          items[Math.min(i + 1, items.length - 1)].focus();
        } else if (e.key === "ArrowUp") {
          e.preventDefault();
          items[Math.max(i - 1, 0)].focus();
        } else if (e.key === "Home") {
          e.preventDefault();
          items[0].focus();
        } else if (e.key === "End") {
          e.preventDefault();
          items[items.length - 1].focus();
        }
      });
    });
  }

  function wireAltPopover() {
    document.addEventListener("click", function (e) {
      const link = e.target.closest(".alt-popover-link");
      if (link) {
        const target = document.getElementById("problem-text-body");
        const details = target ? target.closest("details") : null;
        if (details) details.open = true;
        const alt = link.closest("details");
        if (alt) alt.removeAttribute("open");
      } else if (!e.target.closest(".alt-details")) {
        document.querySelectorAll(".alt-details[open]").forEach(function (d) {
          d.removeAttribute("open");
        });
      }
    });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape") {
        document.querySelectorAll(".alt-details[open]").forEach(function (d) {
          d.removeAttribute("open");
        });
      }
    });
  }

  initTheme();
  wireMenus();
  wireAltPopover();
})();
