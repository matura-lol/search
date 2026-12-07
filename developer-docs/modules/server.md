# Server, Loader & API Modules Reference

This document provides an extremely extensive, rigorous, and exhaustive technical reference for the server, data loader, and API modules of **matura.lol**:
1. **`src/search_matugen/load.py`** — PostgreSQL data loading pipeline, inventory/segment ingestion, multi-source enrichment folding, vocational handling, and Jev AI/meta-tag integration.
2. **`src/search_matugen/server.py`** — FastAPI backend application, security middleware, rate limiting, SEO injection, agent discovery headers, static asset serving, and the multi-stage search/ranking engine.
3. **`src/search_matugen/mcp_server.py`** — Official Model Context Protocol (MCP) server implementing stateless HTTP streamable transport (`/mcp`) and stdio execution for AI agents.

---

## 1. `load.py` — PostgreSQL Data Loading Pipeline

### Purpose & Architecture
`src/search_matugen/load.py` is responsible for ingesting all preprocessed inventories, OCR text segments, curated mathematical overrides, site pseudo-papers, and the enrichment datasets into PostgreSQL. 

It executes the final transformation and deduplication passes, folds TypeSafe Jev AI classification tags and hidden meta-tags, builds search vector expressions, and populates denormalized facet columns and array/ltree structures.

### Execution Flow (`search-matugen load`)
1. **Inventory Loading**: Reads `data/inventory.json` via `inventory.load_snapshot()` to obtain the authoritative list of papers, source PDF metadata, file hashes, and page structures.
2. **Parallel Segment Loading**: Uses a concurrent `ThreadPoolExecutor` to load segmented questions from `data/segments/<paper_id>.json` across all CPU cores.
3. **Importer Dataset Loading**: Loads JSON/JSONL dictionaries for math overrides, site problems, and the enrichment sources (`math_import.json`, `site_import.json`).
4. **OCR & Solution Cache Check**: Verifies OCR page counts/engines via `ocr.ensure_meta()` and scans available AI solver solutions in `config.SOLUTIONS_ROOT`.
5. **Entity Assembly & Enrichment Folding**: Iterates through each paper, constructing base question rows from OCR segments and merging enrichments according to non-overriding authority rules.
6. **Vocational & Jev Tag Folding**: Applies vocational qualification symbol detection (`_apply_vocational`) and reads JSONL tag ledgers (`_load_jev_tags`) to fold Jev dział taxonomy, difficulty ratings, solution methods, answer forms, figure requirements, and hidden meta-tags (`_apply_meta_tags`).
7. **Vocabulary Mining & Topic Refinement**: Trains a local vocabulary model (`topics_engine.mine_vocab`) to classify untagged questions and refines mathematics topics (`math_topics.refine_topics`).
8. **Deduplication**: Flags re-hosted duplicate papers (`dedup.duplicate_map`).
9. **Database COPY Ingestion**: Bulk-inserts papers, file assets, and questions into PostgreSQL, populating full-text search vectors (`text_vec`, `solution_vec`, `meta_vec`), arrays (`topics_arr`), and ltree paths (`topic_paths`).

### Core Data Fields
- **`PAPER_FIELDS`**: `id`, `dir_name`, `subject`, `subject_label`, `category`, `year`, `month`, `level`, `variant`, `seq`, `exam_pdf`, `key_pdf`, `transcript_pdf`, `source_sha256`, `page_count`, `engine`, `question_count`, `duplicate_of`.
- **`QUESTION_FIELDS`**: `id`, `paper_id`, `number`, `parent`, `sort`, `points`, `ptype`, `subject`, `category`, `year`, `month`, `level`, `variant`, `text`, `text_norm`, `solution_norm`, `meta_norm`, `answer`, `answer_text`, `solution`, `solutions`, `answer_page`, `page_from`, `page_to`, `y_from`, `y_to`, `needs_image`, `image`, `solution_image`, `topics`, `topics_arr`, `topic_paths`, `difficulty`, `solution_method`, `answer_form`, `jev_group`, `group_label`, `meta_tags`, `answer_source`, `answer_text_source`, `solution_source`, `topics_source`, `text_source`, `source`, `duplicate_of`.

### Multi-Source Enrichment & Authority Rules
To ensure the integrity of official CKE examination keys, `load.py` enforces strict merging rules:
- **Official CKE Key Preservation**: Official OCR keys (`source="ocr"`) are never overwritten by enrichment imports. Enrichments (the AI solution loader and the site/SVG problem import) are strictly applied as **gap-fillers**: they populate missing short answers (`answer`), missing worked solutions (`solution`), missing point counts (`points`), missing task text (`text`), or missing figures (`image`).
- **Solution Appending (`_add_solution`)**: Worked solutions from multiple sources are preserved in an array (`solutions`), where the highest-precedence source becomes the default `solution`.
- **Question Type Upgrades (`_apply_ptype`)**: Base segmented defaults (`open`) can be upgraded to source-confirmed `closed` (multiple choice), but never downgraded.

