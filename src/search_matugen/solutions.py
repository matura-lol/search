"""AI-generated solutions for questions with no official CKE answer key.

~9,800 questions across the corpus have no answer anywhere in the source
PDFs (no key was ever published, e.g. most `informator-maturalny-*` study
guides) or in the curated math set. For those, agents work through the
gap paper by paper and write a worked solution here.

Storage: one JSON file per paper under ``SOLUTIONS_ROOT``
(``solutions/<paper_id>.json``), mirroring ``data/segments/<paper_id>.json``.
Unlike ``data/`` this is *not* regenerable from the source corpus — it's
costly, non-deterministic model output — so it's tracked in git instead of
gitignored.

Each paper owns exactly one file, so solver agents working disjoint sets of
papers never touch the same file (safe to run many in parallel). Loading is
idempotent: `queue()` skips questions already marked "solved", so a batch can
always be safely re-run or resumed.

``load.py`` overlays these onto the pipeline output the same way it overlays
the curated math import: only into questions with no official answer, tagged
``source='ai'`` so the UI can disclose it never overrides a real CKE key.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from search_matugen import config


def paper_path(paper_id: str) -> Path:
    safe = paper_id.replace("/", "_")
    return config.SOLUTIONS_ROOT / f"{safe}.json"


def load_paper(paper_id: str) -> dict[str, Any]:
    path = paper_path(paper_id)
    if not path.exists():
        return {"paper_id": paper_id, "questions": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def save_paper(paper_id: str, data: dict[str, Any]) -> None:
    config.SOLUTIONS_ROOT.mkdir(parents=True, exist_ok=True)
    path = paper_path(paper_id)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8"
    )
    tmp.replace(path)


def set_answer(
    paper_id: str,
    number: str,
    *,
    answer_text: str,
    answer: str | None = None,
    model: str = "claude-sonnet-5",
    confidence: str = "medium",
) -> None:
    """Merge one solved question into its paper's solutions file."""
    data = load_paper(paper_id)
    data.setdefault("questions", {})[number] = {
        "status": "solved",
        "answer": answer,
        "answer_text": answer_text,
        "model": model,
        "confidence": confidence,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    save_paper(paper_id, data)


def mark_unsolvable(paper_id: str, number: str, *, reason: str,
                    model: str = "claude-sonnet-5") -> None:
    """Record that a question was attempted and could not be solved, so it
    doesn't get re-queued forever (e.g. the scan/OCR is too garbled to read)."""
    data = load_paper(paper_id)
    data.setdefault("questions", {})[number] = {
        "status": "unsolvable",
        "reason": reason,
        "model": model,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    save_paper(paper_id, data)


def solved_numbers(paper_id: str) -> set[str]:
    """Question numbers already attempted (solved or given up on) for a paper."""
    data = load_paper(paper_id)
    return set(data.get("questions", {}).keys())


def all_paper_ids() -> list[str]:
    if not config.SOLUTIONS_ROOT.exists():
        return []
    return sorted(p.stem for p in config.SOLUTIONS_ROOT.glob("*.json"))


QUEUE_SQL = """
    SELECT id, paper_id, number, subject, category, year, level, text, points,
           ptype, needs_image, image
    FROM questions
    WHERE (answer_text IS NULL OR answer_text = '')
      AND (answer IS NULL OR answer = '')
      AND (solution_image IS NULL OR solution_image = '')
      AND (solution IS NULL OR solution = '')
    ORDER BY paper_id, sort
"""
_QUEUE_COLS = [
    "id", "paper_id", "number", "subject", "category", "year", "level",
    "text", "points", "ptype", "needs_image", "image",
]


def queue(dsn: str | None = None) -> list[dict[str, Any]]:
    """Questions with no official answer and not yet attempted by an agent.

    Reads the live DB for the "no official answer" gap (the merged state of
    official/curated sources) and filters out anything already recorded in
    ``solutions/`` — solved or explicitly given up on — so callers always see
    the true remaining work.
    """
    import psycopg

    conn = psycopg.connect(dsn or config.dsn())
    with conn.cursor() as cur:
        cur.execute(QUEUE_SQL)
        rows = cur.fetchall()
    conn.close()

    out: list[dict[str, Any]] = []
    attempted_cache: dict[str, set[str]] = {}
    for row in rows:
        rec = dict(zip(_QUEUE_COLS, row, strict=True))
        pid = rec["paper_id"]
        if pid not in attempted_cache:
            attempted_cache[pid] = solved_numbers(pid)
        if rec["number"] in attempted_cache[pid]:
            continue
        out.append(rec)
    return out


def queue_by_paper(dsn: str | None = None) -> dict[str, list[dict[str, Any]]]:
    by_paper: dict[str, list[dict[str, Any]]] = {}
    for rec in queue(dsn):
        by_paper.setdefault(rec["paper_id"], []).append(rec)
    return by_paper
