# AGENTS.md

## Overview

**matura.lol** is a read-only full-text search engine over the Polish exam
corpus in `../arkusze` (23,919 PDFs / 12,644 papers, including the full
egzaminy zawodowe set: pisemne and praktyczne for
~580 qualification codes), plus 959 site/SVG problems and 2,361 solution
enrichments imported from a curated dataset, plus AI solutions
enriching existing corpus questions. Backend is
PostgreSQL (container started by `scripts/db-up.sh`) with a FastAPI +
vanilla-JS frontend.

Pipeline stages map 1:1 to CLI subcommands:

`inventory → ocr → ocr-tesseract → segment → math-import → site-import → informator-import → jev-tag → jev-check → jev-reassign → images → load → serve`

## Project home

All code, data and models live in two orgs — **GitHub**
([github.com/matura-lol](https://github.com/matura-lol), source + compressed
datasets) and **Hugging Face** ([huggingface.co/matura-lol](https://huggingface.co/matura-lol),
uncompressed datasets + fine-tuned models). Prefer those over any other mirror.

## Commands

- Python ≥ 3.13, uv-managed. In firejail set `$UV_CACHE_DIR = $PWD/.uv-cache`
  before `uv run` (the global cache is read-only).
- `uv run pytest` — offline unit tests (`tests/`).
- `uv run ruff check src tests` — lint.
- Frontend lint + format (Node ≥ 20, npm; configs at the repo root:
  `package.json`, `.oxlintrc.json`, `.oxfmtrc.json`, `stylelint.config.mjs`,
  `.htmlhintrc`). `npm ci` once, then — **before finishing any change under
  `web/`**:
  - `npm run lint` — **Oxlint** (JS: correctness + suspicious + perf, plus
    `no-var`/`prefer-const`/`eqeqeq`), **Stylelint**
    (`stylelint-config-standard`) and **HTMLHint**. All three must pass.
  - `npm run format` — **Oxfmt** (Prettier-compatible) rewrites
    `web/**/*.{js,css,html}`, then `stylelint --fix`; `npm run format:check` is
    the read-only check. Run `format` then `lint` (Oxfmt preserves the blank
    lines Stylelint wants, so they agree).
  - Any `web/` asset edit changes its bytes, so bump the `?v=` cache-buster:
    `python3 scripts/sync-asset-versions.py --bump` (verify with `--check`).
- Browser checks: Firefox can't launch inside the jail, so the user starts
  **geckodriver on the host** (`geckodriver --port 3333`) and it is driven from
  the sandbox over `127.0.0.1:3333` with the patched binary:
  `uv run --with selenium --with psutil python script.py` →
  `webdriver.Remote(command_executor="http://127.0.0.1:3333", options=opts)` with
  `opts.binary_location = "/home/dj/.cache/undetected_firefox/firefox"`.
  If it answers "Connection refused" the host geckodriver is not running — ask
  the user to (re)start it; don't try to launch Firefox in the sandbox.
- `scripts/db-up.sh` / `scripts/db-down.sh [--rm]` — start/stop the PostgreSQL
  container (`search-matugen-pg`, port 5433). In firejail the rootless podman
  socket is `$CONTAINER_HOST`; containers actually run on the host.
- `uv run search-matugen <stage> [--limit N] [--jobs N] …` — pipeline.
- `uv run search-matugen informator-import` — parse the `informator-maturalny`
  PDFs' `Wymaganie szczegółowe` headings into the official per-subject dział
  taxonomy → `data/jev/informator_topics.json` (general-skill headings dropped;
  curated additions fill OCR gaps). Consumed by `jev-tag`.
- `uv run search-matugen jev-tag [--category C] [--only-subject S] [--jobs N]
  [--force]` — tag questions with TypeSafe Jev through OpenCode Zen
  (`JEV_API_KEY` env or `--api-key`, model `jev-1.13`). Each state asks the
  informator dział (Choice), difficulty (Score), solution method (Choice), answer
  form (Choice), bloom level (Choice), time (Score), plus Noul capability flags
  and tool needs. Writes a capability vector, a discrete problem group
  (`topic · method · difficulty · capability bits`) and hidden meta-tags →
  `data/jev/tags.jsonl`. Resumable; reads questions straight from Postgres.
- `uv run search-matugen jev-check [--category C] [--jobs N]` — second pass:
  asks Jev whether each stored answer/solution actually fits its task and logs
  low-probability rows → `data/jev/mismatches.jsonl` (all results →
  `data/jev/answer_checks.jsonl`). Run *after* `jev-tag`.
- `uv run search-matugen jev-reassign [--category C] [--jobs N]` — third pass,
  *after* `jev-tag` (so `jev_group` exists) and `jev-check`: treats the
  mismatches as an orphan pool and asks Jev which related question's answer each
  orphan actually solves; a greedy one-to-one pass consumes each answer once
  (one-to-one, worst mismatch first) and a confirmation `Noul` must approve →
  `data/jev/reassignments.jsonl` for review (never mutates the corpus).
- `uv run search-matugen mistral-solve [--jobs N] [--limit N] [--only-subject S]
  [--model MODEL] [--api-url URL] [--force] [--loop]` — solve matura questions
  (category `matura` only) with an LLM API and write step-by-step solutions
  (in Polish, with LaTeX math) straight into the `questions` table
  (`solution_source='ai'`, matching the other AI-solution sources). Reads the
  API key from `.env`
  (`SOLVER_API_KEY` / `MISTRAL_API_KEY` / `GLM_API_KEY` / `ZHIPU_API_KEY` /
  `OPENCODE_API_KEY`), endpoint from `SOLVER_API_URL` (default Mistral),
  model from `SOLVER_MODEL` (default `zai-glm-5-3-flash`). Reads the question
  queue and writes solutions to the public DB. Every generated solution passes a
  strict self-verification
  call (same model re-reads task + image and judges the answer); a rejected
  solution is regenerated once with the critique. The stored JSONB entry
  carries `verified`. Uses existing answers/solutions as context to
  synthesize new ones. Resumable (skips
  `solution_source='ai'`). With `--loop` it runs continuously: solves until
  the daily rate limit, waits for it to reset (Retry-After or UTC midnight),
  then resumes — repeat until the queue is empty.
- `uv run search-matugen mistral-ocr [--category C]… [--limit N] [--jobs N]
  [--recompute] [--keep-files]` — additional OCR pass with Mistral OCR 4.1
  (`MISTRAL_API_KEY`): uploads each PDF (`purpose='ocr'`), reads it with
  paragraph-level bounding boxes and writes the same `lines` schema as the
  embedded/Tesseract pass into a **parallel** cache
  `data/cache/ocr-mistral/` — the default OCR pipeline is untouched. Resumable;
  ~43.6k pages for `matura` (exam + answer + transcript PDFs, deduplicated by
  sha256). To *use* the new text, set `SEARCH_MATUGEN_OCR_SOURCE=mistral` for
  the downstream stages: `segment --recompute` → `images --recompute` → `load`
  (per-source `ocr_meta_*.json` keeps page counts from mixing).
- `uv run search-matugen serve --host 127.0.0.1 --port 8090` — the web app; also
  mounts the MCP server at `/mcp` and the REST API under `/api`.
- `uv run search-matugen usage [--days N]` — print site usage analytics (daily
  page views per section, search counts, unique daily visitors) for the
  operator/advertisers. Collected server-side without cookies; see
  `src/search_matugen/analytics.py` and `web/privacy.html`.
- `uv run search-matugen serve` runs the Mojo Gate front proxy
  ([morawskidotmy/mojo-gate](https://github.com/morawskidotmy/mojo-gate)) on
  `--port` and the app behind it on `--upstream-port` (default port + 3) with
  `MOJO_GATE_FRONT_PROXY=1`. The proxy binary is built into `build/mojo/gate_mojo`
  when the source changes; this needs `mojo` (`$MOJO`, on PATH, or
  `uv venv ~/.mojo-venv && VIRTUAL_ENV=~/.mojo-venv uv pip install mojo`).
  Without it, or with `--no-mojo` / `MATURA_SERVE_MOJO=0` / `--reload` / a
  non-loopback `--host`, it serves the app alone. Verify parity after touching
  either side: a reference app with `--no-mojo` vs the proxy via
  `scripts/mojo_parity.py` (exact responses + analytics);
  `scripts/test_mojo_rfc.py` checks RFC 9110/9112/9111 conformance;
  `scripts/mojo_bench.py` compares speed.
- `uv run search-matugen mcp` — run the MCP server over stdio (Claude Desktop,
  local agents); reuses the same tools as `/mcp`.
- `uv run search-matugen sitemap [--out DIR]` — write `sitemap.xml` +
  `sitemap-papers.xml` + `sitemap-questions-N.xml` to `data/sitemap/` (default),
  which the server prefers over live generation. `scripts/sitemap.sh` wraps it
  for cron, e.g. `17 4 * * * /path/to/scripts/sitemap.sh`.

## Layout

- `src/search_matugen/`
  - `config.py` — paths (`ARKUSZE_ROOT`, `MATUGEN_ROOT`, cache roots) + DSN + OCR tuning.
  - `inventory.py` — walks `arkusze/`, parses paper metadata from directory names,
    pairs exam↔key, hashes files → `data/inventory.json`.
  - `ocr.py` — per-PDF page text + line boxes, cached by sha256 under
    `data/cache/ocr/<sha[:2]>/<sha>.json.gz`. `run()` = embedded pass;
    `run_tesseract()` = fills only `empty` pages (2nd pass).
  - `sections.py` — `Zadanie N[.M]` / `Temat N` marker detection + section slicing (shared).
  - `segment.py` — builds questions (page/y span, points, type, needs_image) and
    attaches key sections → `data/segments/<paper>.json`.
  - `answers.py` — key section letter/rubric extraction.
  - `math_import.py` — imports the curated math index (`dataset/matematyka/index.json`) → `data/math_import.json`.
  - `site_import.py` — imports `dataset/combined/problems.jsonl` site rows
    (`source=site` → pseudo-papers category `zbiory`) and `source=both` enrichments
    (site description folded into search text + solution SVG) → `data/site_import.json`;
    mirrors `.svgz` assets into `data/images/`.
  - `informator_topics.py` — parses the `informator-maturalny` PDFs'
    `Wymaganie szczegółowe` headings (via the OCR cache) into the official
    per-subject dział taxonomy, dropping general-skill headings and adding
    curated gaps → `data/jev/informator_topics.json`; `topic_labels()` backs the
    Jev Choice criteria.
  - `jev.py` — TypeSafe Jev client + tagging/verification stages. `run()` asks
    each question ~16 atomic Choice/Score/Noul questions against the informator
    taxonomy, builds a capability vector and a discrete problem `group_id`, and
    writes `data/jev/tags.jsonl`; `run_check()` verifies stored answers/solutions
    and logs mismatches. Reads questions from Postgres; resumable.
  - `mistral_ocr.py` — optional re-OCR pass with Mistral OCR 4.1: uploads each
    PDF, converts paragraph blocks (pixel bboxes, markdown/LaTeX content) into
    the shared `lines` schema, caches by sha256 under `data/cache/ocr-mistral/`.
    Never replaces the embedded/Tesseract cache — downstream stages only read
    it when `SEARCH_MATUGEN_OCR_SOURCE=mistral` (`ocr.read_cache` prefers it
    per-PDF, `_meta_cache_path()` keeps per-source page-count caches).
  - `mistral_solve.py` — solves matura questions (`category='matura'`) with an
    LLM API (default model `zai-glm-5-3-flash`) and writes step-by-step solutions
    (Polish, LaTeX math, Markdown structure) into the `questions` table tagged
    `solution_source='ai'` (matching the other AI-solution sources). Reads the
    API key from `.env` (`SOLVER_API_KEY` /
    `MISTRAL_API_KEY` / `GLM_API_KEY` / `ZHIPU_API_KEY` / `OPENCODE_API_KEY`),
    endpoint from `SOLVER_API_URL`. Uses existing answers/solutions as context
    to synthesize new ones. Post-processes unicode math symbols to LaTeX so the
    markdown renderer's MathML pipeline picks them up. Resumable; `--loop` runs
    continuously, waiting out daily rate limits until the queue is empty.
  - `metatags.py` — hidden machine-only tags (command verb, data representation,
    bloom, time band, tool needs) merged into `meta_norm` for search reach and
    grouping; never surfaced in the UI.
  - `images.py` — precomputes one WebP per question into `data/images/`;
    math uses pre-clipped PNGs, everything else is cut from the source PDF.
    `run()` is crash-tolerant (restarts on a worker segfault, skips stuck papers);
    `images --optimize` re-encodes existing WebP smaller (storage pass).
  - `normalize.py` — mojibake repair (legacy cp1250) + display cleanup + search folding.
  - `vocational.py` — vocational-exam qualification symbols (`EE`, `ELM`, `INF`…)
    mapped to trade groups; the loader indexes them into `meta_norm` and the
    server treats them as metadata, so a code query (`elm 2026`) anchors instead
    of matching fuzzy text.
  - `analytics.py` — privacy-respecting usage analytics: every request is
    bucketed into a coarse section (home/search/browse/paper/question/api…) and
    aggregated daily into `analytics_daily`; a daily unique visitor is a salted
    per-day hash of the client IP in `analytics_unique` (no raw IPs, no cross-day
    linking, no cookies, no query text). `usage` subcommand prints a report.
  - `front.py` — optional front proxy. `serve` runs the app behind
    [Mojo Gate](https://github.com/morawskidotmy/mojo-gate) (native Mojo, epoll)
    on the public port and the app on an internal one with
    `MOJO_GATE_FRONT_PROXY=1`. The proxy enforces `_RATE_RULES` (client IP from
    X-Forwarded-For exactly as uvicorn) and replays cached safe GET/HEAD
    responses (60 s TTL), reporting cache hits to the app's loopback-only,
    token-authenticated `/_mojo_gate/analytics`. It flushes its cache on any
    write request; a Python watcher also POSTs `/_mojo_gate/purge` when
    `corpus_meta.loaded_at` changes. Never cached (via `NO_CACHE_PREFIXES`):
    `/question/*`, `/mcp`, `/source`, `/pdf`, `/api/topic-suggestion`; the app
    sends `Cache-Control: no-store` + `Vary: User-Agent` for `/?problem=`. If you
    add a response that depends on a request header, randomness or time, exclude
    it in `front.NO_CACHE_PREFIXES` (and, if needed, `Cache-Control: no-store`).
  - `markdown.py` — minimal Markdown→HTML for worked solutions
    (headings, bold/italic, lists, tables, quotes, links); escapes HTML first.
    The sources' LaTeX (`$…$`, `$$…$$`, `\(…\)`, `\[…\]`) is converted to
    MathML server-side (`latex2mathml`), so equations render natively with no
    KaTeX/CDN and stay visible to crawlers and the JSON API.
  - `db.py` — PostgreSQL schema (GIN `tsvector` + `pg_trgm`), token table for
    typo correction, connect/truncate/facets. A reload stages the corpus in a
    run-scoped schema (`new_stage_schema`) and swaps it into `public` in one
    transaction; a loader-wide advisory lock (`acquire_load_lock`) serializes
    whole runs, so concurrent loaders can never publish each other's tables.
    `similar.py` stages `question_similar` in a run-scoped table under its own
    advisory lock (`SIMILAR_LOCK_KEY`) with a lock-timeout swap.
  - `load.py` — COPYs inventory/segments/math/site into PostgreSQL, then
    folds the `data/jev/tags.jsonl` tags: Jev's dział (preferred over a weak source
    label), difficulty, solution method, answer form, problem group and hidden
    meta-tags, all indexed into `meta_norm`/`meta_vec`. Generated `search_vec`
    column; facets denormalized onto `questions` (which also carry `topics`).
  - `sitemap.py` — builds the sitemap index/papers/questions XML; `write()` emits
    static files to `data/sitemap/` (used by the `sitemap` subcommand).
  - `server.py` — FastAPI: `/api` (endpoint directory), `/api/openapi.json`,
    `/api/search`, `/api/facets`, `/api/paper/{id}`, `/api/question/{id}`,
    `/pdf/{paper}` (whole original PDF), `/source/{paper}/{page}`, `/img/*`,
    `/sitemap.xml` (+ per-type sitemaps), SEO meta injection on `/`, agent
    discovery (`/llms.txt`, `/agents.md`, `Link` headers), CORS, static `web/`.
  - `mcp_server.py` — MCP server (official `mcp` SDK) exposing `search_questions`,
    `get_question`, `get_paper`, `list_facets`. Tools call the same functions as
    the REST endpoints, so both always agree. Mounted at `/mcp` (stateless
    streamable HTTP, JSON responses); `run_stdio()` powers the `mcp` subcommand.
- `web/` — `index.html`, `style.css`, `app.js` (vanilla, DDG-styled). Linted and
  formatted with Oxlint/Oxfmt, Stylelint and HTMLHint (see Commands); the
  server-rendered HTML in `src/search_matugen/pages.py` mirrors these pages and
  must be kept in sync by hand.

## Agent & developer surface

Everything the site serves has a machine-readable twin, so agents never crawl HTML:

- `GET /api` — JSON directory; `GET /api/openapi.json` — full OpenAPI schema.
- `GET /agents.md` — setup for MCP/REST, endpoint table, "fewer requests" recipes.
- `GET /llms.txt` — short llms.txt pointing at the API/MCP.
- `POST /mcp` — stateless streamable-HTTP MCP (no session, JSON responses).
- `Link` headers on `/` advertise `llms.txt`, `/api`, `/mcp`, `/agents.md`.
- `robots.txt` allows `/api/` and `/mcp` for AI agents, disallows `/*?q=`.
- Keep the human UI free of API chatter; discovery is for agents/devs, not users.

## Source policy (public vs private)

`src/search_matugen/source_policy.py` decides what the **public** site may show.
Only official CKE/OKE material (`ocr`), the operator's curated CKE maths set
(`matugen`), our own AI solutions (`ai`) and tags are published. Any other
imported source is reduced to a link
tab ("Zobacz rozwiązanie na …") pointing at its page; its text, answers,
solutions, topic labels, pseudo-papers and mirrored images stay out of the
public DB, so search, `/api`, `/mcp` and sitemaps never expose them.

- `load` defaults to the public policy. `SEARCH_MATUGEN_SOURCE_POLICY=full` with
  `SEARCH_MATUGEN_DSN=…/search_matugen_full` builds the private database with
  everything, served only at priv.matura.lol behind Authentik.
- Importers must keep emitting a `source_url` per row so hidden sources can be
  linked. A new importer is untrusted by default: never add a source
  to `PUBLIC_SOURCES` without written permission from its owner.
- Never publish datasets/exports built from the private database.

## Guardrails

Prose is advisory; lint is structural. When a pattern must never land, encode it
as a blocking check (a ruff/Oxlint/Stylelint rule, or a `scripts/` guard wired
into `npm run lint`) instead of adding another "please remember to…" line here.
The system-wide skill **`lint-enforced-agent-guardrails`**
(`~/.agents/skills/lint-enforced-agent-guardrails/SKILL.md`) covers the
enforcement hierarchy, the ratcheting technique for messy baselines, and this
repo's surfaces and rule catalogue. Load it when a review comment keeps
repeating or before adding a hard rule. The repo has no pre-commit hook or CI
yet, so the gate is only as strong as the agent running it.

## Design direction

- **Everything is a squircle**: There should be no pills (`border-radius: 999px`)
  and no circles (`border-radius: 50%` on buttons, badges, icons, or controls).
  All UI components — badges (including answer badges), topic tags, buttons,
  inputs, carousel arrows/dots, monogram favicons, and icon links (e.g. Discord,
  close × in the learning cue) — must use squircle radii (continuous rounded
  rectangles, ~3px–12px depending on element size).

## Gotchas

- **Legacy mojibake is ambiguous**: `³` and `¹` are both legacy stand-ins for
  `ł`/`ą` *and* legitimate superscripts (`cm³`). `normalize._looks_legacy`
  therefore only repairs on strong markers (`¿ ê \x9c \x9f …`) or ≥2 weak ones
  with no real Polish letters. Do not loosen this without re-checking chemistry
  texts.
- **Search is prefix-based** (`to_tsquery('simple', 'token:*')`): PostgreSQL has
  no Polish stemmer, so prefix matching covers inflection. Two indexed vectors:
  `text_vec` (question content) and `meta_vec` (subject/category/level/year/
  month/variant/number/synonyms). Queries are parsed into metadata terms (year,
  level, category, subject, variant) and content terms; metadata terms anchor
  the result set and add flat ranking bonuses, while content matches dominate
  via `ts_rank_cd(text_vec, ...)` + per-token coverage + `word_similarity`.
  Attempts relax in order: `meta AND text`, `meta AND text(OR)`, `text AND`,
  `text OR`; unknown content tokens are then corrected against the
  `search_token` index and retried as prefix matches, then a trigram fallback
  for typos. The bare `meta` set answers metadata-only queries (no content
  tokens); a typo beside a metadata word returns nothing rather than the whole
  corpus. Corrections come back in `corrected`. Worked solutions live in a third
  vector, `solution_vec` (`solution_norm`), searched only as a last resort, so a
  stray word in an explanation can't drag a task into an unrelated query.
  Typo tolerance is graded by word length, Meilisearch-style
  (`config.TYPO_ONE_MIN`/`TYPO_TWO_MIN`; `matching.typo_budget`): short words
  get no correction, mid-length one edit, long words two. `/api/search` exposes
  Meilisearch's `matchingStrategy` as `matching_strategy=last|all|frequency`
  (`all` never drops a term, `frequency` drops the most common words first) and
  `show_ranking_score[details]=1`, which returns the in-process reranker's
  relative per-result `ranking_score` plus its per-feature contributions.
  `query_syntax.py` adds SearXNG-style operators to `q`: `!bang` filters
  (`!mat`, `!pr`, `!zamkniete`, `!pdf`; chainable, explicit API params win),
  `"quoted phrases"` (adjacency via tsquery `<->`), `-term`/`-"phrase"`
  exclusions, and `!!` feeling-lucky (`/lucky?q=`). `/opensearch.xml` exposes the
  engine to browsers and `/api/suggest` completes bangs. `aggs.py` adds
  Elasticsearch-style aggregations to `/api/search` (`aggs=<json>`: terms,
  histogram/date_histogram, stats, cardinality, range, percentiles, filter →
  an `aggregations` object); `highlight.py` adds ES-style `highlight` fragments
  (`<em>`, HTML-escaped) and `fields=` projects the result keys.
- **Attribution**: `robots.txt`, `llms.txt`, `agents.md` and the homepage
  JSON-LD ask that any reuse (including AI training/RAG) credits `matura.lol`
  with a link.
- **Everything is traceable**: questions keep `paper_id`, `page_from`/`page_to`,
  `y_from`/`y_to`; `papers` keep `exam_pdf`/`key_pdf` + sha256. Never rewrite the
  source PDFs under `arkusze/`.
- **Frontend lint is a gate**: after any `web/` edit run `npm run format` then
  `npm run lint` — both must pass. Stylelint exempts `no-descending-specificity`
  and `no-duplicate-selectors` (cascade-order rules; see `stylelint.config.mjs`),
  and HTMLHint's `attr-value-not-empty` is off (it mis-flags valid boolean
  attributes like `hidden`/`defer`). Oxfmt formats HTML through Prettier, so a
  reformat must preserve the pages' visible text.
- `data/` is generated and gitignored; the corpus is 14 GB — never copy it.