### Vocational Exam Handling (`_apply_vocational`)
Vocational papers (`egzamin-zawodowy`, `informator-zawodowy`) carry qualification codes (e.g., `EE.08`, `ELM.02`, `INF.03`). `_apply_vocational` extracts these symbols from task text and paper IDs, mapping them to trade groups and folding canonical tokens (`elm`, `elm02`, `02`, `2`, trade titles) into `meta_norm`. This ensures code queries (e.g., `elm 2026` or `inf 03`) anchor directly to the correct qualification package.

### Jev AI & Meta-Tag Integration (`_load_jev_tags`, `_apply_meta_tags`)
- **Jev Tags (`data/jev/tags.jsonl`)**: Injects AI-classified subject działy (overriding weak source labels), integer difficulty ratings (`0` to `4`), solution methods (`solution_method`), answer forms (`answer_form`), discrete problem groups (`jev_group`, `group_label`), and figure detection (`visual >= 0.5`).
- **Meta-Tags (`metatags.py`)**: Computes deterministic command verbs and data representation tags for all questions, merging them with Jev capability vectors into `meta_tags` and `meta_norm` for expanded search reach and grouping without exposing internal metadata in the UI.

---

## 2. `server.py` — FastAPI REST API & Web Server

### Purpose & Architecture
`src/search_matugen/server.py` implements the FastAPI web application serving:
- **REST Endpoints (`/api/*`)**: Full-text search (`/api/search`), facets (`/api/facets`), paper lookups (`/api/paper/{id}`), question lookups (`/api/question/{id}`), health status (`/api/health`), autocomplete suggestions (`/api/suggest`), and community topic voting (`/api/topic-suggestion`).
- **Static Frontend**: Serves the vanilla JavaScript/DDG-styled frontend from `web/` (`index.html`, `style.css`, `app.js`).
- **Asset Endpoints**: Complete original PDFs (`/pdf/{paper}`), rendered source pages (`/source/{paper}/{page}`), and precomputed WebP images (`/img/*`).
- **Agent Discovery & SEO**: Injects SEO meta tags (`_home_meta`, `_inject_title`), static sitemaps (`/sitemap.xml`), agent discovery files (`/robots.txt`, `/llms.txt`, `/agents.md`), HTTP `Link` headers, and Markdown negotiation for AI crawlers.
- **CORS & Security**: Implements strict security headers (`SECURITY_HEADERS`), rate-limiting token buckets (`_rate_ok`), GZip compression, and open CORS (`*`) for programmatic agent access.

### Security, Rate Limiting & Proxy Integration
- **Security Headers**: Injects `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, `Permissions-Policy`, and a strict `Content-Security-Policy`.
- **Rate Limiting**: Enforces sliding-window token buckets per client IP:
  - `/api/search`: 90 requests per 60 seconds.
  - `/source`: 240 requests per 60 seconds.
  - `/api`: 400 requests per 60 seconds.
- **Mojo Gate Front Proxy (`FRONT_PROXY`)**: When `MOJO_GATE_FRONT_PROXY=1` (or the legacy `MATURA_FRONT_PROXY=1`), rate-limiting and response caching are offloaded to the [Mojo Gate](https://github.com/morawskidotmy/mojo-gate) front proxy, which reports cached-hit analytics back via the token-authenticated loopback endpoint `/_mojo_gate/analytics`.

### Markdown Content Negotiation (`_wants_markdown`)
AI assistants and LLM scrapers (Anthropic, OpenAI, Mistral, etc.) sending requests with matching User-Agent strings receive clean, pre-rendered Markdown (`_question_markdown_response`) for question pages instead of the full HTML/JS single-page application shell. This minimizes token usage and eliminates DOM parsing overhead.

### Full-Text Search Engine (`/api/search`)
The search implementation in `server.py` is highly sophisticated, combining PostgreSQL GIN full-text search (`text_vec`, `meta_vec`, `solution_vec`), trigram matching (`pg_trgm`), query parsing, spelling correction, and in-process reranking:
1. **Sanitization & Normalization**: Sanitizes query length (`MAX_QUERY_LEN`), normalizes diacritics via `normalize.search_text`, expands vocational codes (`_expand_code_tokens`), and maps scientific eponyms using `_EPONYM_ALIASES` (e.g., normalizing `l'hopitala`, `hopital`, `lhopital` to `hospital`, `hessa` to `hess`, `lorentza` to `lorentz`).
2. **Metadata vs. Content Partitioning (`_split_query_tokens`)**: Splits query tokens into metadata constraints (subject, category, level, year, month, variant, vocational codes) and content search terms. It specifically handles calendar dates in geography/science tasks (`_is_calendar_date_month`) so month names adjacent to day numbers (e.g., `22 czerwca`) are treated as problem content rather than exam session filters.
3. **Query Attempts Strategy (`_build_attempts`)**: Generates an ordered sequence of search attempts with decreasing strictness:
   - Attempt 1: Full AND match across metadata and content vectors (`_tsq_and`).
   - Attempt 2: Blended cross-field matching for multi-token queries.
   - Attempt 3: Domain anchor and modifier combinations (preserving critical scientific terms while relaxing generic modifiers).
   - Attempt 4: Anchor pairs and single domain anchor matches.
   - Attempt 5: Fallback to unconstrained OR or metadata-only sets.
   - Exact Acronym Handling (`_EXACT_ACRONYMS`): Short historical and constitutional acronyms (`ak`, `prl`, `tk`, `sn`, `rpo`, `ue`, `onz`) match strictly as exact tokens without prefix wildcards (`:*`) to prevent full-text wildcard bloating.
