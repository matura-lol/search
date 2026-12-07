# Search & Infrastructure Engine Technical Documentation

This module documentation provides an exhaustive architectural, algorithmic, and operational breakdown of the core search processing, ranking, enrichment, ingestion support, caching, high-performance proxying, analytics, and SEO components within **matura.lol**.

---

## 1. `src/search_matugen/nlq.py` — Natural-Language Query Understanding & Metadata Extraction

### Overview
Polish exam questions are universally phrased in the imperative mood (*"Oblicz pole trójkąta…"*, *"Wyjaśnij, dlaczego…"*) or direct interrogatives. Users querying the search engine, however, frequently employ:
1. **Verbal Nouns (Odsłownikowe rzeczowniki odczasownikowe):** e.g., *"obliczanie pola"*, *"wyznaczanie pochodnej"*, *"rysowanie wykresu"*.
2. **Conversational Lead-ins:** e.g., *"pokaz zadania z…"*, *"szukam…"*, *"chciałbym"*.
3. **Domain Keywords & Synonyms:** Terminology spanning mathematics, biology, chemistry, physics, geography, history, computer science, WOS, and Polish literature.

`nlq.py` is a dependency-free, zero-ML, local query understanding module. It strips noise words, extracts subject hints, isolates domain anchors, and guides search query relaxation without external neural models or GPU dependencies.

### Key Algorithmic Components & Rationale

- **Instruction & Action Word Filtering (`INSTRUCTION_WORDS` / `STOP_EXTRA`):**
  Imperative verbs (*oblicz*, *wyznacz*, *podaj*, *uzasadnij*) and verbal nouns (*obliczanie*, *wyznaczanie*, *rozwiązywanie*, *uzasadnianie*) are stripped from content token matching. This prevents queries like *"obliczanie pola trójkąta"* from requiring the non-existent word *"obliczanie"* in official CKE task prompts, thereby avoiding strict AND-match failures and subsequent noisy relaxation.

- **Subject Hinting (`subject_hint`):**
  Tokens are scanned against comprehensive domain keyword maps (`SUBJECT_KEYWORDS`). Votes are awarded to the subject with the longest (most specific) matching stem (e.g., distinguishing geological stems like *"kras"* from author names like *"krasinski"*). If a clear majority emerges, a subject hint is returned to anchor subsequent database scoring.

- **Generic Class Word Isolation (`GENERIC_CLASS_WORDS`):**
  Broad category nouns (*kwas*, *reakcja*, *funkcja*, *prosta*, *wektor*, *natężenie*, *napięcie*) are classified as generic. During search relaxation, relaxation is forced to anchor on specific modifiers (*salicylowy*, *estryfikacji*, *kwadratowa*, *prostopadła*, *RLC*) rather than flooding results with unconstrained category matches.

---

## 2. `src/search_matugen/rerank.py` — Two-Stage Lexical & Heuristic Reranking

### Overview
PostgreSQL lexical matching yields a broad candidate set via `tsvector` and trigram similarity. `rerank.py` acts as an in-process, dependency-free second-stage reranker. It re-scores candidates using cheap, explainable heuristic features computed over columns already fetched in memory.

### Scoring Features & Feature Weights (`FEATURE_WEIGHTS`)

The final composite score is calculated as a weighted linear combination of the following normalised features:

$$\text{Score} = w_{\text{base}} \left(\frac{\text{Rank}}{\text{MaxRank}}\right) + w_{\text{cov}} \cdot \text{Coverage} + S_{\text{anchor}} + w_{\text{meta}} \cdot \text{MetaCoverage} + w_{\text{phrase}} \cdot \text{HasPhrase} + w_{\text{len}} \cdot \text{LengthPenalty} + w_{\text{quality}} \cdot \text{Quality} + w_{\text{excerpt}} \cdot \text{HasExcerpt}$$

