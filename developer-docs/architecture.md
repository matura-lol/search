# System Architecture & Database Schema

**matura.lol** is a high-performance, read-only search engine and knowledge platform designed over the Polish educational exam corpus (~14 GB across 23,919 PDFs / 12,644 papers, vocational qualification sets, and solution enrichments). The system eschews heavy external vector databases and complex microservice topologies in favor of a robust PostgreSQL core, optimized GIN search vectors, a FastAPI serving layer, and an ultra-fast Mojo front proxy.

---

## High-Level Architecture & Data Flow

The architecture follows a deterministic pipeline model. Raw PDFs stored in `arkusze/` and the enrichment dataset artifacts flow through inventorying, OCR extraction, geometric segmentation, enrichment imports, AI tagging (TypeSafe Jev), and final bulk loading into PostgreSQL.

```
[Raw PDFs in ../arkusze]
       │
       ▼
 [Inventory & OCR] ──► [Geometric Segmentation] ──► [Enrichment Importers]
                                                              │
                                                              ▼
 [PostgreSQL DB] ◄── [Jev AI Tagging & Bulk Loader] ◄─────────┘
       │
       ├─────────────────────────┬─────────────────────────┐
       ▼                         ▼                         ▼
 [FastAPI Server]          [Mojo Front Proxy]         [MCP Server]
       │                         │                         │
       └─────────────────────────┴─────────────────────────┘
                                 │
                                 ▼
                     [Vanilla JS Frontend / AI Agents]
```

### Architectural Layers
1. **Corpus & Storage Layer**: Read-only source files in `arkusze/` and `matugen/`, compressed JSON/ZST cache artifacts in `data/cache/`, cropped WebP question assets in `data/images/`, and Markdown solution notes.
2. **Pipeline Processing Layer**: Python CLI (`search-matugen`) executing modular, resumable stages (`inventory`, `ocr`, `segment`, importers, `jev-tag`, `load`).
3. **Database Layer**: PostgreSQL database (`search_matugen` on port 5433) managing normalized papers, questions, answers, rubrics, worked solutions, hierarchical topic trees, and GIN/Trigram search indexes.
4. **Serving & API Layer**:
   - **FastAPI Backend (`server.py`)**: REST API (`/api`), OpenAPI schema (`/api/openapi.json`), static web assets (`web/`), and raw PDF/source slice proxying.
   - **MCP Server (`mcp_server.py`)**: Stateless HTTP streamable server mounted at `/mcp` and stdio runner for AI coding agents.
   - **Mojo Gate Front Proxy (`mojo-gate`)**: High-performance epoll event loop proxy caching safe GET/HEAD responses (60s TTL), enforcing rate limits, and reporting analytics to the Python loopback app.

---

## PostgreSQL Database Schema

Managed via `db.py` and populated by `load.py`, the schema is tailored for full-text search, prefix matching, faceted filtering, and hierarchical topic navigation.

### Core Tables

#### 1. `papers`
Stores metadata for every exam paper or pseudo-paper source.
- `id` (`text`, PRIMARY KEY): Unique identifier (e.g., `matematyka-2024-maj-pp`).
- `dir_name` (`text`, NOT NULL): Directory path relative to corpus root.
- `subject` (`text`, NOT NULL): Normalized subject key (`matematyka`, `fizyka`, `biologia`, etc.).
- `subject_label` (`text`): Human-readable subject title.
- `category` (`text`, NOT NULL): Corpus category (`matura`, `egzamin-osmoklasisty`, `zbiory`, etc.).
- `year` (`integer`, NOT NULL): Calendar year (default `0`).
- `month` (`text`): Exam session month (`maj`, `czerwiec`, `sierpien`, `lipiec`).
- `level` (`text`): Difficulty tier (`pp` for standard, `pr` for advanced).
- `variant` (`text`): Exam variant or trial number (`1`, `2`, `probny`).
- `seq` (`integer`): Sequence order.
- `exam_pdf`, `key_pdf`, `transcript_pdf` (`text`): Relative file paths.
- `source_sha256` (`bytea`): SHA256 cryptographic hash of the source PDF.
- `page_count` (`integer`): Total page count.
- `engine` (`text`): OCR engine identifier.
- `question_count` (`integer`): Total extracted questions.
- `duplicate_of` (`text`): Target paper ID if deduplicated.

#### 2. `questions`
Core table containing atomic questions and subpoints.
- `id` (`text`, PRIMARY KEY): Unique identifier (e.g., `matematyka-2024-maj-pp-zad-1`).
- `paper_id` (`text`, NOT NULL, REFERENCES `papers(id)` ON DELETE CASCADE): Parent paper foreign key.
- `number` (`text`, NOT NULL): Task number string (`1`, `2.1`, etc.).
- `parent` (`text`): Parent task ID for subpoints.
- `sort` (`real`): Numeric sort order.
- `points` (`integer`): Maximum awardable points.
- `ptype` (`text`): Question type (`otwarte`, `zamkniete`, etc.).
- `subject`, `category`, `year`, `month`, `level`, `variant` (`text`/`integer`): Denormalized facets for zero-join filtering.
- `text`, `text_norm` (`text`): Raw OCR text and normalized search text (mojibake repaired, diacritics folded).
- `solution_norm`, `meta_norm` (`text`): Normalized solution text and metadata search text.
- `answer`, `answer_text`, `solution`, `solutions` (`text`): Official answers, rubrics, and worked solutions.
- `answer_page`, `page_from`, `page_to`, `y_from`, `y_to` (`integer`/`real`): Bounding box coordinates within source PDF.
- `needs_image` (`boolean`): Whether the question requires graphical rendering.
- `image`, `solution_image` (`text`): Asset paths for WebP cutouts.
- `topics`, `topics_arr` (`text`, `text[]`): Comma-separated topics and GIN-indexed text arrays for set overlap (`&&`) queries.
- `topic_paths` (`ltree[]`): Hierarchical topic paths modeled with PostgreSQL `ltree` for subtree (`<@`) matching.
- `difficulty` (`smallint`), `solution_method` (`text`), `answer_form` (`text`): Jev AI metadata.
- `jev_group`, `group_label`, `meta_tags` (`text`): Discrete problem group signature and hidden machine meta-tags.
- `answer_source`, `solution_source`, `topics_source`, `text_source` (`text`): Provenance tracking (`ocr`, `site`, `ai`, etc.).
- `text_vec`, `meta_vec`, `solution_vec` (`tsvector`, GENERATED ALWAYS AS ... STORED): Precomputed search vectors.

