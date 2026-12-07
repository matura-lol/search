"""Import curated math rows from an external dataset.

The curated set already solved maths end to end (text + verified CKE answers for 195
exams). Instead of re-deriving them, we read ``dataset/matematyka/index.json``
and expose the rows as overrides that the loader prefers over our generic
segmentation. Papers outside that set still go through the normal OCR path.
"""

from __future__ import annotations

import json
from pathlib import Path

from search_matugen import config, normalize

INDEX = config.MATUGEN_ROOT / "dataset" / "matematyka" / "index.json"


def load_index(path: Path | None = None) -> dict:
    path = path or INDEX
    return json.loads(path.read_text(encoding="utf-8"))


def build(path: Path | None = None) -> dict:
    index = load_index(path)
    papers: dict[str, dict] = {}
    total = 0
    for exam in index.get("exams", []):
        problems: dict[str, dict] = {}
        for prob in exam.get("problems", []):
            number = str(prob.get("id"))
            text = normalize.clean_display(prob.get("text") or "")
            if not text:
                continue
            problems[number] = {
                "text": text,
                "text_norm": normalize.search_text(text),
                "answer": prob.get("correct_answer"),
                "points": prob.get("points"),
                "ptype": prob.get("type"),
                "needs_image": bool(prob.get("needs_image")),
            }
        papers[exam["id"]] = {
            "year": exam.get("year"),
            "month": exam.get("month"),
            "level": exam.get("level"),
            "type": exam.get("type"),
            "problems": problems,
        }
        total += len(problems)
    return {"source": "matugen", "papers": papers, "total": total}


def run() -> int:
    data = build()
    out = config.DATA_ROOT / "math_import.json"
    tmp = out.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(out)
    print(f"[math-import] {len(data['papers'])} exams, {data['total']} problems -> {out}")
    return 0
