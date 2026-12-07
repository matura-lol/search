"""Per-page OCR / text-layer extraction for every PDF in the corpus.

Two passes keep the corpus tractable:

* the **embedded pass** reads the PDF text layer (fast, exact) and is the
  default — pages without any text layer are recorded as ``empty``;
* the **Tesseract pass** re-visits only those ``empty`` pages, renders them at
  ``OCR_DPI`` and fills in OCR lines.

Results are cached by file sha256, so duplicate PDFs are extracted once and
the Tesseract pass can be run later/in the background without redoing text
extraction.
"""

from __future__ import annotations

import gzip
import json
import os
import shutil
import sys
from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import pymupdf

from search_matugen import config, inventory, normalize

try:  # optional at import time for text-only environments
    import pytesseract
    from PIL import Image
except Exception:  # pragma: no cover
    pytesseract = None  # type: ignore[assignment]
    Image = None  # type: ignore[assignment]


def tesseract_available() -> bool:
    return shutil.which("tesseract") is not None and pytesseract is not None


def cache_path(sha256: str, root: Path | None = None) -> Path:
    root = root or config.OCR_ROOT
    return root / sha256[:2] / f"{sha256}.json.gz"


def _cache_roots() -> list[Path]:
    """Cache roots in preference order.

    The default is the embedded/Tesseract cache only. Setting
    ``SEARCH_MATUGEN_OCR_SOURCE=mistral`` prefers the parallel Mistral OCR
    cache (``mistral-ocr`` stage), falling back to the default per PDF —
    an opt-in override; the standard pipeline never reads it otherwise.
    """
    roots = [config.OCR_ROOT]
    if os.environ.get("SEARCH_MATUGEN_OCR_SOURCE") == "mistral":
        roots.insert(0, config.CACHE_ROOT / "ocr-mistral")
    return roots


def _embedded_lines(page: pymupdf.Page) -> list[dict[str, Any]]:
    lines: list[dict[str, Any]] = []
    data = page.get_text("dict")
    for block in data.get("blocks", []):
        for line in block.get("lines", []):
            text = "".join(span.get("text", "") for span in line.get("spans", []))
            if not text.strip():
                continue
            x0, y0, x1, y1 = line["bbox"]
            lines.append({"b": [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)],
                          "t": text.strip()})
    return lines


def _looks_garbled(lines: list[dict[str, Any]]) -> bool:
    """True when a text layer is unusable (Type3 fonts with no ToUnicode map).

    Such legacy PDFs extract as runs of control characters rather than text;
    keeping them would produce unsearchable questions, so the page is treated
    as empty and handed to the Tesseract pass instead.
    """
    text = "".join(line.get("t", "") for line in lines)
    if len(text) < 60:
        return False
    controls = sum(1 for ch in text if _is_control(ch))
    return controls >= 20 and controls / len(text) > 0.05


def _is_control(ch: str) -> bool:
    code = ord(ch)
    return (code < 32 and ch not in "\t\n\r") or 0x7F <= code <= 0x9F


# Some legacy PDFs embed a custom-encoded font whose ToUnicode maps the
# intended ASCII to ``code + 0x1D`` (``=DGDQLH`` decodes to ``Zadanie``).
# That text layer looks like control-character garbage to `_looks_garbled`,
# but it is fully recoverable, so decode it instead of falling back to OCR.
_SHIFT = 0x1D


def _shift_decode_text(text: str) -> str:
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        if code < 0x7F:
            shifted = code + _SHIFT
            out.append(chr(shifted) if shifted < 0x7F else ch)
        else:
            out.append(ch)
    return "".join(out)


def _looks_shifted(lines: list[dict[str, Any]]) -> bool:
    """True when a garbled layer is ASCII-shifted and decodes to real Polish."""
    text = "".join(line.get("t", "") for line in lines)
    if len(text) < 40:
        return False
    decoded = _shift_decode_text(text)
    # A page may carry just one heading, and normal pages often carry a plain
    # "Arkusz" header alongside shifted body text. Any "zadanie" that appears
    # only after decoding is the discriminator.
    return decoded.lower().count("zadanie") > text.lower().count("zadanie")


