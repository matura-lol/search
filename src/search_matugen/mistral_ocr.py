"""Re-OCR the corpus with Mistral OCR 4.1 (``mistral-ocr-4-1``, /v1/ocr).

This is an *additional* OCR pass, not a replacement: the default pipeline
(embedded text layer + Tesseract second pass in :mod:`search_matugen.ocr`)
is untouched. Results land in a parallel cache and are only read when
``SEARCH_MATUGEN_OCR_SOURCE=mistral`` is set.

The embedded/Tesseract pass extracts raw text with per-line boxes, but scanned
legacy PDFs (Type3 fonts, mojibaked cp1250, watermark-only layers) come out
degraded, and unparsed key rubrics leave questions answerless. Mistral's
document model reads the *image* of every page and returns markdown plus
paragraph-level bounding boxes, which recovers clean Polish text (and LaTeX
for math) even where the text layer is garbage.

Flow per unique PDF:

1. ``POST /v1/files`` (multipart, ``purpose='ocr'``) → ``file_id``;
2. ``POST /v1/ocr`` with ``document: {type: 'file', file_id}`` and
   ``include_blocks: true`` → per-page markdown, pixel dimensions and typed
   content blocks with pixel bounding boxes;
3. blocks are converted to the same ``lines`` schema :mod:`search_matugen.ocr`
   uses (pixel → PDF-point scaling via the page size pymupdf reports), so
   :mod:`search_matugen.segment`, :mod:`search_matugen.answers` and
   :mod:`search_matugen.images` work unchanged.

Results are cached by file sha256 under ``data/cache/ocr-mistral/`` — a
parallel cache, never overwriting the embedded/Tesseract one. Setting
``SEARCH_MATUGEN_OCR_SOURCE=mistral`` makes :func:`search_matugen.ocr.read_cache`
prefer it, which is how ``segment`` / ``images`` / ``load`` pick the new text
up. The stage is resumable: PDFs with a cache entry are skipped unless
``--recompute``.

The API key comes from ``MISTRAL_API_KEY`` (``.env`` or environment), the same
resolution the solver uses.

Usage::

    uv run search-matugen mistral-ocr [--category C]… [--limit N] [--jobs N]
        [--recompute] [--keep-files]

Afterwards::

    SEARCH_MATUGEN_OCR_SOURCE=mistral uv run search-matugen segment --recompute
    SEARCH_MATUGEN_OCR_SOURCE=mistral uv run search-matugen images --recompute
    SEARCH_MATUGEN_OCR_SOURCE=mistral uv run search-matugen load
"""

from __future__ import annotations

import concurrent.futures as cf
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

import pymupdf

from search_matugen import config, inventory
from search_matugen.mistral_solve import get_api_key

DEFAULT_API_BASE = "https://api.mistral.ai"
#: OCR 4.0 was deprecated 2026-09-29; 4.1 is the replacement on the same API.
DEFAULT_MODEL = "mistral-ocr-4-1"
#: Where the parallel cache lives (mirrors config.OCR_ROOT / ocr.cache_path()).
CACHE_ROOT = config.CACHE_ROOT / "ocr-mistral"

_UA = "matura.lol-ocr-mistral/1.0 (+https://matura.lol)"

#: Blocks that carry page furniture or figure references rather than content
#: the question/answer text should include (figures themselves are cropped
#: from the source PDF by the images stage, using the y-spans segmentation
#: derives from the *kept* blocks).
_SKIP_BLOCK_TYPES = frozenset({"image", "header", "footer", "signature"})

_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_MD_MARKERS = ("**", "__", "`", "###", "##", "#")

print_lock = threading.Lock()


def api_base() -> str:
    """Upstream base (no ``/v1``): ``MISTRAL_OCR_API_BASE`` env first, then ``.env``.

    Mirrors :func:`search_matugen.mistral_solve.get_api_url`, so the files/OCR
    calls can be routed through a local proxy from the project's ``.env``
    without exporting the variable.
    """
    base = os.environ.get("MISTRAL_OCR_API_BASE")
    if base:
        return base.rstrip("/")
    env_file = config.PROJECT_ROOT / ".env"
    if env_file.exists():
        try:
            for line in env_file.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line.startswith(("MISTRAL_OCR_API_BASE=", "mistral_ocr_api_base=")):
                    value = line.split("=", 1)[1].strip().strip('"').strip("'")
                    if value:
                        return value.rstrip("/")
        except OSError:
            pass
    return DEFAULT_API_BASE


def mistral_cache_path(sha256: str) -> Path:
    return CACHE_ROOT / sha256[:2] / f"{sha256}.json.gz"


def _clean_block_text(content: str) -> str:
    """One single-line, markdown-light text — the shape `lines` entries use.

    LaTeX ($...$ / $$...$$) is kept deliberately: the markdown renderer
    converts it to MathML, so OCR'd equations survive into question bodies.
    """
    text = _MD_IMAGE_RE.sub(" ", content)
    for marker in _MD_MARKERS:
        text = text.replace(marker, "")
    return " ".join(text.split())


