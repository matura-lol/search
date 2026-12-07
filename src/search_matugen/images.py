"""Precompute one WebP image per question.

Two sources, both traceable to an original artifact:

* math papers already exported have a clipped PNG under
  ``app/public/problems/`` — converted straight to WebP;
* everything else is clipped from the source exam PDF using the page/y span
  recorded during segmentation.

Images are written to ``data/images/<paper>/zad-<number>.webp`` and served by
the API; the source PDF is never modified.
"""

from __future__ import annotations

import json
import os
import re
from concurrent.futures import ProcessPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from typing import Any

import pymupdf
from PIL import Image

from search_matugen import config, inventory

DPI = 150
MARGIN_X = 30.0
PAD_TOP = 4.0
MAX_HEIGHT_PT = 1800.0
WEBP_QUALITY = 82
MAX_WIDTH_PX = 1400

MATH_IMPORT = config.DATA_ROOT / "math_import.json"
SEGMENTS = config.DATA_ROOT / "segments"


def safe_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", value)


def image_rel(paper_id: str, number: str) -> str:
    return f"img/{safe_name(paper_id)}/zad-{safe_name(number)}.webp"


def image_path(paper_id: str, number: str) -> Path:
    return config.IMAGES_ROOT / safe_name(paper_id) / f"zad-{safe_name(number)}.webp"


def _trim(image: Image.Image, margin: int = 8) -> Image.Image:
    gray = image.convert("L")
    ink = gray.point(lambda p: 255 if p < 246 else 0)
    bbox = ink.getbbox()
    if not bbox:
        return image
    x0, y0, x1, y1 = bbox
    x0, y0 = max(0, x0 - margin), max(0, y0 - margin)
    x1 = min(image.width, x1 + margin)
    y1 = min(image.height, y1 + margin)
    return image.crop((x0, y0, x1, y1))


def _cap_width(image: Image.Image, max_width: int = MAX_WIDTH_PX) -> Image.Image:
    if image.width <= max_width:
        return image
    ratio = max_width / image.width
    return image.resize((max_width, max(1, int(image.height * ratio))), Image.LANCZOS)


