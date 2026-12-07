/* matura.lol frontend — vanilla JS, no build step. */

const state = {
  q: "",
  problem: "",
  paper: "",
  filters: {
    subject: "all",
    category: "all",
    level: "all",
    ptype: "all",
    topic: "all",
    difficulty: "all",
    method: "all",
    has: "all",
    source: "all",
    year: "all",
  },
  page: 1,
  limit: 20,
  facets: null,
  facetsPromise: null,
};

const $ = (sel) => document.querySelector(sel);

const SITE_NAME = "matura.lol";
const DEFAULT_TITLE = `${SITE_NAME} — wyszukiwarka zadań szkolnych i egzaminacyjnych`;

function setTitle(title) {
  document.title = title || DEFAULT_TITLE;
}

function focusHeading(selector) {
  const el = document.querySelector(selector);
  if (el) {
    el.setAttribute("tabindex", "-1");
    el.focus({ preventScroll: true });
  }
}

function isTemat(number) {
  return /^temat/i.test(String(number));
}

const FOLD_MAP = { ł: "l", ø: "o", đ: "d", æ: "ae", œ: "oe" };
// Raw vocational qualification-code subjects (incl. placeholders like "mxx").
// Kept in sync with _CODE_SUBJECT_RE in server.py.
const VOCATIONAL_CODE_RE = /^[a-z]{1,5}(\d{1,3}|[xyz]{2})$/;

function fold(value) {
  return String(value ?? "")
    .toLowerCase()
    .replace(/[łøđæœ]/g, (c) => FOLD_MAP[c] || c)
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "");
}

function queryTokens(q) {
  return fold(q)
    .replace(/[^0-9a-ząćęłńóśźż]+/g, " ")
    .split(/\s+/)
    .filter((t) => t.length >= 2);
}

function escapeHtml(value) {
  return String(value ?? "").replace(
    /[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
  );
}

/* Strip the most common Markdown/LaTeX markers for list snippets (question and
   solution text is stored as Markdown with LaTeX for the enriched sources). */
// Short answer rendered by the server (answer_html: Markdown/LaTeX -> MathML,
// images) when it has markup; otherwise the plain text.
function answerIsBlock(rec) {
  const h = rec.answer_html || "";
  return /<(img|table|pre|ul|ol|br)\b/.test(h) || (h.match(/<p>/g) || []).length > 1;
}
function answerInline(rec) {
  if (!rec.answer_html) return escapeHtml(rec.answer || "");
  return rec.answer_html.replace(/^\s*<p>([\s\S]*)<\/p>\s*$/, "$1");
}
// Badge text: only a short one-line answer ("A", "x = 2", an inline formula);
// a long or multi-line answer, or one with an image/table, stays a plain label
// (it is shown in full in the answer section).
const ANSWER_BADGE_MAX = 40;
function answerBadge(rec) {
  if (!rec.answer) return "";
  const plain = String(rec.answer).trim();
  const short = plain.length <= ANSWER_BADGE_MAX && !/\n/.test(plain);
  const value = short && !answerIsBlock(rec) ? `: ${answerInline(rec)}` : "";
  return `<span class="badge answer">odpowiedź${value}</span>`;
}
function answerBlock(rec) {
  if (!rec.answer) return "";
  if (answerIsBlock(rec)) {
    return `<p class="hit-key"><strong>Odpowiedź:</strong></p><div class="md hit-key">${rec.answer_html}</div>`;
  }
  return `<p class="hit-key"><strong>Odpowiedź:</strong> ${answerInline(rec)}</p>`;
}

function mdPlain(text) {
  return String(text || "")
    .replace(/!\[[^\]]*\](?:\([^)]*\))?/g, " ")
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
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

function highlight(text, tokens) {
  const safe = escapeHtml(text);
  if (!tokens.length) return safe;
  return safe
    .split(/(\s+)/)
    .map((chunk) => {
      const folded = fold(chunk).replace(/[^0-9a-z]/g, "");
      if (folded.length < 2) return chunk;
      const hit = tokens.some((t) => folded.startsWith(t));
      return hit ? `<mark>${chunk}</mark>` : chunk;
    })
    .join("");
}

async function api(path, { signal, timeoutMs } = {}) {
  const ctrl = new AbortController();
  const onAbort = () => ctrl.abort();
  if (signal) signal.addEventListener("abort", onAbort, { once: true });
  const timer = timeoutMs ? setTimeout(() => ctrl.abort(), timeoutMs) : null;
  try {
    const res = await fetch(path, { signal: ctrl.signal });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return await res.json();
  } finally {
    if (timer) clearTimeout(timer);
    if (signal) signal.removeEventListener("abort", onAbort);
  }
}

function buildQuery() {
  const params = new URLSearchParams();
  if (state.q) params.set("q", state.q);
  for (const [key, value] of Object.entries(state.filters)) {
    if (value && value !== "all") params.set(key, value);
  }
  params.set("page", String(state.page));
  params.set("limit", String(state.limit));
  return params;
}

/* Query + filters, i.e. the search context to preserve across navigation. */
function contextParams() {
  const params = new URLSearchParams();
  if (state.q) params.set("q", state.q);
  for (const [key, value] of Object.entries(state.filters)) {
    if (value && value !== "all") params.set(key, value);
  }
  if (state.page > 1) params.set("page", String(state.page));
  return params;
}

function syncUrl() {
  const params = contextParams();
  if (state.problem) params.set("problem", state.problem);
  if (state.paper) params.set("paper", state.paper);
  history.replaceState(null, "", params.toString() ? `?${params}` : location.pathname);
}

function readUrl() {
  const params = new URLSearchParams(location.search);
  state.q = params.get("q") || "";
  state.problem = params.get("problem") || "";
  state.paper = params.get("paper") || "";
  for (const key of Object.keys(state.filters)) {
    state.filters[key] = params.get(key) || "all";
  }
  const rawPage = Math.floor(Number(params.get("page")));
  state.page = Number.isFinite(rawPage) ? Math.min(1000, Math.max(1, rawPage)) : 1;
}

function hasFilterContext() {
  return Object.values(state.filters).some((value) => value !== "all");
}

/* ---------- paper view ---------- */
async function showPaper(paperId) {
  cancelSearch();
  $("#home").classList.add("hidden");
  $("#results").classList.add("hidden");
  $("#discover")?.classList.add("hidden");
  $("#topbar").classList.remove("hidden");
  window.scrollTo({ top: 0 });
  const el = $("#problem");
  el.classList.remove("hidden");
  el.classList.remove("has-related");
  el.innerHTML = `<div class="loading">Wczytuję arkusz…</div>`;
  try {
    const data = await api(`/api/paper/${encodeURIComponent(paperId)}`);
    const p = data.paper;
    setTitle(`${p.source_label} · wszystkie zadania · ${SITE_NAME}`);
    const items = data.questions
      .map((q) => {
        const hasImg = Boolean(q.image);
        const img = hasImg
          ? `<img src="${escapeHtml(q.image)}" alt="${escapeHtml(questionAltText(q))}" loading="lazy" decoding="async" />`
          : "";
        return `<a class="paper-item${hasImg ? "" : " noimg"}" href="/?problem=${encodeURIComponent(q.id)}">
        <div class="paper-item-body">
          <div class="hit-url">${escapeHtml(p.source_label)}</div>
          <div class="paper-item-title">${isTemat(q.number) ? "" : "Zadanie "}${escapeHtml(q.number)}</div>
          <p class="hit-snippet">${escapeHtml(mdPlain(q.text || "").slice(0, 220))}</p>
          <div class="hit-badges">
            ${Number(q.points) > 0 ? `<span class="badge">${q.points} pkt</span>` : ""}
            <span class="badge">${escapeHtml(q.ptype_label || q.ptype)}</span>
            ${answerBadge(q)}
            ${sourceBadge(q)}
          </div>
        </div>${img}</a>`;
      })
      .join("");
    el.innerHTML = `
      <div class="problem-head">
        <h1 class="problem-title">${escapeHtml(p.source_label)}</h1>
        <div class="hit-badges"><span class="badge">${data.questions.length} zadań</span></div>
        ${p.exam_pdf ? `<p class="hit-actions"><a class="primary-link" href="/pdf/${encodeURIComponent(p.id)}" target="_blank" rel="noopener">oryginalny arkusz — cały PDF →</a></p>` : ""}
      </div>
      <div class="paper-list">${items}</div>`;
    el.querySelectorAll("img").forEach((img) => {
      img.addEventListener("error", () => img.setAttribute("data-img-loading-error", ""));
    });
    $("#back-home")?.addEventListener("click", () => showHome()); // button removed in the topbar redesign
    focusHeading(".problem-title");
  } catch (err) {
    el.innerHTML = `<div class="empty">Nie znaleziono arkusza (${escapeHtml(err.message)}).</div>`;
  }
}

/* ---------- problem detail ---------- */
const RELATED_COLORS = [
  "#ef6f6c",
  "#f2a65a",
  "#6cc5a3",
  "#6a9bd8",
  "#b58bd8",
  "#e6c15a",
  "#7fd18a",
  "#e58fb1",
  "#8fd0e0",
  "#c9a66b",
];

/* Fresh shuffle per render, so no colour sits in the same tile on refresh. */
function shuffleColors() {
  const pool = RELATED_COLORS.slice();
  for (let i = pool.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [pool[i], pool[j]] = [pool[j], pool[i]];
  }
  return pool;
}

/* Panel visibility prefs: each panel can be dismissed with its × and brought
   back from /docs. Shared localStorage keys with learn-flag.js. */
const PANEL_KEYS = {
  recap: "matura-lol-recap-off",
  related: "matura-lol-related-off",
  stats: "matura-lol-stats-off",
};
function panelOff(name) {
  try {
    return localStorage.getItem(PANEL_KEYS[name]) === "1";
  } catch {
    return false;
  }
}
function setPanelOff(name, off) {
  try {
    if (off) localStorage.setItem(PANEL_KEYS[name], "1");
    else localStorage.removeItem(PANEL_KEYS[name]);
  } catch {
    /* private mode */
  }
}

function disablePanel(name) {
  setPanelOff(name, true);
  if (name === "recap") {
    const recap = $("#recap");
    if (recap) recap.hidden = true;
    /* Release the width the fixed recap reserves (results.no-recap). */
    $("#results")?.classList.add("no-recap");
    return;
  }
  if (name === "stats") {
    const bento = $("#home-bento");
    if (bento) bento.hidden = true;
    return;
  }
  const el = $("#problem");
  if (el) {
    el.querySelector(".related")?.remove();
    el.classList.remove("has-related");
  }
}

/* Same confirm dialog as the learning-mode opt-out: ask before hiding a panel,
   point at /docs to bring it back. */