1. **Base SQL Rank (`base`, weight: `1.0`):** Normalized PostgreSQL ranking score (`ts_rank_cd` / trigram similarity).
2. **Token Coverage (`coverage`, weight: `0.8`):** Ratio of query tokens (including synonym expansions) matched via prefix checking in candidate text or solution bodies.
3. **Domain Anchor Score (`anchor`, weight: `1.0` / penalty: `-3.0`):** If query domain anchors are present, candidate text/metadata/solutions must contain at least one anchor; otherwise, a severe penalty of `-3.0` is applied.
4. **Metadata Coverage (`meta`, weight: `0.3`):** Coverage of query tokens within candidate metadata (`meta_norm`).
5. **Exact Phrase / Bigram Match (`phrase`, weight: `0.8`):** Full query string match (`1.0`) or adjacent bigram match (`0.5`) within question text or solutions.
6. **Length Penalty / Excerpt Bonus (`length`: `0.05`, `excerpt`: `0.5`):** Long, unstructured texts are lightly penalized unless they qualify as structured reading excerpts (`length >= 300` with quote markers, or `length >= 800`).
7. **Quality Flag (`quality`, weight: `0.05`):** Boosts questions backed by official keys, rich solutions, or diagrams.

---

## 3. `src/search_matugen/solutions.py` — AI Solution Loader & Gap Queue Management

### Overview
Approximately 9,800 questions across the corpus lack official CKE answer keys (e.g., study guides like `informator-maturalny-*`). `solutions.py` manages AI-generated worked solutions and answers stored under `SOLUTIONS_ROOT` (`solutions/<paper_id>.json`).

### Key Interfaces & Storage Mechanics
- **Idempotent Storage:** Each paper owns exactly one JSON file (`solutions/<paper_id>.json`) sorted by key. Because files are partitioned per paper, parallel agent workers never contend for the same lock.
- **`set_answer` & `mark_unsolvable`:** Records solved questions with metadata (model name, confidence score, ISO timestamp) or marks unparseable/corrupted scans as `unsolvable` to prevent endless re-queuing.
- **`queue`:** Queries the live PostgreSQL database for questions lacking official answers, solutions, and solution images, filtering out any question numbers already present in the local `solutions/` JSON cache.

---

## 4. `src/search_matugen/dedup.py` — Corpus Paper Deduplication & Canonical Mapping

### Overview
The corpus contains thousands of PDF imports where identical exams are hosted under different identifiers (e.g., re-hosted papers across years or sessions). `dedup.py` detects duplicate papers without deleting underlying files or breaking existing URLs.

### Detection Algorithm & Rules
1. **Legitimate vs. Duplicate distinction (`_is_legit`):**
   - Different formula/variants (`stara` vs `nowa`) are treated as distinct exams.
   - Vocational shared task banks (`informator-egzamin-zawodowy`) are explicitly preserved.
   - Papers differing in subject, category, year, month, or level remain independent.
2. **Base Text Hashing (`_text_hashes`):**
   - Hashes base segment question texts (excluding enrichment merges) using SHA-1 over normalized strings.
   - Requires minimum text length (`MIN_TEXT = 40`).
3. **Containment & Ranking (`_rank`):**
   - Pairs with shared hash overlap $\ge \text{MIN\_SHARED}$ (5) and containment ratio $\ge \text{MIN\_CONTAINMENT}$ (0.6) are evaluated.
   - Canonical ranking prefers real `matura` category papers, newer years, and shorter IDs. The weaker paper receives a `duplicate_of` pointer directed at the canonical paper.

---

## 5. `src/search_matugen/native.py` — Mojo Native Extension Loader & Compilation

### Overview
`native.py` provides transparent integration with prebuilt Mojo extension modules located in `src/mojo/`.

### Mechanics
- **Hash-based Isolation:** The compiled shared library is written to `build/mojo/<name>_<sha256 digest>.so`, where the digest is derived from the source `.mojo` file. This guarantees that editing source files immediately invalidates stale shared objects without requiring manual cleanup.
- **Lazy Build & Fallback:** `build()` invokes the Mojo compiler with `-O3` optimization and `--emit shared-lib`. If the Mojo toolchain (`$MOJO`, system binary, or `~/.mojo-venv`) is absent or compilation fails, `load()` returns `None`, allowing callers to fall back gracefully to pure Python implementations.

---

## 6. `src/search_matugen/pages.py` — Server-Rendered HTML Pages, Markdown & JSON-LD

### Overview
While the interactive frontend is a vanilla-JS single-page application (SPA), search engines and AI crawlers require fully rendered semantic HTML. `pages.py` generates static HTML for question pages (`/question/...`), paper pages (`/paper/...`), and the browse hub (`/browse`).

