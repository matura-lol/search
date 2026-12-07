# Core Module Architecture (`search_matugen`)

This document provides exhaustive technical documentation for the foundational core modules of **search-matugen** (`matura.lol`), located under `src/search_matugen/`. 

These modules establish the base architectural layer of the system: configuration management, command-line interface orchestration, PostgreSQL database schema definition and connection pooling, text normalization & legacy mojibake repair, high-performance Unicode folding with optional Mojo acceleration, and custom Markdown-to-MathML rendering for mathematical exam solutions.

---

## Module Index

1. [`__init__.py`](#__init__py) — Package Initialization and Versioning
2. [`config.py`](#configpy) — Configuration Constants, Paths, Environment Variables, and DSN Rules
3. [`cli.py`](#clipy) — CLI Argument Parsing, Subcommand Dispatch, and Pipeline Control
4. [`db.py`](#dbpy) — PostgreSQL Schema, DDL, Connection Pooling, and Analytics Repositories
5. [`normalize.py`](#normalize.py) — Text Sanitization, Legacy CP1250 Mojibake Repair, and Search Folding
6. [`textfold.py`](#textfoldpy) — Native Mojo Acceleration for Search Text Folding
7. [`markdown.py`](#markdownpy) — Custom Solution Markdown Parser and MathML Conversion

---

## `__init__.py`

### Purpose and Role
The `__init__.py` file defines the root package namespace and exposes package-level versioning metadata consumed across the pipeline and server components.

### Implementation Details
```python
"""matura.lol — searchable index of Polish exam papers."""

__version__ = "0.1.0"
```

---

## `config.py`

### Purpose and Architecture
`config.py` centralizes path resolution, environment variable overrides, database connection strings, and OCR tuning parameters. It is imported by all downstream ingestion scripts, pipeline stages, database drivers, and web services.

### Path Constants & Repository Rooting
- `PROJECT_ROOT`: Resolved as `Path(__file__).resolve().parents[2]` (pointing to the root workspace directory).
- `DATA_ROOT`: `{PROJECT_ROOT}/data` — stores ephemeral runtime data, cache artifacts, images, and sitemaps.
- `WEB_ROOT`: `{PROJECT_ROOT}/web` — static frontend assets (HTML, CSS, client-side JS).
- `ARKUSZE_ROOT`: Source PDF corpus directory. Overridable via `SEARCH_MATUGEN_ARKUSZE` environment variable (defaults to `PROJECT_ROOT.parent / "arkusze"`).
- `MATUGEN_ROOT`: External asset source directory. Overridable via `SEARCH_MATUGEN_MATUGEN` environment variable (defaults to `PROJECT_ROOT.parent / "matugen"`).

### Generated Artefacts & Storage Directories
- `CACHE_ROOT`: `{DATA_ROOT}/cache`
- `OCR_ROOT`: `{CACHE_ROOT}/ocr` — cached page text and geometry JSON blobs.
- `IMAGES_ROOT`: `{DATA_ROOT}/images` — precomputed WebP question and solution crops.
- `PAGES_ROOT`: `{DATA_ROOT}/pages`
- `SITEMAP_ROOT`: `{DATA_ROOT}/sitemap` — pre-rendered XML sitemaps.
- `SOLUTIONS_ROOT`: `{PROJECT_ROOT}/solutions` — model-generated AI solutions tracked in Git.

### Environment Variables & DSN Rules
- `SEARCH_MATUGEN_DSN`: Overrides the default PostgreSQL connection string.
- `MATURA_LOL_SITE_URL`: Public origin URL for canonical URLs, Open Graph tags, and sitemaps (defaults to `https://matura.lol`).
- `DEFAULT_DSN`: 
  ```python
  "postgresql://matugen:matugen_dev_pw@127.0.0.1:5433/search_matugen"
  ```
- `dsn()` function: Returns `os.environ.get("SEARCH_MATUGEN_DSN", DEFAULT_DSN)`.

### OCR Tuning Constants
- `OCR_DPI = 200`: Rasterization resolution for PDF page rendering.
- `OCR_LANGS = "pol+eng"`: Tesseract language packs for Polish text and English scientific notation.
- `FORMULA_CONF = 0.6`: Minimum confidence threshold for formula detection.
- `MIN_EMBEDDED_WORDS = 40`: Threshold of embedded text tokens below which a PDF page is classified as scanned and routed to Tesseract OCR.
- `TEXT_DOC_AVG_WORDS = 5`
- `MAX_IMAGE_PAGE_FRACTION = 0.5`

---

## `cli.py`

### Purpose and Architecture
`cli.py` implements the command-line entry point (`search-matugen` executable) using `argparse`. Every pipeline stage maps 1:1 to a subcommand, reading data produced by preceding stages and persisting results to JSON intermediates or PostgreSQL.

### Subcommand Directory & Pipeline Sequence
The pipeline execution order follows:
`inventory → ocr → ocr-tesseract → segment → math-import → site-import → informator-import → jev-tag → jev-check → jev-reassign → images → load → serve`

### Argument Parsers & Subcommand Specifications
1. **`inventory`**: Scans `arkusze/` and snapshots metadata into `data/inventory.json`.
2. **`ocr`**: Extracts text and line geometry from every PDF. Arguments: `--limit`, `--jobs`, `--recompute`, `--only-subject`, `--with-tesseract`.
3. **`ocr-tesseract`**: Second pass OCR over scanned pages only. Arguments: `--limit`, `--jobs`, `--only-subject`.
4. **`segment`**: Splits papers into discrete questions and answers. Arguments: `--limit`, `--only-subject`, `--recompute`.
5. **`math-import`**: Imports curated math rows.
6. **`site-import`**: Imports site/SVG problems.
7. **`informator-import`**: Parses informator-maturalny PDFs into official per-subject dział taxonomies.
8. **`jev-tag`, `jev-check`, `jev-reassign`**: TypeSafe Jev tagging, answer verification, and orphan remapping via OpenCode Zen API (`model jev-1.13`). Arguments: `--jobs`, `--only-subject`, `--category`, `--max-questions`, `--force`, `--model`, `--api-key`.
9. **`images`**: Precomputes question WebP crop images. Arguments: `--limit`, `--jobs`, `--recompute`, `--optimize`.
10. **`load`**: Loads inventory, segments, and enrichments into PostgreSQL, building search vectors. Arguments: `--limit`.
11. **`sitemap`**: Generates static XML sitemaps under `data/sitemap/`. Arguments: `--out`.
12. **`serve`**: Runs the search web app. Builds native Mojo front proxy (`fast_normalize`) when available and launches uvicorn or Mojo proxy. Arguments: `--host`, `--port`, `--reload`, `--no-mojo`, `--upstream-port`.
13. **`usage`**: Prints site usage analytics. Arguments: `--days`.
14. **`mcp`**: Runs the Model Context Protocol (MCP) server over stdio.

---

## `db.py`

### Purpose and Architecture
`db.py` manages PostgreSQL schema creation, GIN / GiST indexing, connection management, connection pooling via `psycopg_pool`, and analytic data repositories.

### PostgreSQL Extensions
- `pg_trgm`: Provides trigram similarity matching and typo correction (`gin_trgm_ops`).
- `ltree`: Models hierarchical educational topic paths for subtree filtering (`<@` and `~`).

### Database Schema DDL
1. **`papers`**: Stores examination paper metadata (`id`, `dir_name`, `subject`, `subject_label`, `category`, `year`, `month`, `level`, `variant`, `seq`, `exam_pdf`, `key_pdf`, `transcript_pdf`, `source_sha256`, `page_count`, `engine`, `question_count`, `duplicate_of`).
2. **`files`**: Tracks raw file hashes (`sha256`, `rel_path`, `size`, `kind`, `seen`).
3. **`questions`**: Core table storing questions, normalized text, answers, solutions, hierarchical topics, generated search vectors (`text_vec`, `meta_vec`, `solution_vec`), metadata tags, and difficulty scores.
4. **`search_token`**: Distinct tokens extracted from `text_norm` for fast typo correction and trigram ranking.
5. **`corpus_meta`**: Key-value metadata store (`loaded_at` timestamp).
6. **`question_group`**: Precomputed problem clusters based on Jev signatures (`topic · method · difficulty · capability bits`).
7. **`question_topic_vote` & `question_user_topic`**: Community categorization votes surviving corpus reloads.
8. **`analytics_daily` & `analytics_unique`**: Privacy-respecting daily page views, search counts, and salted per-day IP hashes (no cross-day linking).

### Connection Management & Pooling
- `connect(dsn: str | None = None) -> psycopg.Connection`: Establishes a direct autocommit connection using `psycopg`.
- `pooled()` context manager: Borrows a connection from a per-process `ConnectionPool` (max size 16) with automatic session reset (`RESET ALL`) to prevent leakage of session-level settings like `pg_trgm.word_similarity_threshold`.
- PID isolation (`_pool_pid == os.getpid()`) ensures thread and process safety across fork/spawn boundaries.

### Schema Maintenance Functions
- `init_tables(conn)`: Executes `TABLES_SCHEMA`.
- `create_indexes(conn)`: Executes `INDEXES_SCHEMA`.
- `drop_indexes(conn)`: Executes `DROP_INDEXES_SCHEMA`.
- `recreate(conn)`: Drops and rebuilds core tables.
- `truncate(conn)`: Cascading truncation of corpus tables.
- `refresh_tokens(conn)`: Rebuilds `search_token` with `work_mem = '256MB'` and trigram GIN indexes.
- `fetch_facets(conn)`: Aggregates distinct facet counts for subjects, categories, levels, ptypes, difficulties, methods, years, and topics.

---

## `normalize.py`

### Purpose and Architecture
`normalize.py` handles text preprocessing, sanitization, legacy CP1250 mojibake repair, display cleanup, artifact removal, and search token folding.

### Sanitization & Safe Tokenization
- `sanitize_text(value, limit=200)`: Coerces input to a string, strips NUL/control characters, replaces carriage returns and tabs with spaces, and slices to `limit`.
- `safe_token(value, allowed=None, limit=40)`: Validates untrusted request parameters against `_SAFE_TOKEN_RE` (`^[0-9a-ząćęłńóśźż-]{1,40}$`) to prevent SQL injection.

### Legacy CP1250 Mojibake Repair (`fix_mojibake`)
Older CKE PDFs (pre-2015) encode cp1250 bytes extracted as Latin-1 (e.g., `zdaj¹cy`, `nale¿y`, `wyranie`).
- **Strong Hints (`_STRONG_HINTS`)**: Characters like `\u00bf`, `\u00ea`, `\u009c`, etc., immediately trigger mojibake repair.
- **Weak Hints (`_WEAK_HINTS`)**: Characters like `¹` (`\u00b9`) and `³` (`\u00b3`) are legitimate superscripts (`cm³`), so they only count as weak evidence when no real Polish letters are present (`weak >= 2 and real <= 1`).
- **Digit Mapping**: Maps isolated ASCII `3` to `ł` and `1` to `ą` when mojibake markers are present.

### Display Cleanup (`clean_display`)
- Repairs mojibake, normalizes to NFC (preserving superscripts like `cm³`), normalizes em/en dashes, strips control characters, removes ruled-line / fill-in OCR noise (`_ARTIFACT_LINE_RE`, `_ARTIFACT_RUN_RE`, `_SPACED_DOTS_RE`), filters watermarks and footers (`_NOISE_LINE_RE`), and collapses excessive whitespace (`tidy_whitespace`).

### Search Text Folding (`search_text`)
- Repairs mojibake, applies NFKD decomposition, strips combining diacritical marks via `_COMBINING_TABLE`, folds special characters (`ł` -> `l`, `ø` -> `o`, `đ` -> `d`), converts to lowercase, and strips non-word characters (`_NON_WORD_RE`), yielding clean space-separated tokens for PostgreSQL `tsvector` indexing.

---

## `textfold.py`

### Purpose and Architecture
`textfold.py` provides an optional, high-performance native Mojo implementation (`textfold_native`) for `normalize.search_text`. 

### Dynamic Compilation & Caching
- **Table Generation (`build_table`)**: Computes a 4-character slot for every Basic Multilingual Plane (BMP) codepoint using the same folding rules as Python.
- **Library Caching (`_library_for`)**: Hashes the source code of `src/mojo/textfold.mojo` combined with the folding table using SHA-256 (first 16 hex chars) to produce a unique shared library name (`textfold_native_<digest>.so`).
- **Compilation**: Invokes the Mojo compiler (`mojo build -O3 --emit shared-lib`) via `subprocess` if the library does not exist.
- **Integration (`enable`)**: Dynamically loads the compiled `.so` module using `importlib.util` and hooks `normalize._native_fold = fold`. If the toolchain is missing or compilation fails, it degrades gracefully to the pure Python folding path.

---

## `markdown.py`

### Purpose and Architecture
`markdown.py` is a specialized lightweight Markdown-to-HTML parser designed for solution bodies, explanation texts, and worked examples from the enrichment formats.

### Security & Sanitization
- **Strict Escaping**: Input text is HTML-escaped (`html.escape`) *before* inline markup parsing and URL validation are applied, preventing XSS and injection attacks.
- **Fenced Code Protection**: Fenced code blocks (` ```lang `) are extracted and protected first using opaque tokens (`\x01C{i}\x01`), ensuring that LaTeX expressions, backticks, or markup inside code snippets are never interpreted.
- **URL & Image Validation**: Links are validated against `_SAFE_URL` (`http://`, `https://`, `mailto:`, `/`, `#`). Images are strictly validated against `_LOCAL_IMAGE` (`^/img/[A-Za-z0-9._/-]+$`) prohibiting path traversal (`..`).

### LaTeX to MathML Conversion
- **Delimiter Support**: Recognizes four LaTeX delimiters: `$$...$$`, `\[...\]`, `\(...\)`, and `$...$`.
- **MathML Rendering**: Converts extracted TeX expressions to native MathML using `latex2mathml.converter`. If conversion fails, it gracefully falls back to `<code class="math-raw">{html.escape(tex)}</code>`.
- **Placeholder Splice**: Replaces math expressions with opaque tokens (`\x00B{i}\x00` for display blocks, `\x00I{i}\x00` for inline spans) during parsing, and splices the rendered MathML back into the final HTML output.

### Supported Markdown Syntax
- Headings (`#` to `######`)
- Bold (`**...**`, `__...__`)
- Italic (`*...*`, `_..._`)
- Inline code (`` `...` ``)
- Fenced code blocks (` ``` `)
- Links (`[text](url)`)
- Images (`![alt](src)`)
- Blockquotes (`> ...`)
- Unordered lists (`-`, `*`, `+`) and ordered lists (`1.`, `1)`)
- Tables (`| col | col |` with separator line)
- Horizontal rules (`---`, `***`, `___`)