def _target_pdfs(
    categories: list[str] | None, exam_only: bool = False
) -> tuple[Path, list[tuple[str, str, str]]]:
    """The snapshot's corpus root plus unique ``(sha256, rel_path, kind)`` PDFs.

    The root comes from the snapshot itself (``ocr.run`` does the same) — the
    snapshot may point at a corpus outside ``config.ARKUSZE_ROOT``.
    """
    inv = inventory.load_snapshot()
    root = Path(inv.get("root") or config.ARKUSZE_ROOT)
    papers = inv["papers"]
    if categories:
        wanted = set(categories)
        papers = [p for p in papers if p.get("category") in wanted]
    seen: dict[str, tuple[str, str, str]] = {}
    for paper in papers:
        for rec in paper.get("files", []):
            if exam_only and rec.get("kind", "exam") != "exam":
                continue
            sha = rec.get("sha256")
            if sha and sha not in seen:
                seen[sha] = (sha, rec.get("rel_path") or "", rec.get("kind") or "exam")
    return root, sorted(seen.values(), key=lambda item: item[1])


def _scale_blocks(blocks: list[dict[str, Any]], dims: dict[str, Any],
                  page_w: float, page_h: float) -> list[dict[str, Any]]:
    """Content blocks → ``{b, t}`` lines in PDF-point coordinates.

    Mistral returns pixel boxes measured against a rendering of ``dims.width``
    by ``dims.height`` pixels; the pipeline (markers, section slicing, image
    crops) works in PDF points, so the boxes are rescaled per axis.
    """
    dim_w = float(dims.get("width") or 0)
    dim_h = float(dims.get("height") or 0)
    if not dim_w or not dim_h or not page_w or not page_h:
        return []
    sx, sy = page_w / dim_w, page_h / dim_h
    lines: list[dict[str, Any]] = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        if block.get("type") in _SKIP_BLOCK_TYPES:
            continue
        text = _clean_block_text(str(block.get("content") or ""))
        if not text:
            continue
        try:
            x0 = float(block["top_left_x"]) * sx
            y0 = float(block["top_left_y"]) * sy
            x1 = float(block["bottom_right_x"]) * sx
            y1 = float(block["bottom_right_y"]) * sy
        except (KeyError, TypeError, ValueError):
            continue
        lines.append({"b": [round(v, 2) for v in (x0, y0, x1, y1)], "t": text})
    lines.sort(key=lambda line: (line["b"][1], line["b"][0]))
    return lines


def _upload_pdf(api_key: str, pdf_path: Path, timeout: float = 300.0) -> str:
    """Upload one PDF (``purpose='ocr'``) and return its ``file_id``."""
    boundary = uuid.uuid4().hex
    filename = pdf_path.name
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="purpose"\r\n\r\nocr\r\n'
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: application/pdf\r\n\r\n"
    ).encode() + pdf_path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "User-Agent": _UA,
    }
    req = urllib.request.Request(f"{api_base()}/v1/files", data=body, headers=headers,
                                 method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read())
    file_id = payload.get("id")
    if not file_id:
        raise RuntimeError(f"file upload returned no id: {str(payload)[:200]}")
    return file_id


def _post_json(api_key: str, url: str, payload: dict[str, Any],
               timeout: float = 600.0, retries: int = 6) -> dict[str, Any]:
    """POST JSON, honouring Retry-After on 429 and retrying transient errors."""
    body = json.dumps(payload).encode()
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": _UA,
    }
    last: Exception | None = None
    for attempt in range(retries):
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            if exc.code == 429:
                retry_after = exc.headers.get("Retry-After")
                delay = float(retry_after) if retry_after else 2.0 ** attempt
            elif exc.code in (500, 502, 503, 504):
                last = RuntimeError(f"HTTP {exc.code}: {detail}")
                delay = 2.0 ** attempt
            else:
                raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            last = exc
            delay = 2.0 ** attempt
        time.sleep(min(delay, 60.0))
    raise RuntimeError(f"request failed after {retries} attempts: {last}")


