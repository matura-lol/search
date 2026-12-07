"""Import the site collection problems and SVG solutions.

Two kinds of rows live in ``dataset/combined/problems.jsonl``:

* ``source=site`` — standalone collection problems with a saved question
  description (``site_question``) and MathJax SVGs for the question and its
  solution. These become their own pseudo-papers (category ``zbiory``).
* ``source=both`` — a PDF problem correlated with its site page. These enrich
  the existing math question: the site description is appended to its search
  text and the site solution SVG is attached.

SVG assets are gzip (``.svgz``), so they are decompressed and mirrored into
``data/images/`` where the API serves them as ``image/svg+xml``.
"""

from __future__ import annotations

import gzip
import html
import json
import re
from pathlib import Path
from typing import Any

from search_matugen import config, normalize

COMBINED = config.MATUGEN_ROOT / "dataset" / "combined" / "problems.jsonl"
RAW_SVG = config.MATUGEN_ROOT / "dataset" / "solutions_explanations" / "raw" / "hash"
OUT = config.DATA_ROOT / "site_import.json"

_YEAR_RE = re.compile(r"(?:19|20)\d{2}")


def _clean(value: str | None) -> str | None:
    if not value:
        return None
    return normalize.clean_display(html.unescape(value)) or None


def _level(*texts: str | None) -> str | None:
    blob = " ".join(t or "" for t in texts).lower()
    if "rozszerz" in blob:
        return "rozszerzona"
    if "podstaw" in blob:
        return "podstawowa"
    return None


def _year(*texts: str | None) -> int:
    for text in texts:
        match = _YEAR_RE.search(text or "")
        if match:
            return int(match.group(0))
    return 0


def _mirror(ref: str | None, rel: str) -> str | None:
    """Decompress the referenced ``.svgz`` into ``data/images/<rel>`` and return
    its web path. ``rel`` is relative to the images root."""
    if not ref:
        return None
    src = RAW_SVG / Path(ref).name
    if not src.is_file():
        return None
    dest = config.IMAGES_ROOT / rel
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        raw = src.read_bytes()
        # these are named ``.svgz`` but are plain SVG XML; only
        # decompress when the gzip magic is actually present.
        if raw[:2] == b"\x1f\x8b":
            try:
                raw = gzip.decompress(raw)
            except OSError:
                return None
        tmp = dest.with_suffix(dest.suffix + ".tmp")
        tmp.write_bytes(raw)
        tmp.replace(dest)
    return f"img/{rel}"


def _site_url(row: dict[str, Any]) -> str | None:
    """The task's source page (linked when content is hidden)."""
    url = str(row.get("site_url") or "")
    return url if url.startswith("https://") else None


def build() -> dict[str, Any]:
    papers: dict[str, dict[str, Any]] = {}
    questions: dict[str, dict[str, Any]] = {}
    enrich: dict[str, dict[str, Any]] = {}

    with COMBINED.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            row = json.loads(line)
            source = row.get("source")
            if source == "site":
                group = str(row.get("site_group") or "site")
                pid = f"site-{group}"
                title = _clean(row.get("site_title") or row.get("site_set")) or "Zbiór zadań"
                if pid not in papers:
                    papers[pid] = {
                        "id": pid,
                        "title": title,
                        "year": _year(row.get("site_title"), row.get("site_set")),
                        "level": _level(row.get("site_title"), row.get("site_set")),
                    }
                sid = str(row.get("site_id") or row.get("id", "").split("/")[-1])
                qid = f"{pid}/zad/{sid}"
                questions[qid] = {
                    "id": qid,
                    "paper_id": pid,
                    "number": sid,
                    "text": _clean(row.get("site_question") or row.get("search_text")),
                    "answer": row.get("answer") or row.get("answer_key_letter"),
                    "image": _mirror(row.get("site_zad_svg"), f"site/{group}/zad-{sid}.svg"),
                    "solution_image": _mirror(row.get("site_rozw_svg"),
                                              f"site/{group}/rozw-{sid}.svg"),
                    "source_url": _site_url(row),
                }
            elif source == "both" and row.get("exam_id"):
                number = str(row.get("id", "")).split("/", 1)[-1]
                if not number:
                    continue
                exam_id = row["exam_id"]
                qid = f"{exam_id}/zad/{number}"
                enrich[qid] = {
                    "site_question": _clean(row.get("site_question")),
                    "solution_image": _mirror(row.get("site_rozw_svg"),
                                              f"{exam_id}/sol-{number}.svg"),
                    "source_url": _site_url(row),
                }

    return {
        "papers": papers,
        "questions": list(questions.values()),
        "enrich": enrich,
    }


def run() -> int:
    data = build()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(OUT)
    print(f"[site-import] {len(data['papers'])} collections, {len(data['questions'])} problems, "
          f"{len(data['enrich'])} PDF enrichments -> {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