#### 3. Support & Auxiliary Tables
- `search_token` (`token text PRIMARY KEY`, `n integer`): Normalized token frequency dictionary for typo correction and spelling suggestions.
- `corpus_meta` (`key text PRIMARY KEY`, `value text`): Key/value store recording corpus build metadata (e.g., `loaded_at` timestamp for truthful sitemap `lastmod` and HTTP caching invalidation).
- `question_group` (`id text PRIMARY KEY`, `label`, `subject`, `topic`, `method`, `difficulty`, `size`): Precomputed problem groups (Jev signature).
- `analytics_daily` & `analytics_unique`: Privacy-preserving usage tracking tables.

---

## Search Indexing & Query Compilation Mechanics

Because PostgreSQL does not include a native Polish stemmer, full-text search relies on prefix matching (`to_tsquery('simple', 'token:*')`) combined with multi-vector scoring and trigram similarity.

### Dual-Vector Indexing Strategy
1. **`meta_vec`**: Indexes metadata tags (`subject`, `category`, `level`, `year`, `month`, `variant`, `number`). Anchors metadata filters and injects flat ranking boosts.
2. **`text_vec`**: Indexes question body text (`text_norm`). Drives relevance ranking via `ts_rank_cd`, token coverage, and `word_similarity`.
3. **`solution_vec`**: Indexes worked solutions (`solution_norm`). Searched strictly as a last-resort fallback. Isolating solutions prevents a stray word in an explanation (e.g., a probability term in an algebraic proof) from hijacking top-level task search results.
4. **Trigram Indexes (`gin_trgm_ops`)**: Applied to `text_norm` and `search_token.token` to enable fuzzy matching and typo correction.
5. **Hierarchical Indexes**: `topics_arr` uses GIN for array overlap (`&&`), while `topic_paths` uses GiST (`ltree`) for exact subtree inheritance queries.

### Query Compilation & Relaxation Pipeline
Queries processed by `nlq.py` and `server.py` follow a rigorous relaxation sequence:
1. **Natural Language Parsing**: Strips action verbs and procedural verbal nouns (`oblicz`, `wyznacz`, `rozwiąż`) to eliminate query pollution.
2. **Metadata Extraction**: Isolates year, level, category, and subject terms.
3. **Strict Search**: Evaluates `meta AND text`.
4. **Relaxed Search**: If strict matching returns insufficient results, relaxes to `meta AND text(OR)`, followed by `text AND`, and finally `text OR`.
5. **Typo Correction & Trigrams**: Unmatched content tokens are checked against `search_token` for prefix correction, falling back to trigram similarity. Corrections are returned in the response metadata (`corrected`).

---

## Privacy-Respecting Analytics

Usage analytics (`analytics.py`) operate without cookies or persistent client tracking:
- **`analytics_daily`**: Aggregates daily page views, search counts, and bot views per section (`home`, `search`, `browse`, `paper`, `question`, `api`, etc.).
- **`analytics_unique`**: Stores daily salted IP hashes (`sha256(ip + daily_salt)`) to compute unique daily visitors. Raw IP addresses are discarded immediately, preventing cross-day user tracking.

---

## Mojo Gate Front Proxy (`mojo-gate`)

When enabled (`MATURA_SERVE_MOJO=1`), the [Mojo Gate](https://github.com/morawskidotmy/mojo-gate) front proxy runs in front of the FastAPI Python backend:
- **Epoll Event Loop**: Built in Mojo using Linux `epoll` for zero-overhead, non-blocking socket multiplexing and high concurrency.
- **Response Caching**: Caches safe GET/HEAD responses in memory (60s TTL; bounded at 256 MB). The cache is flushed on any write request and, via `/_mojo_gate/purge`, when `corpus_meta.loaded_at` changes (corpus reload).
- **Cache Bypass Rules**: `front.NO_CACHE_PREFIXES` excludes `/question/*`, `/mcp`, `/source`, `/pdf` and `/api/topic-suggestion`; the app sends `Cache-Control: no-store` for `/?problem=` (user-agent-dependent) and `/api/*`, and requests carrying Cookie/Authorization/Range/If-* headers are never cached.
- **Rate Limiting**: Enforces Python's rate rules (`front.RATE_RULES`, mirroring `_RATE_RULES`) directly in Mojo based on the client IP derived from `X-Forwarded-For` (matching Uvicorn's `ProxyHeadersMiddleware`).
- **Upstream Relay & Analytics**: Relays requests to the Python upstream server with `Connection: close` while keeping client keep-alive connections open. Batches analytics reports from cache hits to Python's loopback, token-authenticated endpoint (`/_mojo_gate/analytics`).
