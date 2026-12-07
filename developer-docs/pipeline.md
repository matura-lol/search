# Pipeline Stages & Scrapers Guide

The `search-matugen` CLI (`src/search_matugen/cli.py`) orchestrates the end-to-end data ingestion, processing, OCR enhancement, geometric segmentation, AI tagging (Jev), image generation, and database loading pipeline. Each stage reads intermediate artifacts from prior stages and writes structured JSON or ZST-compressed JSONL files under `data/`.

---

## Stage Execution Order

```
inventory → ocr → ocr-tesseract → segment → math-import → site-import
→ informator-import → jev-tag → jev-check → jev-reassign
→ images → load → sitemap → serve / mcp
```

---

## Detailed Pipeline Stage Reference

### 1. Inventory (`inventory.py`)
- **Command**: `uv run search-matugen inventory`
- **Purpose**: Recursively walks the raw corpus directory (`arkusze/`), parses paper metadata (subject, category, level, year, month, variant) from directory paths and filenames, pairs exam PDFs with official answer key PDFs, computes SHA256 hashes of source files, and outputs `data/inventory.json`.

### 2. OCR & Extraction (`ocr.py`)
- **Command**: `uv run search-matugen ocr [--limit N] [--jobs N] [--recompute] [--only-subject S] [--with-tesseract]`
- **Purpose**: Extracts text layers, line boxes, and layout geometry from every PDF page using PyMuPDF. Results are cached per page under `data/cache/ocr/<sha[:2]>/<sha>.json.gz`.
- **Second Pass (`ocr-tesseract`)**: Runs Tesseract OCR specifically on scanned, empty-text image pages to recover legacy rasters.

### 3. Section Parsing & Segmentation (`sections.py`, `segment.py`)
- **Command**: `uv run search-matugen segment [--limit N] [--only-subject S] [--recompute]`
- **Purpose**: Detects task marker headers (`Zadanie N[.M]`, `Temat N`), slices document pages into discrete question records (recording page/y bounding box spans, points, question types, and image requirements), and outputs `data/segments/<paper>.json`.

### 4. Answer & Rubric Extraction (`answers.py`)
- **Purpose**: Parses official answer key PDFs to extract correct options, numeric values, and CKE marking criteria (`Zasady oceniania`).

### 5. Curated & Static Importers
- **`math-import` (`math_import.py`)**: Imports curated math indexing dataset (`dataset/matematyka/index.json`) into `data/math_import.json`.
- **`site-import` (`site_import.py`)**: Imports combined site/SVG problem bank (`dataset/combined/problems.jsonl`, category `zbiory`) and mirrors `.svgz`/`.svg` visual assets into `data/images/`.

### 6. Informator Topics & Jev AI Tagging (`informator_topics.py`, `jev.py`)
- **`informator-import`**: Parses official `informator-maturalny` PDFs into subject dział taxonomies (`data/jev/informator_topics.json`).
- **`jev-tag`**: Executes TypeSafe Jev model (`jev-1.13`) on every question (asking ~16 atomic Choice/Score/Noul questions against the informator taxonomy) to build capability vectors, discrete problem groups (`topic · method · difficulty · capability bits`), and hidden machine meta-tags (`data/jev/tags.jsonl`). Fully resumable, reading straight from PostgreSQL.
- **`jev-check` & `jev-reassign`**: Verifies whether stored answers and solutions match their tasks (`data/jev/mismatches.jsonl`) and reassigns orphan answers to corresponding questions via a greedy one-to-one confirmation pass.

### 7. Image Pre-computation (`images.py`)
- **Command**: `uv run search-matugen images [--limit N] [--jobs N] [--recompute] [--optimize]`
- **Purpose**: Precomputes one WebP image per question into `data/images/` (math clipped via PNGs, text cut directly from source PDFs). The `--optimize` flag re-encodes existing WebP images to minimize storage size.

### 8. Database Loading (`load.py`)
- **Command**: `uv run search-matugen load [--limit N]`
- **Purpose**: Bulk COPYs inventory, segments, math, site, and the enrichment datasets into PostgreSQL, folds `tags.jsonl` tags into `questions`, generates `search_vec` columns, and denormalizes facets for zero-join queries.

### 9. Sitemap & Serving (`sitemap.py`, `server.py`, `mcp_server.py`)
- **`sitemap`**: Writes static XML sitemaps (`sitemap.xml`, `sitemap-papers.xml`, `sitemap-questions-N.xml`) to `data/sitemap/`.
- **`serve`**: Starts the FastAPI web server and REST API (with optional Mojo front proxy on `MATURA_SERVE_MOJO=1`).
- **`mcp`**: Runs the stateless MCP server over stdio for local agents and Claude Desktop integration.