### Key Features
- **Semantic HTML & Shell (`_shell`):** Injects responsive viewport tags, dark/light theme color meta tags, and OpenGraph/Twitter card metadata.
- **Structured Data (JSON-LD):** Embeds `FAQPage`, `BreadcrumbList`, and `Quiz` / `Question` schemas with `acceptedAnswer` or `suggestedAnswer` provenance nodes.
- **Solution Tab Switcher (`_solutions_block` / `solution_options`):** Aggregates the available solution sources (`site`, `ai`, `matugen`, `ocr`) into tabbed views with native MathML rendering.
- **Related Questions Bento Grid (`_related_panel`):** Renders topic-matched sibling task tiles with dynamic color palettes and image thumbnails.

---

## 7. `src/search_matugen/proxies.py` — Proxy Pool Rotation, Pacing & Blacklisting

### Overview
Long-running network jobs must distribute HTTP requests across diverse proxy exit IPs. `proxies.py` interfaces with the `proxymanager` utility to manage and rotate proxy pools.

### Core Classes
- **`RateLimiter`:** Enforces a thread-safe minimum time interval between consecutive requests per proxy key.
- **`ProxyPool`:** Implements round-robin proxy rotation with pacing and dynamic blacklisting (`ban`). Failed proxies are permanently excluded for the duration of the scraping run, while pool refreshes retain the accumulated blacklist.

---

## 8. `src/search_matugen/front.py` — Mojo Gate Bridge & Uvicorn Supervisor

### Overview
`front.py` orchestrates the execution of the FastAPI application behind the [Mojo Gate](https://github.com/morawskidotmy/mojo-gate) front proxy.

### Operational Flow
1. **Binary Verification (`ensure_binary`):** Builds Mojo Gate's `gate.mojo` (shipped by the installed `mojo-gate` package) into `build/mojo/gate_mojo` when the source is newer, via `mojo_gate.ensure_binary`.
2. **Configuration:** Passes the project's `RATE_RULES`, `NO_CACHE_PREFIXES`, analytics endpoint (`/_mojo_gate/analytics`) and purge endpoint to `mojo_gate.serve`, which starts Uvicorn on an internal upstream port (`MOJO_GATE_FRONT_PROXY=1`), waits for `/api/health`, and launches the proxy with process-death signaling.
3. **Corpus Reload Flush:** A Python watcher thread polls `corpus_meta.loaded_at` and POSTs `/_mojo_gate/purge` when it changes, since the native proxy has no database access.

---

## 9. `src/search_matugen/analytics.py` — Privacy-Respecting Usage Analytics & Bot Filtering

### Overview
`analytics.py` records site usage statistics without compromising user privacy.

### Privacy Guarantees
- **No Cookies & No Raw IPs:** Client IP addresses are never logged. Instead, a daily salted hash is computed via `_ip_hash`:
  
  $$\text{Hash} = \text{SHA256}(\text{Salt} \mid \text{Day} \mid \text{IP})$$
  
  The salt rotates daily, preventing cross-day user tracking.
- **Robust Bot Filtering (`is_bot`):** Inspects the `User-Agent` header against comprehensive lists of known search crawlers, AI scrapers, uptime monitors, and HTTP libraries (`curl`, `python`, `axios`). Non-browser agents increment `bot_views` and are excluded from human views, searches, and unique visitor counts.
- **Buffered Upserts:** In-memory buffers collect view counts and unique visitor sets, flushing to PostgreSQL (`analytics_daily`, `analytics_unique`) asynchronously every 60 seconds.

---

## 10. `src/search_matugen/sitemap.py` — XML Sitemap Generation & Pagination

### Overview
`sitemap.py` generates standards-compliant XML sitemaps to assist search engine crawlers.

### Mechanics
- **Pagination:** Question sitemaps are partitioned into fixed-size chunks (`SITEMAP_PAGE = 40,000`) up to `MAX_QUESTION_PAGES`, referenced by a root sitemap index (`sitemap.xml`).
- **Exclusion of Duplicates:** Queries filter out duplicate papers and questions (`duplicate_of IS NULL`) to prevent duplicate indexing.
- **Lastmod Handling:** Stamps sitemaps with the corpus load timestamp (`corpus_loaded_at`), avoiding false change notifications from automated daily cron runs.