def _ocr_lines(page: pymupdf.Page, dpi: int, langs: str) -> list[dict[str, Any]]:
    if not tesseract_available():
        return []
    os.environ.setdefault("OMP_THREAD_LIMIT", "1")
    zoom = dpi / 72.0
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY, alpha=False)
    image = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    data = pytesseract.image_to_data(image, lang=langs, output_type=pytesseract.Output.DICT,
                                     config="--oem 1 --psm 6")
    scale = 72.0 / dpi
    grouped: dict[tuple[int, int, int], dict[str, Any]] = {}
    for i in range(len(data["text"])):
        word = str(data["text"][i]).strip()
        if not word or str(data["conf"][i]).strip() in {"-1", ""}:
            continue
        key = (int(data["block_num"][i]), int(data["par_num"][i]), int(data["line_num"][i]))
        x, y = int(data["left"][i]), int(data["top"][i])
        w, h = int(data["width"][i]), int(data["height"][i])
        box = [x * scale, y * scale, (x + w) * scale, (y + h) * scale]
        entry = grouped.setdefault(key, {"b": box, "words": []})
        entry["words"].append(word)
        entry["b"] = [min(entry["b"][0], box[0]), min(entry["b"][1], box[1]),
                      max(entry["b"][2], box[2]), max(entry["b"][3], box[3])]
    return [
        {"b": [round(v, 2) for v in grouped[key]["b"]], "t": " ".join(grouped[key]["words"])}
        for key in sorted(grouped)
    ]


def _only_noise(lines: list[dict[str, Any]]) -> bool:
    """True when every line is page furniture (a watermark, page footer).

    Some scanned papers carry a text layer holding nothing but the
    watermark; trusting it hid the page image from OCR, so ~2,100 papers came out
    with no questions. Such a page counts as having no text.
    """
    return all(normalize._NOISE_LINE_RE.match(line.get("t", "")) for line in lines)


def _page_lines(page: pymupdf.Page, do_ocr: bool) -> tuple[str, list[dict[str, Any]]]:
    embedded = _embedded_lines(page)
    if embedded and _only_noise(embedded):
        embedded = []
    if embedded and not _looks_garbled(embedded):
        return "embedded", embedded
    if embedded and _looks_shifted(embedded):
        return "embedded", [
            {**line, "t": _shift_decode_text(line.get("t", ""))} for line in embedded
        ]
    if do_ocr and tesseract_available() and page.get_image_info():
        return "ocr", _ocr_lines(page, config.OCR_DPI, config.OCR_LANGS)
    return "empty", []


def extract_pdf(pdf_path: Path, rel_path: str, sha256: str, do_ocr: bool = True) -> dict[str, Any]:
    """Extract every page of one PDF; returns the cache document."""
    document = pymupdf.open(pdf_path)
    pages: list[dict[str, Any]] = []
    modes: set[str] = set()
    try:
        for page_no in range(document.page_count):
            page = document[page_no]
            rect = page.rect
            engine, lines = _page_lines(page, do_ocr)
            if lines:
                modes.add(engine)
            pages.append({
                "page": page_no + 1,
                "w": round(rect.width, 2),
                "h": round(rect.height, 2),
                "engine": engine,
                "lines": lines,
            })
    finally:
        document.close()
    if len(modes) > 1:
        engine = "mixed"
    elif modes:
        engine = next(iter(modes))
    else:
        engine = "empty"
    return {"sha256": sha256, "pdf": rel_path, "engine": engine, "pages": pages}


def write_cache(doc: dict[str, Any], path: Path | None = None) -> Path:
    path = path or cache_path(doc["sha256"])
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.gz.tmp")
    with gzip.open(tmp, "wt", encoding="utf-8") as handle:
        json.dump(doc, handle, ensure_ascii=False, separators=(",", ":"))
    tmp.replace(path)
    return path


def read_cache(sha256: str) -> dict[str, Any] | None:
    for root in _cache_roots():
        path = root / sha256[:2] / f"{sha256}.json.gz"
        if not path.exists():
            continue
        try:
            with gzip.open(path, "rt", encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, json.JSONDecodeError):
            continue
    return None


def _meta_cache_path() -> Path:
    """Meta cache per OCR source: page counts differ between caches, so a
    source switch must never read the other source's stale page counts."""
    source = os.environ.get("SEARCH_MATUGEN_OCR_SOURCE")
    name = f"ocr_meta_{source}.json" if source else "ocr_meta.json"
    return config.CACHE_ROOT / name


OCR_META_CACHE = config.CACHE_ROOT / "ocr_meta.json"


def ensure_meta(shas: Iterable[str]) -> dict[str, tuple[int | None, str | None]]:
    """Batch-fetch (page_count, engine) for shas using a compact JSON cache."""
    meta_path = _meta_cache_path()
    sha_set = {s for s in shas if s}
    meta: dict[str, list[Any]] = {}
    if meta_path.exists():
        try:
            with meta_path.open("rb") as f:
                meta = json.loads(f.read())
        except (OSError, json.JSONDecodeError):
            meta = {}

    missing = [sha for sha in sha_set if sha not in meta]
    if missing:
        from concurrent.futures import ThreadPoolExecutor

        def _fetch_one(sha: str) -> tuple[str, list[Any]]:
            doc = read_cache(sha)
            if doc:
                return sha, [len(doc.get("pages", [])), doc.get("engine")]
            return sha, [None, None]

        with ThreadPoolExecutor(max_workers=min(32, (os.cpu_count() or 4) * 4)) as executor:
            for sha, entry in executor.map(_fetch_one, missing):
                meta[sha] = entry

        meta_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = meta_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(meta, separators=(",", ":")), encoding="utf-8")
        tmp.replace(meta_path)

    return {k: (meta[k][0], meta[k][1]) for k in sha_set if k in meta}


