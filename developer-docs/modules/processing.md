# Processing & Extraction Modules Reference

This document provides exhaustive technical documentation for the core PDF processing, OCR text extraction, section parsing, question segmentation, answer key extraction, and image pre-computation modules in `search_matugen`.

---

## Module Index

1. [`inventory.py`](#1-inventorypy) — Corpus scanning, directory walking, metadata parsing, and exam/key pairing.
2. [`ocr.py`](#2-ocrpy) — Dual-pass PDF text extraction (embedded text layer + Tesseract OCR fallback) with Gzip JSON caching.
3. [`sections.py`](#3-sectionspy) — Robust regex marker detection (`Zadanie N[.M]`, `Temat N`, `Task N`, etc.) and document slicing.
4. [`segment.py`](#4-segmentpy) — Geometric question extraction, span calculation, type classification, and segment serialization.
5. [`answers.py`](#5-answerspy) — CKE answer key extraction, tabular keys, inline answer matching, and rubric parsing.
6. [`images.py`](#6-imagespy) — WebP pre-computation, math SVG/PNG clipping, PDF rendering/cropping, and storage optimization.

---

## 1. `inventory.py`

### Purpose & Architecture
`inventory.py` is the entry point of the pipeline. It recursively walks the 14 GB `arkusze/` directory, discovers examination papers and ancillary files, classifies them by kind (`exam`, `answer`, `transcript`), extracts semantic metadata from directory names and paths, pairs exams with their official answer keys (`-odpowiedzi` or `-zasady-oceniania`), computes cryptographic SHA256 hashes for deduplication and cache indexing, and serializes the state to `data/inventory.json`.

Subsequent pipeline stages rely exclusively on `inventory.json` so they never need to re-walk the filesystem or re-hash files.

### Key Data Structures & Dataclasses

#### `PdfRecord`
Represents an individual PDF file found within an exam directory:
```python
@dataclass
class PdfRecord:
    dir_name: str
    filename: str
    rel_path: str
    kind: str      # 'exam' | 'answer' | 'transcript'
    sha256: str
    size: int
    seq: int       # Sequence index for duplicate suffixes (e.g., -2, -3)
```

#### `Paper`
Represents a unified examination paper entity grouping its associated files:
```python
@dataclass
class Paper:
    id: str
    dir_name: str
    subject: str
    subject_label: str
    category: str
    year: int
    month: str | None
    level: str | None
    variant: str | None
    seq: int
    exam_pdf: str | None = None
    key_pdf: str | None = None
    transcript_pdf: str | None = None
    source_sha256: str | None = None
    files: list[PdfRecord] = field(default_factory=list)
```

### Suffix & Metadata Extraction Heuristics
- **Kind Suffixes**: Directory names ending in `-odpowiedzi` or `-zasady-oceniania` are classified as `answer` keys. Names ending in `-transkrypcja` are classified as `transcript`. All other PDFs are classified as `exam`.
- **Sequence Suffixes**: Duplicate directories (e.g., `...-2`, `...-3`) are stripped prior to kind detection to correctly identify answer keys associated with alternative exam sessions or variants.
- **Category Keywords**: Path segments are matched against prioritized keywords (`informator-zawodowy`, `informator-maturalny`, `egzamin-osmoklasisty`, `egzamin-gimnazjalny`, `egzamin-zawodowy`, `probna`, `przykladowy`, `matura`, `tablice`) to assign a standardized category. If unmatched, it defaults to `inne`.
- **Subject Normalization**: Subjects are scanned against a longest-first prefix array (`jezyk-polski-i-matematyka`, `matematyczno-przyrodniczy`, `historia-i-wos`, `jezyk-angielski`, `matematyka`, `biologia`, `chemia`, `fizyka`, etc.) to prevent prefix collision (e.g., ensuring `jezyk-polski` does not swallow `jezyk-polski-i-matematyka`).

### Inventory JSON Schema (`data/inventory.json`)
```json
{
  "root": "/path/to/arkusze",
  "total_papers": 12644,
  "total_files": 23919,
  "papers": [
    {
      "id": "matematyka-2024-maj-rozszerzona",
      "dir_name": "matematyka-2024-maj-rozszerzona",
      "subject": "matematyka",
      "subject_label": "matematyka",
      "category": "matura",
      "year": 2024,
      "month": "maj",
      "level": "rozszerzona",
      "variant": null,
      "seq": 0,
      "exam_pdf": "matematyka/2024/matematyka-2024-maj-rozszerzona.pdf",
      "key_pdf": "matematyka/2024/matematyka-2024-maj-rozszerzona-odpowiedzi.pdf",
      "transcript_pdf": null,
      "source_sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
      "files": [
        {
          "dir_name": "matematyka-2024-maj-rozszerzona",
          "filename": "matematyka-2024-maj-rozszerzona.pdf",
          "rel_path": "matematyka/2024/matematyka-2024-maj-rozszerzona.pdf",
          "kind": "exam",
          "sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
          "size": 1048576,
          "seq": 0
        }
      ]
    }
  ]
}
```

---

## 2. `ocr.py`

### Purpose & Architecture
`ocr.py` extracts text layers, word/line bounding boxes, and metadata from every PDF page in the corpus. To balance throughput with accuracy across legacy and modern PDFs, it operates in two distinct passes:
1. **Embedded Pass (`run()`)**: Fast extraction using PyMuPDF (`fitz`) to read native PDF text layers.
2. **Tesseract Second Pass (`run_tesseract()`)**: Re-visits pages flagged as `empty`, renders them to grayscale bitmaps at `OCR_DPI` (150 DPI), and runs Tesseract OCR (`pol+eng`, `--oem 1 --psm 6`) to recover text.

### Caching Mechanism
Extracted per-file documents are serialized and compressed using Gzip (`json.dump` with compact separators) and stored under:
```
data/cache/ocr/<sha[:2]>/<sha>.json.gz
```
Additionally, a compact summary cache (`data/cache/ocr_meta.json`) caches `(page_count, engine)` tuples for all processed SHAs to accelerate multi-stage pipeline checks.

### Garbled Layer & Noise Heuristics
- **Garbled Type 3 Fonts (`_looks_garbled`)**: Detects legacy PDFs whose Type 3 fonts lack ToUnicode mapping, resulting in control-character strings (e.g., control code ratio > 5%).
- **Shift-Decoded Legacy Fonts (`_shift_decode_text`)**: Handles legacy PDFs with ASCII-shifted custom encodings (where characters are shifted by `0x1D`), automatically reversing the shift if decoded text reveals valid Polish task markers (`Zadanie`).
- **Watermark-Only Noise (`_only_noise`)**: Some scanned papers frequently embed a text layer containing solely a watermark footer (e.g., website URL). `_only_noise` detects these using `_NOISE_LINE_RE` and forces the page engine to `empty`, enabling Tesseract to recover the actual content.

---

## 3. `sections.py`

### Purpose & Architecture
`sections.py` implements regular expression matching and layout heuristics to detect task and section headers (`Zadanie N[.M]`, `Temat N`, `Task N`, `Przykładowe zadanie N`, `Zad. (...)`, etc.) across exam papers and answer keys.

### Key Regex Patterns
- **Standard Tasks**: `MARKER_RE` matches `Zadanie 1`, `Zadanie 3.2`, capturing optional point allocations like `(2 pkt)` or `(1 punkt)`.
- **Essay/Composition Topics**: `TEMAT_RE` matches `Temat 1.` common in extended humanities and Polish exams.
- **Bilingual Tasks**: `TASK_RE` matches `Task 1. (5 points)`.
- **Vocational Examples**: `EXAMPLE_RE` (`Przykładowe zadanie N`) and `PRACTICAL_RE` (`Zadanie egzaminacyjne`).
- **Bare Point Tasks**: `BARE_ZAD_RE` matches trial papers that number tasks solely by points (`Zad. (1 pkt)`).
- **Part Breaks**: `ARKUSZ_RE` detects uppercase cover headers (`ARKUSZ I`, `ARKUSZ II`) to prevent questions from bleeding across exam parts.
- **Answer Spaced Rules**: `_ANSWER_RULE_RE` matches horizontal ruled lines (dots, underscores, dashes) marking blank writing space, allowing segment slicers to terminate image crops cleanly.

---

## 4. `segment.py`

### Purpose & Architecture
`segment.py` takes the extracted OCR pages and markers for a paper, slices the document into individual questions, records precise geometric page and `y`-coordinate spans (for bounding box image extraction), classifies question types, detects whether a question requires an accompanying figure/image, and serializes the result to `data/segments/<paper_id>.json`.

### Question Classification (`_classify`)
- **`true_false`**: Triggered when text contains phrases like `"oceń prawdziwość"` or matching true/false boolean patterns (`p ... f`).
- **`closed`**: Triggered when options (`A`, `B`, `C`, `D`) appear at line starts, `"wybierz"` is present, or key answer length is $\le 1$.
- **`open`**: Default classification for free-response, calculation, and essay questions.

### `needs_image` Heuristics
Evaluates whether a question references visual artifacts (`na rysunku`, `na wykresie`, `rysunek przedstawia`, `z wykresu`, `na fotografii`, `na schemacie`) and excludes self-drawing tasks (`naszkicuj`, `narysuj`, `sporządź`, `przerysuj`).

### Segment JSON Schema (`data/segments/<paper>.json`)
```json
{
  "paper_id": "matematyka-2024-maj-rozszerzona",
  "subject": "matematyka",
  "category": "matura",
  "year": 2024,
  "level": "rozszerzona",
  "questions": [
    {
      "id": "matematyka-2024-maj-rozszerzona/zad/1",
      "paper_id": "matematyka-2024-maj-rozszerzona",
      "number": "1",
      "parent": "1",
      "sort": 1.0,
      "points": 1,
      "page_from": 1,
      "page_to": 1,
      "y_from": 120.5,
      "y_to": 245.0,
      "text": "Zadanie 1. (1 pkt)\nDana jest funkcja f określona wzorem...",
      "needs_image": false,
      "answer": "B",
      "answer_text": "Prawidłowa odpowiedź: B",
      "answer_page": 5,
      "ptype": "closed"
    }
  ]
}
```

---

## 5. `answers.py`

### Purpose & Architecture
`answers.py` parses official CKE answer key PDFs. It supports two primary formats:
1. **Marker-Based Keys**: Standard keys sharing the exam's `Zadanie N[.M]` structure.
2. **Tabular Keys (`find_markers_tabular`, `parse_key_columns`)**: Used by older ~2010s "Model odpowiedzi i schemat oceniania" documents (common in geography, biology, chemistry, history) which lack `Zadanie` headings and use 4-column tables (`Nr zad. | Poprawna odpowiedź | Pkt | Kryterium oceniania`) or 2-column numeric tables (`1 | B`).

### Answer Extraction Heuristics
- **Explicit Inline Hints (`_LETTER_HINT`)**: Matches regex patterns like `Odpowiedź prawidłowa: C` or `Answer: B`.
- **Solo Letters (`_SOLO_LETTER`)**: Fallback extraction for concise key cells containing single option letters.
- **Multi-Option Parsing (`_MULTI`)**: Extracts comma-separated option lists (e.g., `A, C, D`).

---

## 6. `images.py`

### Purpose & Architecture
`images.py` precomputes one optimized WebP image per question to be served by the web frontend and API. 

### Sources & Cropping Mechanics
1. **Pre-clipped Math PNGs**: For mathematics papers, pre-clipped PNGs from the legacy `matugen` repository (`app/public/problems/<paper_id>__zad<base>.png`) are directly converted to WebP.
2. **PDF Bounding Box Crops (`_crop_from_pdf`)**: For all other papers, images are cropped directly from the source exam PDF using the page and `y`-coordinate bounds (`page_from`, `page_to`, `y_from`, `y_to`) computed during segmentation, applying a 30 pt left margin and padding.

### Post-Processing & Storage Optimization (`optimize`)
- **Trimming & Rescaling**: Images are trimmed (`_trim`) to remove surrounding whitespace, rescaled (`_cap_width`) to a maximum width of 1400 px (or 1100 px in the optimization pass), and encoded as WebP (quality 82, method 6).
- **Storage Optimization Pass**: `images --optimize` re-encodes existing WebP images in place at quality 76 when files exceed 25 KB, yielding significant storage savings across hundreds of thousands of precomputed question assets.

---
*For details on how these processed segments and images are indexed into PostgreSQL and served over REST/MCP, refer to `developer-docs/modules/core.md` and `developer-docs/modules/server.md`.*
