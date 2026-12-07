/* matura.lol — mobile app tab bar.
   Fixed bottom navigation on phones (≤720px): Szukaj / Przeglądaj / Nauka /
   Statystyka / Więcej. Desktop never shows it. index.html and the
   server-rendered pages carry the markup; static/legal pages get it injected
   here. In-page actions reuse the SPA's existing handlers (app.js's search
   focus, learn.js's discover/studio), so the bar feels native everywhere. */
(function () {
  "use strict";

  const ICONS = {
    home: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.3-3.3"/></svg>',
    browse:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><rect x="4" y="4" width="7" height="7" rx="2"/><rect x="13" y="4" width="7" height="7" rx="2"/><rect x="4" y="13" width="7" height="7" rx="2"/><rect x="13" y="13" width="7" height="7" rx="2"/></svg>',
    learn:
      '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M13.5.67s.74 2.65.74 4.8c0 2.06-1.35 3.73-3.41 3.73-2.07 0-3.63-1.67-3.63-3.73l.03-.36C5.21 7.51 4 10.62 4 14c0 4.42 3.58 8 8 8s8-3.58 8-8C20 8.61 17.41 3.8 13.5.67zM11.71 19c-1.78 0-3.22-1.4-3.22-3.14 0-1.62 1.05-2.76 2.81-3.12 1.77-.36 3.6-1.21 4.62-2.58.39 1.29.59 2.65.59 4.04 0 2.65-2.15 4.8-4.8 4.8z"/></svg>',
    stats:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><path d="M4 20V11M10 20V4M16 20v-6M21 20H3"/></svg>',
    menu: '<svg viewBox="0 0 24 24" fill="currentColor"><circle cx="12" cy="5" r="1.8"/><circle cx="12" cy="12" r="1.8"/><circle cx="12" cy="19" r="1.8"/></svg>',
  };

  const BAR_MARKUP =
    '<a class="apptab" data-tab="home" href="/" aria-label="Szukaj" title="Szukaj">' +
    ICONS.home +
    "<span>Szukaj</span></a>" +
    '<a class="apptab" data-tab="browse" href="/browse" aria-label="Przeglądaj arkusze" title="Przeglądaj">' +
    ICONS.browse +
    "<span>Przeglądaj</span></a>" +
    '<button class="apptab" data-tab="learn" type="button" aria-label="Tryb nauki" title="Tryb nauki">' +
    ICONS.learn +
    "<span>Nauka</span></button>" +
    '<a class="apptab" data-tab="stats" href="/statystyka" aria-label="Statystyka" title="Statystyka">' +
    ICONS.stats +
    "<span>Statystyka</span></a>" +
    '<button class="apptab" data-tab="menu" type="button" aria-expanded="false" aria-haspopup="menu" aria-label="Więcej" title="Więcej">' +
    ICONS.menu +
    "<span>Więcej</span></button>" +
    '<div class="apptab-menu" id="apptab-menu" role="menu" hidden>' +
    '<a role="menuitem" href="/docs">Dokumentacja</a>' +
    '<a role="menuitem" href="/about">O projekcie</a>' +
    '<a role="menuitem" href="/privacy">Polityka prywatności</a>' +
    '<a role="menuitem" href="/terms">Regulamin</a>' +
    '<a role="menuitem" href="https://discord.gg/UBMVWXDJwU" target="_blank" rel="noopener">Wsparcie na Discordzie</a>' +
    "</div>";

  const $ = function (sel) {
    return document.querySelector(sel);
  };

  /* Firefox/Chrome on Android overlay their bottom toolbar on fixed bars and
     report env(safe-area-inset-bottom) as 0, so the app tab bar ends up cut
     behind the browser's navigation buttons. Track the visual viewport and
     expose the overlap as --browser-inset so the bar, sheets and content pad
     up above the browser UI (this also lifts them over the iOS keyboard). */
  function trackBrowserInset() {
    if (!window.visualViewport) return;
    function pad() {
      const overlap = Math.max(0, Math.round(window.innerHeight - window.visualViewport.height));
      document.documentElement.style.setProperty("--browser-inset", overlap + "px");
    }
    window.visualViewport.addEventListener("resize", pad);
    window.visualViewport.addEventListener("scroll", pad);
    window.addEventListener("resize", pad);
    pad();
  }
  trackBrowserInset();

  function isMobile() {
    /* Phones in landscape are wider than 720px; match them via hover:none +
       short height so the tab bar (and its wiring) works in any orientation. */
    return !!(
      window.matchMedia &&
      window.matchMedia("(max-width: 720px), (hover: none) and (max-height: 600px)").matches
    );
  }

  function ensureBar() {
    if ($("#apptabbar")) return;
    const bar = document.createElement("nav");
    bar.id = "apptabbar";
    bar.className = "apptabbar";
    bar.setAttribute("aria-label", "Nawigacja");
    bar.innerHTML = BAR_MARKUP;
    document.body.appendChild(bar);
  }

  function setActiveTab(name) {
    const tabs = document.querySelectorAll(".apptab");
    for (let i = 0; i < tabs.length; i += 1) {
      if (name && tabs[i].dataset.tab === name) tabs[i].setAttribute("data-active", "true");
      else tabs[i].removeAttribute("data-active");
    }
  }
  function setActive() {
    const path = location.pathname;
    setActiveTab(
      path === "/"
        ? "home"
        : path === "/browse"
          ? "browse"
          : path === "/statystyka"
            ? "stats"
            : null,
    );
  }

  /* ---------------- "Więcej" bottom sheet ---------------- */
  /* No full-screen scrim: the sheet floats above the bar, fades in, and a tap
     anywhere else (or Escape) fades it out. */
  let sheetGen = 0;
  function openSheet() {
    const sheet = $("#apptab-menu");
    const btn = $('.apptab[data-tab="menu"]');
    if (!sheet || !btn) return;
    sheetGen += 1;
    sheet.classList.remove("closing");
    sheet.hidden = false;
    void sheet.offsetWidth; /* restart the slide-up */
    sheet.classList.add("reveal");
    btn.setAttribute("aria-expanded", "true");
    btn.setAttribute("data-active", "true");
    document.addEventListener("click", outsideClose, true);
    document.addEventListener("keydown", escClose);
  }
  function closeSheet() {
    const sheet = $("#apptab-menu");
    const btn = $('.apptab[data-tab="menu"]');
    if (!sheet || sheet.hidden || sheet.classList.contains("closing")) return;
    const gen = ++sheetGen;
    sheet.classList.remove("reveal");
    sheet.classList.add("closing");
    if (btn) {
      btn.setAttribute("aria-expanded", "false");
      btn.removeAttribute("data-active");
    }
    let done = false;
    function finish() {
      if (done || gen !== sheetGen) return;
      done = true;
      sheet.removeEventListener("animationend", onEnd);
      sheet.classList.remove("closing");
      sheet.hidden = true;
      document.removeEventListener("click", outsideClose, true);
      document.removeEventListener("keydown", escClose);
    }
    function onEnd(e) {
      if (e.target === sheet) finish();
    }
    sheet.addEventListener("animationend", onEnd);
    setTimeout(finish, 260);
  }
  function outsideClose(e) {
    const sheet = $("#apptab-menu");
    if (!sheet || sheet.hidden) return;
    if (e.target.closest("#apptab-menu") || e.target.closest('.apptab[data-tab="menu"]')) return;
    closeSheet();
  }
  function escClose(e) {
    if (e.key === "Escape") closeSheet();
  }

  /* ---------------- in-page tab actions ---------------- */
  function goSearch(e) {
    /* Only the SPA (index.html) owns #q-home; everywhere else the anchor
       navigates to "/". */
    if (!$("#q-home")) return;
    e.preventDefault();
    const L = window.maturaLearn;
    if (L && L.closeStudio) L.closeStudio();
    setActiveTab("home");
    const q = $(".topbar:not(.hidden) #q-top") || $("#q-home");
    window.scrollTo({ top: 0 });
    if (q) q.focus();
  }
  function goLearn(e) {
    /* "Nauka" is the learning studio itself (learn.js), presented as a view
       inside the app on phones. Tapping it again closes it; the Nauka tab is
       highlighted while the studio is open. */
    const L = window.maturaLearn;
    if (L && L.openStudio) {
      e.preventDefault();
      if (L.isOpen && L.isOpen()) {
        L.closeStudio();
        setActiveTab("home");
        return;
      }
      L.openStudio("sm2");
      setActiveTab("learn");
      return;
    }
    const main = $("#topbar-learn-main");
    if (main) {
      e.preventDefault();
      main.click();
      return;
    }
    /* Static pages have no learning chrome — land on the search home. */
    if (location.pathname !== "/") location.href = "/";
  }

  function wire() {
    if (!isMobile()) return;
    ensureBar();
    setActive();
    const bar = $("#apptabbar");
    if (!bar) return;
    bar.addEventListener("click", function (e) {
      const tab = e.target.closest(".apptab");
      if (!tab) return;
      if (tab.dataset.tab === "menu") {
        e.preventDefault();
        /* Toggle: a second tap on Więcej closes the sheet (also cancels an
           in-progress fade-out and reopens). */
        const sheet = $("#apptab-menu");
        if (!sheet.hidden && !sheet.classList.contains("closing")) closeSheet();
        else openSheet();
      } else if (tab.dataset.tab === "learn") {
        goLearn(e);
      } else if (tab.dataset.tab === "home") {
        goSearch(e);
      }
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", wire);
  else wire();
})();
