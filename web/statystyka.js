/* matura.lol — Statystyka: client-side query builder over /api/search.
   Answers the examinee's question: for this query, which parts matter most,
   how did they rise over the years, and what is the composition? Uses the
   `count=` aggregate (topic / year / subject / …). No dependencies. */
(function () {
  "use strict";

  const $ = function (sel) {
    return document.querySelector(sel);
  };
  const PALETTE = [
    "#de5833",
    "#3b82f6",
    "#2e8b57",
    "#8e44ad",
    "#d68910",
    "#0e7490",
    "#c2410c",
    "#64748b",
    "#7c3aed",
    "#059669",
    "#b91c1c",
    "#0f766e",
  ];
  const FILTERS = ["subject", "category", "level", "ptype", "year", "topic"];
  const SPLITS = { level: "levels", category: "categories", ptype: "ptypes" };
  const TOP_TREND = 6;
  let facets = null;
  let lastDist = null;

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function pct(part, whole) {
    return whole ? (part / whole) * 100 : 0;
  }
  function fmt(n) {
    return Number(n || 0).toLocaleString("pl-PL");
  }

  function fill(select, items, allLabel) {
    let html = '<option value="">' + esc(allLabel) + "</option>";
    items.forEach(function (item) {
      const value = typeof item === "object" ? item.id : item;
      const label = typeof item === "object" ? item.label : String(item);
      html += '<option value="' + esc(value) + '">' + esc(label) + "</option>";
    });
    select.innerHTML = html;
  }

  function params(extra) {
    const p = new URLSearchParams();
    const q = $("#st-q").value.trim();
    if (q) p.set("q", q);
    FILTERS.forEach(function (key) {
      const value = $("#st-" + key).value;
      if (value) p.set(key, value);
    });
    if (extra)
      Object.keys(extra).forEach(function (key) {
        p.set(key, extra[key]);
      });
    return p;
  }
  function trendParams() {
    const p = params({ count: "year", limit: "1" });
    p.delete("year"); /* the trend always spans every year */
    return p;
  }
  function api(p) {
    return fetch("/api/search?" + p.toString()).then(function (r) {
      return r.json();
    });
  }
  /* Deep link into the main search for a given topic, opened in a new tab. */
  function searchUrl(topic) {
    const p = params();
    p.delete("count");
    if (topic) p.set("topic", topic);
    return "/?" + p.toString();
  }

  function loadFacets() {
    return fetch("/api/facets")
      .then(function (r) {
        return r.json();
      })
      .then(function (data) {
        facets = data;
        fill($("#st-subject"), data.subjects, "wszystkie przedmioty");
        fill($("#st-category"), data.categories, "wszystkie kategorie");
        fill($("#st-level"), data.levels, "oba poziomy");
        fill($("#st-ptype"), data.ptypes, "wszystkie typy");
        fill(
          $("#st-year"),
          data.years.slice().sort(function (a, b) {
            return b - a;
          }),
          "wszystkie lata",
        );
        fill($("#st-topic"), data.topics, "wszystkie działy");
      });
  }

  /* ---------------- insight ---------------- */
  function renderInsight(topics, ptypes, total) {
    if (!topics.length) {
      $("#stats-insight").innerHTML =
        '<p class="insight-big">Brak działów dla tego zapytania</p>' +
        '<p class="insight-sub">Zawęź zapytanie do przedmiotu lub kategorii, żeby zobaczyć rozkład materiału.</p>';
      return;
    }
    const top = topics[0];
    const share = pct(top.count, total).toFixed(0);
    const second = topics[1];
    const ptype = ptypes[0];
    let html =
      '<p class="insight-kicker">Od tego zacznij naukę</p>' +
      '<p class="insight-big">' +
      esc(top.label || top.id) +
      "</p>" +
      '<p class="insight-sub">To najczęstszy dział w tym zestawie: <b>' +
      fmt(top.count) +
      "</b> zadań, czyli <b>" +
      share +
      "%</b> wszystkich. " +
      (second
        ? "Zaraz za nim jest <b>" +
          esc(second.label || second.id) +
          "</b> — te dwa tematy dają najwięcej punktów."
        : "") +
      "</p>";
    if (ptype) {
      html +=
        '<p class="insight-sub">Zadania są najczęściej <b>' +
        esc(ptype.label || ptype.id) +
        "</b> (" +
        fmt(ptype.count) +
        ") — poćwicz ten format.</p>";
    }
    $("#stats-insight").innerHTML = html;
  }

  /* ---------------- numbered ranking ---------------- */
  function renderRanking(items, total) {
    const el = $("#stats-ranking");
    if (!items.length) {
      el.innerHTML = '<p class="stats-empty">Brak działów dla tego zapytania.</p>';
      return;
    }
    const max = items[0].count || 1;
    el.innerHTML = items
      .map(function (it, i) {
        const share = pct(it.count, total);
        return (
          '<div class="rank-row' +
          (i < 3 ? " top" : "") +
          '" data-id="' +
          esc(it.id) +
          '">' +
          '<span class="rank-num">' +
          (i + 1) +
          "</span>" +
          '<span class="rank-label">' +
          esc(it.label || it.id) +
          "</span>" +
          '<span class="rank-track"><span class="rank-fill" data-w="' +
          ((it.count / max) * 100).toFixed(1) +
          '"></span></span>' +
          '<span class="rank-val">' +
          fmt(it.count) +
          " <small>" +
          share.toFixed(1) +
          "%</small></span></div>"
        );
      })
      .join("");
    requestAnimationFrame(function () {
      el.querySelectorAll(".rank-fill").forEach(function (f) {
        f.style.width = f.dataset.w + "%";
      });
    });
    el.querySelectorAll(".rank-row").forEach(function (row) {
      row.addEventListener("click", function () {
        $("#st-topic").value = row.dataset.id;
        run();
      });
    });
  }

  /* ---------------- topic blocks ----------------
     A subject has ~100 fine topics, which leaves a big "inne" slice. For the
     composition we fold them into a handful of blocks a student recognises. */
  const BLOCKS = [
    [
      "Geometria",
      /planimetr|stereometr|geometrycz|analityczn|brył|bryl|figur|wielokąt|wielokat|kąt|kat|okręg|okreg|trójkąt|trojkat|przekształc|przeksztalc|wektor|pole/,
    ],
    ["Trygonometria", /trygonometr|sinus|cosinus|tangens|cotangens/],
    ["Ciągi", /ciąg|ciag/],
    [
      "Funkcje i wykresy",
      /funkcj|wykres|kwadratow|liniow|wykładnicz|wykladnicz|logarytm|wielomian|homograficzn/,
    ],
    ["Analiza", /granic|pochodn|optymalizac|ekstrem|asymptot/],
    [
      "Algebra",
      /algebra|rownania|równania|nierown|nierówn|uklad|układ|parametr|bezwzgl|bezwgledn|liczb|naturaln|wymiern|dział|dzial|potęg|poteg|ułamk|ulamk|procent|logarytm|pierwias/,
    ],
    [
      "Statystyka i prawdopodobieństwo",
      /statystyk|prawdopodob|kombinatory|średni|sredni|median|dominant|wariancj|odchylen|częstoś|czestos|moda/,
    ],
  ];

  function blockOf(topic) {
    const text = String(topic || "").toLowerCase();
    for (let i = 0; i < BLOCKS.length; i += 1) {
      if (BLOCKS[i][1].test(text)) return BLOCKS[i][0];
    }
    return null;
  }

  /* Fold fine topics into blocks when the subject is mathematics-like; each
     block keeps its biggest topic id so it can still deep-link to a search. */
  function aggregateBlocks(items) {
    const by = {};
    const order = [];
    let matched = false;
    items.forEach(function (it) {
      const block = blockOf(it.id);
      if (block) matched = true;
      const key = block || it.label || it.id;
      if (!by[key]) {
        by[key] = { id: it.id, label: key, count: 0 };
        order.push(key);
      }
      by[key].count += it.count;
      if (it.count > (by[key]._top || 0)) {
        by[key]._top = it.count;
        by[key].id = it.id;
      }
    });
    if (!matched) return items;
    return order
      .map(function (key) {
        return by[key];
      })
      .sort(function (a, b) {
        return b.count - a.count;
      });
  }

  /* ---------------- donut composition ---------------- */
  function renderDonut(items, total) {
    const el = $("#stats-donut");
    if (!items.length) {
      el.innerHTML = '<p class="stats-empty">Brak danych do wykresu składu.</p>';
      return;
    }
    const top = aggregateBlocks(items).slice(0, 8);
    const shown = top.reduce(function (s, i) {
      return s + i.count;
    }, 0);
    const rest = Math.max(0, total - shown);
    const parts = top.map(function (it, i) {
      return {
        id: it.id,
        label: it.label || it.id,
        count: it.count,
        color: PALETTE[i % PALETTE.length],
      };
    });
    if (rest > 0) parts.push({ id: "", label: "inne", count: rest, color: "var(--line)" });
    const sum =
      parts.reduce(function (s, p) {
        return s + p.count;
      }, 0) || 1;
    const r = 70,
      C = 2 * Math.PI * r;
    let off = 0;
    const segs = parts
      .map(function (p) {
        const frac = p.count / sum;
        const seg =
          '<circle class="donut-seg" data-topic="' +
          esc(p.id || "") +
          '"' +
          ' cx="100" cy="100" r="' +
          r +
          '" fill="none" stroke="' +
          p.color +
          '" stroke-width="26" stroke-dasharray="' +
          (frac * C).toFixed(2) +
          " " +
          ((1 - frac) * C).toFixed(2) +
          '" stroke-dashoffset="' +
          (-off * C).toFixed(2) +
          '" transform="rotate(-90 100 100)"><title>' +
          esc(p.label) +
          " — " +
          fmt(p.count) +
          (p.id ? " (kliknij, aby otworzyć wyszukiwanie)" : "") +
          "</title></circle>";
        off += frac;
        return seg;
      })
      .join("");
    const legend = parts
      .map(function (p) {
        const inner =
          '<span class="swatch" style="background:' +
          p.color +
          '"></span>' +
          esc(p.label) +
          " <small>" +
          pct(p.count, sum).toFixed(1) +
          "%</small>";
        return p.id
          ? '<a class="donut-leg" href="' +
              esc(searchUrl(p.id)) +
              '" target="_blank" rel="noopener" title="Otwórz wyszukiwanie: ' +
              esc(p.label) +
              '">' +
              inner +
              "</a>"
          : '<span class="donut-leg">' + inner + "</span>";
      })
      .join("");
    el.innerHTML =
      '<div class="donut-wrap"><svg viewBox="0 0 200 200" class="donut">' +
      segs +
      '</svg><div class="donut-center"><b>' +
      fmt(total) +
      "</b><span>zadań<br>w składzie</span></div></div>" +
      '<div class="donut-legend">' +
      legend +
      "</div>";
    el.querySelectorAll(".donut-seg").forEach(function (seg) {
      if (!seg.dataset.topic) return;
      seg.style.cursor = "pointer";
      seg.addEventListener("click", function () {
        window.open(searchUrl(seg.dataset.topic), "_blank", "noopener");
      });
    });
  }

  /* ---------------- generic distribution ---------------- */
  function renderDist(data) {
    lastDist = data;
    const counts = data.counts || [];
    const group = $("#st-count").value;
    const max = counts.reduce(function (m, c) {
      return Math.max(m, c.count);
    }, 1);
    const total = data.total || 0;
    $("#stats-title").textContent = "Rozkład · " + group;
    if (!counts.length) {
      $("#stats-bars").innerHTML = '<p class="stats-empty">Brak wyników dla tych filtrów.</p>';
      return;
    }
    $("#stats-bars").innerHTML = counts
      .map(function (c) {
        return (
          '<div class="bar-row" data-id="' +
          esc(c.id) +
          '" title="' +
          esc(c.label) +
          " — " +
          c.count +
          '">' +
          '<span class="bar-label">' +
          esc(c.label || "(brak)") +
          "</span>" +
          '<span class="bar-track"><span class="bar-fill" data-w="' +
          ((c.count / max) * 100).toFixed(1) +
          '"></span></span>' +
          '<span class="bar-val">' +
          fmt(c.count) +
          " <small>" +
          pct(c.count, total).toFixed(1) +
          "%</small></span></div>"
        );
      })
      .join("");
    requestAnimationFrame(function () {
      $("#stats-bars")
        .querySelectorAll(".bar-fill")
        .forEach(function (f) {
          f.style.width = f.dataset.w + "%";
        });
    });
    const target = FILTERS.indexOf(group) >= 0 ? $("#st-" + group) : null;
    if (target) {
      $("#stats-bars")
        .querySelectorAll(".bar-row")
        .forEach(function (row) {
          row.addEventListener("click", function () {
            target.value = row.dataset.id;
            run();
          });
        });
    }
  }

  /* ---------------- trend chart ---------------- */
  function renderTrend(series) {
    const yearsSet = {};
    let max = 1;
    series.forEach(function (s) {
      s.map = {};
      (s.counts || []).forEach(function (c) {
        const year = parseInt(c.id, 10);
        if (!year) return;
        s.map[year] = c.count;
        yearsSet[year] = true;
        max = Math.max(max, c.count);
      });
    });
    const years = Object.keys(yearsSet)
      .map(Number)
      .sort(function (a, b) {
        return a - b;
      });
    if (!years.length) {
      $("#stats-chart").innerHTML = '<p class="stats-empty">Brak danych do trendu.</p>';
      $("#stats-legend").innerHTML = "";
      $("#stats-trend-table").innerHTML = "";
      return;
    }
    const W = 900,
      H = 260,
      padL = 46,
      padR = 16,
      padT = 14,
      padB = 28;
    const px = function (year) {
      const span = W - padL - padR;
      return years.length === 1
        ? padL + span / 2
        : padL + (years.indexOf(year) / (years.length - 1)) * span;
    };
    const py = function (value) {
      return H - padB - (value / max) * (H - padT - padB);
    };
    let grid = "";
    for (let g = 0; g <= 4; g += 1) {
      const tick = Math.round((max * g) / 4);
      const ty = py(tick);
      grid +=
        '<line x1="' +
        padL +
        '" y1="' +
        ty +
        '" x2="' +
        (W - padR) +
        '" y2="' +
        ty +
        '" stroke="var(--soft)"/><text x="' +
        (padL - 6) +
        '" y="' +
        (ty + 4) +
        '" text-anchor="end" font-size="10" fill="var(--muted)">' +
        tick +
        "</text>";
    }
    const labels = years
      .map(function (year, i) {
        if (years.length > 14 && i % 2) return "";
        return (
          '<text x="' +
          px(year) +
          '" y="' +
          (H - 8) +
          '" text-anchor="middle" font-size="10" fill="var(--muted)">' +
          year +
          "</text>"
        );
      })
      .join("");
    const lines = series.map(function (s, i) {
      const color = PALETTE[i % PALETTE.length];
      const points = years
        .map(function (y) {
          return px(y) + "," + py(s.map[y] || 0);
        })
        .join(" ");
      const dots = years
        .map(function (y) {
          return (
            '<circle cx="' +
            px(y) +
            '" cy="' +
            py(s.map[y] || 0) +
            '" r="2.4" fill="' +
            color +
            '"/>'
          );
        })
        .join("");
      return {
        label: s.label,
        color: color,
        svg:
          '<polyline points="' +
          points +
          '" fill="none" stroke="' +
          color +
          '" stroke-width="2"/>' +
          dots,
      };
    });
    $("#stats-chart").innerHTML =
      '<svg viewBox="0 0 ' +
      W +
      " " +
      H +
      '" role="img" aria-label="Liczba zadań w kolejnych latach">' +
      grid +
      labels +
      lines
        .map(function (l) {
          return l.svg;
        })
        .join("") +
      "</svg>";
    animateChart("#stats-chart svg");
    $("#stats-legend").innerHTML = lines
      .map(function (l) {
        return (
          '<span class="legend-item"><span class="swatch" style="background:' +
          l.color +
          '"></span>' +
          esc(l.label) +
          "</span>"
        );
      })
      .join("");
    const head =
      "<tr><th>rok</th>" +
      series
        .map(function (s) {
          return "<th>" + esc(s.label) + "</th>";
        })
        .join("") +
      "</tr>";
    const body = years
      .map(function (y) {
        return (
          "<tr><td>" +
          y +
          "</td>" +
          series
            .map(function (s) {
              return "<td>" + (s.map[y] || 0) + "</td>";
            })
            .join("") +
          "</tr>"
        );
      })
      .join("");
    $("#stats-trend-table").innerHTML = '<table class="stats-table">' + head + body + "</table>";
  }

  function animateChart(sel) {
    const svg = $(sel);
    if (!svg) return;
    svg.querySelectorAll("polyline").forEach(function (line, i) {
      let length = 0;
      try {
        length = line.getTotalLength();
      } catch {
        /* keep 0 */
      }
      if (length) {
        line.style.strokeDasharray = length;
        line.style.strokeDashoffset = length;
        line.style.animation =
          "stats-draw 1.1s " + i * 0.15 + "s cubic-bezier(.4, 0, .2, 1) forwards";
      }
    });
    svg.querySelectorAll("circle").forEach(function (dot, i) {
      dot.style.opacity = "0";
      dot.style.transformBox = "fill-box";
      dot.style.transformOrigin = "center";
      dot.style.animation =
        "stats-pop .42s " + (0.6 + (i % 12) * 0.045) + "s cubic-bezier(.2, .8, .3, 1) forwards";
    });
  }

  function renderKpis(dist, topTopic) {
    $("#stats-kpis").hidden = false;
    $("#kpi-total").textContent = fmt(dist.total);
    $("#kpi-groups").textContent = fmt((dist.counts || []).length);
    $("#kpi-top").textContent = topTopic ? topTopic.label || topTopic.id : "—";
  }

  /* ---------------- orchestration ---------------- */
  function splitSeries() {
    const by = $("#st-split").value;
    if (!by || !SPLITS[by]) return null;
    return (facets[SPLITS[by]] || []).map(function (item) {
      const extra = {};
      extra[by] = item.id;
      return { label: item.label || item.id, extra: extra };
    });
  }

  function run() {
    const distP = params({ count: $("#st-count").value, limit: "1" });
    const topicP = params({ count: "topic", limit: "1" });
    const ptypeP = params({ count: "ptype", limit: "1" });

    Promise.all([api(distP), api(topicP), api(ptypeP)])
      .then(function (out) {
        const dist = out[0],
          topics = out[1],
          ptypes = out[2];
        const allTopics = topics.counts || [];
        const topicItems = allTopics.slice(0, 12);
        renderKpis(dist, topicItems[0]);
        renderDist(dist);
        renderInsight(topicItems, ptypes.counts || [], dist.total, $("#st-count").value);
        renderRanking(topicItems, topics.total);
        renderDonut(allTopics, topics.total);

        const split = splitSeries();
        let series;
        if (split) {
          series = split.map(function (s) {
            const p = trendParams();
            Object.keys(s.extra).forEach(function (k) {
              p.set(k, s.extra[k]);
            });
            return api(p).then(function (d) {
              return { label: s.label, counts: d.counts || [] };
            });
          });
        } else {
          series = topicItems.slice(0, TOP_TREND).map(function (t) {
            const p = trendParams();
            p.set("topic", t.id);
            return api(p).then(function (d) {
              return { label: t.label || t.id, counts: d.counts || [] };
            });
          });
        }
        return Promise.all(
          series.length ? series : [Promise.resolve({ label: "wszystkie", counts: [] })],
        ).then(function (res) {
          renderTrend(res);
        });
      })
      .then(function () {
        $("#stats-error").hidden = true;
        syncDockHeight(); /* an error row can change the dock's height */
      })
      .catch(function (err) {
        $("#stats-error").hidden = false;
        $("#stats-error").textContent = "Błąd zapytania: " + err.message;
        syncDockHeight();
      });
  }

  /* ---------------- infinite carousel ----------------
     The current card is always kept at DOM position 0; "next" animates one card
     over, then moves the first card to the end and snaps back with no
     transition, so it loops forever without clones (real slides only, IDs stay
     unique so charts keep rendering). */
  function initCarousel() {
    const track = $("#car-track");
    if (!track) return;
    const viewport = track.parentElement;
    const dots = $("#car-dots");
    const count = track.querySelectorAll(".slide").length;
    if (!count) return;
    let logical = 0;
    let animating = false;
    const EASE = "transform .45s cubic-bezier(.2, .8, .3, 1)";

    dots.innerHTML = "";
    for (let i = 0; i < count; i += 1) {
      const dot = document.createElement("button");
      dot.type = "button";
      dot.className = "carousel-dot";
      dot.setAttribute("aria-label", "Wykres " + (i + 1));
      dot.addEventListener(
        "click",
        (function (k) {
          return function () {
            go(k);
          };
        })(i),
      );
      dots.appendChild(dot);
    }

    function step() {
      return viewport.clientWidth;
    }
    function markActive() {
      Array.prototype.forEach.call(track.children, function (s, j) {
        s.classList.toggle("active", j === 0);
      });
    }
    function syncDots() {
      Array.prototype.forEach.call(dots.children, function (d, j) {
        d.classList.toggle("active", j === logical);
        d.setAttribute("aria-current", j === logical ? "true" : "false");
      });
    }
    function release() {
      animating = false;
    }

    function next(after) {
      if (animating || step() === 0) return;
      animating = true;
      track.style.transition = EASE;
      track.style.transform = "translateX(" + -step() + "px)";
      track.addEventListener(
        "transitionend",
        function () {
          track.appendChild(track.firstElementChild);
          track.style.transition = "none";
          track.style.transform = "translateX(0)";
          void track.offsetWidth;
          logical = (logical + 1) % count;
          markActive();
          syncDots();
          release();
          if (after) after();
        },
        { once: true },
      );
      setTimeout(release, 560);
    }

    function prev(after) {
      if (animating || step() === 0) return;
      animating = true;
      track.insertBefore(track.lastElementChild, track.firstElementChild);
      track.style.transition = "none";
      track.style.transform = "translateX(" + -step() + "px)";
      void track.offsetWidth;
      track.style.transition = EASE;
      track.style.transform = "translateX(0)";
      track.addEventListener(
        "transitionend",
        function () {
          logical = (logical - 1 + count) % count;
          markActive();
          syncDots();
          release();
          if (after) after();
        },
        { once: true },
      );
      setTimeout(release, 560);
    }

    function go(k) {
      const target = ((k % count) + count) % count;
      const diff = (target - logical + count) % count;
      if (!diff) return;
      const forward = diff <= count - diff;
      let remaining = forward ? diff : count - diff;
      (function once() {
        if (remaining <= 0) return;
        remaining -= 1;
        if (forward) next(once);
        else prev(once);
      })();
    }

    $("#car-prev").addEventListener("click", function () {
      prev();
    });
    $("#car-next").addEventListener("click", function () {
      next();
    });
    document.addEventListener("keydown", function (e) {
      const t = e.target;
      if (t && (t.tagName === "INPUT" || t.tagName === "SELECT" || t.tagName === "TEXTAREA"))
        return;
      if (e.key === "ArrowLeft") prev();
      else if (e.key === "ArrowRight") next();
    });
    window.addEventListener("resize", function () {
      track.style.transition = "none";
      track.style.transform = "translateX(0)";
      void track.offsetWidth;
      /* A rotation mid-animation could leave `logical` stale (DOM already
         rotated, transition killed before the transitionend bookkeeping).
         Re-derive it from the slide now visible. */
      logical = Number(track.firstElementChild.dataset.idx || 0);
      animating = false;
      /* Rotation resets the carousel, so the dots/aria-current must follow
         the slide that is actually visible again. */
      markActive();
      syncDots();
    });
    markActive();
    syncDots();
  }

  /* Reserve room for the fixed dock so the panels never sit under it. */
  function syncDockHeight() {
    const dock = $("#stats-filters-view") || $("#stats-form");
    if (!dock) return;
    document.documentElement.style.setProperty("--dock-h", dock.offsetHeight + "px");
  }

  /* ---------------- chart zoom lightbox ----------------
     Opens the donut / trend chart at a large base size; the stage scrolls and
     the wheel (or pinch-zoom on touch) keeps working over it. */
  function openChartZoom(label, source) {
    const view = $("#stats-zoomview");
    const stage = $("#stats-zoomstage");
    if (!view || !stage) return;
    stage.innerHTML = "";
    const scaler = document.createElement("div");
    scaler.className = "stats-zoomscaler";
    const clone = source.cloneNode(true);
    clone.querySelectorAll("svg").forEach(function (svg) {
      svg.setAttribute("width", "1800");
      svg.setAttribute("height", "");
      svg.style.width = "1800px";
      svg.style.height = "auto";
      svg.style.maxWidth = "none";
    });
    /* The donut sits inside a fixed-width wrap; open it up too. */
    clone.querySelectorAll(".donut-wrap").forEach(function (w) {
      w.style.width = "900px";
    });
    scaler.appendChild(clone);
    stage.appendChild(scaler);
    $("#stats-zoom-title").textContent = label;
    view.hidden = false;
    document.body.style.overflow = "hidden";
    let scale = 1;
    function onWheel(e) {
      e.preventDefault();
      scale = Math.max(0.5, Math.min(12, scale * (e.deltaY < 0 ? 1.12 : 1 / 1.12)));
      scaler.style.transform = "scale(" + scale + ")";
    }
    stage.addEventListener("wheel", onWheel, { passive: false });
    stage._statsZoomWheel = onWheel;
  }
  function closeChartZoom() {
    const view = $("#stats-zoomview");
    const stage = $("#stats-zoomstage");
    if (!view || view.hidden) return;
    view.hidden = true;
    document.body.style.overflow = "";
    if (stage && stage._statsZoomWheel) stage.removeEventListener("wheel", stage._statsZoomWheel);
  }

  function init() {
    initCarousel();
    syncDockHeight();
    window.addEventListener("resize", syncDockHeight);
    loadFacets()
      .then(function () {
        syncDockHeight();
        return run();
      })
      .catch(function () {
        $("#stats-error").hidden = false;
        $("#stats-error").textContent = "Nie udało się pobrać list filtrów.";
        syncDockHeight(); /* the error row changes the dock's height */
      });

    /* On phones the filters are a full-screen screen opened from the app bar;
       on desktop the same view is the always-visible floating dock, so the
       open button stays hidden and nothing here affects it. */
    const fView = $("#stats-filters-view");
    const fOpen = $("#stats-filters-open");
    const fClose = $("#stats-filters-close");
    if (fView && fOpen) {
      function openFilters() {
        fView.hidden = false;
        fOpen.setAttribute("aria-expanded", "true");
        window.scrollTo({ top: 0 });
      }
      function closeFilters() {
        fView.hidden = true;
        fOpen.setAttribute("aria-expanded", "false");
      }
      fOpen.addEventListener("click", openFilters);
      if (fClose) fClose.addEventListener("click", closeFilters);
      $("#stats-form").addEventListener("submit", function () {
        /* Collapse the mobile filter screen after running a query. */
        if (window.matchMedia("(max-width: 720px)").matches) closeFilters();
      });
    }

    $("#stats-form").addEventListener("submit", function (e) {
      e.preventDefault();
      run();
    });
    $("#stats-json-toggle").addEventListener("click", function () {
      const pre = $("#stats-json");
      pre.hidden = !pre.hidden;
      if (!pre.hidden) pre.textContent = JSON.stringify(lastDist, null, 2);
    });

    document.querySelectorAll(".stats-zoom").forEach(function (b) {
      b.addEventListener("click", function () {
        const slide = b.closest(".slide");
        const titleEl = slide && slide.querySelector(".stats-panel-head span");
        const target = b.dataset.zoom === "donut" ? $("#stats-donut") : $("#stats-chart");
        if (target) openChartZoom(titleEl ? titleEl.textContent : "Wykres", target);
      });
    });
    const zoomClose = $("#stats-zoom-close");
    if (zoomClose) zoomClose.addEventListener("click", closeChartZoom);
    document.addEventListener("keydown", function (e) {
      const view = $("#stats-zoomview");
      if (e.key === "Escape" && view && !view.hidden) closeChartZoom();
    });
  }

  if (document.readyState !== "loading") init();
  else document.addEventListener("DOMContentLoaded", init);
})();
