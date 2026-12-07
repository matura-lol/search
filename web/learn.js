/* matura.lol — tryb nauki.
   Trzy narzędzia na istniejących danych. Użytkownik wpisuje termin (temat,
   przedmiot albo kod kwalifikacji), a my budujemy z pasujących zadań talię:
     • Wpajanie wiedzy  — powtórki rozłożone w czasie (algorytm SM-2) + Pomodoro
     • Szybka powtórka  — aktywne przypominanie (efekt testowania)
     • Trening przekrojowy — przeplatanie (interleaving) kilku terminów
   Postęp liczy się i zapisuje w całości po stronie klienta (localStorage). */
(function () {
  "use strict";

  /* ---------------- helpers ---------------- */
  const $ = function (sel, root) {
    return (root || document).querySelector(sel);
  };
  const $$ = function (sel, root) {
    return Array.prototype.slice.call((root || document).querySelectorAll(sel));
  };

  const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  function esc(v) {
    return String(v == null ? "" : v).replace(/[&<>"']/g, function (c) {
      return ESC[c];
    });
  }
  function fold(v) {
    return String(v == null ? "" : v)
      .toLowerCase()
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .replace(/ł/g, "l");
  }
  /* Strip the common Markdown/LaTeX markers so a card reads cleanly. The
     original question image carries the maths whenever OCR text is lossy. */
  function plain(text) {
    return String(text || "")
      .replace(/\$\$[\s\S]+?\$\$/g, " ")
      .replace(/\\\[[\s\S]+?\\\]/g, " ")
      .replace(/\\\([\s\S]+?\\\)/g, " ")
      .replace(/(?:^|[^\\])\$(?!\$)(?:\\.|[^$\\\n])+?\$/g, " ")
      .replace(/\\[a-zA-Z]+\s?/g, " ")
      .replace(/[{}]/g, "")
      .replace(/^#{1,6}\s+/gm, "")
      .replace(/\*\*(.+?)\*\*/g, "$1")
      .replace(/__([^_]+)__/g, "$1")
      .replace(/[*_`>|]/g, " ")
      .replace(/\s+/g, " ")
      .trim();
  }
  function shuffle(a) {
    for (let i = a.length - 1; i > 0; i -= 1) {
      const j = Math.floor(Math.random() * (i + 1));
      const t = a[i];
      a[i] = a[j];
      a[j] = t;
    }
    return a;
  }
  function fmt(sec) {
    const m = Math.floor(sec / 60),
      s = sec % 60;
    return (m < 10 ? "0" : "") + m + ":" + (s < 10 ? "0" : "") + s;
  }
  function chime() {
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      const ctx = new Ctx();
      const o = ctx.createOscillator(),
        g = ctx.createGain();
      o.type = "sine";
      o.frequency.value = 660;
      o.connect(g);
      g.connect(ctx.destination);
      g.gain.setValueAtTime(0.0001, ctx.currentTime);
      g.gain.exponentialRampToValueAtTime(0.16, ctx.currentTime + 0.03);
      g.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + 0.9);
      o.start();
      o.stop(ctx.currentTime + 1);
      setTimeout(function () {
        try {
          ctx.close();
        } catch {
          /* noop */
        }
      }, 1200);
    } catch {
      /* audio is a nicety, never a blocker */
    }
  }

  /* ---------------- storage / profile ---------------- */
  const STORE = "matura-lol-learn";
  const POOL = "matura-lol-pool-";
  const POOL_TTL = 6 * 3600 * 1000;

  const LEVEL_NAMES = [
    "Nowicjusz",
    "Uczeń",
    "Bywalec",
    "Znawca",
    "Ekspert",
    "Mistrz",
    "Architekt wiedzy",
    "Legenda matury",
    "Mózg roku",
    "Nieśmiertelny",
  ];

  const BADGES = {
    first: { emoji: "🌱", label: "Pierwsze kroki" },
    streak3: { emoji: "🔥", label: "Rozpalony (3 sesje)" },
    streak7: { emoji: "🏆", label: "Tydzień ognia" },
    cards50: { emoji: "📚", label: "50 powtórek" },
    perfect: { emoji: "🎯", label: "Bezbłędna runda" },
    level5: { emoji: "⭐", label: "Poziom 5" },
    pomodoro4: { emoji: "🍅", label: "4 pomodoro" },
  };

  function defaultProfile() {
    return {
      v: 1,
      xp: 0,
      level: 1,
      streak: 0,
      bestStreak: 0,
      lastDay: "",
      reviews: 0,
      correct: 0,
      pomodoros: 0,
      sessions: 0,
      cards: {},
      badges: [],
      updated: 0,
    };
  }
  function loadProfile() {
    try {
      const raw = JSON.parse(localStorage.getItem(STORE) || "null");
      if (!raw || typeof raw !== "object") return defaultProfile();
      const p = Object.assign(defaultProfile(), raw);
      p.cards = raw.cards && typeof raw.cards === "object" ? raw.cards : {};
      p.badges = Array.isArray(raw.badges) ? raw.badges : [];
      return p;
    } catch {
      return defaultProfile();
    }
  }
  const profile = loadProfile();
  function saveProfile() {
    profile.updated = Date.now();
    try {
      localStorage.setItem(STORE, JSON.stringify(profile));
    } catch {
      /* private mode / quota — keep going in memory */
    }
  }
  function award(id) {
    if (profile.badges.indexOf(id) !== -1) return false;
    profile.badges.push(id);
    return true;
  }

  function xpForLevel(l) {
    return 50 * (l - 1) * l;
  }
  function levelForXp(xp) {
    let l = 1;
    while (l < 99 && xp >= xpForLevel(l + 1)) l += 1;
    return l;
  }
  function xpIntoLevel(xp) {
    const level = levelForXp(xp),
      base = xpForLevel(level),
      next = xpForLevel(level + 1);
    return {
      level: level,
      next: next,
      pct: Math.min(1, Math.max(0, (xp - base) / Math.max(1, next - base))),
    };
  }
  function addXp(n) {
    profile.xp = (profile.xp || 0) + n;
    profile.level = levelForXp(profile.xp);
  }
  function levelName(l) {
    return LEVEL_NAMES[Math.min(Math.max(l, 1), LEVEL_NAMES.length) - 1];
  }

  function dayKey(d) {
    d = d || new Date();
    return (
      d.getFullYear() +
      "-" +
      String(d.getMonth() + 1).padStart(2, "0") +
      "-" +
      String(d.getDate()).padStart(2, "0")
    );
  }
  function yesterdayKey() {
    const d = new Date();
    d.setDate(d.getDate() - 1);
    return dayKey(d);
  }
  function bumpStreak() {
    const today = dayKey();
    if (profile.lastDay === today) return false;
    profile.streak = profile.lastDay === yesterdayKey() ? (profile.streak || 0) + 1 : 1;
    profile.lastDay = today;
    if (profile.streak > (profile.bestStreak || 0)) profile.bestStreak = profile.streak;
    return true;
  }

  /* ---------------- SM-2 ---------------- */
  function newCardState() {
    return { ef: 2.5, reps: 0, interval: 0, due: 0, lapses: 0, last: 0 };
  }
  function schedule(st, q) {
    if (q < 3) {
      st.reps = 0;
      st.lapses = (st.lapses || 0) + 1;
      st.interval = 0;
      st.due = Date.now() + 10 * 60 * 1000;
    } else {
      st.ef = Math.max(1.3, (st.ef || 2.5) + (0.1 - (5 - q) * (0.08 + (5 - q) * 0.02)));
      st.reps = (st.reps || 0) + 1;
      if (st.reps === 1) st.interval = 1;
      else if (st.reps === 2) st.interval = 6;
      else st.interval = Math.round((st.interval || 6) * st.ef);
      st.due = Date.now() + st.interval * 86400000;
    }
    st.last = Date.now();
    return st;
  }
  /* Simulate a grade to preview the next review. The user-facing unit is a
     "sesja" — one study session per day for a given deck. */
  function nextIntervalLabel(card, q) {
    const st = profile.cards[card.id];
    const clone = Object.assign(
      newCardState(),
      st ? { ef: st.ef, reps: st.reps, interval: st.interval } : {},
    );
    schedule(clone, q);
    if (q < 3) return "wróć w tej sesji";
    const n = clone.interval;
    return n <= 1 ? "następna sesja" : "za " + n + " sesji";
  }

  /* ---------------- data (term -> deck) ---------------- */
  function getJSON(path) {
    return fetch(path, { headers: { Accept: "application/json" } }).then(function (res) {
      if (!res.ok) throw new Error("HTTP " + res.status);
      return res.json();
    });
  }
  function suggestTerms(term) {
    return getJSON("/api/suggest?q=" + encodeURIComponent(term) + "&limit=8")
      .then(function (d) {
        return (d.suggestions || []).slice(0, 8);
      })
      .catch(function () {
        return [];
      });
  }
  /* Listening tasks have no audio file in the corpus, so they cannot be
     studied as cards — keep them out of every deck. */
  function isAudioTask(text) {
    return /nagrani|uslysz|wysluch|sluchani|sluchaj|dwukrotnie|audio|mp3|odsluch|posluchaj/.test(
      fold(text),
    );
  }
  /* Informatory print the correct answer inside the task itself, so they make
     no sense as flashcards — keep them out of every deck too. */
  function isInformator(r) {
    return (
      fold(r.category || "").indexOf("informator") !== -1 ||
      fold(r.subject || "") === "informator" ||
      fold(r.paper_id || "").indexOf("informator") === 0
    );
  }
  /* Practical vocational exams are hands-on workshops, not quiz material. */
  function isPractical(r) {
    return (
      fold(r.paper_id || "").indexOf("praktyczn") !== -1 ||
      fold(r.category || "").indexOf("praktyczn") !== -1
    );
  }
  function cardFrom(r) {
    return {
      id: r.id,
      subject: r.subject || "",
      subject_label: r.subject_label || r.subject || "",
      number: r.number || "",
      year: r.year || null,
      points: r.points || 0,
      ptype: r.ptype || "",
      text: plain(r.text || "").slice(0, 1400),
      solution: plain(r.solution || "").slice(0, 1600),
      answer_text: plain(r.answer_text || "").slice(0, 800),
      answer_short: plain(r.answer || "").slice(0, 120),
      image: r.image || "",
      topic: r.topics || "",
      paper_id: r.paper_id || "",
      page_from: r.page_from || null,
    };
  }
  function poolKey(term) {
    return (
      POOL +
      "q:" +
      fold(term)
        .replace(/[^a-z0-9]+/g, "_")
        .slice(0, 60)
    );
  }
  function poolGet(term) {
    try {
      const raw = JSON.parse(localStorage.getItem(poolKey(term)) || "null");
      if (raw && raw.cards && Date.now() - raw.ts < POOL_TTL) return raw.cards;
    } catch {
      /* noop */
    }
    return null;
  }
  function poolSet(term, cards) {
    try {
      localStorage.setItem(poolKey(term), JSON.stringify({ ts: Date.now(), cards: cards }));
    } catch {
      /* quota — pool is only a cache */
    }
  }
  function fetchPool(term) {
    const cached = poolGet(term);
    if (cached && cached.length >= 10) return Promise.resolve(cached);
    const base = "/api/search?q=" + encodeURIComponent(term) + "&has=answer&limit=100";
    return getJSON(base + "&page=1").then(function (first) {
      const maxPage = Math.max(1, Math.min(first.pages || 1, 50));
      const picks = [1];
      let guard = 0;
      while (picks.length < 3 && picks.length < maxPage && guard < 40) {
        picks.push(1 + Math.floor(Math.random() * maxPage));
        guard += 1;
      }
      const jobs = picks
        .filter(function (p) {
          return p !== 1;
        })
        .map(function (p) {
          return getJSON(base + "&page=" + p)
            .then(function (d) {
              return d.results || [];
            })
            .catch(function () {
              return [];
            });
        });
      return Promise.all(jobs).then(function (extra) {
        let results = (first.results || []).slice();
        extra.forEach(function (list) {
          results = results.concat(list);
        });
        const out = [],
          seen = {};
        results.forEach(function (r) {
          if (!r || !r.id || seen[r.id]) return;
          if (!r.text && !r.image) return;
          if (isAudioTask((r.text || "") + " " + (r.topics || ""))) return;
          if (isInformator(r)) return;
          if (isPractical(r)) return;
          const card = cardFrom(r);
          if (!card.solution && !card.answer_text && !card.answer_short) return;
          seen[r.id] = 1;
          out.push(card);
        });
        if (first.total === 0) throw new Error("empty");
        poolSet(term, out);
        return out;
      });
    });
  }

  /* Content snapshot stored alongside SM-2 scheduling so a due card can still
     be shown after the pool cache is gone. */
  function cardSnapshot(c) {
    return {
      subject: c.subject,
      subject_label: c.subject_label,
      number: c.number,
      year: c.year,
      points: c.points,
      ptype: c.ptype,
      text: c.text,
      solution: c.solution,
      answer_text: c.answer_text,
      answer_short: c.answer_short,
      image: c.image,
      topic: c.topic,
      paper_id: c.paper_id,
      page_from: c.page_from,
    };
  }
  function cardOfState(id, st) {
    return {
      id: id,
      subject: st.subject,
      subject_label: st.subject_label,
      number: st.number,
      year: st.year,
      points: st.points,
      ptype: st.ptype,
      text: st.text,
      solution: st.solution,
      answer_text: st.answer_text,
      answer_short: st.answer_short,
      image: st.image,
      topic: st.topic,
      paper_id: st.paper_id,
      page_from: st.page_from,
    };
  }

  /* ---------------- session state ---------------- */
  const TOOLS = {
    history: { emoji: "📚", name: "Twoje sesje", method: "historia" },
    sm2: { emoji: "🔥", name: "Wpajanie wiedzy", method: "powtórki rozłożone (SM-2)" },
    recall: { emoji: "🧠", name: "Szybka powtórka", method: "aktywne przypominanie" },
    interleave: { emoji: "⚡", name: "Trening przekrojowy", method: "przeplatanie" },
  };
  const WORK = 25 * 60,
    BREAK = 5 * 60;

  const session = {
    tool: "sm2",
    term: "",
    terms: [],
    queue: [],
    index: 0,
    revealed: false,
    correct: 0,
    wrong: 0,
    xpGained: 0,
    newBadges: [],
    startedLevel: 1,
    running: false,
  };
  let overlay = null;
  /* One global Pomodoro for the whole site: it keeps running while the user
     browses and is persisted, so a reload resumes the same phase. */
  const POMO_KEY = "matura-lol-pomodoro";
  let pomo = null;
  let pomoTicker = null;
  let pomoHideTimer = null;

  /* Fade the modal menus in and out instead of snapping, and manage focus
     like a proper dialog (HIG: Modality): move focus in, restore on close. */
  let lastFocused = null;
  function focusables(root) {
    return Array.prototype.slice.call(
      root.querySelectorAll(
        "a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), " +
          'textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
      ),
    );
  }
  function showOverlay(el) {
    if (document.activeElement && !el.contains(document.activeElement))
      lastFocused = document.activeElement;
    el.hidden = false;
    void el.offsetWidth; /* force reflow so the transition runs */
    el.classList.add("open");
    const f = focusables(el);
    if (f.length) {
      try {
        f[0].focus();
      } catch {
        /* noop */
      }
    }
  }
  function hideOverlay(el) {
    el.classList.remove("open");
    setTimeout(function () {
      el.hidden = true;
      if (lastFocused && lastFocused.focus) {
        try {
          lastFocused.focus();
        } catch {
          /* noop */
        }
      }
      lastFocused = null;
    }, 200);
  }

  function currentCard() {
    return session.queue[session.index];
  }

  /* ---------------- studio DOM ---------------- */
  function ensureOverlay() {
    if (overlay) return overlay;
    overlay = document.createElement("div");
    overlay.className = "learn-overlay";
    overlay.id = "learn-overlay";
    overlay.setAttribute("role", "dialog");
    overlay.setAttribute("aria-modal", "true");
    overlay.setAttribute("aria-label", "Tryb nauki");
    overlay.hidden = true;
    overlay.innerHTML =
      '<div class="learn-dialog">' +
      '<div class="learn-dialog-head">' +
      '<h2 class="learn-dialog-title" id="learn-title"></h2>' +
      '<div class="learn-head-right">' +
      '<span class="learn-stat learn-streak" id="learn-streak"></span>' +
      '<span class="lvl" id="learn-level"></span>' +
      '<button class="learn-close" id="learn-close" type="button" aria-label="Zamknij">×</button>' +
      "</div>" +
      "</div>" +
      '<div class="learn-progressline"><span id="learn-progress" style="width:0%"></span></div>' +
      '<div class="learn-stats" id="learn-stats"></div>' +
      '<div class="learn-modebar" id="learn-modebar" role="tablist" aria-label="Tryb nauki">' +
      '<span class="learn-modebar-blob" aria-hidden="true"></span>' +
      '<button type="button" class="learn-modebar-btn" data-mode="history" role="tab" title="Twoje sesje">📚</button>' +
      '<button type="button" class="learn-modebar-btn" data-mode="sm2" role="tab" title="Wpajanie wiedzy">🔥</button>' +
      '<button type="button" class="learn-modebar-btn" data-mode="recall" role="tab" title="Szybka powtórka">🧠</button>' +
      '<button type="button" class="learn-modebar-btn" data-mode="interleave" role="tab" title="Trening przekrojowy">⚡</button>' +
      '<span class="learn-modebar-spacer"></span>' +
      '<button type="button" class="learn-quit" id="learn-quit" title="Zakończ sesję i wróć do wpisywania">Zakończ</button>' +
      '<span class="learn-brandpill" aria-hidden="true">matura<span class="dot">.lol</span></span>' +
      "</div>" +
      '<div class="learn-pomo" id="learn-pomo" hidden></div>' +
      '<div id="learn-cardarea"></div>' +
      "</div>";
    document.body.appendChild(overlay);
    overlay.addEventListener("mousedown", function (e) {
      if (e.target === overlay) closeStudio();
    });
    $("#learn-close").addEventListener("click", closeStudio);
    $$(".learn-modebar-btn", overlay).forEach(function (b) {
      b.addEventListener("click", function () {
        switchMode(b.dataset.mode);
      });
    });
    const quit = $("#learn-quit");
    if (quit) quit.addEventListener("click", quitLearning);
    return overlay;
  }

  function setProgress(f) {
    const el = $("#learn-progress");
    if (el) el.style.width = Math.round(Math.max(0, Math.min(1, f)) * 100) + "%";
  }
  function setPomoHidden(hidden) {
    const el = $("#learn-pomo");
    if (el) el.hidden = !!hidden;
  }
  function setStage(html, cls) {
    const a = $("#learn-cardarea");
    if (!a) return;
    a.className = "learn-stage" + (cls ? " " + cls : "");
    a.innerHTML = html;
  }

  /* ---------------- mode bar (history + 3 modes) ---------------- */
  let lastBlobMode = null;
  function positionModeBlob(force) {
    const bar = $("#learn-modebar");
    if (!bar) return;
    const active = bar.querySelector(".learn-modebar-btn.on");
    const blob = bar.querySelector(".learn-modebar-blob");
    if (!active || !blob) return;
    // Reading offsetWidth/offsetLeft forces layout, so only do it when the
    // active mode changes (or on resize) — not on every card render.
    if (!force && active.dataset.mode === lastBlobMode && blob.style.width) return;
    lastBlobMode = active.dataset.mode;
    blob.style.width = active.offsetWidth + "px";
    blob.style.transform = "translateX(" + active.offsetLeft + "px)";
  }

  function renderModeBar() {
    const bar = $("#learn-modebar");
    if (!bar) return;
    const history = session.tool === "history";
    bar.classList.toggle("history", history);
    /* No deck in progress (picker / summary / after "Zakończ") -> the quit
       button becomes the matura.lol squircle, exactly like the history tab. */
    bar.classList.toggle("idle", !session.running);
    $$(".learn-modebar-btn", bar).forEach(function (b) {
      const on = b.dataset.mode === session.tool;
      b.classList.toggle("on", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
    positionModeBlob();
  }

  /* Resume the saved session for a mode, else fall back to the start menu.
     Deliberately does NOT fall back to history: "Zakończ" marks the session
     stopped, so switching modes must not silently resume it. */
  function resumeOrPick(tool) {
    const saved = loadActive();
    if (saved && saved.tool === tool && saved.term) {
      if (tool === "sm2") {
        startSm2(saved.term);
        return true;
      }
      if (tool === "recall") {
        startRecall(saved.term);
        return true;
      }
      startInterleave(saved.terms && saved.terms.length ? saved.terms : [saved.term]);
      return true;
    }
    return false;
  }

  /* Jump straight into an old session, moving the mode bar with it. */
  function resumeEntry(entry) {
    if (!entry || !entry.tool) return;
    closeHistory();
    session.tool = entry.tool;
    renderHeader();
    const term = entry.term || "";
    if (entry.tool === "sm2") startSm2(term);
    else if (entry.tool === "recall") startRecall(term);
    else
      startInterleave(
        String(term)
          .split(",")
          .map(function (s) {
            return s.trim();
          })
          .filter(Boolean),
      );
  }

  function switchMode(mode) {
    if (mode === "history") {
      session.tool = "history";
      renderHeader();
      setPomoHidden(true);
      setProgress(0);
      const area = $("#learn-cardarea");
      if (area) area.className = "learn-stage";
      renderHistory("#learn-cardarea");
      return;
    }
    session.tool = mode;
    renderHeader();
    if (!resumeOrPick(mode)) renderPicker(mode);
  }

  /* "Zakończ" clears the saved session but keeps the studio open, landing on
     the start screen so the next query can be typed. */
  function quitLearning() {
    clearActive();
    session.running = false;
    session.queue = [];
    session.index = 0;
    const tool = session.tool === "history" ? "sm2" : session.tool;
    session.tool = tool;
    renderHeader();
    renderPicker(tool);
  }

  function renderHeader() {
    const t = TOOLS[session.tool] || TOOLS.sm2;
    const title = $("#learn-title");
    const emoji = pomoOn() && session.tool === "sm2" ? pomoEmoji() : t.emoji;
    if (title)
      title.innerHTML =
        '<span aria-hidden="true">' +
        emoji +
        "</span> " +
        esc(t.name) +
        ' <span class="learn-method">' +
        esc(t.method) +
        "</span>";
    const streak = $("#learn-streak");
    if (streak) streak.innerHTML = "🔥 <b>" + (profile.streak || 0) + "</b> sesji";
    const lvl = $("#learn-level");
    if (lvl) {
      const info = xpIntoLevel(profile.xp || 0);
      const r = 15,
        c = 2 * Math.PI * r;
      const toNext = Math.max(0, info.next - (profile.xp || 0));
      lvl.title =
        (profile.xp || 0) + " XP — do poziomu " + (info.level + 1) + ": " + toNext + " XP";
      lvl.innerHTML =
        '<span class="lvl-ring" role="img" aria-label="Poziom ' +
        profile.level +
        ", " +
        Math.round(info.pct * 100) +
        "% do poziomu " +
        (info.level + 1) +
        '">' +
        '<svg viewBox="0 0 40 40" aria-hidden="true">' +
        '<circle class="lvl-bg" cx="20" cy="20" r="' +
        r +
        '"></circle>' +
        '<circle class="lvl-fg" cx="20" cy="20" r="' +
        r +
        '" stroke-dasharray="' +
        c.toFixed(1) +
        '" stroke-dashoffset="' +
        (c * (1 - info.pct)).toFixed(1) +
        '"></circle>' +
        "</svg>" +
        '<span class="lvl-num">' +
        profile.level +
        "</span>" +
        "</span>" +
        '<span class="lvl-name">' +
        esc(levelName(profile.level)) +
        "<small>" +
        toNext +
        " XP do poziomu " +
        (info.level + 1) +
        "</small></span>";
    }
    const stats = $("#learn-stats");
    if (stats) {
      const total = session.queue.length,
        done = session.index;
      const acc = done ? Math.round((session.correct / done) * 100) : 0;
      stats.innerHTML =
        '<span class="learn-stat">postęp <b>' +
        done +
        "/" +
        total +
        "</b></span>" +
        '<span class="learn-stat">trafienia <b>' +
        acc +
        "%</b></span>" +
        '<span class="learn-stat">powtórki <b>' +
        (profile.reviews || 0) +
        "</b></span>" +
        '<span class="learn-stat">XP sesji <b>+' +
        session.xpGained +
        "</b></span>";
    }
    renderModeBar();
    renderPomo();
  }

  /* ---------------- pomodoro (global, keeps ticking site-wide) ---------------- */
  /* The timer is the single wall-clock source of truth, persisted to
     localStorage: it survives reloads and keeps counting while the user browses
     or moves between learning and search. */
  const POMO_EMOJI = { work: "🍅", break: "☕" };
  function pomoTotal(p) {
    return p.phase === "work" ? WORK : BREAK;
  }
  function pomoNow() {
    return Math.floor(Date.now() / 1000);
  }
  function pomoIsActive() {
    return !!(pomo && pomo.active);
  }
  /* The flame is only replaced while the timer is actually running, so pause
     or reset brings the fire icon back to normal. */
  function pomoOn() {
    return !!(pomo && pomo.active && pomo.running);
  }
  function pomoRemaining(p) {
    if (!p) return 0;
    if (p.running && p.endsAt) return Math.max(0, p.endsAt - pomoNow());
    return Math.max(0, p.remaining | 0);
  }
  function pomoEmoji() {
    return POMO_EMOJI[(pomo && pomo.phase) || "work"];
  }
  function pomoNew() {
    return { active: true, phase: "work", running: false, remaining: WORK, endsAt: null };
  }
  function savePomo() {
    try {
      if (pomoIsActive()) localStorage.setItem(POMO_KEY, JSON.stringify(pomo));
      else localStorage.removeItem(POMO_KEY);
    } catch {
      /* private mode */
    }
  }
  function loadPomo() {
    try {
      const raw = JSON.parse(localStorage.getItem(POMO_KEY) || "null");
      if (!raw || !raw.active) return null;
      if (raw.running && raw.endsAt) {
        /* Roll through any phases that elapsed while the tab was closed. */
        let guard = 0;
        while (raw.endsAt <= pomoNow() && guard < 200) {
          if (raw.phase === "work") {
            profile.pomodoros = (profile.pomodoros || 0) + 1;
            if (profile.pomodoros >= 4) award("pomodoro4");
            raw.phase = "break";
          } else raw.phase = "work";
          raw.endsAt += pomoTotal(raw);
          guard += 1;
        }
        raw.remaining = Math.max(0, raw.endsAt - pomoNow());
        saveProfile();
      }
      return raw;
    } catch {
      return null;
    }
  }
  function startPomoTicker() {
    if (pomoTicker || !pomoIsActive() || !pomo.running) return;
    pomoTicker = setInterval(pomoStep, 1000);
  }
  function stopPomoTimer() {
    if (pomoTicker) {
      clearInterval(pomoTicker);
      pomoTicker = null;
    }
  }
  function pomoStart() {
    if (!pomoIsActive()) pomo = pomoNew();
    /* Read the remaining time before flipping `running`, so a paused timer
       resumes from where it stopped instead of resetting to a full phase. */
    const left = pomoRemaining(pomo);
    pomo.running = true;
    pomo.endsAt = pomoNow() + (left > 0 ? left : pomoTotal(pomo));
    pomo.remaining = pomoRemaining(pomo);
    startPomoTicker();
    savePomo();
    renderPomo();
    applyPomoTheme();
  }
  /* Auto-start only when no Pomodoro exists yet; an already-running (or paused)
     timer is left alone so it stays continuous across sessions. */
  function pomoEnsure() {
    if (!pomoIsActive()) pomoStart();
    else {
      startPomoTicker();
      renderPomo();
      applyPomoTheme();
    }
  }
  function pomoToggle() {
    if (!pomoIsActive()) {
      pomoStart();
      return;
    }
    if (pomo.running) {
      pomo.remaining = pomoRemaining(pomo);
      pomo.running = false;
      stopPomoTimer();
      savePomo();
      renderPomo();
      applyPomoTheme();
    } else pomoStart();
  }
  function pomoReset() {
    /* With no exercise in progress, "Reset" retracts the Pomodoro and the
       flame comes back; during a session it restarts the work phase. */
    if (!session.running) {
      stopPomoTimer();
      pomo = null;
      savePomo();
      renderPomo();
      applyPomoTheme();
      return;
    }
    pomo = pomoNew();
    stopPomoTimer();
    savePomo();
    renderPomo();
    applyPomoTheme();
  }
  function pomoSkip() {
    if (!pomoIsActive()) return;
    pomoAdvance();
    savePomo();
    renderPomo();
    applyPomoTheme();
  }
  function pomoAdvance() {
    if (pomo.phase === "work") {
      profile.pomodoros = (profile.pomodoros || 0) + 1;
      if (profile.pomodoros >= 4 && award("pomodoro4")) session.newBadges.push("pomodoro4");
      saveProfile();
      pomo.phase = "break";
    } else {
      pomo.phase = "work";
    }
    const total = pomoTotal(pomo);
    pomo.remaining = total;
    pomo.endsAt = pomoNow() + total;
  }
  function pomoStep() {
    if (!pomoIsActive()) {
      stopPomoTimer();
      return;
    }
    if (!pomo.running) return;
    if (pomoRemaining(pomo) <= 0) {
      chime();
      pomoAdvance();
      savePomo();
      flashPomo();
      applyPomoTheme();
    }
    pomo.remaining = pomoRemaining(pomo);
    renderPomo();
    renderPomoCue();
  }
  function updatePomoClock() {
    if (!pomoIsActive()) return;
    const left = pomoRemaining(pomo);
    const frac = Math.min(1, Math.max(0, 1 - left / pomoTotal(pomo)));
    const fg = $(".ring-fg");
    if (fg) fg.style.strokeDashoffset = (326.7 * (1 - frac)).toFixed(2);
    const clock = $("#pomo-clock");
    if (clock) clock.textContent = fmt(left);
    renderPomoCue();
  }
  function flashPomo() {
    const el = $("#learn-pomo");
    if (!el) return;
    el.classList.remove("flash");
    void el.offsetWidth; /* restart the animation */
    el.classList.add("flash");
  }
  function renderPomo() {
    const el = $("#learn-pomo");
    if (!el) return;
    if (!pomoIsActive()) {
      /* Fade the panel out instead of snapping it away. */
      if (el.hidden) return;
      el.classList.add("closing");
      clearTimeout(pomoHideTimer);
      pomoHideTimer = setTimeout(function () {
        el.hidden = true;
        el.classList.remove("closing");
      }, 300);
      return;
    }
    clearTimeout(pomoHideTimer);
    el.classList.remove("closing");
    const isBreak = pomo.phase === "break";
    el.hidden = false;
    el.classList.toggle("break", isBreak);
    if (!$("#pomo-ring")) {
      el.innerHTML =
        '<div class="pomo-ring" id="pomo-ring" role="img" aria-label="Postęp Pomodoro">' +
        '<svg viewBox="0 0 120 120" aria-hidden="true">' +
        '<circle class="ring-bg" cx="60" cy="60" r="52"></circle>' +
        '<circle class="ring-fg" cx="60" cy="60" r="52"></circle>' +
        "</svg>" +
        '<div class="pomo-face">' +
        '<span class="pomo-emoji" aria-hidden="true">' +
        (isBreak ? "☕" : "🍅") +
        "</span>" +
        '<span class="pomo-clock" id="pomo-clock">' +
        fmt(pomoRemaining(pomo)) +
        "</span>" +
        "</div>" +
        "</div>" +
        '<div class="pomo-side">' +
        '<div class="pomo-phase">' +
        (isBreak ? "Przerwa" : "Nauka") +
        "</div>" +
        '<div class="pomo-hint">' +
        (isBreak
          ? "Odpocznij — za chwilę wracamy do zadań."
          : "Timer działa też poza nauką. Po 25 min zadzwoni i włączy przerwę.") +
        "</div>" +
        '<div class="learn-pomo-btns">' +
        '<button type="button" id="pomo-toggle">' +
        (pomo.running ? "Pauza" : "Wznów") +
        "</button>" +
        '<button type="button" id="pomo-reset">Reset</button>' +
        '<button type="button" id="pomo-skip">Pomiń</button>' +
        "</div>" +
        "</div>";
      $("#pomo-toggle").addEventListener("click", pomoToggle);
      $("#pomo-reset").addEventListener("click", pomoReset);
      $("#pomo-skip").addEventListener("click", pomoSkip);
    } else {
      /* Update in place so the ring's dashoffset transition can run (reset
         and phase changes "flow" instead of snapping). */
      const emoji = el.querySelector(".pomo-emoji");
      if (emoji) emoji.textContent = isBreak ? "☕" : "🍅";
      const phase = el.querySelector(".pomo-phase");
      if (phase) phase.textContent = isBreak ? "Przerwa" : "Nauka";
      const hint = el.querySelector(".pomo-hint");
      if (hint)
        hint.textContent = isBreak
          ? "Odpocznij — za chwilę wracamy do zadań."
          : "Timer działa też poza nauką. Po 25 min zadzwoni i włączy przerwę.";
      const toggle = $("#pomo-toggle");
      if (toggle) toggle.textContent = pomo.running ? "Pauza" : "Wznów";
    }
    updatePomoClock();
  }

  /* ---------------- pomodoro site-wide surface ---------------- */
  /* Any 🔥 that stands for the learning mode becomes the live Pomodoro: the
     corner cue, the bento tile, the mode bar and the dialog title. */
  function ensurePomoCueIndicators() {
    $$("#topbar-learn .learn-cue-main").forEach(function (main) {
      if ($(".pomo-mini", main)) return;
      const mini = document.createElement("span");
      mini.className = "pomo-mini";
      mini.setAttribute("aria-hidden", "true");
      mini.innerHTML =
        '<span class="pomo-mini-emoji">🍅</span><span class="pomo-mini-clock">25:00</span>';
      const label = $(".learn-cue-label", main);
      if (label) main.insertBefore(mini, label);
      else main.appendChild(mini);
    });
  }
  function renderPomoCue() {
    if (!pomoIsActive()) return;
    const text = fmt(pomoRemaining(pomo));
    const emoji = pomoEmoji();
    $$(".pomo-mini-emoji").forEach(function (el) {
      el.textContent = emoji;
    });
    $$(".pomo-mini-clock").forEach(function (el) {
      el.textContent = text;
    });
  }
  function applyPomoTheme() {
    const on = pomoOn();
    document.documentElement.classList.toggle("pomo-on", on);
    /* While a Pomodoro exists the learning squircle (topbar + homepage hero) is just
   the live timer — never the "Tryb nauki" label. */
    const topbarCue = $("#topbar-learn");
    if (topbarCue) {
      topbarCue.classList.toggle("pomo-live", pomoIsActive());
    }
    const emoji = pomoEmoji();
    /* The "Wpajanie wiedzy" bento tile keeps its own 🔥 identity; only the
       corner cue, mode bar and dialog title carry the live timer. */
    const panel = $(".learn-panel-fire h3 [aria-hidden]");
    if (panel) panel.textContent = on ? emoji : "🔥";
    const mode = $('.learn-modebar-btn[data-mode="sm2"]');
    if (mode) mode.textContent = on ? emoji : "🔥";
    const optTitle = $("#learn-optout-overlay .learn-dialog-title [aria-hidden]");
    if (optTitle) optTitle.textContent = on ? emoji : "🔥";
    renderPomoCue();
  }

  /* The "Zapytaj AI" (Duck.ai) link is built by app.js, shared with search. */
  function askAiLink(id) {
    return typeof askAiButton === "function" && id ? askAiButton(id) : "";
  }

  /* The cards are built from search snippets, where the source Markdown/LaTeX is
     stripped to plain text (math disappears entirely). The question endpoint
     carries the same server-rendered HTML the question page uses (Markdown →
     HTML, LaTeX → MathML), so fetch it once per card and upgrade both the
     prompt and the revealed answer. */
  const qCache = {};
  function loadQuestion(id) {
    if (!id || typeof getJSON !== "function") return Promise.reject(new Error("no id"));
    if (!qCache[id]) {
      qCache[id] = getJSON("/api/question/" + encodeURIComponent(id)).catch(function (err) {
        delete qCache[id];
        throw err;
      });
    }
    return qCache[id];
  }

  /* Replace the plain, math-stripped treść with the rendered version. */
  function upgradePrompt(id, box) {
    if (!id || !box) return;
    loadQuestion(id)
      .then(function (rec) {
        if (!box.isConnected || !rec || !rec.text_html) return;
        box.innerHTML = '<div class="md">' + rec.text_html + "</div>";
      })
      .catch(function () {
        /* keep the plain fallback */
      });
  }

  /* Upgrade the plain-text fallback with the same server-rendered solution the
     question page shows. `solution_options` orders the site SVG solution first,
     so that source is favoured. With no worked solution, render the short
     answer / marking scheme under its original label instead. */
  function upgradeSolution(id, box) {
    if (!id || !box) return;
    loadQuestion(id)
      .then(function (rec) {
        if (!box.isConnected || !rec) return;
        const options = rec.solutions;
        if (options && options.length) {
          const best = options[0];
          let html = "";
          if (best.kind === "image" && best.image) {
            html =
              '<img class="learn-solution-img" src="' +
              esc(best.image) +
              '" alt="Rozwiązanie" loading="lazy" decoding="async" />';
          } else if (best.html) {
            html = '<div class="md">' + best.html + "</div>";
          }
          if (!html) return;
          box.innerHTML =
            '<span class="learn-answer-label">Rozwiązanie</span>' +
            html +
            '<p class="learn-answer-src">źródło: ' +
            esc(best.label || "rozwiązanie") +
            "</p>";
          return;
        }
        /* No worked solution: the snippet stripped LaTeX from the key, so render
         the server HTML under the label the fallback already picked. */
        const body = rec.answer_html || rec.answer_text_html;
        if (!body) return;
        const labelEl = box.querySelector(".learn-answer-label");
        const label = labelEl ? labelEl.textContent : "Odpowiedź";
        box.innerHTML =
          '<span class="learn-answer-label">' +
          esc(label) +
          "</span>" +
          '<div class="md">' +
          body +
          "</div>";
      })
      .catch(function () {
        /* keep the plain fallback */
      });
  }

  /* ---------------- card rendering ---------------- */
  function renderCard() {
    const card = currentCard();
    if (!card) {
      renderSummary();
      return;
    }
    setProgress(session.index / Math.max(1, session.queue.length));
    renderHeader();
    /* renderHeader already shows/hides the panel; keep the ring flowing. */
    if (pomoIsActive() && $("#pomo-ring")) updatePomoClock();

    const meta = [];
    if (card.subject_label) meta.push('<span class="badge">' + esc(card.subject_label) + "</span>");
    if (card.year) meta.push('<span class="badge">' + esc(card.year) + "</span>");
    if (card.number) meta.push('<span class="badge">zad. ' + esc(card.number) + "</span>");
    if (Number(card.points) > 0)
      meta.push('<span class="badge">' + esc(card.points) + " pkt</span>");
    if (catFixes[card.id])
      meta.push('<span class="badge">dział: ' + esc(catFixes[card.id]) + "</span>");

    const img = card.image
      ? '<span class="learn-figure">' +
        '<img class="learn-prompt-img" src="' +
        esc(card.image) +
        '" alt="Treść zadania" loading="lazy" decoding="async" />' +
        '<a class="learn-zoom" href="' +
        esc(card.image) +
        '" target="_blank" rel="noopener"' +
        ' aria-label="Powiększ obraz" title="Powiększ obraz">' +
        '<svg class="learn-zoom-icon" viewBox="0 0 24 24" aria-hidden="true">' +
        '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.2-3.2"/></svg>' +
        '<span class="learn-zoom-text">powiększ obraz</span>' +
        "</a>" +
        "</span>"
      : "";
    const prompt = card.text ? '<div class="learn-prompt">' + esc(card.text) + "</div>" : "";
    setStage(
      '<div class="learn-meta">' +
        meta.join("") +
        "</div>" +
        img +
        prompt +
        (!card.text && !card.image
          ? '<p class="learn-hintline">Brak treści — otwórz pełne zadanie w wyszukiwarce.</p>'
          : "") +
        '<div id="learn-revealzone"></div>' +
        '<div class="learn-actions">' +
        '<button type="button" class="btn learn-skip" id="learn-skip">Pomiń zadanie →</button>' +
        '<button type="button" class="btn learn-wrongcat" id="learn-wrongcat">Zła kategoria?</button>' +
        '<a class="learn-openlink" href="/?problem=' +
        encodeURIComponent(card.id) +
        '" target="_blank" rel="noopener">otwórz w wyszukiwarce →</a>' +
        "</div>",
    );
    const area = $("#learn-cardarea");
    $$("img", area).forEach(function (im) {
      im.addEventListener("error", function () {
        im.remove();
      });
    });
    /* The snippet's treść is math-stripped; swap in the rendered version. */
    const promptEl = $(".learn-prompt", area);
    if (promptEl) upgradePrompt(card.id, promptEl);
    if (area) {
      area.classList.remove("card-in");
      void area.offsetWidth;
      area.classList.add("card-in");
    }
    const skip = $("#learn-skip");
    if (skip) skip.addEventListener("click", skipCard);
    const wrong = $("#learn-wrongcat");
    if (wrong)
      wrong.addEventListener("click", function () {
        openCatPicker(currentCard() || card);
      });
    renderRevealZone();
  }

  function renderRevealZone() {
    const zone = $("#learn-revealzone");
    if (!zone) return;
    const card = currentCard();
    if (!session.revealed) {
      zone.innerHTML =
        '<div class="learn-reveal"><div class="learn-reveal-prompt">' +
        '<button type="button" class="btn primary" id="learn-reveal">Pokaż odpowiedź</button>' +
        askAiLink(card && card.id) +
        "</div></div>";
      $("#learn-reveal").addEventListener("click", function () {
        session.revealed = true;
        renderRevealZone();
      });
      if (typeof refreshAskAi === "function") refreshAskAi(zone);
      return;
    }
    /* The worked rozwiązanie is the real "answer" for studying; the klucz is
       mainly a grading rubric, so it only appears as a small note. */
    let reveal;
    if (card.solution) {
      reveal =
        '<div class="learn-answer"><span class="learn-answer-label">Rozwiązanie</span>' +
        esc(card.solution) +
        "</div>";
      if (card.answer_short && card.answer_short.length <= 12) {
        reveal += '<p class="learn-answer-key">klucz: ' + esc(card.answer_short) + "</p>";
      }
    } else if (card.answer_short) {
      reveal =
        '<div class="learn-answer"><span class="learn-answer-label">Odpowiedź</span>' +
        esc(card.answer_short) +
        "</div>";
    } else if (card.answer_text) {
      reveal =
        '<div class="learn-answer"><span class="learn-answer-label">Klucz oceniania</span>' +
        esc(card.answer_text) +
        "</div>";
    } else {
      reveal =
        '<div class="learn-answer"><span class="learn-answer-label">Odpowiedź</span>brak zapisanej odpowiedzi — otwórz pełne zadanie.</div>';
    }
    let grades;
    if (session.tool === "sm2") {
      grades =
        '<div class="learn-grades">' +
        '<button type="button" class="learn-gbtn g-again" data-q="1">Nie umiem<small>' +
        esc(nextIntervalLabel(card, 1)) +
        "</small></button>" +
        '<button type="button" class="learn-gbtn g-hard" data-q="3">Trudne<small>' +
        esc(nextIntervalLabel(card, 3)) +
        "</small></button>" +
        '<button type="button" class="learn-gbtn g-good" data-q="4">Dobrze<small>' +
        esc(nextIntervalLabel(card, 4)) +
        "</small></button>" +
        '<button type="button" class="learn-gbtn g-easy" data-q="5">Łatwe<small>' +
        esc(nextIntervalLabel(card, 5)) +
        "</small></button>" +
        "</div>";
    } else {
      grades =
        '<div class="learn-grades two">' +
        '<button type="button" class="learn-gbtn g-no" data-ok="0">Nie umiałem<small>+3 XP</small></button>' +
        '<button type="button" class="learn-gbtn g-yes" data-ok="1">Umiałem<small>+10 XP</small></button>' +
        "</div>";
    }
    zone.innerHTML = '<div class="learn-reveal">' + reveal + grades + "</div>";
    $$(".learn-gbtn", zone).forEach(function (b) {
      b.addEventListener("click", function () {
        if (b.dataset.q !== undefined) gradeSm2(Number(b.dataset.q));
        else gradeRecall(b.dataset.ok === "1");
      });
    });
    /* Replace the plain fallback with the formatted, math-aware solution. */
    if (card && card.id) upgradeSolution(card.id, zone.querySelector(".learn-answer"));
  }

  /* ---------------- grading ---------------- */
  function recordAnswer(ok, gained) {
    profile.reviews = (profile.reviews || 0) + 1;
    if (ok) profile.correct = (profile.correct || 0) + 1;
    addXp(gained);
    session.xpGained += gained;
    bumpStreak();
    if (profile.streak >= 3 && award("streak3")) session.newBadges.push("streak3");
    if (profile.streak >= 7 && award("streak7")) session.newBadges.push("streak7");
    if (profile.reviews >= 50 && award("cards50")) session.newBadges.push("cards50");
    if (profile.level >= 5 && award("level5")) session.newBadges.push("level5");
    saveProfile();
    updateStats();
  }
  function gradeSm2(q) {
    const card = currentCard();
    if (!card) return;
    const st = profile.cards[card.id] || (profile.cards[card.id] = newCardState());
    Object.assign(st, cardSnapshot(card));
    st.deck = session.term;
    schedule(st, q);
    if (q >= 3) session.correct += 1;
    else session.wrong += 1;
    const gained = q < 3 ? 4 : 8 + (q - 3) * 3;
    recordAnswer(q >= 3, gained);
    popXp(gained);
    advance();
  }
  function gradeRecall(ok) {
    if (ok) session.correct += 1;
    else session.wrong += 1;
    const gained = ok ? 10 : 3;
    recordAnswer(ok, gained);
    popXp(gained);
    advance();
  }
  function advance() {
    session.index += 1;
    session.revealed = false;
    if (session.index >= session.queue.length) renderSummary();
    else renderCard();
  }
  /* Skip the current card without grading or scheduling it. */
  function skipCard() {
    advance();
  }
  function popXp(n) {
    const host = $("#learn-cardarea");
    if (!host) return;
    const el = document.createElement("span");
    el.className = "xp-pop";
    el.textContent = "+" + n + " XP";
    host.appendChild(el);
    setTimeout(function () {
      el.remove();
    }, 850);
  }
  function confetti(host) {
    if (!host) return;
    const colors = ["#ff8a3d", "#ff3d2e", "#3b82f6", "#2e9e63", "#c98a1a", "#c3b3ff"];
    for (let i = 0; i < 30; i += 1) {
      const s = document.createElement("span");
      s.className = "cf";
      s.style.left = Math.random() * 100 + "%";
      s.style.background = colors[i % colors.length];
      s.style.animationDelay = (Math.random() * 0.5).toFixed(2) + "s";
      s.style.animationDuration = (1.5 + Math.random() * 1.2).toFixed(2) + "s";
      s.style.transform = "rotate(" + Math.floor(Math.random() * 360) + "deg)";
      host.appendChild(s);
    }
    setTimeout(function () {
      $$(".cf", host).forEach(function (el) {
        el.remove();
      });
    }, 3200);
  }

  /* ---------------- summary ---------------- */
  function renderSummary() {
    /* The Pomodoro is site-wide: finishing a deck must not kill the timer. */
    session.running = false;
    setProgress(1);
    if (profile.reviews > 0 && award("first")) session.newBadges.push("first");
    if (
      session.correct > 0 &&
      session.wrong === 0 &&
      session.queue.length >= 5 &&
      award("perfect")
    ) {
      session.newBadges.push("perfect");
    }
    profile.sessions = (profile.sessions || 0) + 1;
    recordHistory();
    saveProfile();
    renderHeader();

    const total = session.queue.length;
    const answered = session.correct + session.wrong;
    const acc = answered ? Math.round((session.correct / answered) * 100) : 0;
    const leveled = profile.level > session.startedLevel;
    const badges = session.newBadges.filter(function (b, i, a) {
      return BADGES[b] && a.indexOf(b) === i;
    });
    const badgeHtml = badges
      .map(function (id) {
        return (
          '<span class="learn-badge"><span aria-hidden="true">' +
          BADGES[id].emoji +
          "</span> " +
          esc(BADGES[id].label) +
          "</span>"
        );
      })
      .join("");

    const empty = total === 0;
    const head = empty ? "Wszystko na dziś powtórzone!" : "Sesja zakończona";
    const sub = empty
      ? "Nie masz zaległych powtórek dla tego terminu. Wróć później albo ucz się na zapas."
      : "Przerobione karty: " + total + ".";

    setStage(
      '<div class="learn-bigemoji" aria-hidden="true">' +
        (acc >= 80 ? "🎉" : acc >= 50 ? "💪" : "📚") +
        "</div>" +
        "<h3>" +
        esc(head) +
        "</h3>" +
        '<p style="color:var(--muted)">' +
        esc(sub) +
        "</p>" +
        '<div class="learn-summary-stats">' +
        '<div class="learn-summary-stat"><b>+' +
        session.xpGained +
        "</b><small>zdobyte XP</small></div>" +
        '<div class="learn-summary-stat"><b>' +
        total +
        "</b><small>kart</small></div>" +
        '<div class="learn-summary-stat"><b>' +
        acc +
        "%</b><small>trafień</small></div>" +
        '<div class="learn-summary-stat"><b>' +
        (profile.streak || 0) +
        "</b><small>sesji z rzędu</small></div>" +
        "</div>" +
        (leveled
          ? '<p class="learn-badge">⬆️ Awans na poziom ' +
            profile.level +
            ": " +
            esc(levelName(profile.level)) +
            "</p>"
          : "") +
        (badgeHtml ? '<div class="learn-badges">' + badgeHtml + "</div>" : "") +
        '<div class="learn-actions" style="justify-content:center">' +
        (empty
          ? '<button type="button" class="btn primary" id="learn-cram">Ucz się na zapas</button>'
          : '<button type="button" class="btn primary" id="learn-again">Jeszcze raz</button>') +
        '<button type="button" class="btn" id="learn-close2">Zakończ</button>' +
        "</div>",
      "learn-summary",
    );
    if (total > 0) confetti($("#learn-cardarea"));
    const again = $("#learn-again");
    if (again) again.addEventListener("click", restartSession);
    const cram = $("#learn-cram");
    if (cram)
      cram.addEventListener("click", function () {
        if (session.tool === "sm2") startSm2(session.term, { cram: true });
      });
    $("#learn-close2").addEventListener("click", closeStudio);
  }

  function restartSession() {
    if (session.tool === "sm2") startSm2(session.term, { cram: true });
    else if (session.tool === "recall") startRecall(session.term);
    else startInterleave(session.terms && session.terms.length ? session.terms : [session.term]);
  }

  /* ---------------- session starters ---------------- */
  function showLoading(msg) {
    setProgress(0);
    setStage(esc(msg || "Wczytuję…"), "learn-loading");
  }
  function showError(msg) {
    setStage(
      '<p class="learn-hintline">' +
        esc(msg || "Nie udało się pobrać danych. Spróbuj ponownie.") +
        "</p>" +
        '<div class="learn-actions"><button type="button" class="btn" id="learn-back">Zmień termin</button></div>',
    );
    const back = $("#learn-back");
    if (back)
      back.addEventListener("click", function () {
        renderPicker(session.tool);
      });
  }
  function beginSession(queue, tool) {
    session.queue = queue || [];
    session.index = 0;
    session.revealed = false;
    session.correct = 0;
    session.wrong = 0;
    session.xpGained = 0;
    session.newBadges = [];
    session.startedLevel = profile.level;
    session.startedAt = Date.now();
    session.recorded = false;
    session.running = true;
    if (tool === "sm2") pomoEnsure();
    renderHeader();
    if (!session.queue.length) renderSummary();
    else renderCard();
  }

  function startSm2(term, opts) {
    opts = opts || {};
    session.tool = "sm2";
    session.term = term;
    saveActive("sm2", term);
    renderHeader();
    showLoading("Buduję talię…");
    return fetchPool(term)
      .then(function (pool) {
        const byId = {};
        pool.forEach(function (c) {
          byId[c.id] = c;
        });
        Object.keys(profile.cards).forEach(function (id) {
          const st = profile.cards[id];
          if (st && st.term === term && !byId[id]) byId[id] = cardOfState(id, st);
        });
        const now = Date.now(),
          due = [],
          fresh = [];
        Object.keys(byId).forEach(function (id) {
          const st = profile.cards[id];
          if (!st) fresh.push(byId[id]);
          else if ((st.due || 0) <= now) due.push(byId[id]);
        });
        due.sort(function (a, b) {
          return (profile.cards[a.id].due || 0) - (profile.cards[b.id].due || 0);
        });
        shuffle(fresh);
        const queue = opts.cram
          ? shuffle(
              Object.keys(byId).map(function (id) {
                return byId[id];
              }),
            ).slice(0, 10)
          : due.concat(fresh).slice(0, 20);
        beginSession(queue, "sm2");
      })
      .catch(function () {
        showError("Nic nie znaleziono dla \u201e" + term + "\u201d. Spróbuj innego terminu.");
      });
  }

  function startRecall(term) {
    session.tool = "recall";
    session.term = term;
    saveActive("recall", term);
    renderHeader();
    showLoading("Losuję zadania…");
    return fetchPool(term)
      .then(function (pool) {
        if (!pool.length) return showError("Brak zadań z odpowiedzią dla tego terminu.");
        beginSession(shuffle(pool.slice()).slice(0, 10), "recall");
      })
      .catch(function () {
        showError("Nic nie znaleziono dla \u201e" + term + "\u201d.");
      });
  }

  function startInterleave(terms) {
    terms = (terms || []).filter(Boolean);
    session.tool = "interleave";
    session.terms = terms;
    session.term = terms.join(", ");
    saveActive("interleave", session.term, terms);
    if (!terms.length) return renderPicker("interleave");
    renderHeader();
    showLoading("Mieszam tematy…");
    const chains = Promise.all(
      terms.map(function (t) {
        return fetchPool(t).catch(function () {
          return [];
        });
      }),
    );
    return chains.then(function (pools) {
      const buckets = pools.map(function (p) {
        return shuffle(p.slice());
      });
      const queue = [];
      let i = 0,
        guard = 0;
      while (
        queue.length < 15 &&
        buckets.some(function (b) {
          return b.length;
        }) &&
        guard < 500
      ) {
        const b = buckets[i % buckets.length];
        if (b.length) queue.push(b.shift());
        i += 1;
        guard += 1;
      }
      if (!queue.length) return showError("Brak zadań dla podanych tematów.");
      beginSession(queue, "interleave");
    });
  }

  /* ---------------- term-driven picker ---------------- */
  function renderPicker(tool) {
    session.tool = tool || "sm2";
    session.running = false;
    setProgress(0);
    renderHeader();
    const multi = tool === "interleave";
    const methodNote =
      tool === "sm2"
        ? '<p class="learn-src">Algorytm SM-2 (SuperMemo 2) — <a href="https://www.super-memory.com/english/ol/sm2.htm" target="_blank" rel="noopener">jak działa? ↗</a></p>'
        : "";
    const copy =
      tool === "sm2"
        ? "Wpisz temat, przedmiot albo kod kwalifikacji — zbudujemy z pasujących zadań talię i rozłożymy powtórki w czasie."
        : tool === "recall"
          ? "Wpisz termin. Najpierw spróbuj przypomnieć sobie odpowiedź, dopiero potem ją odsłoń."
          : "Wpisz tematy rozdzielone przecinkiem. Zadania pomieszamy, żeby ćwiczyć rozpoznawanie metod, a nie schematów.";
    const examples = multi
      ? ["matematyka, biologia", "prawdopodobieństwo", "historia, wos"]
      : ["prawdopodobieństwo", "fotosynteza", "planimetria", "ELM.02"];
    setStage(
      '<div class="learn-picker">' +
        methodNote +
        "<p>" +
        esc(copy) +
        "</p>" +
        '<div class="learn-combo">' +
        '<input id="picker-term" type="text" autocomplete="off" role="combobox" aria-expanded="false"' +
        ' aria-controls="picker-suggest" aria-autocomplete="list"' +
        ' placeholder="' +
        (multi ? "np. matematyka, biologia" : "np. prawdopodobieństwo, ELM.02…") +
        '" />' +
        '<div id="picker-suggest" class="learn-combo-list" role="listbox" hidden></div>' +
        "</div>" +
        '<div class="learn-actions">' +
        '<button type="button" class="btn primary" id="picker-start-term">Zacznij</button>' +
        examples
          .map(function (ex) {
            return (
              '<button type="button" class="learn-subj" data-term="' +
              esc(ex) +
              '">' +
              esc(ex) +
              "</button>"
            );
          })
          .join("") +
        "</div>" +
        "</div>",
    );
    const input = $("#picker-term");
    makeTermCombo(input, $("#picker-suggest"), function (term) {
      startChosen(tool, term);
    });
    const startBtn = $("#picker-start-term");
    function go() {
      const term = input.value.trim();
      if (term.length >= 2) startChosen(tool, term);
      else input.focus();
    }
    startBtn.addEventListener("click", go);
    $$("[data-term]", $("#learn-cardarea")).forEach(function (b) {
      b.addEventListener("click", function () {
        startChosen(tool, b.dataset.term);
      });
    });
    input.focus();
  }

  function startChosen(tool, term) {
    if (tool === "sm2") startSm2(term);
    else if (tool === "recall") startRecall(term);
    else
      startInterleave(
        term
          .split(",")
          .map(function (s) {
            return s.trim();
          })
          .filter(Boolean),
      );
  }

  /* ---------------- open / close ---------------- */
  function openStudio(tool, term) {
    ensureOverlay();
    session.tool = tool || "sm2";
    showOverlay(overlay);
    document.body.style.overflow = "hidden";
    renderHeader();
    if (term && term.trim().length >= 2) {
      startChosen(session.tool, term.trim());
      return;
    }
    /* No explicit term: resume the saved/last session instead of starting over,
       so leaving to search and coming back lands in the same place. */
    if (!resumeOrPick(session.tool)) renderPicker(tool);
  }
  function closeStudio() {
    if (!overlay) return;
    recordHistory();
    hideOverlay(overlay);
    document.body.style.overflow = "";
    /* Leave the Pomodoro running — it lives outside the studio now. */
    saveProfile();
  }

  /* History opens as a hovering menu, the same way the learning modes do. */
  let historyOverlay = null;
  function ensureHistoryOverlay() {
    if (historyOverlay) return historyOverlay;
    historyOverlay = document.createElement("div");
    historyOverlay.className = "learn-overlay";
    historyOverlay.id = "learn-history-overlay";
    historyOverlay.setAttribute("role", "dialog");
    historyOverlay.setAttribute("aria-modal", "true");
    historyOverlay.setAttribute("aria-label", "Twoje sesje");
    historyOverlay.hidden = true;
    historyOverlay.innerHTML =
      '<div class="learn-dialog">' +
      '<div class="learn-dialog-head">' +
      '<h2 class="learn-dialog-title"><span aria-hidden="true">📚</span> Twoje sesje</h2>' +
      '<div class="learn-head-right">' +
      '<button class="learn-close" id="history-close" type="button" aria-label="Zamknij">×</button>' +
      "</div>" +
      "</div>" +
      '<div class="history-searchwrap">' +
      '<input id="history-search" type="search" autocomplete="off"' +
      ' placeholder="Szukaj w sesjach — temat, tryb, data…" aria-label="Szukaj w sesjach" />' +
      "</div>" +
      '<div class="learn-stage" id="history-body"></div>' +
      "</div>";
    document.body.appendChild(historyOverlay);
    historyOverlay.addEventListener("mousedown", function (e) {
      if (e.target === historyOverlay) closeHistory();
    });
    $("#history-close").addEventListener("click", closeHistory);
    $("#history-search").addEventListener("input", function () {
      renderHistory();
    });
    return historyOverlay;
  }
  function openHistory() {
    ensureHistoryOverlay();
    renderHistory();
    showOverlay(historyOverlay);
    document.body.style.overflow = "hidden";
  }
  function closeHistory() {
    if (!historyOverlay) return;
    hideOverlay(historyOverlay);
    document.body.style.overflow = "";
  }

  /* ---------------- term combobox ---------------- */
  function makeTermCombo(input, list, onStart) {
    if (!input || !list) return;
    let items = [],
      active = -1,
      seq = 0,
      timer = null;
    function close() {
      list.hidden = true;
      list.innerHTML = "";
      active = -1;
      input.setAttribute("aria-expanded", "false");
    }
    function render() {
      if (!items.length) {
        close();
        return;
      }
      list.innerHTML = items
        .map(function (s, i) {
          return (
            '<div class="learn-combo-opt" role="option" id="lt-' +
            i +
            '" aria-selected="' +
            (i === active) +
            '" data-i="' +
            i +
            '"><span>' +
            esc(s) +
            "</span></div>"
          );
        })
        .join("");
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
      $$(".learn-combo-opt", list).forEach(function (node) {
        node.addEventListener("mousedown", function (e) {
          e.preventDefault();
          choose(Number(node.dataset.i));
        });
      });
    }
    function choose(i) {
      if (!items[i]) return;
      input.value = items[i];
      close();
      onStart(input.value.trim());
    }
    function fetchSuggest() {
      const term = input.value.trim();
      if (term.length < 2) {
        items = [];
        close();
        return;
      }
      const id = ++seq;
      clearTimeout(timer);
      timer = setTimeout(function () {
        suggestTerms(term).then(function (list2) {
          if (id !== seq) return;
          items = list2;
          active = -1;
          render();
        });
      }, 140);
    }
    input.addEventListener("input", fetchSuggest);
    input.addEventListener("focus", fetchSuggest);
    input.addEventListener("blur", function () {
      setTimeout(close, 130);
    });
    input.addEventListener("keydown", function (e) {
      if (e.key === "ArrowDown" && !list.hidden) {
        e.preventDefault();
        active = Math.min(active + 1, items.length - 1);
        render();
      } else if (e.key === "ArrowUp" && !list.hidden) {
        e.preventDefault();
        active = Math.max(active - 1, 0);
        render();
      } else if (e.key === "Enter") {
        e.preventDefault();
        if (!list.hidden && active >= 0) choose(active);
        else onStart(input.value.trim());
      } else if (e.key === "Escape" && !list.hidden) {
        close();
      }
    });
  }

  /* ---------------- discovery widget ---------------- */
  function updateStats() {
    const el = $("#learn-due");
    if (!el) return;
    const now = Date.now();
    let known = 0,
      due = 0;
    Object.keys(profile.cards).forEach(function (id) {
      const st = profile.cards[id];
      if (!st) return;
      known += 1;
      if ((st.due || 0) <= now) due += 1;
    });
    el.textContent = known ? due + " do powtórki · " + known + " w nauce" : "gotowe na nową talię";
  }

  function initWidget() {
    const input = $("#learn-term-input"),
      list = $("#learn-term-list"),
      start = $("#learn-start");
    if (!input || !list || !start) return;
    function refresh() {
      start.disabled = input.value.trim().length < 2;
    }
    makeTermCombo(input, list, function (term) {
      if (term.length >= 2) openStudio("sm2", term);
    });
    input.addEventListener("input", refresh);
    start.addEventListener("click", function () {
      const term = input.value.trim();
      if (term.length >= 2) openStudio("sm2", term);
    });
    refresh();
  }

  /* ---------------- learning-mode preference + opt-out ---------------- */
  const DISABLED_KEY = "matura-lol-learn-disabled";
  /* The active session is remembered so re-opening the studio resumes it
     instead of starting a new one (the user can browse and come back). */
  const ACTIVE_KEY = "matura-lol-learn-active";
  function saveActive(tool, term, terms) {
    try {
      localStorage.setItem(
        ACTIVE_KEY,
        JSON.stringify({ tool: tool, term: term || "", terms: terms || [] }),
      );
    } catch {
      /* private mode */
    }
  }
  function loadActive() {
    try {
      return JSON.parse(localStorage.getItem(ACTIVE_KEY) || "null");
    } catch {
      return null;
    }
  }
  function clearActive() {
    try {
      localStorage.removeItem(ACTIVE_KEY);
    } catch {
      /* noop */
    }
  }
  function learningDisabled() {
    try {
      return localStorage.getItem(DISABLED_KEY) === "1";
    } catch {
      return false;
    }
  }
  function applyLearningPref() {
    const off = learningDisabled();
    ["#learn-cue", "#topbar-learn", ".history-cta"].forEach(function (sel) {
      const el = $(sel);
      if (el) el.classList.toggle("learn-off", off);
    });
    const d = $("#discover");
    if (off && d) {
      d.classList.add("hidden");
      d.classList.remove("reveal");
      d.classList.remove("closing");
    }
  }
  function setLearningDisabled(off) {
    try {
      if (off) localStorage.setItem(DISABLED_KEY, "1");
      else localStorage.removeItem(DISABLED_KEY);
    } catch {
      /* private mode */
    }
    applyLearningPref();
  }
  /* Desktop: collapse the in-hero discover section back up (animated). */
  function hideDiscover(d) {
    const shell = $("#learn-cue");
    if (shell) {
      shell.classList.remove("open");
      shell.classList.add("retracted");
      if (document.activeElement && shell.contains(document.activeElement))
        document.activeElement.blur();
    }
    d.classList.remove("reveal");
    d.classList.add("closing");
    let done = false;
    function finish() {
      if (done) return;
      done = true;
      d.removeEventListener("animationend", onEnd);
      d.classList.remove("closing");
      d.classList.add("hidden");
    }
    function onEnd(e) {
      if (e.target === d) finish();
    }
    d.addEventListener("animationend", onEnd);
    setTimeout(finish, 340);
  }

  let optOutOverlay = null;
  function ensureOptOutOverlay() {
    if (optOutOverlay) return optOutOverlay;
    optOutOverlay = document.createElement("div");
    optOutOverlay.className = "learn-overlay";
    optOutOverlay.id = "learn-optout-overlay";
    optOutOverlay.setAttribute("role", "dialog");
    optOutOverlay.setAttribute("aria-modal", "true");
    optOutOverlay.setAttribute("aria-label", "Tryb nauki");
    optOutOverlay.hidden = true;
    optOutOverlay.innerHTML =
      '<div class="learn-dialog">' +
      '<div class="learn-dialog-head">' +
      '<h2 class="learn-dialog-title"><span aria-hidden="true">🔥</span> Tryb nauki</h2>' +
      '<div class="learn-head-right">' +
      '<button class="learn-close" id="optout-close" type="button" aria-label="Zamknij">×</button>' +
      "</div>" +
      "</div>" +
      '<div class="learn-stage">' +
      "<p>Chcesz korzystać z trybu nauki?</p>" +
      '<p class="learn-hintline">Jeśli nie, schowamy go na stałe. Włączysz go ponownie w ' +
      '<a href="/docs">dokumentacji</a>.</p>' +
      '<div class="learn-actions">' +
      '<button type="button" class="btn primary" id="optout-keep">Tak, zostaw</button>' +
      '<button type="button" class="btn" id="optout-off">Nie, nie pokazuj więcej</button>' +
      "</div>" +
      "</div>" +
      "</div>";
    document.body.appendChild(optOutOverlay);
    optOutOverlay.addEventListener("mousedown", function (e) {
      if (e.target === optOutOverlay) closeOptOut();
    });
    $("#optout-close").addEventListener("click", closeOptOut);
    $("#optout-keep").addEventListener("click", closeOptOut);
    $("#optout-off").addEventListener("click", function () {
      setLearningDisabled(true);
      closeOptOut();
    });
    applyPomoTheme(); /* keep the title emoji in sync with the site-wide timer */
    return optOutOverlay;
  }
  function openOptOut() {
    ensureOptOutOverlay();
    showOverlay(optOutOverlay);
    document.body.style.overflow = "hidden";
  }
  function closeOptOut() {
    if (!optOutOverlay) return;
    hideOverlay(optOutOverlay);
    document.body.style.overflow = "";
  }

  /* ---------------- "zła kategoria" (community topic fixes) ---------------- */
  const catFixes = (function () {
    try {
      return JSON.parse(localStorage.getItem("matura-lol-catfix") || "{}");
    } catch {
      return {};
    }
  })();
  function saveCatFix(qid, topic) {
    catFixes[qid] = topic;
    try {
      localStorage.setItem("matura-lol-catfix", JSON.stringify(catFixes));
    } catch {
      /* quota */
    }
  }
  function sendCatSuggestion(qid, topic) {
    return fetch("/api/topic-suggestion", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question_id: qid, topic: topic }),
    })
      .then(function (r) {
        return r.json();
      })
      .catch(function () {
        return null;
      });
  }

  let topicsPromise = null;
  function loadTopics() {
    if (!topicsPromise) {
      topicsPromise = getJSON("/api/facets")
        .then(function (d) {
          return (d.topics || []).slice(0, 40);
        })
        .catch(function () {
          return [];
        });
    }
    return topicsPromise;
  }

  let catOverlay = null;
  function ensureCatOverlay() {
    if (catOverlay) return catOverlay;
    catOverlay = document.createElement("div");
    catOverlay.className = "learn-overlay";
    catOverlay.id = "learn-cat-overlay";
    catOverlay.setAttribute("role", "dialog");
    catOverlay.setAttribute("aria-modal", "true");
    catOverlay.setAttribute("aria-label", "Zgłoś złą kategorię");
    catOverlay.hidden = true;
    catOverlay.innerHTML =
      '<div class="learn-dialog">' +
      '<div class="learn-dialog-head">' +
      '<h2 class="learn-dialog-title">🏷️ Zła kategoria?</h2>' +
      '<div class="learn-head-right">' +
      '<button class="learn-close" id="cat-close" type="button" aria-label="Zamknij">×</button>' +
      "</div>" +
      "</div>" +
      '<div class="learn-stage">' +
      '<p class="learn-hintline">Wybierz właściwy dział. Twój wybór działa od razu u Ciebie, ' +
      "a po 10 zgodnych zgłoszeniach od różnych osób trafia do bazy.</p>" +
      '<div class="learn-picker-subjects" id="learn-cat-list"></div>' +
      '<div class="learn-actions"><span class="history-chart-label" id="learn-cat-status"></span></div>' +
      "</div>" +
      "</div>";
    document.body.appendChild(catOverlay);
    catOverlay.addEventListener("mousedown", function (e) {
      if (e.target === catOverlay) closeCat();
    });
    $("#cat-close").addEventListener("click", closeCat);
    return catOverlay;
  }
  function openCatPicker(card) {
    ensureCatOverlay();
    const host = $("#learn-cat-list");
    const status = $("#learn-cat-status");
    if (status) status.textContent = "";
    host.innerHTML = '<p class="learn-hintline">Wczytuję działy…</p>';
    showOverlay(catOverlay);
    loadTopics().then(function (topics) {
      if (!topics.length) {
        host.innerHTML = '<p class="learn-hintline">Nie udało się wczytać działów.</p>';
        return;
      }
      host.innerHTML = topics
        .map(function (t) {
          return (
            '<button type="button" class="learn-subj" data-topic="' +
            esc(t.label) +
            '">' +
            esc(t.label) +
            " (" +
            t.count.toLocaleString("pl") +
            ")</button>"
          );
        })
        .join("");
      $$(".learn-subj", host).forEach(function (b) {
        b.addEventListener("click", function () {
          const topic = b.dataset.topic;
          saveCatFix(card.id, topic);
          if (status) status.textContent = "Dzięki! Zapisano: " + topic;
          sendCatSuggestion(card.id, topic).then(function (res) {
            if (status && res) {
              status.textContent =
                "Dzięki! Zapisano: " +
                topic +
                " (" +
                res.votes +
                "/" +
                res.threshold +
                " zgłoszeń)";
            }
          });
          renderCard(); /* show the badge immediately */
        });
      });
    });
  }
  function closeCat() {
    if (!catOverlay) return;
    hideOverlay(catOverlay);
    document.body.style.overflow = "";
  }

  function wireStatic() {
    $$("[data-tool]").forEach(function (el) {
      el.addEventListener("click", function () {
        openStudio(el.dataset.tool);
      });
    });
    $$("[data-focus-search]").forEach(function (el) {
      el.addEventListener("click", function () {
        const q = $("#q-home");
        window.scrollTo({ top: 0, behavior: scrollBehavior() });
        if (q) q.focus();
      });
    });
    const cueShell = $("#learn-cue");
    const cue = $("#home-learn-go");
    if (cueShell)
      cueShell.addEventListener("mouseleave", function () {
        cueShell.classList.remove("retracted");
      });
    if (cue)
      cue.addEventListener("click", function () {
        /* Desktop: the flame toggles the in-hero discover widget. On phones the
         flame is hidden — "Nauka" lives in the tab bar and opens the studio. */
        const d = $("#discover");
        if (!d) return;
        if (!d.classList.contains("hidden")) {
          hideDiscover(d);
          return;
        }
        d.classList.remove("hidden");
        d.classList.remove("closing");
        d.classList.remove("reveal");
        void d.offsetWidth; /* restart the slide-down */
        d.classList.add("reveal");
        if (cueShell) {
          cueShell.classList.remove("retracted");
          cueShell.classList.add("open");
        }
        d.scrollIntoView({ behavior: scrollBehavior(), block: "start" });
      });
    const cueX = $("#home-learn-off");
    if (cueX)
      cueX.addEventListener("click", function (e) {
        e.stopPropagation();
        openOptOut();
      });
    const topMain = $("#topbar-learn-main");
    if (topMain)
      topMain.addEventListener("click", function () {
        openStudio("sm2");
      });
    const topX = $("#topbar-learn-close");
    if (topX)
      topX.addEventListener("click", function (e) {
        e.stopPropagation();
        openOptOut();
      });

    const histBtn = $("#learn-history-btn");
    if (histBtn) histBtn.addEventListener("click", openHistory);

    window.addEventListener("resize", function () {
      positionModeBlob(true);
    });

    document.addEventListener("keydown", function (e) {
      const open = [overlay, historyOverlay, optOutOverlay].findLast(function (o) {
        return o && !o.hidden;
      });
      if (!open) return;
      if (e.key === "Escape") {
        /* Stop the event so app.js's Escape→home handler can't fire in the
           same press (the studio may sit over a results view). */
        e.stopImmediatePropagation();
        if (open === overlay) closeStudio();
        else if (open === optOutOverlay) closeOptOut();
        else closeHistory();
        return;
      }
      if (e.key !== "Tab") return;
      /* keep Tab inside the open dialog (HIG: Modality) */
      const f = focusables(open);
      if (!f.length) return;
      const first = f[0],
        last = f[f.length - 1];
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    });
  }

  /* ---------------- bento hover candy ---------------- */
  function prefersReducedMotion() {
    return !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  }
  /* Smooth scrolling janks on low-end phones; keep it only when it's welcome. */
  function scrollBehavior() {
    return prefersReducedMotion() ? "auto" : "smooth";
  }
  function removeLater(el, ms) {
    setTimeout(function () {
      el.remove();
    }, ms);
  }

  function addFire(card, cx, cy, i) {
    const p = document.createElement("span");
    const flame = i % 3 === 0;
    p.className = "bento-particle fire" + (flame ? "" : " ember");
    if (flame) {
      p.textContent = "🔥";
      p.style.fontSize = 10 + Math.floor(Math.random() * 6) + "px";
    }
    p.style.left = cx + Math.random() * 26 - 13 + "px";
    p.style.top = cy + Math.random() * 8 - 4 + "px";
    p.style.setProperty("--dx", (Math.random() * 30 - 15).toFixed(1) + "px");
    p.style.setProperty("--rise", (-48 - Math.random() * 48).toFixed(0) + "px");
    p.style.setProperty("--dur", (1.1 + Math.random() * 1.0).toFixed(2) + "s");
    p.style.setProperty("--delay", (Math.random() * 0.28).toFixed(2) + "s");
    card.appendChild(p);
    removeLater(p, 2600);
  }
  function addBrain(card, cx, cy, i) {
    const p = document.createElement("span");
    p.className = "bento-particle brain";
    p.textContent = "🧠";
    p.style.fontSize = 11 + Math.floor(Math.random() * 5) + "px";
    p.style.left = cx + Math.random() * 10 - 5 + "px";
    p.style.top = cy + Math.random() * 6 - 3 + "px";
    p.style.setProperty("--dx", ((i - 2) * 22 + (Math.random() * 12 - 6)).toFixed(0) + "px");
    p.style.setProperty("--up", (-20 - Math.random() * 20).toFixed(0) + "px");
    p.style.setProperty("--ground", (92 + Math.random() * 60).toFixed(0) + "px");
    p.style.setProperty("--dur", (1.9 + Math.random() * 0.8).toFixed(2) + "s");
    p.style.setProperty("--delay", (Math.random() * 0.12).toFixed(2) + "s");
    card.appendChild(p);
    removeLater(p, 3200);
  }
  function wireBentoJoy() {
    $$(".bento-card").forEach(function (card) {
      const tool = card.dataset.tool;
      let busy = false;
      function burst() {
        if (busy || prefersReducedMotion()) return;
        if (tool !== "sm2" && tool !== "recall") return; /* lightning is pure CSS */
        busy = true;
        setTimeout(function () {
          busy = false;
        }, 900);
        const emoji = $(".bento-emoji", card);
        if (!emoji) return;
        const c = card.getBoundingClientRect(),
          e = emoji.getBoundingClientRect();
        const cx = e.left - c.left + e.width / 2,
          cy = e.top - c.top + e.height / 2;
        const n = tool === "recall" ? 5 : 9;
        for (let i = 0; i < n; i += 1) {
          if (tool === "recall") addBrain(card, cx, cy, i);
          else addFire(card, cx, cy, i);
        }
      }
      card.addEventListener("mouseenter", burst);
      card.addEventListener("focus", burst);
    });
  }

  /* ---------------- session history (game-slot style) ---------------- */
  function recordHistory() {
    if (session.recorded) return;
    if (!session.queue.length || session.index === 0) return;
    session.recorded = true;
    const answered = session.correct + session.wrong;
    const entry = {
      id: "s" + Date.now().toString(36) + Math.floor(Math.random() * 1000).toString(36),
      tool: session.tool,
      term: session.term || "",
      terms: (session.terms || []).slice(),
      at: Date.now(),
      duration: session.startedAt ? Math.round((Date.now() - session.startedAt) / 1000) : 0,
      reviewed: session.index,
      correct: session.correct,
      wrong: session.wrong,
      accuracy: answered ? Math.round((session.correct / answered) * 100) : 0,
      xp: session.xpGained,
      queue: session.queue.length,
    };
    profile.history = [entry].concat(profile.history || []).slice(0, 40);
    saveProfile();
    if (historyOverlay && !historyOverlay.hidden) renderHistory();
  }
  function fmtDate(ts) {
    const d = new Date(ts);
    const m = ["sty", "lut", "mar", "kwi", "maj", "cze", "lip", "sie", "wrz", "paz", "lis", "gru"];
    return (
      d.getDate() +
      " " +
      m[d.getMonth()] +
      ", " +
      String(d.getHours()).padStart(2, "0") +
      ":" +
      String(d.getMinutes()).padStart(2, "0")
    );
  }
  function accColor(pct) {
    return pct >= 80 ? "var(--learn-good)" : pct >= 50 ? "#e0a13a" : "var(--learn-bad)";
  }
  function donutSvg(pct) {
    const r = 26,
      c = 2 * Math.PI * r;
    const clamped = Math.max(0, Math.min(100, pct));
    const off = c * (1 - clamped / 100);
    return (
      '<svg class="hc-donut" viewBox="0 0 64 64" role="img" aria-label="trafienia ' +
      pct +
      '%">' +
      '<circle cx="32" cy="32" r="' +
      r +
      '" fill="none" stroke="var(--soft)" stroke-width="8"/>' +
      '<circle cx="32" cy="32" r="' +
      r +
      '" fill="none" stroke="' +
      accColor(pct) +
      '" stroke-width="8" ' +
      'stroke-linecap="round" stroke-dasharray="' +
      c.toFixed(1) +
      '" stroke-dashoffset="' +
      off.toFixed(1) +
      '" ' +
      'transform="rotate(-90 32 32)"/>' +
      '<text x="32" y="37" text-anchor="middle" class="hc-donut-text">' +
      clamped +
      "%</text>" +
      "</svg>"
    );
  }
  function sparkSvg(values) {
    if (values.length < 2) return "";
    const w = 200,
      h = 36,
      pad = 4;
    const max = Math.max.apply(null, values),
      min = Math.min.apply(null, values);
    const span = Math.max(1, max - min);
    const pts = values
      .map(function (v, i) {
        const x = pad + (w - 2 * pad) * (i / (values.length - 1));
        const y = h - pad - (h - 2 * pad) * ((v - min) / span);
        return x.toFixed(1) + "," + y.toFixed(1);
      })
      .join(" ");
    return (
      '<svg class="hc-spark" viewBox="0 0 ' +
      w +
      " " +
      h +
      '" preserveAspectRatio="none" aria-hidden="true">' +
      '<polyline points="' +
      pts +
      '" fill="none" stroke="var(--accent)" stroke-width="2"/></svg>'
    );
  }
  function barChart(entries) {
    const max = entries.reduce(function (m, e) {
      return Math.max(m, e.reviewed);
    }, 1);
    return (
      '<div class="hc-barchart" role="img" aria-label="Liczba kart przerobionych w kolejnych sesjach">' +
      entries
        .map(function (e) {
          const t = TOOLS[e.tool] || TOOLS.sm2;
          const h = Math.max(4, Math.round((e.reviewed / max) * 58));
          return (
            '<div class="hc-bar" title="' +
            esc(fmtDate(e.at)) +
            " · " +
            esc(t.name) +
            " · " +
            e.reviewed +
            ' kart">' +
            '<span class="hc-bar-val">' +
            e.reviewed +
            "</span>" +
            '<span class="hc-bar-col" style="height:' +
            h +
            'px"></span>' +
            '<span class="hc-bar-label" aria-hidden="true">' +
            t.emoji +
            "</span>" +
            "</div>"
          );
        })
        .join("") +
      "</div>"
    );
  }
  function renderHistory(hostSel) {
    const host = $(hostSel || "#history-body");
    if (!host) return;
    const searchEl = $("#history-search");
    const q = fold(searchEl ? searchEl.value : "");
    const all = profile.history || [];
    const hist = q
      ? all.filter(function (e) {
          const t = TOOLS[e.tool] || TOOLS.sm2;
          return (
            fold(e.term).indexOf(q) !== -1 ||
            fold(t.name).indexOf(q) !== -1 ||
            fold(fmtDate(e.at)).indexOf(q) !== -1
          );
        })
      : all;
    const totalReviews = hist.reduce(function (s, e) {
      return s + e.reviewed;
    }, 0);
    const avg = hist.length
      ? Math.round(
          hist.reduce(function (s, e) {
            return s + e.accuracy;
          }, 0) / hist.length,
        )
      : 0;
    const head =
      '<div class="history-head">' +
      '<div class="history-summary">' +
      '<span class="learn-stat">sesje <b>' +
      hist.length +
      "</b></span>" +
      '<span class="learn-stat">powtórki <b>' +
      totalReviews +
      "</b></span>" +
      '<span class="learn-stat">średnia <b>' +
      avg +
      "%</b></span>" +
      '<span class="learn-stat">poziom <b>' +
      profile.level +
      "</b></span>" +
      '<span class="learn-stat">🔥 <b>' +
      (profile.streak || 0) +
      "</b> sesji</span>" +
      "</div>" +
      "</div>";
    if (!hist.length) {
      const msg = q
        ? "Brak sesji pasujących do „" + esc(searchEl ? searchEl.value : "") + "”."
        : "Brak zapisanych sesji. Zacznij naukę — pojawią się tu z wykresami postępu.";
      host.innerHTML = head + '<p class="history-empty">' + msg + "</p>";
      return;
    }
    const recent = hist.slice(0, 10).reverse(); /* chronological: newest on the right */
    const chart =
      hist.length >= 2
        ? '<div class="history-chart">' +
          '<span class="history-chart-label">Karty przerobione w sesjach (najnowsza po prawej)</span>' +
          barChart(recent) +
          "</div>"
        : "";
    const cards = hist
      .map(function (e) {
        const t = TOOLS[e.tool] || TOOLS.sm2;
        const deck = hist.filter(function (x) {
          return x.tool === e.tool && x.term === e.term;
        });
        const trend = deck
          .slice(0, 8)
          .map(function (x) {
            return x.accuracy;
          })
          .reverse();
        let known = 0;
        Object.keys(profile.cards).forEach(function (id) {
          const st = profile.cards[id];
          if (st && st.deck === e.term) known += 1;
        });
        return (
          '<article class="history-card">' +
          '<div class="hc-top"><span class="hc-emoji" aria-hidden="true">' +
          t.emoji +
          "</span>" +
          '<span class="hc-mode">' +
          esc(t.name) +
          "</span>" +
          '<span class="hc-date">' +
          esc(fmtDate(e.at)) +
          "</span></div>" +
          '<div class="hc-term">' +
          esc(e.term || "—") +
          "</div>" +
          '<div class="hc-body">' +
          donutSvg(e.accuracy) +
          '<div class="hc-stats">' +
          "<div><b>" +
          e.reviewed +
          "</b><small>kart</small></div>" +
          "<div><b>" +
          e.accuracy +
          "%</b><small>trafień</small></div>" +
          "<div><b>+" +
          e.xp +
          "</b><small>XP</small></div>" +
          (known ? "<div><b>" + known + "</b><small>w talii</small></div>" : "") +
          "</div>" +
          "</div>" +
          (trend.length >= 2
            ? '<div class="hc-trend"><span class="history-chart-label">trafienia</span>' +
              sparkSvg(trend) +
              "</div>"
            : "") +
          '<button type="button" class="btn hc-resume" data-tool="' +
          esc(e.tool) +
          '" data-term="' +
          esc(e.term) +
          '">Kontynuuj sesję →</button>' +
          "</article>"
        );
      })
      .join("");
    host.innerHTML = head + chart + '<div class="history-grid">' + cards + "</div>";
    $$(".hc-resume", host).forEach(function (b) {
      b.addEventListener("click", function () {
        resumeEntry({ tool: b.dataset.tool, term: b.dataset.term });
      });
    });
  }

  function init() {
    ensureOverlay();
    initWidget();
    wireStatic();
    wireBentoJoy();
    updateStats();
    applyLearningPref();
    /* Resume a Pomodoro that was running before the reload. */
    ensurePomoCueIndicators();
    pomo = loadPomo();
    applyPomoTheme();
    startPomoTicker();
  }

  /* The mobile app tab bar opens the learning studio itself (learn.js), which
     is a view inside the app on phones. The studio exposes the same tools
     here, so the bar and the topbar squircle share one entry point. */
  window.maturaLearn = {
    openStudio: openStudio,
    closeStudio: closeStudio,
    openHistory: openHistory,
    isOpen: function () {
      return !!(overlay && !overlay.hidden);
    },
  };

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