def _save(image: Image.Image, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    image = _trim(_cap_width(image.convert("RGB")))
    tmp = out.with_suffix(".webp.tmp")
    image.save(tmp, format="WEBP", quality=WEBP_QUALITY, method=6)
    tmp.replace(out)


def _crop_from_pdf(doc: pymupdf.Document, q: dict[str, Any]) -> Image.Image | None:
    page_from = int(q.get("page_from") or 0)
    page_to = int(q.get("page_to") or page_from)
    if not page_from:
        return None
    if page_to < page_from:
        page_to = page_from
    y_from = q.get("y_from") or 0.0
    y_to = q.get("y_to")
    last = min(page_to, doc.page_count)
    parts: list[Image.Image] = []
    acc = 0.0
    for page_no in range(page_from - 1, last):
        page = doc[page_no]
        rect = page.rect
        top = max(0.0, y_from - PAD_TOP) if page_no == page_from - 1 else 0.0
        # In two-column papers the next marker can sit above the current one;
        # only trust y_to when it actually bounds the region.
        bottom = y_to if (page_no == last - 1 and y_to and y_to > top) else rect.y1
        if bottom - top < 12.0:
            continue
        if acc + (bottom - top) > MAX_HEIGHT_PT:
            bottom = top + max(0.0, MAX_HEIGHT_PT - acc)
        if bottom - top < 12.0:
            break
        clip = pymupdf.Rect(MARGIN_X, top, rect.x1 - MARGIN_X, min(rect.y1, bottom))
        zoom = DPI / 72.0
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip, alpha=False)
        parts.append(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
        acc += bottom - top
    if not parts:
        return None
    width = max(p.width for p in parts)
    height = sum(p.height for p in parts)
    canvas = Image.new("RGB", (width, height), (255, 255, 255))
    y = 0
    for part in parts:
        canvas.paste(part, (0, y))
        y += part.height
    return canvas


def _math_png(paper_id: str, number: str) -> Path | None:
    base = number.split(".")[0]
    candidate = config.MATUGEN_ROOT / "app" / "public" / "problems" / f"{paper_id}__zad{base}.png"
    return candidate if candidate.exists() else None


_MATH_CACHE: dict[str, Any] | None = None


def _math_papers() -> dict[str, Any]:
    global _MATH_CACHE
    if _MATH_CACHE is None:
        if MATH_IMPORT.exists():
            _MATH_CACHE = json.loads(MATH_IMPORT.read_text(encoding="utf-8")).get("papers", {})
        else:
            _MATH_CACHE = {}
    return _MATH_CACHE


def _questions_for(paper_id: str) -> list[dict[str, Any]]:
    questions: dict[str, dict[str, Any]] = {}
    seg = SEGMENTS / f"{safe_name(paper_id)}.json"
    if seg.exists():
        data = json.loads(seg.read_text(encoding="utf-8"))
        for q in data.get("questions", []):
            questions[q["number"]] = q
    for number in _math_papers().get(paper_id, {}).get("problems", {}):
        questions.setdefault(number, {"number": number})
    return list(questions.values())


def process_paper(paper: dict[str, Any], recompute: bool, root: Path) -> tuple[str, int]:
    questions = _questions_for(paper["id"])
    if not questions:
        return paper["id"], 0
    pdf_path = root / paper["exam_pdf"] if paper.get("exam_pdf") else None
    doc = pymupdf.open(pdf_path) if pdf_path and pdf_path.exists() else None
    written = 0
    try:
        for q in questions:
            out = image_path(paper["id"], q["number"])
            if out.exists() and not recompute:
                continue
            png = _math_png(paper["id"], q["number"])
            try:
                if png is not None:
                    with Image.open(png) as im:
                        _save(im, out)
                    written += 1
                    continue
                if doc is not None:
                    image = _crop_from_pdf(doc, q)
                    if image is not None:
                        _save(image, out)
                        written += 1
            except Exception:  # pragma: no cover - per-question resilience
                continue
    finally:
        if doc is not None:
            doc.close()
    return paper["id"], written


OPT_MAX_WIDTH = 1100
OPT_QUALITY = 76
MIN_OPT_BYTES = 25_000


def optimize_one(path_str: str) -> int:
    """Re-encode one WebP smaller; returns bytes saved (0 if not worth it)."""
    path = Path(path_str)
    try:
        original = path.stat().st_size
        if original <= MIN_OPT_BYTES:
            return 0
        with Image.open(path) as im:
            image = _cap_width(im.convert("RGB"), OPT_MAX_WIDTH)
            tmp = path.with_suffix(".opt.webp")
            image.save(tmp, format="WEBP", quality=OPT_QUALITY, method=6)
        new_size = tmp.stat().st_size
        if new_size < original:
            tmp.replace(path)
            return original - new_size
        tmp.unlink()
        return 0
    except Exception:  # pragma: no cover - per-file resilience
        return 0


def optimize(jobs: int = 2) -> int:
    """Shrink every precomputed WebP in place (storage-optimization pass).

    Idempotent and crash-tolerant: a worker segfault aborts the batch but
    leaves already-processed files smaller, so re-running finishes the job.
    """
    files = sorted(str(p) for p in config.IMAGES_ROOT.rglob("*.webp"))
    workers = jobs or 2
    print(f"[images] optimizing {len(files)} images, {workers} workers", flush=True)
    saved = done = 0
    try:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(optimize_one, f) for f in files]
            for future in as_completed(futures):
                saved += future.result()
                done += 1
                if done % 2000 == 0:
                    print(f"  [images] optimized {done}/{len(files)}, saved {saved/1e6:.1f} MB",
                          flush=True)
    except BrokenProcessPool:
        print(f"[images] optimize batch aborted after {done} images; re-run to continue",
              flush=True)
    print(f"[images] optimize done: saved {saved/1e6:.1f} MB across {done} images",
          flush=True)
    return 0


def _missing_images(paper: dict[str, Any]) -> bool:
    questions = _questions_for(paper["id"])
    return any(not image_path(paper["id"], q["number"]).exists() for q in questions)


def run(
    limit: int | None = None,
    jobs: int = 0,
    recompute: bool = False,
    only_subject: str | None = None,
    categories: list[str] | None = None,
) -> int:
    data = inventory.load_snapshot()
    papers = data["papers"]
    if only_subject:
        papers = [p for p in papers if p["subject"] == only_subject]
    if categories:
        wanted = set(categories)
        papers = [p for p in papers if p.get("category") in wanted]
    if limit:
        papers = papers[:limit]
    workers = jobs or max(1, (os.cpu_count() or 2) - 1)
    root = Path(data["root"])
    print(f"[images] {len(papers)} papers, {workers} workers", flush=True)
    total = 0
    failed: set[str] = set()
    pending = list(papers)
    while pending:
        pass_total = 0
        done = 0
        broken = False
        try:
            with ProcessPoolExecutor(max_workers=workers) as pool:
                futures = {pool.submit(process_paper, p, recompute, root): p for p in pending}
                for future in as_completed(futures):
                    paper = futures[future]
                    done += 1
                    try:
                        _pid, count = future.result()
                        pass_total += count
                    except Exception:
                        failed.add(paper["id"])
                    if done % 100 == 0:
                        print(f"  [images] pass {done}/{len(pending)}, +{pass_total} images",
                              flush=True)
        except BrokenProcessPool:
            broken = True
        total += pass_total
        remaining = [p for p in pending if p["id"] not in failed and _missing_images(p)]
        print(f"  [images] pass: +{pass_total} images, "
              f"{len(pending)} papers, {len(remaining)} remaining, broken={broken}", flush=True)
        if len(remaining) == len(pending):
            failed.update(p["id"] for p in remaining)
            break
        pending = remaining
    print(f"[images] done: {total} images, {len(failed)} papers skipped", flush=True)
    return 0