def ocr_pdf(api_key: str, sha256: str, rel_path: str, model: str,
            pdf_path: Path, keep_file: bool = False) -> dict[str, Any]:
    """OCR one PDF end-to-end and return the cache document.

    The uploaded file is deleted after the OCR call unless *keep_file* —
    2,629 PDFs left in the files API would be pure clutter.
    """
    file_id = _upload_pdf(api_key, pdf_path)
    try:
        payload = _post_json(api_key, f"{api_base()}/v1/ocr", {
            "model": model,
            "document": {"type": "file", "file_id": file_id},
            "include_blocks": True,
        })
    finally:
        if not keep_file:
            try:
                req = urllib.request.Request(
                    f"{api_base()}/v1/files/{file_id}", method="DELETE",
                    headers={"Authorization": f"Bearer {api_key}", "User-Agent": _UA})
                urllib.request.urlopen(req, timeout=60)
            except Exception:
                pass

    with pymupdf.open(pdf_path) as document:
        page_sizes = [(round(page.rect.width, 2), round(page.rect.height, 2))
                      for page in document]

    pages: list[dict[str, Any]] = []
    for entry in payload.get("pages") or []:
        index = int(entry.get("index", 0))
        if index < 0 or index >= len(page_sizes):
            continue
        page_w, page_h = page_sizes[index]
        lines = _scale_blocks(entry.get("blocks") or [],
                              entry.get("dimensions") or {}, page_w, page_h)
        if not lines:
            # No blocks (blank or figure-only page): fall back to the page's
            # own markdown so the text still lands in the corpus.
            markdown = _clean_block_text(str(entry.get("markdown") or ""))
            if markdown:
                lines = [{"b": [0.0, 0.0, page_w, page_h], "t": markdown}]
        pages.append({
            "page": index + 1,
            "w": page_w,
            "h": page_h,
            "engine": "mistral",
            "lines": lines,
        })
    pages.sort(key=lambda page: page["page"])
    return {"sha256": sha256, "pdf": rel_path, "engine": "mistral", "pages": pages}


def _write_cache(doc: dict[str, Any]) -> Path:
    path = mistral_cache_path(doc["sha256"])
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.gz.tmp")
    with gzip_open_tmp(tmp) as handle:
        json.dump(doc, handle, ensure_ascii=False, separators=(",", ":"))
    tmp.replace(path)
    return path


def gzip_open_tmp(path: Path):
    import gzip

    return gzip.open(path, "wt", encoding="utf-8")


def _process_pdf(job: tuple[str, str, str], api_key: str, model: str,
                 arkusze_root: Path, recompute: bool, keep_files: bool,
                 ) -> tuple[str, bool, str]:
    """One PDF: skip when cached, else OCR + write. Returns (sha, ok, note)."""
    sha, rel_path, _kind = job
    if not recompute and mistral_cache_path(sha).exists():
        return sha, True, "cached"
    pdf_path = arkusze_root / rel_path
    if not pdf_path.is_file():
        return sha, False, f"missing file {rel_path}"
    try:
        doc = ocr_pdf(api_key, sha, rel_path, model, pdf_path, keep_file=keep_files)
        _write_cache(doc)
        return sha, True, f"{len(doc['pages'])}p/{sum(len(p['lines']) for p in doc['pages'])} lines"
    except Exception as exc:
        return sha, False, repr(exc)[:200]


def run(categories: list[str] | None = None, limit: int | None = None,
        jobs: int = 2, recompute: bool = False, keep_files: bool = False,
        model: str | None = None, api_key: str | None = None,
        exam_only: bool = False) -> int:
    """Re-OCR the selected category's PDFs into the parallel mistral cache."""
    api_key = api_key or get_api_key()
    if not api_key:
        print("[ocr-mistral] no API key: set MISTRAL_API_KEY in .env or the environment",
              file=sys.stderr, flush=True)
        return 2
    model = model or os.environ.get("MISTRAL_OCR_MODEL", DEFAULT_MODEL)
    categories = categories or ["matura"]

    targets_root, targets = _target_pdfs(categories, exam_only=exam_only)
    if limit:
        targets = targets[:limit]
    todo = [t for t in targets if recompute or not mistral_cache_path(t[0]).exists()]
    print(f"[ocr-mistral] model={model} categories={','.join(categories)} "
          f"root={targets_root} pdfs={len(targets)} todo={len(todo)}", flush=True)
    if not todo:
        print("[ocr-mistral] nothing to do (all cached)", flush=True)
        return 0

    ok = failed = 0
    started = time.monotonic()
    with cf.ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        futures = {
            pool.submit(_process_pdf, job, api_key, model, targets_root,
                        recompute, keep_files): job
            for job in todo
        }
        for i, future in enumerate(cf.as_completed(futures), 1):
            _sha, success, note = future.result()
            if success:
                ok += 1
            else:
                failed += 1
                with print_lock:
                    print(f"[ocr-mistral] {futures[future][1]} failed: {note}",
                          file=sys.stderr, flush=True)
            if i % 25 == 0 or i == len(todo):
                rate = i / max(time.monotonic() - started, 1e-6)
                eta = (len(todo) - i) / rate if rate else 0
                print(f"[ocr-mistral] {i}/{len(todo)} ({ok} ok, {failed} failed, "
                      f"{rate:.2f}/s, ETA {eta/60:.0f}m)", flush=True)
    print(f"[ocr-mistral] done: {ok} ok, {failed} failed -> {CACHE_ROOT}", flush=True)
    if ok:
        print("[ocr-mistral] next steps:", flush=True)
        print("  SEARCH_MATUGEN_OCR_SOURCE=mistral uv run search-matugen segment --recompute",
              flush=True)
        print("  SEARCH_MATUGEN_OCR_SOURCE=mistral uv run search-matugen images --recompute",
              flush=True)
        print("  SEARCH_MATUGEN_OCR_SOURCE=mistral uv run search-matugen load", flush=True)
    return 0 if failed == 0 else 1