4. **Spelling Correction (`_correct_tokens`)**: Unknown content tokens are checked against the `search_token` index using trigram similarity (`strict_word_similarity`), automatically correcting typos (e.g., `antkodon` -> `antykodon`).
5. **Solution Vector Search**: If text vector searches yield no results, searches `solution_vec` to find concepts mentioned in worked solutions.
6. **Fuzzy Trigram Fallback (`_run_fuzzy`)**: As a last resort, applies `pg_trgm` word similarity matching (`text_norm %% query`).
7. **SQL Ranking & Pruning (`_rank_sql`, `_similarity_prune`)**: Computes weighted scores combining `ts_rank_cd`, exact metadata matches, and word similarity, pruning candidate rows that cannot make the requested result page.
8. **In-Process Reranking (`rerank.rerank`)**: Reorders the fetched result window using lexical overlap and quality signals.
9. **Value Aggregation (`?count=`)**: Supports `count=<subject|category|level|ptype|year|month|variant|topic|difficulty>` to compute value distributions over the matched candidate set in a single request.

### REST API Endpoints Reference
- `GET /api` — JSON endpoint directory.
- `GET /api/openapi.json` — Complete OpenAPI 3 schema.
- `GET /api/health` — Database row counts and system health.
- `GET /api/facets` — Available filter values, taxonomies, and entity counts.
- `GET /api/search` — Advanced full-text search with metadata filtering, pagination, and value aggregation (`?count=`).
- `GET /api/suggest` — Predictive query autocomplete suggestions from the token index.
- `POST /api/topic-suggestion` — Community topic correction voting (requires 10 distinct voter hashes).
- `GET /api/paper/{paper_id}` — Complete metadata and all questions for an exam paper in ordered sequence.
- `GET /api/question/{question_id}` — Full question details, answer keys, worked solution options, Markdown HTML rendering, and related questions.
- `GET /pdf/{paper_id}` — Full original exam PDF download.
- `GET /source/{paper_id}/{page}` — Rendered source page PNG image (cached).

---

## 3. `mcp_server.py` — Model Context Protocol Server

### Purpose & Architecture
`src/search_matugen/mcp_server.py` implements the official Model Context Protocol (MCP) server using the official Python `mcp` SDK. It exposes the entire matura.lol search corpus to AI coding agents (Claude Desktop, Claude Code, custom MCP clients) so they can query exams programmatically without scraping HTML pages.

To ensure total consistency, **every MCP tool calls the exact same backend functions as the REST API (`search_matugen.server`)**, guaranteeing that REST and MCP responses always agree.

### Transports & Deployment
1. **Stateless HTTP Streamable Transport (`/mcp`)**: Mounted directly on the FastAPI application (`server.py`) as a raw ASGI route (`mcp_server.mcp_asgi_app`). Designed as stateless (`stateless_http=True`) and read-only, allowing it to sit behind caching CDNs without maintaining per-session state.
2. **Stdio Transport (`run_stdio`)**: Powers the `search-matugen mcp` CLI subcommand for local execution in Claude Desktop or terminal agent environments.

### Tools Exposed
- **`search_questions`**: Full-text search over exam questions.
  - *Parameters*: `query` (str), `subject` (str | None), `category` (str | None), `level` (str | None), `ptype` (str | None), `topic` (str | None), `has` (str | None), `year` (int | None), `sort` (str), `limit` (int), `page` (int).
  - *Returns*: JSON string containing matching questions, metadata, snippets, and pagination info.
- **`get_question`**: Fetch a single question by ID.
  - *Parameters*: `question_id` (str).
  - *Returns*: JSON string with full OCR text, official answer keys, AI solutions, source PDF pages, and image URLs.
- **`get_paper`**: Fetch a complete exam paper.
  - *Parameters*: `paper_id` (str).
  - *Returns*: JSON string with paper metadata and all questions in sequential order.
- **`list_facets`**: Retrieve available filter values and counts.
  - *Parameters*: None.
  - *Returns*: JSON string containing available subjects, categories, levels, ptypes, topics, and year ranges.

### Error Handling & Agent Instructions (`_INSTRUCTIONS`)
- **Error Wrapping**: FastAPI `HTTPException` and internal exceptions are caught and converted into official `ToolError` exceptions, providing clean error messages to AI agents.
- **Agent Instructions**: The server provides explicit system instructions (`_INSTRUCTIONS`) advising agents to query in Polish, use metadata parameters rather than keyword stuffing, prefer tools over HTML scraping, cite question and paper IDs, and correctly distinguish official CKE keys (`source="ocr"`) from enrichment or model-generated solutions.