def _process_one(record: dict[str, Any], root: Path, recompute: bool,
                 do_ocr: bool) -> tuple[str, str]:
    sha = record["sha256"]
    if not recompute and cache_path(sha).exists():
        return record["rel_path"], "skipped"
    pdf_path = root / record["rel_path"]
    try:
        doc = extract_pdf(pdf_path, record["rel_path"], sha, do_ocr=do_ocr)
    except Exception as exc:  # pragma: no cover - per-file resilience
        return record["rel_path"], f"error: {exc}"
    write_cache(doc)
    return record["rel_path"], f"ok ({len(doc['pages'])}p {doc['engine']})"


def _tesseract_one(record: dict[str, Any], root: Path) -> tuple[str, int]:
    """Fill ``empty`` pages of an existing cache using Tesseract."""
    doc = read_cache(record["sha256"])
    if doc is None:
        return record["rel_path"], 0
    # Also redo pages cached before watermark-only text layers were recognised.
    for page in doc["pages"]:
        if page["engine"] == "embedded" and _only_noise(page.get("lines", [])):
            page["engine"] = "empty"
    pending = [p for p in doc["pages"] if p["engine"] == "empty"]
    if not pending:
        return record["rel_path"], 0
    try:
        document = pymupdf.open(root / record["rel_path"])
    except Exception:
        return record["rel_path"], 0
    filled = 0
    try:
        for page in doc["pages"]:
            if page["engine"] != "empty":
                continue
            index = page["page"] - 1
            if index >= document.page_count:
                continue
            lines = _ocr_lines(document[index], config.OCR_DPI, config.OCR_LANGS)
            if lines:
                page["engine"] = "ocr"
                page["lines"] = lines
                filled += 1
    finally:
        document.close()
    if filled:
        engines = {p["engine"] for p in doc["pages"] if p["engine"] != "empty"}
        doc["engine"] = (
            "mixed" if len(engines) > 1 else (next(iter(engines)) if engines else "empty")
        )
        write_cache(doc)
    return record["rel_path"], filled


def all_exam_pdf_records(only_subject: str | None = None) -> list[dict[str, Any]]:
    data = inventory.load_snapshot()
    records: list[dict[str, Any]] = []
    seen: set[str] = set()
    for paper in data["papers"]:
        if only_subject and paper["subject"] != only_subject:
            continue
        for rec in paper["files"]:
            if rec["kind"] not in ("exam", "answer", "transcript"):
                continue
            if rec["sha256"] in seen:
                continue
            seen.add(rec["sha256"])
            records.append(rec)
    return records


def _workers(jobs: int) -> int:
    return jobs or max(1, (os.cpu_count() or 2))


def run(limit: int | None = None, jobs: int = 0, recompute: bool = False,
        only_subject: str | None = None, do_ocr: bool = False) -> int:
    root = Path(inventory.load_snapshot()["root"])
    records = all_exam_pdf_records(only_subject)
    if limit:
        records = records[:limit]
    workers = _workers(jobs)
    print(f"[ocr] {len(records)} unique PDFs, {workers} workers, do_ocr={do_ocr}", flush=True)
    done = 0
    results: dict[str, int] = {}
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_process_one, rec, root, recompute, do_ocr): rec
                   for rec in records}
        for future in as_completed(futures):
            _rel, verdict = future.result()
            key = verdict.split(" ")[0].split(":")[0]
            results[key] = results.get(key, 0) + 1
            done += 1
            if done % 250 == 0:
                print(f"  [ocr] {done}/{len(records)} {results}", flush=True)
    print(f"[ocr] done: {results}", flush=True)
    return 0


def run_tesseract(limit: int | None = None, jobs: int = 2,
                  only_subject: str | None = None) -> int:
    """Second pass: OCR the pages the embedded pass left empty (or watermark-only)."""
    if not tesseract_available():
        print("[ocr] tesseract unavailable", file=sys.stderr)
        return 1
    root = Path(inventory.load_snapshot()["root"])
    records = all_exam_pdf_records(only_subject)
    if limit:
        records = records[:limit]
    workers = _workers(jobs)
    print(f"[ocr] tesseract pass over {len(records)} PDFs, {workers} workers", flush=True)
    total = done = 0
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_tesseract_one, rec, root): rec for rec in records}
        for future in as_completed(futures):
            _rel, filled = future.result()
            total += filled
            done += 1
            if done % 100 == 0:
                print(f"  [ocr] {done}/{len(records)} pages filled={total}", flush=True)
    print(f"[ocr] tesseract done: {total} pages filled", flush=True)
    return 0