function askPanelDisable(name) {
  const isRecap = name === "recap";
  const isStats = name === "stats";
  const label = isRecap ? "recap" : isStats ? "statystyki ruchu" : "sekcję „Podobne zadania”";
  const icon = isRecap ? "📊" : isStats ? "📈" : "🧩";
  const title = isRecap
    ? "Ukryć recap?"
    : isStats
      ? "Ukryć statystyki ruchu?"
      : "Ukryć podobne zadania?";
  const lastFocused = document.activeElement;
  const overlay = document.createElement("div");
  overlay.className = "learn-overlay";
  overlay.setAttribute("role", "dialog");
  overlay.setAttribute("aria-modal", "true");
  overlay.setAttribute("aria-label", title);
  overlay.hidden = true;
  overlay.innerHTML =
    '<div class="learn-dialog">' +
    '<div class="learn-dialog-head">' +
    `<h2 class="learn-dialog-title"><span aria-hidden="true">${icon}</span> ${title}</h2>` +
    '<div class="learn-head-right"><button class="learn-close" type="button" aria-label="Zamknij">×</button></div>' +
    "</div>" +
    '<div class="learn-stage">' +
    `<p class="learn-hintline">Schowamy ${label}. Włączysz to ponownie w ` +
    '<a href="/docs">dokumentacji</a>.</p>' +
    '<div class="learn-actions">' +
    '<button type="button" class="btn primary" data-answer="keep">Tak, zostaw</button>' +
    '<button type="button" class="btn" data-answer="off">Nie, ukryj</button>' +
    "</div></div></div>";
  document.body.appendChild(overlay);

  const close = () => {
    overlay.classList.remove("open");
    document.body.style.overflow = "";
    document.removeEventListener("keydown", onKey, true);
    setTimeout(() => {
      overlay.hidden = true;
      overlay.remove();
      if (lastFocused && lastFocused.focus) {
        try {
          lastFocused.focus();
        } catch {
          /* noop */
        }
      }
    }, 200);
  };
  const onKey = (event) => {
    if (event.key === "Escape") {
      event.preventDefault();
      /* Also stop init's Escape→home handler: closing the dialog must not
         throw away the results view behind it. */
      event.stopImmediatePropagation();
      close();
      return;
    }
    if (event.key !== "Tab") return;
    const f = [...overlay.querySelectorAll("a[href], button:not([disabled])")];
    if (!f.length) return;
    const first = f[0];
    const last = f[f.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  };
  overlay.addEventListener("mousedown", (event) => {
    if (event.target === overlay) close();
  });
  overlay.querySelector(".learn-close").addEventListener("click", close);
  overlay.querySelector('[data-answer="keep"]').addEventListener("click", close);
  overlay.querySelector('[data-answer="off"]').addEventListener("click", () => {
    disablePanel(name);
    close();
  });

  document.addEventListener("keydown", onKey, true);
  document.body.style.overflow = "hidden";
  overlay.hidden = false;
  void overlay.offsetWidth;
  overlay.classList.add("open");
  overlay.querySelector('[data-answer="keep"]')?.focus();
}

function relatedPanel(rec) {
  const items = Array.isArray(rec.related) ? rec.related : [];
  if (!items.length || panelOff("related")) return "";
  const palette = shuffleColors();
  const cards = items
    .map((q, i) => {
      const num = q.number || "";
      const label = `${isTemat(num) ? "Temat" : "Zadanie"} ${num}`.trim();
      const allTopics = String(q.topics || "")
        .split(",")
        .map((t) => t.trim())
        .filter(Boolean);
      const topics = allTopics.slice(0, 2);
      const aria = allTopics.length ? `${label} — ${allTopics.join(", ")}` : label;
      const inner = q.image
        ? `<img class="related-card-img" src="${escapeHtml(q.image)}" alt="" loading="lazy" decoding="async" />`
        : `<span class="related-card-fill" aria-hidden="true"></span>`;
      let pills = "";
      if (topics.length) {
        pills = topics.map((t) => `<span class="related-tag">${escapeHtml(t)}</span>`).join("");
        if (allTopics.length > topics.length) {
          pills += `<span class="related-tag more">+${allTopics.length - topics.length}</span>`;
        }
        pills = `<span class="related-card-tags" aria-hidden="true">${pills}</span>`;
      }
      const cls = q.image ? "related-card has-img" : "related-card";
      const color = palette[i % palette.length];
      return `<a class="${cls}" href="/?problem=${encodeURIComponent(q.id)}" aria-label="${escapeHtml(aria)}" style="--c:${color}">${inner}${pills}</a>`;
    })
    .join("");
  return `<aside class="related" aria-labelledby="related-heading">
    <div class="related-box">
      <div class="related-head">
        <h2 class="related-title" id="related-heading">Podobne zadania</h2>
        <button type="button" class="panel-close" id="related-close" aria-label="Ukryj podobne zadania" title="Ukryj"><svg viewBox="0 0 12 12" aria-hidden="true"><path d="M2.5 2.5 L9.5 9.5 M9.5 2.5 L2.5 9.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg></button>
      </div>
      <div class="related-grid">${cards}</div>
    </div>
  </aside>`;
}

function questionAltText(rec, maxLen = 150) {
  const subj = rec.subject_label || "Zadanie";
  const num = String(rec.number || "").trim();
  const temat = isTemat(num);
  const prefix = temat ? `${subj} — ${num}` : num ? `${subj} — zadanie ${num}` : subj;
  const raw = mdPlain(rec.text || "")
    .replace(/\s+/g, " ")
    .trim();
  if (!raw) return `${prefix}.`;
  const avail = maxLen - prefix.length - 2;
  if (avail <= 20) return `${prefix}.`;
  if (raw.length > avail) {
    const cut = raw.slice(0, avail);
    const lastSpace = cut.lastIndexOf(" ");
    const trimmed = (lastSpace > 0 ? cut.slice(0, lastSpace) : cut).replace(/[.,;:-]+$/, "");
    return `${prefix}: ${trimmed}…`;
  }
  return `${prefix}: ${raw}`;
}

async function showProblem(id) {
  cancelSearch();
  $("#home").classList.add("hidden");
  $("#results").classList.add("hidden");
  $("#discover")?.classList.add("hidden");
  $("#topbar").classList.remove("hidden");
  /* A below-fold tap on a hit must not land mid-problem; start at the head. */
  window.scrollTo({ top: 0 });
  const el = $("#problem");
  el.classList.remove("hidden");
  el.classList.remove("has-related");
  el.innerHTML = `<div class="loading">Wczytuję zadanie…</div>`;
  try {
    const rec = await api(`/api/question/${encodeURIComponent(id)}`);
    el.classList.toggle(
      "has-related",
      !panelOff("related") && Array.isArray(rec.related) && rec.related.length > 0,
    );
    setTitle(
      `${rec.subject_label} — ${isTemat(rec.number) ? "" : "zadanie "}${rec.number}${rec.year ? ` (${rec.year})` : ""} · ${SITE_NAME}`,
    );
    const key =
      rec.answer || rec.answer_text
        ? `<details class="problem-section"><summary>${answerKeyLabel(rec)}</summary>${sourceNotice(rec)}${answerBlock(rec)}${rec.answer_text ? `<div class="md hit-key">${rec.answer_text_html || escapeHtml(rec.answer_text)}</div>` : ""}</details>`
        : "";
    const solutions = solutionsBlock(rec);
    const hasImage = Boolean(rec.image);
    const actionsHtml = `
      <p class="hit-actions">
        ${rec.page_from ? `<a class="primary-link" href="/pdf/${encodeURIComponent(rec.paper_id)}#page=${rec.page_from}" target="_blank" rel="noopener">oryginalny arkusz — cały PDF (str. ${rec.page_from}) →</a>` : ""}
        ${askAiButton(rec.id)}
        <span class="ask-ai-note">matura.lol nie jest powiązane z duck.ai</span>
      </p>`;
    const alt = questionAltText(rec);
    const bodyHtml = hasImage
      ? `
      <div class="problem-grid">
        <div class="problem-media">
          <div class="problem-media-wrap">
            <img src="${escapeHtml(rec.image)}" alt="" decoding="async" aria-describedby="problem-text-body" />
            <details class="alt-details">
              <summary class="alt-btn" aria-label="Pokaż opis alternatywny obrazu" title="Pokaż opis alternatywny (alt text)">ALT</summary>
              <div class="alt-popover" role="dialog" aria-label="Opis alternatywny">
                <div class="alt-popover-head">
                  <span class="alt-popover-title">Opis alternatywny (alt)</span>
                </div>
                <p class="alt-popover-text">${escapeHtml(alt)}</p>
                <a class="alt-popover-link" href="#problem-text-body">Przejdź do pełnej treści (tekst) ↓</a>
              </div>
            </details>
          </div>
        </div>
        <div class="problem-text">
          <details class="problem-section" id="problem-text-section"><summary>${textSummary(rec, "Treść (tekst)")}</summary>
            <div class="md hit-key" id="problem-text-body">${rec.text_html || escapeHtml(rec.text)}</div>
          </details>
          ${solutions}
          ${key}
          ${actionsHtml}
        </div>
      </div>
    `
      : `
      <div class="problem-text problem-no-media">
        <details class="problem-section" open id="problem-text-section"><summary>${textSummary(rec, "Treść")}</summary>
          <div class="md hit-key" id="problem-text-body">${rec.text_html || escapeHtml(rec.text)}</div>
        </details>
        ${solutions}
        ${key}
        ${actionsHtml}
      </div>
    `;
    el.innerHTML = `
      <div class="problem-head">
        <h1 class="problem-title">${escapeHtml(rec.subject_label)} — ${isTemat(rec.number) ? "" : "zadanie "}${escapeHtml(rec.number)}</h1>
        <div class="hit-badges">
          ${Number(rec.points) > 0 ? `<span class="badge">${rec.points} pkt</span>` : ""}
          <span class="badge">${escapeHtml(rec.ptype_label || rec.ptype)}</span>
          ${answerBadge(rec)}
          ${sourceBadge(rec)}
        </div>
        ${topicPills(rec.topics)}
      </div>
      ${bodyHtml}
      ${relatedPanel(rec)}`;
    el.querySelectorAll(".problem-media img").forEach((img) => {
      img.addEventListener("error", () => {
        const grid = img.closest(".problem-grid");
        if (grid) {
          const textEl = grid.querySelector(".hit-key");
          const textHtml = textEl ? textEl.innerHTML : "";
          grid.outerHTML = `
            <div class="problem-text problem-no-media">
              <details class="problem-section" open><summary>${textSummary(rec, "Treść")}</summary>
                <div class="md hit-key">${textHtml}</div>
              </details>
              ${solutions}
              ${key}
              ${actionsHtml}
            </div>`;
        }
      });
    });
    el.querySelectorAll("img").forEach((img) => {
      img.addEventListener("error", () => img.setAttribute("data-img-loading-error", ""));
    });
    refreshAskAi(el);
    el.querySelector("#related-close")?.addEventListener("click", () => askPanelDisable("related"));
    focusHeading(".problem-title");
  } catch (err) {
    el.innerHTML = `<div class="empty">Nie znaleziono zadania (${escapeHtml(err.message)}).</div>`;
  }
}

/* ---------- query history ---------- */
function loadHistory() {
  try {
    return JSON.parse(localStorage.getItem("matura-lol-history") || "[]");
  } catch {
    return [];
  }
}

function rememberQuery(q) {
  if (!q) return;
  const history = loadHistory().filter((item) => item.toLowerCase() !== q.toLowerCase());
  history.unshift(q);
  try {
    localStorage.setItem("matura-lol-history", JSON.stringify(history.slice(0, 8)));
  } catch {
    /* storage unavailable (private mode / blocked) */
  }
}

/* ---------- predictive search suggestions (Algolia-style) ----------
   Recents + category (subject/topic) matches + server word completions, in one
   full-width dropdown. Replaces the native <datalist> (which cannot be styled
   to the search box width). */
function dedupeSuggestions(list) {
  const seen = new Set();
  return list.filter((item) => {
    const key = item.value.toLowerCase();
    if (!item.value || seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

let suggestSeq = 0;

function attachSuggest(input) {
  if (!input) return;
  const box = input.closest(".searchbox");
  if (!box) return;
  const panel = document.createElement("div");
  panel.className = "suggest";
  panel.id = `suggest-${++suggestSeq}`;
  panel.setAttribute("role", "listbox");
  panel.hidden = true;
  box.appendChild(panel);
  input.setAttribute("role", "combobox");
  input.setAttribute("aria-controls", panel.id);

  let items = [];
  let active = -1;
  let timer = null;
  let requestId = 0;
  let closeTimer = null;

  const finishClose = () => {
    clearTimeout(closeTimer);
    closeTimer = null;
    panel.hidden = true;
    panel.classList.remove("closing");
    panel.innerHTML = "";
  };

  const close = (immediate) => {
    clearTimeout(closeTimer);
    closeTimer = null;
    items = [];
    active = -1;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
    if (panel.hidden) return;
    if (immediate || !panel.innerHTML) {
      finishClose();
      return;
    }
    panel.classList.add("closing");
    closeTimer = setTimeout(finishClose, 160);
  };

  const render = () => {
    if (!items.length) {
      close();
      return;
    }
    clearTimeout(closeTimer);
    closeTimer = null;
    panel.classList.remove("closing");
    panel.innerHTML = items
      .map(
        (item, i) =>
          `<div class="suggest-item" role="option" id="${panel.id}-opt-${i}" aria-selected="${i === active}" data-value="${escapeHtml(item.value)}">` +
          `<span class="suggest-label">${escapeHtml(item.value)}</span>` +
          `<span class="suggest-kind">${escapeHtml(item.kind)}</span></div>`,
      )
      .join("");
    panel.hidden = false;
    input.setAttribute("aria-expanded", "true");
    if (active >= 0 && items[active]) {
      input.setAttribute("aria-activedescendant", `${panel.id}-opt-${active}`);
    } else {
      input.removeAttribute("aria-activedescendant");
    }
    panel.querySelectorAll(".suggest-item").forEach((node, i) => {
      node.addEventListener("mousedown", (event) => {
        event.preventDefault();
        choose(i);
      });
    });
  };

  const choose = (index) => {
    const item = items[index];
    if (!item) return;
    input.value = item.value;
    close(true);
    input.form?.requestSubmit();
  };

  const setItems = (next) => {
    items = next;
    active = -1;
    render();
  };

  const localSuggestions = (term) => {
    const folded = fold(term);
    const lastToken = folded.split(/\s+/).pop() || "";
    const base = term.split(/\s+/).slice(0, -1).join(" ");
    const out = [];
    for (const q of loadHistory()) {
      if (!term || fold(q).includes(folded)) out.push({ value: q, kind: "ostatnie" });
    }
    if (lastToken.length >= 2) {
      const facets = state.facets || {};
      const cats = [
        ...(facets.subjects || []).map((s) => ({ id: s.id, label: s.label, kind: "przedmiot" })),
        ...(facets.topics || []).map((t) => ({ id: t.id, label: t.label, kind: "dział" })),
      ];
      for (const c of cats) {
        if (fold(c.label).startsWith(lastToken)) {
          out.push({ value: `${base} ${c.id}`.trim(), kind: c.kind });
        }
      }
    }
    return out;
  };

  const update = async () => {
    const term = input.value.trim();
    const local = localSuggestions(term);
    setItems(dedupeSuggestions(local).slice(0, 8));
    if (term.length < 2) return;
    const id = ++requestId;
    try {
      const data = await api(`/api/suggest?q=${encodeURIComponent(term)}&limit=8`);
      if (id !== requestId) return;
      const remote = (data.suggestions || []).map((s) => ({ value: s, kind: "podpowiedź" }));
      setItems(dedupeSuggestions([...local, ...remote]).slice(0, 10));
    } catch {
      /* keep the local suggestions */
    }
  };

  input.setAttribute("autocomplete", "off");
  input.setAttribute("aria-autocomplete", "list");
  input.setAttribute("aria-expanded", "false");
  input.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(update, 120);
  });
  input.addEventListener("focus", update);
  input.addEventListener("blur", () => setTimeout(() => close(), 120));
  input.addEventListener("keydown", (event) => {
    if (panel.hidden) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      active = Math.min(active + 1, items.length - 1);
      render();
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      active = Math.max(active - 1, -1);
      render();
    } else if (event.key === "Enter") {
      if (active >= 0) {
        event.preventDefault();
        choose(active);
      }
    } else if (event.key === "Escape") {
      close();
    }
  });
}

/* ---------- facets, tabs, filters ---------- */
async function loadFacets() {
  if (state.facets) return state.facets;
  if (!state.facetsPromise) state.facetsPromise = api("/api/facets");
  try {
    state.facets = await state.facetsPromise;
  } catch (err) {
    state.facetsPromise = null; // allow a retry on the next call
    throw err;
  }
  const total = state.facets.total || state.facets.subjects.reduce((sum, s) => sum + s.count, 0);
  $("#home-stats").textContent =
    `${total.toLocaleString("pl")} zadań · ${state.facets.subjects.length} przedmiotów`;
  coerceFilters();
  return state.facets;
}

/* Drop filter values that aren't real facet ids (e.g. a hand-edited or stale
   URL) so the `<select>` can't disagree with the query that was sent. */
function coerceFilters() {
  const f = state.facets;
  if (!f) return;
  const valid = {
    subject: new Set((f.subjects || []).map((s) => s.id)),
    level: new Set((f.levels || []).map((s) => s.id)),
    ptype: new Set((f.ptypes || []).map((s) => s.id)),
    difficulty: new Set((f.difficulties || []).map((s) => s.id)),
    method: new Set((f.methods || []).map((s) => s.id)),
    category: new Set(TAB_CATEGORIES.map(([id]) => id)),
  };
  let changed = false;
  for (const [key, set] of Object.entries(valid)) {
    if (state.filters[key] !== "all" && !set.has(state.filters[key])) {
      // A raw vocational code (e.g. ?subject=a61) stays exact in the query:
      // it's valid even though the dropdown shows the aggregated trade
      // category. Don't reset it, and don't retrigger a search for it.
      const codeOk = key === "subject" && VOCATIONAL_CODE_RE.test(state.filters.subject || "");
      if (!codeOk) {
        state.filters[key] = "all";
        changed = true;
      }
    }
  }
  if (state.filters.year !== "all" && !/^\d{4}$/.test(state.filters.year)) {
    state.filters.year = "all";
    changed = true;
  }
  if (changed) {
    syncUrl();
    // Don't navigate away from a problem/paper detail view.
    if (state.q && !state.problem && !state.paper) performSearch({ focus: false });
  }
}

const TAB_CATEGORIES = [
  ["all", "Wszystko"],
  ["matura", "Matura"],
  ["probna", "Próbna"],
  ["egzamin-osmoklasisty", "Ósmoklasisty"],
  ["egzamin-gimnazjalny", "Gimnazjalny"],
  ["informator-zawodowy", "Zawodowe"],
  ["zbiory", "Zbiory"],
  ["tablice", "Tablice"],
];

function updateTabsOverflow() {
  const tabs = $("#tabs");
  tabs.classList.toggle("overflowing", tabs.scrollWidth > tabs.clientWidth + 1);
}

function renderTabs() {
  $("#tabs").innerHTML = TAB_CATEGORIES.map(
    ([id, label]) =>
      `<button class="tab${state.filters.category === id ? " on" : ""}"` +
      `${state.filters.category === id ? ' aria-current="true"' : ""} data-cat="${id}">${label}</button>`,
  ).join("");
  $("#tabs")
    .querySelectorAll(".tab")
    .forEach((btn) => {
      btn.addEventListener("click", () => {
        state.filters.category = btn.dataset.cat;
        state.page = 1;
        renderTabs();
        /* The row can overflow at 1024-1272px; bring the freshly activated
         tab into view or its accent line is cut off at the row's edge. */
        scrollActiveTab();
        performSearch();
      });
    });
  updateTabsOverflow();
}

function scrollActiveTab() {
  $("#tabs").querySelector(".tab.on")?.scrollIntoView({ inline: "nearest", block: "nearest" });
}

function selectHtml(name, items, current, allLabel) {
  const opts = [`<option value="all">${allLabel}</option>`];
  for (const item of items) {
    opts.push(
      `<option value="${escapeHtml(item.id)}"${current === item.id ? " selected" : ""}>${escapeHtml(item.label)}</option>`,
    );
  }
  // A raw vocational code (e.g. ?subject=a61) is a valid filter but has no
  // matching <option>; keep the URL exact while showing the trade category,
  // with the code so users see the filter is narrower than the whole category.
  if (name === "subject" && VOCATIONAL_CODE_RE.test(current || "")) {
    const display = /[xyz]{2}$/.test(current)
      ? "Egzamin zawodowy"
      : `Egzamin zawodowy ${current.toUpperCase()}`;
    opts.push(`<option value="${escapeHtml(current)}" selected>${escapeHtml(display)}</option>`);
  }
  return `<select data-filter="${name}" aria-label="${allLabel}">${opts.join("")}</select>`;
}

async function renderFilters() {
  let facets;
  try {
    facets = await loadFacets();
  } catch {
    return; // no filter UI when facets are unavailable; search still works
  }
  const years = [];
  for (let y = facets.years[1]; y >= Math.max(facets.years[0], 2002); y -= 1) {
    years.push({ id: String(y), label: String(y) });
  }
  const materials = [
    {
      id: "solution",
      label: `z rozwiązaniem (${(facets.with_solution || 0).toLocaleString("pl")})`,
    },
    { id: "answer", label: `z kluczem (${(facets.with_answer || 0).toLocaleString("pl")})` },
  ];
  $("#filters").innerHTML =
    `<label>Przedmiot</label>${selectHtml("subject", facets.subjects, state.filters.subject, "wszystkie przedmioty")}` +
    `<label>Rok</label>${selectHtml("year", years, state.filters.year, "wszystkie lata")}` +
    `<label>Poziom</label>${selectHtml("level", facets.levels, state.filters.level, "każdy poziom")}` +
    `<label>Typ zadania</label>${selectHtml("ptype", facets.ptypes, state.filters.ptype, "każdy typ")}` +
    `<label>Trudność</label>${selectHtml("difficulty", facets.difficulties || [], state.filters.difficulty, "każda trudność")}` +
    `<label>Sposób</label>${selectHtml("method", facets.methods || [], state.filters.method, "każdy sposób")}` +
    `<label>Dział</label>${selectHtml("topic", facets.topics || [], state.filters.topic, "każdy dział")}` +
    `<label>Materiały</label>${selectHtml("has", materials, state.filters.has, "wszystkie")}` +
    `<button type="button" class="clear" id="clear-filters">wyczyść</button>`;
  $("#filters")
    .querySelectorAll("select")
    .forEach((sel) => {
      sel.addEventListener("change", () => {
        state.filters[sel.dataset.filter] = sel.value;
        state.page = 1;
        performSearch({ focus: false }); // keep focus in the filter bar
      });
    });
  $("#clear-filters").addEventListener("click", () => {
    for (const key of Object.keys(state.filters)) state.filters[key] = "all";
    state.page = 1;
    renderTabs();
    renderFilters();
    performSearch();
  });
}

/* ---------- result cards ---------- */
function breadcrumb(rec) {
  const bits = ["matura.lol", rec.subject_label || rec.subject, rec.category_label || rec.category];
  if (rec.year) bits.push(String(rec.year));
  return bits.filter(Boolean).join(" › ");
}

const FAVICON_COLORS = ["#de5833", "#2f6fd0", "#2e8b57", "#8e44ad", "#d68910", "#0e7490"];

const FAVICON_DESCENDERS = new Set(["J", "Q"]);

function favicon(rec) {
  const key = rec.subject_label || rec.subject || "?";
  let hash = 0;
  for (const ch of key) hash = (hash * 31 + ch.charCodeAt(0)) % 9973;
  const color = FAVICON_COLORS[hash % FAVICON_COLORS.length];
  const letter = key.charAt(0).toUpperCase();
  const cls = FAVICON_DESCENDERS.has(letter) ? "favicon descender" : "favicon";
  return `<span class="${cls}" style="background:${color}" aria-hidden="true">${escapeHtml(letter)}</span>`;
}

/* Only source === "ocr" is the official CKE key extracted from the source PDF.
   Everything else (site, matugen, ai) is curated or model-generated and must
   never be presented as the official answer. Mirrors pages._OFFICIAL_SOURCE /
   _SOURCE_NOTE on the server. */
const OFFICIAL_SOURCE = "ocr";
const SOURCE_NOTES = {
  ai: "Rozwiązanie wygenerowane przez AI — może zawierać błędy, brak oficjalnego klucza CKE.",
  site: "Odpowiedź ze zbioru zadań — źródło nieoficjalne.",
  matugen: "Odpowiedź z opracowania — źródło nieoficjalne.",
};
function effectiveSource(rec) {
  if (rec.answer_text) return rec.answer_text_source || rec.source;
  if (rec.answer) return rec.answer_source || rec.source;
  return rec.source;
}
function answerKeyLabel(rec) {
  const source = effectiveSource(rec);
  if (source === "ai") return "odpowiedź (wygenerowane przez AI)";
  return source === OFFICIAL_SOURCE ? "klucz odpowiedzi" : "odpowiedź (źródło nieoficjalne)";
}
function sourceBadge(rec) {
  const source = effectiveSource(rec);
  if (source === "ai") {
    return `<span class="badge ai" title="${escapeHtml(SOURCE_NOTES.ai)}">AI</span>`;
  }
  if (source && source !== OFFICIAL_SOURCE) {
    const note = SOURCE_NOTES[source] || "Źródło nieoficjalne.";
    return `<span class="badge" title="${escapeHtml(note)}">źródło: ${escapeHtml(source)}</span>`;
  }
  return "";
}
function sourceNotice(rec) {
  const source = effectiveSource(rec);
  if (!source || source === OFFICIAL_SOURCE) return "";
  const note = SOURCE_NOTES[source] || "Źródło nieoficjalne.";
  const cls = source === "ai" ? "ai-notice" : "source-notice";
  return `<p class="${cls}">${escapeHtml(note)}</p>`;
}

const SOLUTION_LABELS = {
  site: "zbiór zadań",
  ai: "AI",
  matugen: "opracowanie",
  ocr: "klucz CKE",
};

function solutionPanel(option, rec) {
  if (option.kind === "image") {
    const num = rec?.number ? ` zadania ${rec.number}` : "";
    return `<div class="svg-wrap"><img src="${escapeHtml(option.image)}" alt="Rozwiązanie graficzne${escapeHtml(num)}." loading="lazy" decoding="async" /></div>`;
  }
  if (option.kind === "link") {
    const site = escapeHtml(option.label);
    return `<p class="sol-link"><a class="btn primary" href="${escapeHtml(option.url)}" rel="noopener nofollow" target="_blank">Zobacz rozwiązanie na ${site} →</a></p><p class="source-notice">${site} nie jest powiązany z matura.lol.</p>`;
  }
  // option.html is rendered and escaped server-side.
  return `<div class="md hit-key">${option.html || ""}</div>`;
}

/* All solutions of a question in one section; multiple sources become tabs. */
function solutionsBlock(rec) {
  let options = Array.isArray(rec.solutions) ? rec.solutions : [];
  if (!options.length && rec.solution) {
    options = [
      {
        source: rec.solution_source,
        label: SOLUTION_LABELS[rec.solution_source] || "rozwiązanie",
        kind: "text",
        html: rec.solution_html || escapeHtml(rec.solution),
      },
    ];
  }
  if (!options.length) return "";
  if (options.length === 1) {
    return `<details class="problem-section"><summary>rozwiązanie</summary><p class="source-notice">źródło: ${escapeHtml(options[0].label)}</p>${solutionPanel(options[0], rec)}</details>`;
  }
  const inputs = options
    .map((_o, i) => `<input type="radio" name="sol" id="sol-${i}"${i === 0 ? " checked" : ""}>`)
    .join("");
  const tabs = options
    .map((o, i) => `<label for="sol-${i}">${escapeHtml(o.label)}</label>`)
    .join("");
  const panels = options
    .map((o) => `<div class="sol-panel">${solutionPanel(o, rec)}</div>`)
    .join("");
  return `<details class="problem-section"><summary>rozwiązanie</summary><div class="sol-tabs">${inputs}<div class="sol-tablist">${tabs}</div><div class="sol-panels">${panels}</div></div></details>`;
}

/* ---------- "Zapytaj AI" (forwards to Duck.ai) ---------- */
/* matura.lol is not affiliated with duck.ai; this only opens their chat with
   the question link so the model can read and explain it. An iframe is not
   possible (their framing policy + our CSP), so it is a new-tab link. */
const DUCK_AI_LOGO =
  '<svg class="ask-ai-logo" viewBox="0 0 14 14" aria-hidden="true" focusable="false">' +
  '<path fill="currentColor" d="m 0.9818,7.0182 q 0,-2.6087 1.7047523,-4.31345 Q 4.3913046,1 ' +
  "7.0000002,1 9.6086959,1 11.313448,2.70475 13.0182,4.4095 13.0182,7.0182 q 0,2.20829 " +
  "-1.249747,3.79778 Q 10.518706,12.40546 8.3710821,12.8908 8.2618809,12.68453 " +
  "7.9646109,12.25986 7.667341,11.83519 7.5460063,11.58038 q 0.7765419,0.31547 " +
  "1.0434782,0.31547 0.1941355,0 0.1941355,-0.60667 0,-1.12841 -0.2062689,-1.12841 " +
  "-0.3033367,0 -1.1769464,0.66734 0,-0.16987 -0.1820021,-0.1456 l -0.060667,0 " +
  "Q 6.8422654,9.8453 6.8422654,9.19009 q 0,-0.182 0.0364,-0.364 1.1162791,0.546 " +
  "1.7957533,0.546 0.3761375,0 1.1344793,-0.2184 0.758342,-0.2184 0.758342,-0.4732 " +
  "0,-0.15774 -0.206269,-0.15774 -0.31547,0 -0.9100103,0.0849 -0.59454,0.0849 " +
  "-0.9100101,0.0849 -0.3276037,0 -0.7219414,-0.16987 -0.3943377,-0.16987 " +
  "-0.3943377,-0.46107 0,-0.0607 0.0182,-0.091 0.0182,-0.0303 0.054601,-0.0364 " +
  "0.0364,-0.006 0.072801,0 0.0364,0.006 0.097068,0.0121 0.060667,0.006 0.1092012,0.006 " +
  "0.1092012,0 0.3154701,0.0303 0.206269,0.0303 0.3033367,0.0303 0.3761376,0 " +
  "1.5409505,-0.44287 1.164813,-0.44287 1.164813,-0.68554 0,-0.1456 -0.224469,-0.20627 " +
  "-0.224469,-0.0607 -0.418605,-0.0607 -0.169868,0 -0.5096055,0.091 -0.3397371,0.091 " +
  "-0.7401416,0.2184 -0.4004044,0.1274 -0.5338726,0.1638 0.048534,-0.24267 " +
  "0.048534,-0.38827 0,-0.57027 -0.3033367,-1.32861 Q 8.1162799,4.6155 " +
  "7.7158754,4.2515 7.3882718,3.9603 6.8422657,3.8511 6.5025286,3.41429 " +
  "5.7805873,3.05635 5.0586459,2.69842 4.5005064,2.69842 q -0.1092012,0 " +
  "-0.3336704,0.0425 -0.2244692,0.0425 -0.2851365,0.0546 l -0.2669363,0.37614 " +
  "0.072801,0.0121 q 0.084934,0 0.2608696,-0.0243 0.1759353,-0.0243 0.2608695,-0.0243 " +
  "0.4125379,0 0.9464105,0.16987 -0.3397371,0.16987 -0.5945399,0.23053 -0.024267,0.0121 " +
  "-0.1577351,0.0303 -0.1334681,0.0182 -0.2244691,0.0364 -0.091001,0.0182 " +
  "-0.1698686,0.0728 -0.078867,0.0546 -0.078867,0.13953 0.6794742,-0.0728 " +
  "1.0192113,-0.0728 0.4610718,0 0.7280081,0.0849 -0.9342771,0.1092 " +
  "-1.437816,0.64307 -0.5035389,0.53387 -0.5035389,1.46815 0,0.32761 0.048534,0.60667 " +
  "0.2305359,1.45602 0.8857432,4.34379 0.4004045,1.86855 0.4489383,2.06269 L 5.1314461,13 " +
  "Q 3.1900912,12.39333 2.0859456,10.74924 0.9818,9.10516 0.9818,7.0182 Z M 4.4155715,5.51365 " +
  "q 0,0.0728 0.0364,0.1456 -0.012134,-0.19413 0.2184024,-0.33974 0.2305359,-0.1456 " +
  "0.4368049,-0.1456 0.097068,0 0.2426693,0.0607 -0.1213346,-0.15773 -0.3518705,-0.15773 " +
  "-0.206269,0 -0.3943378,0.11526 -0.1880687,0.11527 -0.1880687,0.32154 z m 0.4004044,0.91001 " +
  "q 0,-0.15773 0.1274015,-0.28514 0.1274014,-0.1274 0.2851365,-0.1274 0.157735,0 " +
  "0.2851365,0.1274 0.1274014,0.12741 0.1274014,0.28514 0,0.15774 -0.1274014,0.28514 " +
  "Q 5.3862489,6.8362 5.2285139,6.8362 5.0707788,6.8362 4.9433774,6.7088 " +
  "4.8159759,6.5814 4.8159759,6.42366 Z M 5.3013147,6.29019 q 0,0.0971 0.1092012,0.0971 " +
  "0.1092012,0 0.1092012,-0.0971 0,-0.1092 -0.1092012,-0.1092 -0.1092012,0 " +
  "-0.1092012,0.1092 z M 7.3397373,5.23458 q 0.097068,-0.15773 0.4489383,-0.15773 " +
  "0.1577351,0 0.4004045,0.12133 -0.1213347,-0.26694 -0.4246714,-0.26694 " +
  "-0.3761375,0 -0.4246714,0.30334 z m 0.2790698,0.94641 q 0,-0.1456 0.1092012,-0.24874 " +
  "0.1092012,-0.10313 0.2426694,-0.10313 0.1456016,0 0.2487361,0.10313 " +
  "0.1031344,0.10314 0.1031344,0.24874 0,0.13347 -0.1031344,0.24267 -0.1031345,0.1092 " +
  "-0.2487361,0.1092 -0.1334682,0 -0.2426694,-0.1092 Q 7.6188071,6.31446 7.6188071,6.18099 " +
  "Z M 8.0434785,6.05966 q 0,0.0971 0.084934,0.0971 0.097068,0 0.097068,-0.0971 " +
  '0,-0.0849 -0.097068,-0.0849 -0.084934,0 -0.084934,0.0849 z"/></svg>';

function duckStamp(date) {
  const d = date || new Date();
  const pad = (n, w) => String(n).padStart(w, "0");
  return `${pad(d.getHours(), 2)}-${pad(d.getMinutes(), 2)}-${pad(d.getSeconds(), 2)}_${pad(d.getMilliseconds(), 3)}`;
}

function askAiUrl(id, when) {
  const prompt =
    "Przeczytaj proszę to i wytłumacz jak rozwiązać " +
    "https://matura.lol/question/" +
    encodeURIComponent(id);
  const params = new URLSearchParams({
    ia: "chat",
    duckai: "1",
    home: "1",
    prompt: "1",
    origin: "funnel_home_website",
    t: "h_",
    we_feature_name: "search-from-homepage",
    we_started_at: duckStamp(when),
    q: prompt,
    model: "gpt-5.6-luna",
    reasoning: "low",
  });
  return "https://duck.ai/chat?" + params.toString();
}

function refreshAskAi(root) {
  (root || document).querySelectorAll(".ask-ai").forEach((a) => {
    const refresh = () => {
      a.href = askAiUrl(a.dataset.qid);
    };
    a.addEventListener("mousedown", refresh);
    a.addEventListener("click", refresh);
  });
}

function askAiButton(id) {
  return (
    `<a class="ask-ai" data-qid="${escapeHtml(id)}" href="${askAiUrl(id)}" target="_blank" rel="noopener"` +
    ` title="Otwórz w Duck.ai. matura.lol nie jest powiązany z duck.ai — link tylko przekierowuje."
      aria-label="Zapytaj AI (Duck.ai) — otwiera się w nowej karcie">` +
    DUCK_AI_LOGO +
    "<span>Zapytaj AI</span></a>"
  );
}

/* "działy: tag tag" as clickable squircles that filter by topic. */
function topicPills(topics) {
  if (!topics) return "";
  const pills = String(topics)
    .split(",")
    .map((t) => t.trim())
    .filter(Boolean)
    .map(
      (t) => `<a class="topic-pill" href="/?topic=${encodeURIComponent(t)}">${escapeHtml(t)}</a>`,
    )
    .join("");
  return pills ? `<div class="hit-topics">działy: ${pills}</div>` : "";
}

function hitCard(rec, tokens) {
  const hasImage = Boolean(rec.image);
  const badges = [];
  if (Number(rec.points) > 0) badges.push(`<span class="badge">${rec.points} pkt</span>`);
  if (rec.ptype)
    badges.push(`<span class="badge">${escapeHtml(rec.ptype_label || rec.ptype)}</span>`);
  if (rec.difficulty_label) {
    badges.push(
      `<span class="badge difficulty-${rec.difficulty}">${escapeHtml(rec.difficulty_label)}</span>`,
    );
  }
  if (rec.solution_method) {
    badges.push(
      `<span class="badge method">${escapeHtml(rec.method_label || rec.solution_method.replace(/_/g, " "))}</span>`,
    );
  }
  if (rec.answer) badges.push(answerBadge(rec));
  badges.push(sourceBadge(rec));
  const snippet = highlight(mdPlain(rec.snippet || ""), tokens);
  const media = hasImage
    ? `<div class="hit-thumb"><img src="${escapeHtml(rec.image)}" alt="" loading="lazy" decoding="async" /></div>`
    : "";
  const key =
    rec.answer || rec.answer_text
      ? `<details class="hit-key-details"><summary>${answerKeyLabel(rec)}</summary>${sourceNotice(rec)}
         ${answerBlock(rec)}
         ${
           rec.answer_text
             ? rec.answer_text_html
               ? `<div class="md hit-key hit-key-scroll">${rec.answer_text_html}</div>`
               : `<p class="hit-key">${highlight(rec.answer_text.slice(0, 700), tokens)}</p>`
             : ""
         }</details>`
      : "";
  const solution = rec.solution
    ? `<details class="hit-key-details"><summary>rozwiązanie</summary>
         <p class="hit-key">${highlight(mdPlain(rec.solution.slice(0, 1400)), tokens)}</p></details>`
    : "";
  const source = rec.page_from
    ? `<a href="/pdf/${encodeURIComponent(rec.paper_id)}#page=${rec.page_from}" target="_blank" rel="noopener">oryginalny arkusz (PDF) →</a>`
    : "";
  const paper = `<a href="/?paper=${encodeURIComponent(rec.paper_id)}">wszystkie zadania z arkusza →</a>`;
  const ctx = contextParams().toString();
  const qs = ctx ? `&${ctx}` : "";
  return `<article class="hit${hasImage ? "" : " noimg"}">
    <div class="hit-body">
      <div class="hit-head">${favicon(rec)}<span class="hit-url">${escapeHtml(breadcrumb(rec))}</span></div>
      <h2 class="hit-title"><a href="/?problem=${encodeURIComponent(rec.id)}${qs}" data-qid="${escapeHtml(rec.id)}">
        ${escapeHtml(rec.subject_label)} — ${isTemat(rec.number) ? "" : "zadanie "}${escapeHtml(rec.number)}</a></h2>
      <p class="hit-snippet">${snippet}</p>
      <div class="hit-badges">${badges.join("")}</div>
      ${topicPills(rec.topics)}
      <div class="hit-actions">${source}${paper}${key}${solution}${askAiButton(rec.id)}</div>
    </div>
    ${media}
  </article>`;
}

function renderPager(total, pages, page) {
  if (pages <= 1) {
    $("#pager").innerHTML = "";
    return;
  }
  const go = (p) => {
    state.page = p;
    performSearch();
    window.scrollTo({ top: 0 });
  };
  /* Deep result sets (hundreds of pages) get a jump-to-page form; prev/next
     alone would mean hundreds of clicks. */
  const jump =
    pages > 10
      ? `<form class="pager-go" aria-label="Przejdź do strony">
         <span>strona</span>
         <input type="number" min="1" max="${pages}" value="${page}" aria-label="Numer strony" />
         <span>z ${pages}</span>
         <button type="submit">idź</button>
       </form>`
      : `<span>strona ${page} z ${pages}</span>`;
  $("#pager").innerHTML = `
    <button id="prev" ${page <= 1 ? "disabled" : ""}>← poprzednia</button>
    ${jump}
    <button id="next" ${page >= pages ? "disabled" : ""}>następna →</button>`;
  $("#prev")?.addEventListener("click", () => go(page - 1));
  $("#next")?.addEventListener("click", () => go(page + 1));
  $("#pager")
    .querySelector(".pager-go")
    ?.addEventListener("submit", (e) => {
      e.preventDefault();
      const input = e.currentTarget.querySelector("input");
      const p = Math.min(
        pages,
        Math.max(1, parseInt(input.value, 10) || 1),
      ); /* empty field lands on page 1 */
      if (p !== page) go(p);
    });
}

let searchSeq = 0;
let searchController = null;

/* Results are effectively static for a given query (the corpus only changes
   on reload), so a small in-memory cache makes Back/forward and filter
   toggling paint with zero requests. */
const searchCache = new Map();
const SEARCH_CACHE_MAX = 10;

/* Leaving the results view must kill any in-flight search, otherwise its
   request keeps the progress bar alive and later writes into a hidden list. */
function cancelSearch() {
  searchSeq += 1;
  if (searchController) {
    searchController.abort();
    searchController = null;
  }
  setLoadingBar(false);
  const list = $("#list");
  if (list) {
    list.classList.remove("stale");
    list.removeAttribute("aria-busy");
    list.inert = false;
  }
}

function skeletonHTML(n) {
  let out = "";
  for (let i = 0; i < n; i += 1) {
    out +=
      '<div class="skeleton" aria-hidden="true">' +
      '<div class="skeleton-bars"><span></span><span></span><span></span></div>' +
      '<div class="skeleton-thumb"></div></div>';
  }
  return out;
}

/* Cached / local API searches resolve in a few dozen milliseconds, which
   would hide the bar before its grow-out and retract are ever seen. Keep it
   on screen for a full cycle so it always grows out and fully retracts to
   zero, regardless of how fast the query is. */
const LOADBAR_MIN_MS = 2600;
let loadbarShownAt = 0;
let loadbarHideTimer = null;

const IS_LOADING_MIN_MS = 650; /* keep the magnifier→sparkle morph visible */
let loadingShownAt = 0;
let isLoadingOn = false;
let loadingOffTimer = null;

function setSearchLoading(on) {
  /* Pulsate every search input (home + topbar) while a query is in flight.
     The local API answers in milliseconds, so hold the state briefly or the
     morph would flash too fast to see. */
  const boxes = document.querySelectorAll(".searchbox");
  if (on) {
    if (loadingOffTimer !== null) {
      clearTimeout(loadingOffTimer);
      loadingOffTimer = null;
    }
    isLoadingOn = true;
    loadingShownAt = performance.now();
    boxes.forEach((box) => box.classList.add("is-loading"));
    return;
  }
  if (!isLoadingOn) {
    /* A second "off" (renderResults + the finally) must not cancel the hold. */
    if (loadingOffTimer === null) {
      boxes.forEach((box) => box.classList.remove("is-loading"));
    }
    return;
  }
  isLoadingOn = false;
  const wait = Math.max(0, IS_LOADING_MIN_MS - (performance.now() - loadingShownAt));
  const finish = () => {
    loadingOffTimer = null;
    document.querySelectorAll(".searchbox").forEach((box) => box.classList.remove("is-loading"));
  };
  if (wait === 0) finish();
  else loadingOffTimer = setTimeout(finish, wait);
}

function setLoadingBar(on) {
  setSearchLoading(on);
  const bar = $("#loadbar");
  if (!bar) return;
  if (loadbarHideTimer !== null) {
    clearTimeout(loadbarHideTimer);
    loadbarHideTimer = null;
  }
  if (on) {
    loadbarShownAt = performance.now();
    /* Toggle display so the ::after animation restarts from scaleX(0) even
       when a previous search left the bar on screen. */
    bar.hidden = true;
    void bar.offsetWidth;
    bar.hidden = false;
  } else {
    const elapsed = performance.now() - loadbarShownAt;
    loadbarHideTimer = setTimeout(
      () => {
        loadbarHideTimer = null;
        bar.hidden = true;
      },
      Math.max(0, LOADBAR_MIN_MS - elapsed),
    );
  }
}

/* Whole-paper downloads ("elm 02 egzamin"): a horizontal carousel of bento
   boxes above the results. Colours are drawn at random from a pool so the
   cards are easy to tell apart (and not always the same first colour). */
const PDF_COLORS = [
  "#ef6f6c",
  "#f2a65a",
  "#6cc5a3",
  "#6a9bd8",
  "#b58bd8",
  "#e6c15a",
  "#7fd18a",
  "#e58fb1",
  "#8fd0e0",
  "#c9a66b",
];
/* Drag-to-scroll with snap — the carousel behaves like a physical deck. */
function enableDragScroll(el) {
  if (!el || el.dataset.drag === "1") return;
  el.dataset.drag = "1";
  let down = false;
  let moved = false;
  let startX = 0;
  let startLeft = 0;
  const move = (e) => {
    if (!down) return;
    const dx = e.clientX - startX;
    if (Math.abs(dx) > 4) moved = true;
    el.scrollLeft = startLeft - dx;
  };
  const end = () => {
    if (!down) return;
    down = false;
    el.classList.remove("dragging");
    document.removeEventListener("pointermove", move);
    document.removeEventListener("pointerup", end);
    document.removeEventListener("pointercancel", end);
    const card = el.querySelector(".pdf-card");
    if (!card) return;
    const step = card.getBoundingClientRect().width + 12;
    el.scrollTo({ left: Math.round(el.scrollLeft / step) * step, behavior: "smooth" });
  };
  el.addEventListener("pointerdown", (e) => {
    /* Touch already scrolls natively (scroll-snap + momentum); running the
       JS drag on top double-moves and kills the fling, so it is mouse-only. */
    if (e.pointerType !== "mouse" || e.button !== 0) return;
    down = true;
    moved = false;
    startX = e.clientX;
    startLeft = el.scrollLeft;
    el.classList.add("dragging");
    /* No pointer capture: in Firefox capture retargets the click that follows
       a press to the carousel, so a plain click on a card would never reach
       its <a> and the PDF wouldn't open. Listen on document instead, which
       keeps the drag alive outside the element the same way capture did. */
    document.addEventListener("pointermove", move);
    document.addEventListener("pointerup", end);
    document.addEventListener("pointercancel", end);
  });
  // Swallow the click that ends a drag so it doesn't open a PDF.
  el.addEventListener(
    "click",
    (e) => {
      if (moved) {
        e.preventDefault();
        e.stopPropagation();
        moved = false;
      }
    },
    true,
  );
}

function renderPdfCarousel(items) {
  const host = $("#pdf-carousel");
  if (!host) return;
  // The label lives in the wrapper; hide the whole block, not just the deck.
  const block = host.closest(".carousel-block") || host;
  if (!items || !items.length) {
    block.hidden = true;
    host.innerHTML = "";
    return;
  }
  const pool = PDF_COLORS.slice();
  for (let i = pool.length - 1; i > 0; i -= 1) {
    const j = Math.floor(Math.random() * (i + 1));
    [pool[i], pool[j]] = [pool[j], pool[i]];
  }
  host.innerHTML = items
    .map((item, i) => {
      const color = pool[i % pool.length];
      const file = item.file ? `<span class="pdf-card-file">${escapeHtml(item.file)}</span>` : "";
      return (
        `<a class="pdf-card" href="${escapeHtml(item.url)}" target="_blank" rel="noopener"` +
        ` style="--c: ${color}" title="Pobierz cały arkusz (PDF)${item.file ? " — " + escapeHtml(item.file) : ""}">` +
        '<span class="pdf-card-emoji" aria-hidden="true">📄</span>' +
        `<span class="pdf-card-label">${escapeHtml(item.label)}</span>` +
        file +
        '<span class="pdf-card-dl">PDF ↓</span></a>'
      );
    })
    .join("");
  block.hidden = false;
  enableDragScroll(host);
}

function renderCarousels(data) {
  renderPdfCarousel(data.related_pdfs || []);
}

let chromeBuilt = false;

/* The "narzędzia" filter row slides open/closed from a squircle button. */
function setToolsOpen(open) {
  const tools = $("#tools");
  const toggle = $("#tools-toggle");
  if (!tools) return;
  tools.classList.toggle("open", open);
  if (toggle) toggle.setAttribute("aria-expanded", open ? "true" : "false");
}

/* Tabs/filters build ~840 <option> nodes; build them once, on first need.
   Marked done only after the selects exist so a transient /api/facets failure
   can retry instead of leaving the filter UI missing for the session. */
function ensureChrome() {
  if (chromeBuilt) return;
  renderTabs();
  scrollActiveTab();
  renderFilters()
    .then(() => {
      chromeBuilt = Boolean($("#filters") && $("#filters").querySelector("select"));
      /* The tools row is collapsed by default; reveal it when a filter is active
       (e.g. landed via a dział squircle) so the current state isn't hidden. */
      if (hasFilterContext()) setToolsOpen(true);
    })
    .catch(() => {});
}

/* Shared "nothing matched" state: blinking eyes + a plain explanation. */
function emptyStateHTML() {
  return (
    '<div class="empty empty-strong">' +
    '<div class="empty-eyes" aria-hidden="true"></div>' +
    (state.q
      ? `Nie znaleziono żadnych zadań pasujących do „${escapeHtml(state.q)}”.`
      : "Nie znaleziono żadnych zadań dla tych filtrów.") +
    "<span>Spróbuj innych słów, usuń filtry albo sprawdź pisownię.</span></div>"
  );
}

function renderResults(data, { focus } = {}) {
  const list = $("#list");
  // One owner for the loading chrome: renderResults only runs for the current
  // search, so a cached re-query can't leave the bar animating forever.
  setLoadingBar(false);
  list.classList.remove("stale");
  list.removeAttribute("aria-busy");
  list.inert = false;
  // Crossfade the swap instead of replaying the 20-card entrance animation.
  const hadHits = Boolean(list.querySelector(".hit"));
  list.classList.toggle("swap", hadHits);
  if (data.total > 0 && state.page > data.pages) {
    // A deep link past the last page: clamp and refetch instead of showing
    // a false "no results".
    state.page = data.pages;
    syncUrl();
    return performSearch({ focus });
  }
  const tokens = queryTokens(state.q);
  if (!data.results.length) {
    const msg = state.q ? `Brak wyników dla „${state.q}”.` : "Brak zadań.";
    $("#meta").textContent = msg;
    $("#list").innerHTML = emptyStateHTML();
    $("#pager").innerHTML = "";
    /* Still offer the papers themselves when only the downloads matched. */
    renderCarousels(data);
    renderRecap(data);
    if (focus) focusHeading("#results-heading");
    return;
  }
  const suffix = state.q ? ` dla „${state.q}”` : "";
  const fixed = data.corrected ? Object.values(data.corrected) : [];
  const note = fixed.length
    ? ` · poprawiono: ${fixed.map(escapeHtml).join(", ")}`
    : data.relaxed
      ? " · wyniki rozszerzone"
      : data.fuzzy
        ? " · wyniki podobne"
        : "";
  const highlightTokens = fixed.length ? [...new Set([...tokens, ...fixed])] : tokens;
  $("#meta").textContent = `${data.total.toLocaleString("pl")} zadań${suffix}${note}`;
  if (state.q) rememberQuery(state.q);
  /* Rebuilding the list collapses the user's open answer/solution
     disclosures; carry them over by question id and disclosure index. */
  const openState = [...list.querySelectorAll(".hit")]
    .map((card) => {
      const qid = card.querySelector(".hit-title a")?.dataset.qid;
      if (!qid) return null;
      const idx = [...card.querySelectorAll(".hit-key-details")]
        .map((d, i) => (d.open ? i : -1))
        .filter((i) => i >= 0);
      return idx.length ? { qid, idx } : null;
    })
    .filter(Boolean);
  $("#list").innerHTML = data.results.map((r) => hitCard(r, highlightTokens)).join("");
  for (const { qid, idx } of openState) {
    const card = [...$("#list").querySelectorAll(".hit")].find(
      (c) => c.querySelector(".hit-title a")?.dataset.qid === qid,
    );
    if (!card) continue;
    card.querySelectorAll(".hit-key-details").forEach((d, i) => {
      if (idx.includes(i)) d.open = true;
    });
  }
  $("#list")
    .querySelectorAll(".hit")
    .forEach((el, i) => {
      el.style.setProperty("--i", String(Math.min(i, 12)));
    });
  $("#list")
    .querySelectorAll("img")
    .forEach((img) => {
      img.addEventListener("error", () => {
        img.closest(".hit")?.classList.add("noimg");
        img.closest(".hit-thumb")?.remove();
      });
    });
  refreshAskAi($("#list"));
  renderPager(data.total, data.pages, data.page);
  renderCarousels(data);
  renderRecap(data);
  if (focus) focusHeading("#results-heading");
}

/* ---------------- recap sidebar (desktop only) ----------------
   A bento box that answers "what am I looking at?": how many results, which
   działy dominate (animated donut + bars) and which paper matches the most. */
const RECAP_BLOCKS = [
  [
    "Geometria",
    /planimetr|stereometr|geometrycz|analityczn|brył|bryl|figur|wielokąt|wielokat|kąt|kat|okręg|okreg|trójkąt|trojkat|przekształc|przeksztalc|wektor|pole/,
  ],
  ["Trygonometria", /trygonometr|sinus|cosinus|tangens/],
  ["Ciągi", /ciąg|ciag/],
  ["Funkcje", /funkcj|wykres|kwadratow|liniow|wykładnicz|wykladnicz|logarytm|wielomian/],
  ["Analiza", /granic|pochodn|optymalizac|ekstrem/],
  [
    "Algebra",
    /algebra|rownania|równania|nierown|nierówn|uklad|układ|parametr|bezwzgl|bezwgledn|liczb|naturaln|wymiern|dział|dzial|potęg|poteg|ułamk|ulamk|procent|pierwias/,
  ],
  [
    "Statystyka i prawdopodobieństwo",
    /statystyk|prawdopodob|kombinatory|średni|sredni|median|dominant|wariancj|odchylen|częstoś|czestos/,
  ],
];
const RECAP_PALETTE = [
  "#de5833",
  "#3b82f6",
  "#2e8b57",
  "#8e44ad",
  "#d68910",
  "#0e7490",
  "#c2410c",
  "#64748b",
];
/* How many topic bars are visible by default; hovering a smaller slice swaps
   it in for the last one. */
const RECAP_BAR_LIMIT = 4;

function recapBlockOf(topic) {
  const text = String(topic || "").toLowerCase();
  for (const [name, pattern] of RECAP_BLOCKS) {
    if (pattern.test(text)) return name;
  }
  return null;
}

function recapAggregate(counts, mathOnly = true) {
  const by = new Map();
  let matched = false;
  for (const item of counts) {
    // The blocks are a matematyka taxonomy (e.g. its Algebra rule matches the
    // word "układ", so "układ krążenia" would otherwise land in Algebra). Only
    // fold topics into them when every hit is a maths task.
    const block = mathOnly ? recapBlockOf(item.id) : null;
    if (block) matched = true;
    const key = block || item.label || item.id;
    const cur = by.get(key) || { label: key, count: 0, top: 0, id: item.id };
    cur.count += item.count;
    if (item.count > cur.top) {
      cur.top = item.count;
      cur.id = item.id;
    }
    by.set(key, cur);
  }
  const out = [...by.values()].sort((a, b) => b.count - a.count);
  return matched ? out : counts.map((c) => ({ label: c.label || c.id, count: c.count, id: c.id }));
}

function renderRecapDonut(blocks, total) {
  const el = $("#recap-donut");
  if (!el) return;
  if (!blocks.length) {
    el.innerHTML = "";
    return;
  }
  const top = blocks.slice(0, 6);
  const shown = top.reduce((sum, b) => sum + b.count, 0);
  const rest = Math.max(0, (total || shown) - shown);
  const parts = top.map((b, i) => ({
    id: b.id,
    label: b.label,
    count: b.count,
    color: RECAP_PALETTE[i % RECAP_PALETTE.length],
  }));
  if (rest > 0) parts.push({ id: "", label: "inne", count: rest, color: "var(--line)" });
  const sum = parts.reduce((s, p) => s + p.count, 0) || 1;
  const r = 52;
  const C = 2 * Math.PI * r;
  let offset = 0;
  const segs = parts
    .map((p) => {
      const frac = p.count / sum;
      const len = frac * C;
      const circle =
        `<circle cx="70" cy="70" r="${r}" fill="none" stroke="${p.color}"` +
        ` stroke-width="18" stroke-dasharray="0 ${C.toFixed(2)}"` +
        ` stroke-dashoffset="${(-offset * C).toFixed(2)}" transform="rotate(-90 70 70)"` +
        ` data-len="${len.toFixed(2)}" data-circ="${C.toFixed(2)}"` +
        ` data-block="${escapeHtml(p.label)}" class="recap-seg">` +
        `<title>${escapeHtml(p.label)} — ${p.count.toLocaleString("pl")}` +
        (p.id ? " (kliknij, aby wyszukać)" : "") +
        "</title></circle>";
      offset += frac;
      return p.id
        ? `<a href="${escapeHtml(recapUrl(p.id))}" class="recap-seg-link">${circle}</a>`
        : circle;
    })
    .join("");
  el.innerHTML =
    `<svg viewBox="0 0 140 140">${segs}</svg>` +
    `<div class="recap-donut-center"><b>${shown.toLocaleString("pl")}</b><span>zadań</span></div>`;
  /* Segments draw in one after another, not all at once. */
  requestAnimationFrame(() => {
    el.querySelectorAll("circle").forEach((c, i) => {
      c.style.transitionDelay = i * 0.09 + "s";
      c.style.strokeDasharray = `${c.dataset.len} ${c.dataset.circ}`;
    });
  });
  /* Segment navigation happens through the .recap-seg-link anchors; the
     bare "inne" circle is deliberately inert (its label has no topic). */
}

function renderRecapBars(blocks) {
  const el = $("#recap-bars");
  if (!el) return;
  const max = blocks.reduce((m, b) => Math.max(m, b.count), 1);
  el.innerHTML = blocks
    .map((b, i) => {
      const inner =
        `<span class="recap-bar-label">${escapeHtml(b.label)}</span>` +
        `<span class="recap-bar-val">${b.count.toLocaleString("pl")}</span>` +
        `<span class="recap-bar-track"><span class="recap-bar-fill" data-w="${(
          (b.count / max) *
          100
        ).toFixed(1)}"></span></span>`;
      const hidden = i >= RECAP_BAR_LIMIT ? " hidden" : "";
      const style = ` style="--i:${i}"`;
      return b.id
        ? `<a class="recap-bar" href="${escapeHtml(recapUrl(b.id))}"${hidden}${style}` +
            ` data-block="${escapeHtml(b.label)}" title="Szukaj: ${escapeHtml(b.label)}">${inner}</a>`
        : `<div class="recap-bar"${hidden}${style} data-block="${escapeHtml(b.label)}">${inner}</div>`;
    })
    .join("");
  /* Bars fill in gradually, one after another, instead of all at once. */
  requestAnimationFrame(() => {
    el.querySelectorAll(".recap-bar-fill").forEach((f, i) => {
      f.style.transitionDelay = i * 0.09 + "s";
      f.style.width = f.dataset.w + "%";
    });
  });
}

/* Difficulty breakdown: one vertical column per Jev level (łatwe → trudne),
   coloured from the donut palette, rising like the donut's segments do. */
const RECAP_DIFF_SHORT = {
  "bardzo łatwe": "b.łatwe",
  łatwe: "łatwe",
  średnie: "średnie",
  trudne: "trudne",
  "bardzo trudne": "b.trudne",
};
function renderRecapDifficulty(counts) {
  const el = $("#recap-difficulty");
  if (!el) return;
  const levels = (counts || [])
    .filter((b) => b.id !== "" && b.id !== null && b.count > 0)
    .sort((a, b) => Number(a.id) - Number(b.id));
  if (!levels.length) {
    el.hidden = true;
    return;
  }
  el.hidden = false;
  const max = levels.reduce((m, b) => Math.max(m, b.count), 1);
  const BAR_MAX = 46; /* px above the label row; chart height is fixed in CSS */
  const diffUrl = (id) => {
    const p = contextParams();
    p.set("difficulty", id);
    return p.toString() ? `/?${p}` : "/";
  };
  el.innerHTML =
    '<div class="recap-difficulty-title">Poziom trudności</div>' +
    '<div class="recap-diff-chart">' +
    levels
      .map((b, i) => {
        const h = Math.max(4, Math.round((b.count / max) * BAR_MAX));
        const color = RECAP_PALETTE[i % RECAP_PALETTE.length];
        const label = RECAP_DIFF_SHORT[b.label] || b.label;
        return (
          `<a class="recap-diff-col" href="${escapeHtml(diffUrl(b.id))}" style="--c:${color}"` +
          ` title="${escapeHtml(b.label)} — ${b.count.toLocaleString("pl")} zadań (kliknij, aby filtrować)">` +
          `<span class="recap-diff-val">${b.count.toLocaleString("pl")}</span>` +
          `<span class="recap-diff-bar" data-h="${h}"></span>` +
          `<span class="recap-diff-label">${escapeHtml(label)}</span>` +
          "</a>"
        );
      })
      .join("") +
    "</div>";
  requestAnimationFrame(() => {
    el.querySelectorAll(".recap-diff-bar").forEach((bar, i) => {
      bar.style.transitionDelay = i * 0.09 + "s";
      bar.style.height = bar.dataset.h + "px";
    });
  });
}

/* Hovering a donut colour lights its row in the list. If that category is
   smaller than the visible ones, it slides up in place of the last row. */
function wireRecapHover() {
  const segs = [...document.querySelectorAll("#recap-donut .recap-seg[data-block]")];
  const rows = [...document.querySelectorAll("#recap-bars .recap-bar[data-block]")];

  function restore() {
    rows.forEach((row, i) => {
      row.hidden = i >= RECAP_BAR_LIMIT;
      row.classList.remove("lit", "slide-up");
    });
  }

  function show(block) {
    const target = rows.find((row) => row.dataset.block === block);
    if (!target) return;
    rows.forEach((row) => row.classList.remove("lit"));
    if (rows.indexOf(target) < RECAP_BAR_LIMIT) {
      target.classList.add("lit");
      return;
    }
    const last = rows[RECAP_BAR_LIMIT - 1];
    if (last) {
      last.hidden = true;
      last.classList.remove("lit");
    }
    target.hidden = false;
    target.classList.remove("slide-up");
    void target.offsetWidth; // restart the slide
    target.classList.add("slide-up", "lit");
  }

  segs.forEach((seg) => {
    seg.addEventListener("mouseenter", () => show(seg.dataset.block));
    seg.addEventListener("mouseleave", restore);
  });
  rows.forEach((row) => {
    row.addEventListener("mouseenter", () =>
      segs.forEach((seg) => seg.classList.toggle("lit", seg.dataset.block === row.dataset.block)),
    );
    row.addEventListener("mouseleave", () => segs.forEach((seg) => seg.classList.remove("lit")));
  });
}

/* Deep link to the search filtered to one dział (real href, so it can be
   opened in a new tab or shared). */
function recapUrl(topic) {
  const params = contextParams();
  if (topic) params.set("topic", topic);
  const qs = params.toString();
  return qs ? `/?${qs}` : "/";
}

function renderRecap(data) {
  const el = $("#recap");
  if (!el) return;
  if (!data.results || !data.results.length || panelOff("recap")) {
    el.hidden = true;
    return;
  }
  el.hidden = false;

  const byPaper = new Map();
  for (const rec of data.results) {
    const cur = byPaper.get(rec.paper_id) || { count: 0, rec };
    cur.count += 1;
    byPaper.set(rec.paper_id, cur);
  }
  const topPaper = [...byPaper.values()].sort((a, b) => b.count - a.count)[0];

  const kpis = $("#recap-kpis");
  kpis.innerHTML =
    `<div class="recap-kpi"><b>${(data.total || 0).toLocaleString("pl")}</b>` +
    `<span>wyników</span></div>` +
    `<div class="recap-kpi"><b>${byPaper.size}</b><span>arkuszy</span></div>`;

  const paperEl = $("#recap-paper");
  if (topPaper) {
    const rec = topPaper.rec;
    paperEl.innerHTML =
      '<div class="recap-paper-title">Najbliższy arkusz</div>' +
      `<a href="/?paper=${encodeURIComponent(rec.paper_id)}">${escapeHtml(breadcrumb(rec))}</a>` +
      `<small>${topPaper.count} pasujących zadań</small>`;
  } else {
    paperEl.innerHTML = "";
  }

  const params = contextParams();
  params.set("count", "topic");
  params.set("limit", "1");
  const subjects = new Set(data.results.map((rec) => rec.subject));
  const mathOnly = subjects.size === 1 && subjects.has("matematyka");
  /* Guard against a stale query's counts landing after the next search
     already rendered its own recap (same pattern as performSearch's seq). */
  const seq = searchSeq;
  fetch(`/api/search?${params}`)
    .then((r) => r.json())
    .then((counts) => {
      if (seq !== searchSeq || state.problem || state.paper) return; // superseded
      const blocks = recapAggregate(counts.counts || [], mathOnly);
      renderRecapDonut(blocks, counts.total || 0);
      renderRecapBars(blocks);
      wireRecapHover();
      if (mathOnly && blocks[0]) {
        kpis.insertAdjacentHTML(
          "beforeend",
          '<div class="recap-kpi wide"><b>' +
            escapeHtml(blocks[0].label) +
            "</b><span>najczęstszy dział</span></div>",
        );
      }
    })
    .catch(() => {
      /* the recap is optional chrome */
    });
  const diffParams = contextParams();
  diffParams.set("count", "difficulty");
  diffParams.set("limit", "1");
  fetch(`/api/search?${diffParams}`)
    .then((r) => r.json())
    .then((resp) => {
      if (seq !== searchSeq || state.problem || state.paper) return; // superseded
      renderRecapDifficulty(resp.counts || []);
    })
    .catch(() => {
      /* the recap is optional chrome */
    });
}

async function performSearch({ focus = true } = {}) {
  /* SearXNG-style `!!` (feeling lucky): jump straight to the first result. */
  if (/(^|\s)!!(\s|$)/.test(state.q)) {
    location.assign("/lucky?q=" + encodeURIComponent(state.q));
    return;
  }
  const seq = ++searchSeq;
  if (searchController) searchController.abort();
  searchController = new AbortController();
  state.problem = "";
  state.paper = "";
  syncUrl();
  setTitle(
    state.q
      ? `„${state.q}” — wyszukiwarka zadań · ${SITE_NAME}`
      : `Wszystkie zadania · ${SITE_NAME}`,
  );
  $("#problem").classList.add("hidden");
  $("#home").classList.add("hidden");
  $("#discover")?.classList.add("hidden");
  $("#topbar").classList.remove("hidden");
  $("#results").classList.remove("hidden");
  /* Back from a problem must land at the top of the list, not mid-list
     where the problem view had scrolled. */
  window.scrollTo({ top: 0 });
  /* The phone suggest panel is fixed below the sticky bar; keep its offset
     in sync with the bar's real height. */
  document.documentElement.style.setProperty("--topbar-h", `${$("#topbar").offsetHeight}px`);
  scrollActiveTab();
  /* The tabs were built while hidden (0-width), so their overflow edge-fade
     can only be measured now that the row is on screen. */
  updateTabsOverflow();
  $("#q-top").value = state.q;

  /* Show the progress bar before anything else, so even a cache hit or an
     instantly-served query still gets its full grow/retract animation. */
  setLoadingBar(true);

  const cacheKey = buildQuery().toString();
  const listEl = $("#list");
  const cached = searchCache.get(cacheKey);
  if (cached) {
    searchCache.delete(cacheKey); /* LRU touch */
    searchCache.set(cacheKey, cached);
    renderResults(cached, { focus });
    setLoadingBar(false);
    return;
  }

  /* Stale-while-revalidate: keep the previous results on screen (dimmed and
     inert) so the page never collapses to a spinner; the first load gets
     skeleton placeholders that already reserve the final layout. */
  if (listEl.querySelector(".hit")) {
    listEl.classList.add("stale");
    listEl.inert = true;
  } else {
    listEl.innerHTML = skeletonHTML(5);
    /* Only when we actually replace the list do we drop the old meta/pager,
       so stale hits keep a consistent header instead of jumping. */
    $("#meta").textContent = "";
    $("#pager").innerHTML = "";
  }
  listEl.setAttribute("aria-busy", "true");
  try {
    const data = await api(`/api/search?${cacheKey}`, {
      signal: searchController.signal,
      timeoutMs: 12000,
    });
    if (seq !== searchSeq) return; // a newer search superseded this one
    searchCache.set(cacheKey, data);
    if (searchCache.size > SEARCH_CACHE_MAX) {
      searchCache.delete(searchCache.keys().next().value);
    }
    renderResults(data, { focus });
  } catch (err) {
    if (seq !== searchSeq) return;
    listEl.classList.remove("stale");
    listEl.removeAttribute("aria-busy");
    listEl.inert = false;
    $("#meta").textContent = "";
    /* A timeout reads as "no results" to the user: show the same calm state
       rather than a technical message. */
    if (err.name === "AbortError") {
      $("#list").innerHTML = emptyStateHTML();
    } else {
      $("#list").innerHTML =
        `<div class="empty">Błąd wyszukiwania: ${escapeHtml(err.message)}</div>`;
    }
  } finally {
    if (seq === searchSeq) setLoadingBar(false);
  }
}

/* ---------- wiring ---------- */
function submitFrom(inputId) {
  return (event) => {
    event.preventDefault();
    state.q = $(inputId).value.trim();
    state.page = 1;
    if (!state.q) {
      showHome();
      return;
    }
    performSearch();
  };
}

function showHome() {
  cancelSearch();
  state.q = "";
  state.problem = "";
  state.paper = "";
  state.page = 1;
  for (const key of Object.keys(state.filters)) state.filters[key] = "all";
  ensureChrome();
  setTitle(DEFAULT_TITLE);
  history.replaceState(null, "", location.pathname);
  $("#results").classList.add("hidden");
  $("#problem").classList.add("hidden");
  $("#topbar").classList.add("hidden");
  $("#home").classList.remove("hidden");
  $("#q-home").value = "";
  /* Only desktop gets programmatic focus on view switches: on touch it would
     pop the keyboard over the hero without any user intent. */
  if (matchMedia("(pointer: fine)").matches) $("#q-home").focus();
  initLogoFlip();
}

function applyThemeButton() {
  const dark = document.documentElement.dataset.theme === "dark";
  document.querySelectorAll(".themebtn").forEach((btn) => {
    const glyph = btn.querySelector(".theme-glyph") || btn;
    glyph.textContent = dark ? "🌙" : "🌞";
    btn.setAttribute("aria-pressed", String(dark));
    btn.setAttribute("aria-label", dark ? "Włącz tryb jasny" : "Włącz tryb ciemny");
  });
  // Dark is the default; a manual choice also drives the browser chrome
  // (address bar).
  document.querySelectorAll('meta[name="theme-color"]').forEach((m) => m.remove());
  const meta = document.createElement("meta");
  meta.name = "theme-color";
  meta.content = dark ? "#14161a" : "#ffffff";
  document.head.appendChild(meta);
}

function reduceMotion() {
  return !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
}

/* ---------- low-power mode ----------
   The site always runs in the lean profile: no full-screen backdrop blur and
   no always-on animations. The class stays on <html> so the CSS can neutralise
   the heavy effects, and window.maturaLowFx remains for anything that wants to
   check it. */
function applyLowFx() {
  document.documentElement.classList.add("lowfx");
}
function initLowFx() {
  applyLowFx();
  window.maturaLowFx = { current: () => true };
}

/* Burst of the new theme's emoji from the button (like the bento particles). */
function themeBurst(emoji) {
  const btn = $("#theme-toggle");
  if (!btn || reduceMotion()) return;
  const rect = btn.getBoundingClientRect();
  const cx = rect.left + rect.width / 2;
  const cy = rect.top + rect.height / 2;
  for (let i = 0; i < 8; i += 1) {
    const s = document.createElement("span");
    s.className = "theme-particle";
    s.textContent = emoji;
    s.style.left = `${cx}px`;
    s.style.top = `${cy}px`;
    s.style.fontSize = `${12 + Math.round(Math.random() * 8)}px`;
    s.style.setProperty("--dx", `${((Math.random() * 2 - 1) * 24) | 0}px`);
    s.style.setProperty("--fall", `${90 + Math.round(Math.random() * 70)}px`);
    s.style.animationDelay = `${(Math.random() * 0.08).toFixed(2)}s`;
    document.body.appendChild(s);
    setTimeout(() => s.remove(), 900);
  }
}

/* Hover the logo to flip it to "Dni do matury" (matura starts 3 May). */
function daysToMatura() {
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  let target = new Date(now.getFullYear(), 4, 3); // 3 May
  if (today > target) target = new Date(now.getFullYear() + 1, 4, 3);
  return Math.round((target - today) / 86400000);
}

function initLogoFlip() {
  const flip = $("#logo-flip");
  if (!flip) return;
  const back = $("#logo-days");
  const days = daysToMatura();
  if (back) {
    if (days <= 0) {
      back.textContent = "Dziś matura! 🔥";
    } else {
      // Only the units digit gets the accent, like ".lol" in the front face.
      const digits = String(days);
      const rest = digits.slice(0, -1);
      const unit = digits.slice(-1);
      back.innerHTML =
        '<span class="days-line">Do matury: ' +
        (rest ? `<span class="days-rest">${rest}</span>` : "") +
        `<span class="days-num">${unit}</span> dni</span>`;
    }
  }
  // 3D-flip the logo to the back face once per visit, then flip back.
  try {
    if (sessionStorage.getItem("matura-lol-flipped") === "1") return;
  } catch {
    /* storage unavailable */
  }
  setTimeout(() => {
    flip.classList.add("flipped");
    try {
      sessionStorage.setItem("matura-lol-flipped", "1");
    } catch {
      /* storage unavailable */
    }
    setTimeout(() => flip.classList.remove("flipped"), 1000);
  }, 2000);
}

function initTheme() {
  // theme.js already applied the saved theme before first paint; only fall
  // back here if it is somehow missing.
  if (!document.documentElement.dataset.theme) {
    document.documentElement.dataset.theme = "dark";
  }
  applyThemeButton();
  document.querySelectorAll(".themebtn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      document.documentElement.dataset.theme = next;
      try {
        localStorage.setItem("matura-lol-theme", next);
      } catch {
        /* storage unavailable */
      }
      applyThemeButton();
      document.querySelectorAll(".themebtn").forEach((b) => {
        if (!reduceMotion()) {
          b.classList.remove("spin");
          void b.offsetWidth;
          b.classList.add("spin");
        }
      });
      themeBurst(next === "light" ? "🌞" : "🌙");
    });
  });
}

