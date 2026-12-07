"""Split a paper into individual questions and attach its answer key.

Problems are delimited by ``Zadanie N[.M]`` header lines, the same convention
CKE uses across subjects, so one implementation works for every exam. Each
question records its page span and y-range (used later to cut its image) and
the matching key section (rubric text plus, for closed tasks, the letter).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from search_matugen import answers, config, inventory, normalize, ocr
from search_matugen.sections import find_markers, slice_sections

_FIGURE_REFS = (
    "na rysunku", "na wykresie", "przedstawiono na rysunku", "przedstawiono na wykresie",
    "rysunek przedstawia", "wykres przedstawia", "z rysunku", "z wykresu",
    "jak na rysunku", "jak na wykresie", "na fotografii", "na schemacie",
)
_SELF_DRAW = ("naszkicuj", "narysuj", "sporzad", "sporząd", "przerysuj")


def _classify(text: str, letters: str | None) -> str:
    low = text.lower()
    if "oceń prawdziwość" in low or re.search(r"\bp\b\s+\bn?f\b", low):
        return "true_false"
    if re.search(r"(?:^|\n)\s*[A-D][.)]\s", text) or "wybierz" in low:
        return "closed"
    if letters and len(letters) <= 1:
        return "closed"
    return "open"


def _needs_image(text: str) -> bool:
    low = text.lower()
    if any(s in low for s in _SELF_DRAW):
        return False
    return any(r in low for r in _FIGURE_REFS)


def _sort_number(number: str) -> float:
    if number.lower().startswith("temat"):
        match = re.search(r"\d+", number)
        return 1000.0 + int(match.group()) if match else 0.0
    match = re.fullmatch(r"P(\d+)", number)
    if match:  # vocational ``Przykładowe zadanie N``
        return 500.0 + int(match.group(1))
    match = re.fullmatch(r"PB(\d+)", number)
    if match:  # unnumbered ``Przykładowe zadanie`` headers, document order
        return 600.0 + int(match.group(1))
    match = re.fullmatch(r"Z(\d+)", number)
    if match:  # unnumbered ``Zad.`` headers, kept in document order
        return 2000.0 + int(match.group(1))
    if number == "PE":  # single vocational practical task
        return 3000.0
    try:
        return float(number)
    except ValueError:
        return 0.0


def build_questions(pages: list[dict[str, Any]], paper_id: str) -> list[dict[str, Any]]:
    sections = slice_sections(pages, find_markers(pages))
    out: list[dict[str, Any]] = []
    for section in sections:
        text = normalize.clean_display(section["text"])
        if len(text) < 3:
            continue
        number = section["id"]
        head = number.split(".")[0]
        out.append({
            "id": f"{paper_id}/zad/{number}",
            "paper_id": paper_id,
            "number": number,
            "parent": head,
            "sort": _sort_number(number),
            "points": section["points"],
            "page_from": section["page_from"],
            "page_to": section["page_to"],
            "y_from": section["y_from"],
            "y_to": section["y_to"],
            "text": text,
            "needs_image": _needs_image(text),
        })
    return out


def _paper_output_path(paper_id: str) -> Path:
    safe = paper_id.replace("/", "_")
    return config.DATA_ROOT / "segments" / f"{safe}.json"


def segment_paper(paper: dict[str, Any]) -> dict[str, Any] | None:
    if not paper.get("exam_pdf") or not paper.get("source_sha256"):
        return None
    exam_doc = ocr.read_cache(paper["source_sha256"])
    if exam_doc is None:
        return None
    questions = build_questions(exam_doc["pages"], paper["id"])

    keys: dict[str, dict[str, Any]] = {}
    key_full_text: str | None = None
    if paper.get("key_pdf"):
        key_sha = next(
            (f["sha256"] for f in paper["files"] if f["kind"] == "answer"), None
        )
        key_doc = ocr.read_cache(key_sha) if key_sha else None
        if key_doc is not None:
            keys = answers.parse_key(key_doc["pages"])
            if not keys:
                # Some keys (vocational ``zasady oceniania`` tables) carry no
                # ``Zadanie`` headings at all; keep their prose as the rubric.
                key_full_text = normalize.clean_display(
                    "\n".join(
                        line.get("t", "")
                        for page in key_doc["pages"]
                        for line in page.get("lines", [])
                    )
                )

    for question in questions:
        key = answers.lookup(keys, question["number"]) if keys else None
        question["answer"] = key["letters"] if key else None
        question["answer_text"] = normalize.clean_display(key["text"]) if key else None
        question["answer_page"] = key["page_from"] if key else None
        if key is None:
            if question["number"] == "PE" and key_full_text:
                question["answer_text"] = key_full_text
            else:
                inline = answers.extract_inline_answer(question["text"])
                if inline:
                    question["answer"] = inline
        question["ptype"] = _classify(question["text"], question["answer"])

    return {
        "paper_id": paper["id"],
        "subject": paper["subject"],
        "category": paper["category"],
        "year": paper["year"],
        "level": paper["level"],
        "questions": questions,
    }


def run(
    limit: int | None = None,
    only_subject: str | None = None,
    categories: list[str] | None = None,
    recompute: bool = False,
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
    out_dir = config.DATA_ROOT / "segments"
    out_dir.mkdir(parents=True, exist_ok=True)

    written = skipped = empty = 0
    for i, paper in enumerate(papers, 1):
        target = _paper_output_path(paper["id"])
        if target.exists() and not recompute:
            skipped += 1
            continue
        try:
            result = segment_paper(paper)
        except Exception as exc:  # pragma: no cover - resilience
            print(f"  [segment] {paper['id']}: {exc}")
            continue
        if not result or not result["questions"]:
            empty += 1
            target.unlink(missing_ok=True)
            continue
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        tmp.replace(target)
        written += 1
        if i % 250 == 0:
            print(f"  [segment] {i}/{len(papers)} written={written} skipped={skipped}",
                  flush=True)

    print(f"[segment] written={written} skipped={skipped} empty={empty}", flush=True)
    return 0
