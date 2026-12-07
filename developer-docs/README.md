# matura.lol Developer Documentation

Welcome to the official developer documentation for **matura.lol** — a high-performance, read-only full-text search engine and platform over the Polish educational exam corpus (~14 GB across 23,919 PDFs / 12,644 papers, including Egzamin Ósmoklasisty, Gimnazjalny, Matura, vocational qualification sets (~580 codes), and extensive solution enrichments).

This documentation provides an exhaustive, highly detailed, and technically rigorous technical reference for the system architecture, database design, pipeline stages, AI tagging (Jev), and serving layers.

---

## Documentation Index

### Architecture & Pipeline
- [System Architecture & Database Schema](./architecture.md) — Comprehensive design, data flow, PostgreSQL schema (`tsvector`, `pg_trgm`, `ltree`), search query compilation & ranking mechanics, privacy analytics, and Mojo Gate front proxy.
- [Pipeline Stages & Scrapers Guide](./pipeline.md) — Step-by-step technical documentation of the CLI stages (`inventory` through `serve`), command-line flags, JSON/JSONL/ZST artifact formats, and resumable execution.

### Module Reference (`src/search_matugen/`)
- [Core & Utilities (`core.md`)](./modules/core.md) — Configuration (`config.py`), CLI runner (`cli.py`), PostgreSQL connection/schema helper (`db.py`), Mojibake normalization (`normalize.py`), text folding (`textfold.py`), and Markdown / MathML rendering (`markdown.py`).
- [Processing & Extraction (`processing.md`)](./modules/processing.md) — PDF inventorying (`inventory.py`), OCR extraction and Tesseract second pass (`ocr.py`), section header parsing (`sections.py`), question geometry segmentation (`segment.py`), answer/rubric extraction (`answers.py`), and image cropping/WebP optimization (`images.py`).
- [Taxonomy, Jev & Metadata (`taxonomy.md`)](./modules/taxonomy.md) — Informator dział taxonomy parsing (`informator_topics.py`), TypeSafe Jev AI tagging, verification, and reassignment (`jev.py`), hidden meta-tags (`metatags.py`), vocational trade codes (`vocational.py`), and taxonomy/topic engines (`taxonomy.py`, `math_topics.py`, `topics_engine.py`).
- [Search, NLP & Advanced Features (`search.md`)](./modules/search.md) — Natural-language query understanding (`nlq.py`), result reranking (`rerank.py`), AI solution loader (`solutions.py`), paper deduplication (`dedup.py`), native presentation helpers (`native.py`), page slicing (`pages.py`), proxy pool management (`proxies.py`), Mojo front proxy bridge (`front.py`), privacy-respecting analytics (`analytics.py`), and sitemap generation (`sitemap.py`).
- [Server, Loader & API (`server.md`)](./modules/server.md) — PostgreSQL data loader (`load.py`), FastAPI REST API & web frontend (`server.py`), and MCP stateless HTTP/stdio server (`mcp_server.py`).

---

## Development Environment & Runbook

### Prerequisites & Setup
- **Python**: Version ≥ 3.13, managed exclusively via `uv`.
- **Environment Cache**: When operating inside firejail, set `$UV_CACHE_DIR = $PWD/.uv-cache` prior to executing `uv run` (the global uv cache is read-only).
- **Database Service**: PostgreSQL container (`search-matugen-pg`, listening on port 5433). Start or stop the container using helper scripts:
  ```bash
  scripts/db-up.sh
  scripts/db-down.sh [--rm]
  ```
- **Testing**: Run offline unit tests with:
  ```bash
  uv run pytest
  ```
- **Linting & Formatting**: Enforce code style with Ruff:
  ```bash
  uv run ruff check src tests
  ```

### Pipeline Execution
Execute pipeline stages using the CLI runner:
```bash
uv run search-matugen <stage> [--limit N] [--jobs N] [--recompute] [--only-subject S] …
```

### Local Serving & Development Server
- **FastAPI / Python Standalone**:
  ```bash
  uv run search-matugen serve --host 127.0.0.1 --port 8090
  ```
- **Mojo Gate Front Proxy Integration**:
  When `MATURA_SERVE_MOJO=1` (default in production scripts), `serve` launches the [Mojo Gate](https://github.com/morawskidotmy/mojo-gate) epoll front proxy on `--port` and proxies requests to the Python app on port + 3.
- **MCP Server (stdio)**:
  ```bash
  uv run search-matugen mcp
  ```