/* 3-dot menu: toggle a dropdown, close on outside click / Escape. */
function wireMenus() {
  document.querySelectorAll(".menu").forEach((menu) => {
    const btn = menu.querySelector(".menu-btn");
    const list = menu.querySelector(".menu-list");
    if (!btn || !list) return;
    const DUR = 280; // one dot wave; the list slides over the same span
    const set = (open) => {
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
        menu.classList.add("open"); // dots wave first
        // The dropdown only drops in once the dot wave has finished.
        menu._openTimer = setTimeout(() => {
          list.hidden = false;
          list.classList.remove("reveal");
          void list.offsetWidth; // restart the slide
          list.classList.add("reveal");
          menu._revealTimer = setTimeout(() => list.classList.remove("reveal"), DUR);
          /* APG menu pattern: keyboard focus moves into the list on open. */
          list.querySelector('a[role="menuitem"]')?.focus();
        }, DUR);
      } else if (wasOpen) {
        menu.classList.remove("open");
        void menu.offsetWidth; // commit the removal so the reverse wave restarts
        menu.classList.add("closing"); // 1) dots replay in reverse
        list.classList.remove("reveal");
        menu._closeTimer = setTimeout(() => {
          void list.offsetWidth;
          list.classList.add("rise"); // 2) then the menu slides up
          menu._hideTimer = setTimeout(() => {
            list.hidden = true;
            list.classList.remove("rise");
            menu.classList.remove("closing");
          }, DUR);
        }, DUR);
        /* Dismissed via Escape/outside click: focus returns to the button. */
        btn.focus();
      }
    };
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      set(list.hidden);
    });
    document.addEventListener("click", (e) => {
      if (!menu.contains(e.target)) set(false);
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && menu.classList.contains("open")) {
        /* Stopping the event here also stops init's Escape→home handler, so
           dismissing an open menu can't throw away the current results. */
        set(false);
        e.stopImmediatePropagation();
      }
    });
    /* Arrow/Home/End navigation inside the list (APG menu pattern). */
    list.addEventListener("keydown", (e) => {
      const items = [...list.querySelectorAll('a[role="menuitem"]')];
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

function initBento() {
  const bento = $("#home-bento");
  if (!bento) return;
  if (panelOff("stats")) {
    bento.hidden = true;
    return;
  }
  $("#home-bento-close")?.addEventListener("click", () => askPanelDisable("stats"));
  const card = bento.querySelector(".bento-ticker-card");

  /* Phones: the panel is a left-edge drawer opened by an arrow tab. */
  const mobileMQ = window.matchMedia("(max-width: 720px), (hover: none) and (max-height: 600px)");
  const toggle = document.createElement("button");
  toggle.type = "button";
  toggle.className = "home-bento-toggle";
  toggle.id = "home-bento-toggle";
  toggle.setAttribute("aria-controls", "home-bento");
  toggle.setAttribute("aria-expanded", "false");
  toggle.setAttribute("aria-label", "Pokaż statystyki ruchu");
  toggle.title = "Statystyki ruchu";
  toggle.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 6l6 6-6 6"/></svg>';
  bento.appendChild(toggle);
  const setStatsOpen = (open) => {
    bento.classList.toggle("open", open);
    toggle.setAttribute("aria-expanded", open ? "true" : "false");
    toggle.setAttribute("aria-label", open ? "Ukryj statystyki ruchu" : "Pokaż statystyki ruchu");
    /* Keep the slid-away card out of the tab order on phones. */
    if (card) {
      if (mobileMQ.matches && !open) card.setAttribute("inert", "");
      else card.removeAttribute("inert");
    }
  };
  toggle.addEventListener("click", () => setStatsOpen(!bento.classList.contains("open")));
  const onViewport = () => setStatsOpen(bento.classList.contains("open") && mobileMQ.matches);
  if (mobileMQ.addEventListener) mobileMQ.addEventListener("change", onViewport);
  else if (mobileMQ.addListener) mobileMQ.addListener(onViewport);
  setStatsOpen(false);

  if (!card) return;
  card.querySelectorAll(".bento-donut-circle[data-len]").forEach((c) => {
    requestAnimationFrame(() => {
      c.style.strokeDasharray = `${c.dataset.len} ${c.dataset.circ}`;
    });
  });
  card.querySelectorAll(".bento-bar-fill[data-w]").forEach((f) => {
    requestAnimationFrame(() => {
      f.style.width = f.dataset.w + "%";
    });
  });
  card.querySelectorAll(".bento-diff-bar[data-h]").forEach((b, i) => {
    b.style.transitionDelay = 0.012 * i + "s";
    requestAnimationFrame(() => {
      b.style.height = b.dataset.h + "px";
    });
  });
}

async function init() {
  initTheme();
  initLowFx();
  wireMenus();
  initBento();
  readUrl();
  if (panelOff("recap")) $("#results").classList.add("no-recap");
  $("#form-home").addEventListener("submit", submitFrom("#q-home"));
  $("#form-top").addEventListener("submit", submitFrom("#q-top"));
  $("#home-link").addEventListener("click", (event) => {
    event.preventDefault();
    showHome();
  });
  document.addEventListener("keydown", (event) => {
    const active = document.activeElement;
    const typing =
      ["INPUT", "TEXTAREA", "SELECT"].includes(active.tagName) || active.isContentEditable;
    if (event.key === "/" && !typing && !event.ctrlKey && !event.metaKey && !event.altKey) {
      event.preventDefault();
      ($("#home").classList.contains("hidden") ? $("#q-top") : $("#q-home")).focus();
    }
    if (
      event.key === "Escape" &&
      !typing &&
      !$("#results").classList.contains("hidden") &&
      !document.querySelector(".menu.open")
    )
      showHome();
  });
  window.addEventListener("popstate", () => {
    readUrl();
    if (state.problem) showProblem(state.problem);
    else if (state.paper) showPaper(state.paper);
    else if (state.q || hasFilterContext()) {
      $("#q-home").value = state.q;
      performSearch();
    } else showHome();
  });
  document.addEventListener("click", (e) => {
    const link = e.target.closest(".alt-popover-link");
    if (link) {
      e.preventDefault();
      const target = document.getElementById("problem-text-body");
      const details = target?.closest("details");
      if (details) details.open = true;
      target?.scrollIntoView({ behavior: "smooth", block: "start" });
      link.closest("details")?.removeAttribute("open");
    } else if (!e.target.closest(".alt-details")) {
      document.querySelectorAll(".alt-details[open]").forEach((d) => d.removeAttribute("open"));
    }
  });
  window.addEventListener("resize", () => {
    /* Rotation changes whether the tabs row overflows; re-measure the
       edge-fade class (the chrome may have been built while hidden). */
    if (!$("#results").classList.contains("hidden")) {
      updateTabsOverflow();
      document.documentElement.style.setProperty("--topbar-h", `${$("#topbar").offsetHeight}px`);
    }
  });
  $("#tools-toggle")?.addEventListener("click", () => {
    const tools = $("#tools");
    setToolsOpen(!(tools && tools.classList.contains("open")));
  });
  $("#recap-close")?.addEventListener("click", () => askPanelDisable("recap"));
  attachSuggest($("#q-home"));
  attachSuggest($("#q-top"));
  // Render the target view immediately; facets/tabs/filters are only needed
  // for home/results and load in the background. A URL with only filters
  // (e.g. /?subject=matematyka, linked from rendered-page breadcrumbs) must
  // search with those filters, not bounce to the blank homepage.
  if (state.problem) {
    showProblem(state.problem);
  } else if (state.paper) {
    showPaper(state.paper);
  } else if (state.q || hasFilterContext()) {
    $("#q-home").value = state.q;
    performSearch();
  } else {
    showHome();
  }
  loadFacets()
    .then(() => {
      /* Fill the chrome after the first results paint so it never competes. */
      requestAnimationFrame(() => setTimeout(ensureChrome, 0));
    })
    .catch(() => {});
}

init();
