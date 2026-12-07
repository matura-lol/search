"""Load the inventory, segmented questions and math overrides into PostgreSQL."""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import gc
import json
import os
import re
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import psycopg

from search_matugen import (
    config,
    db,
    dedup,
    images,
    inventory,
    math_topics,
    metatags,
    native,
    normalize,
    ocr,
    similar,
    source_policy,
    taxonomy,
    textfold,
    topics_engine,
    vocational,
)
from search_matugen import solutions as ai_solutions

SEGMENTS = config.DATA_ROOT / "segments"
MATH_IMPORT = config.DATA_ROOT / "math_import.json"
SITE_IMPORT = config.DATA_ROOT / "site_import.json"
JEV_TAGS = config.DATA_ROOT / "jev" / "tags.jsonl"
JEV_TAG_KEYS = (
    "topic", "difficulty", "difficulty_label", "method", "answer_form",
    "group_id", "group_label", "visual", "bloom", "time_band",
    "needs_formula_sheet", "needs_calculator",
)

QUESTION_FIELDS = [
    "id", "paper_id", "number", "parent", "sort", "points", "ptype",
    "subject", "category", "year", "month", "level", "variant",
    "text", "text_norm", "solution_norm", "meta_norm", "answer", "answer_text",
    "solution",
    "solutions", "answer_page",
    "page_from", "page_to", "y_from", "y_to", "needs_image", "image",
    "solution_image", "topics", "topics_arr", "topic_paths", "difficulty",
    "solution_method", "answer_form", "jev_group", "group_label", "meta_tags",
    "answer_source", "answer_text_source", "solution_source", "topics_source",
    "text_source", "source", "duplicate_of", "source_ref", "source_url",
]
PAPER_FIELDS = [
    "id", "dir_name", "subject", "subject_label", "category", "year", "month",
    "level", "variant", "seq", "exam_pdf", "key_pdf", "transcript_pdf",
    "source_sha256", "page_count", "engine", "question_count", "duplicate_of",
]


def _segment_path(paper_id: str) -> Path:
    return SEGMENTS / f"{paper_id.replace('/', '_')}.json"


def _load_single_segment(paper_id: str) -> tuple[str, dict[str, Any] | None]:
    p = _segment_path(paper_id)
    try:
        with p.open("rb") as f:
            return paper_id, json.loads(f.read())
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return paper_id, None


def _paper_row(paper: dict[str, Any],
               ocr_meta: dict[str, tuple[int | None, str | None]] | None = None) -> dict[str, Any]:
    page_count = engine = None
    sha = paper.get("source_sha256")
    if sha:
        if ocr_meta is not None and sha in ocr_meta:
            page_count, engine = ocr_meta[sha]
        else:
            doc = ocr.read_cache(sha)
            if doc:
                page_count = len(doc.get("pages", []))
                engine = doc.get("engine")
    # Snapshots written before the inventory fix still say subject='informator';
    # re-derive it so the facet is correct without re-walking 14 GB of PDFs.
    subject = paper["subject"]
    if subject == "informator":
        subject = inventory.parse_paper_id(paper["id"])["subject"]
    return {
        "id": paper["id"],
        "dir_name": paper["dir_name"],
        "subject": subject,
        "subject_label": paper.get("subject_label"),
        "category": paper["category"],
        "year": paper.get("year") or 0,
        "month": paper.get("month"),
        "level": paper.get("level"),
        "variant": paper.get("variant"),
        "seq": paper.get("seq") or 0,
        "exam_pdf": paper.get("exam_pdf"),
        "key_pdf": paper.get("key_pdf"),
        "transcript_pdf": paper.get("transcript_pdf"),
        "source_sha256": bytes.fromhex(sha) if isinstance(sha, str) and sha else sha,
        "page_count": page_count,
        "engine": engine,
        "question_count": 0,
    }


def _base_question(paper: dict[str, Any], q: dict[str, Any],
                   meta_parts: tuple[str, str] | None = None) -> dict[str, Any]:
    text = q.get("text") or ""
    return {
        "id": q["id"],
        "paper_id": paper["id"],
        "number": q["number"],
        "parent": q.get("parent") or q["number"].split(".")[0],
        "sort": q.get("sort") or _sort_key(q["number"]),
        "points": q.get("points"),
        "ptype": q.get("ptype") or "open",
        "subject": paper["subject"],
        "category": paper["category"],
        "year": paper.get("year") or 0,
        "month": paper.get("month"),
        "level": paper.get("level"),
        "variant": paper.get("variant"),
        "text": text,
        "text_norm": normalize.search_text(text),
        "meta_norm": _meta_norm(paper, q, meta_parts),
        "answer": q.get("answer"),
        "answer_text": q.get("answer_text"),
        "solution": None,
        "answer_page": q.get("answer_page"),
        "page_from": q.get("page_from"),
        "page_to": q.get("page_to"),
        "y_from": q.get("y_from"),
        "y_to": q.get("y_to"),
        "needs_image": bool(q.get("needs_image")),
        "image": images.image_rel(paper["id"], q["number"]),
        "solution_image": q.get("solution_image"),
        "topics": q.get("topics"),
        "difficulty": q.get("difficulty"),
        "solution_method": None,
        "answer_form": None,
        "jev_group": None,
        "group_label": None,
        "meta_tags": None,
        # Base segments are the official OCR CKE text/key.
        "answer_source": "ocr" if q.get("answer") else None,
        "answer_text_source": "ocr" if q.get("answer_text") else None,
        "solution_source": None,
        "topics_source": None,
        "text_source": "ocr",
        "source": q.get("source") or "ocr",
    }


# Query-facing synonyms so natural phrases ("matura rozszerzona 2025") match.
_LEVEL_SYNONYMS = {"rozszerzona": "rozszerzona rozszerzony", "podstawowa": "podstawowa podstawowy"}
_CATEGORY_SYNONYMS = {
    "matura": "matura",
    "probna": "probna probny",
    "przykladowy": "przykladowy przykladowa",
    "egzamin-osmoklasisty": "osmoklasisty osmoklasista",
    "egzamin-gimnazjalny": "gimnazjalny gimnazjum",
    "informator-maturalny": "informator maturalny",
    "informator-zawodowy": "informator zawodowy technik",
    "zbiory": "zbiory zadania zbior",
}


def _paper_meta_parts(paper: dict[str, Any]) -> tuple[str, str]:
    prefix_parts = [
        paper["subject"], paper.get("subject_label"), paper["category"],
        paper.get("level"), paper.get("variant"),
        paper.get("month"), str(paper.get("year") or ""),
    ]
    suffix_parts = [paper["id"]]
    suffix_parts.extend(_LEVEL_SYNONYMS.get(paper.get("level") or "", "").split())
    suffix_parts.extend(_CATEGORY_SYNONYMS.get(paper["category"], "").split())
    prefix = normalize.search_text(" ".join(p for p in prefix_parts if p))
    suffix = normalize.search_text(" ".join(p for p in suffix_parts if p))
    return prefix, suffix


def _meta_norm(paper: dict[str, Any], q: dict[str, Any],
               parts_cache: tuple[str, str] | None = None) -> str:
    prefix, suffix = parts_cache or _paper_meta_parts(paper)
    num_norm = normalize.search_text(str(q.get("number") or ""))
    return " ".join(filter(None, (prefix, num_norm, suffix)))


def _sort_key(number: str) -> float:
    try:
        return float(number)
    except ValueError:
        return 0.0


def _load_jev_tags(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Read the Jev tag ledger written by ``search-matugen jev-tag``."""
    path = path or JEV_TAGS
    tags: dict[str, dict[str, Any]] = {}
    if not path.exists():
        return tags
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("id"):
                # Keep only what _apply_jev_tags/metatags.from_tag read: the
                # *_probs/capabilities dicts cost ~300 MB across the ledger.
                tags[rec["id"]] = {k: rec[k] for k in JEV_TAG_KEYS if k in rec}
    return tags


def _apply_jev_tags(questions: list[dict[str, Any]],
                    tags: dict[str, dict[str, Any]]) -> int:
    """Prefer Jev's dział, index its difficulty, and honour its figure flag."""
    applied = 0
    norm_cache: dict[str, str] = {}

    def get_norm(s: str) -> str:
        res = norm_cache.get(s)
        if res is None:
            res = normalize.search_text(s)
            norm_cache[s] = res
        return res

    for q in questions:
        tag = tags.get(q.get("id"))
        if not tag:
            continue
        applied += 1
        topic = tag.get("topic")
        if topic:
            existing = [t.strip() for t in (q.get("topics") or "").split(",") if t.strip()]
            merged = [topic] + [t for t in existing if t.lower() != topic.lower()]
            q["topics"] = ", ".join(merged)
            current = q.get("topics_source")
            q["topics_source"] = "jev" if not current else "multiple"
            q["meta_norm"] = " ".join(
                filter(None, [q.get("meta_norm"), get_norm(topic)])).strip()
        if tag.get("difficulty") is not None:
            q["difficulty"] = int(tag["difficulty"])
            q["meta_norm"] = " ".join(
                filter(None, [q.get("meta_norm"),
                              get_norm(tag.get("difficulty_label") or "")])).strip()
        if tag.get("method"):
            q["solution_method"] = tag["method"]
            q["meta_norm"] = " ".join(
                filter(None, [q.get("meta_norm"),
                              get_norm(tag["method"].replace("_", " "))])).strip()
        if tag.get("answer_form"):
            q["answer_form"] = tag["answer_form"]
        if tag.get("group_id"):
            q["jev_group"] = tag["group_id"]
            q["group_label"] = tag.get("group_label")
        if tag.get("visual") is not None and tag["visual"] >= 0.5:
            q["needs_image"] = True
    return applied


def _apply_meta_tags(questions: list[dict[str, Any]],
                     tags: dict[str, dict[str, Any]]) -> int:
    """Index hidden meta-tags for every question into ``meta_norm``.

    Deterministic command/representation tags run for all questions; the Jev tag
    record adds bloom level, time band and tool needs. Nothing here is shown to
    the user — it only widens what a query can match.
    """
    applied = 0
    norm_cache: dict[str, str] = {}

    def get_norm(s: str) -> str:
        res = norm_cache.get(s)
        if res is None:
            res = normalize.search_text(s)
            norm_cache[s] = res
        return res

    for q in questions:
        groups = [metatags.deterministic(q.get("text"))]
        if q.get("solution_method"):
            groups.append([q["solution_method"].replace("_", " ")])
        if q.get("answer_form"):
            groups.append([q["answer_form"].replace("_", " ")])
        tag = tags.get(q.get("id"))
        if tag:
            groups.append(metatags.from_tag(tag))
        merged = metatags.merge(*groups)
        if not merged:
            continue
        q["meta_tags"] = ", ".join(merged)
        joined_merged = " ".join(get_norm(t) for t in merged)
        q["meta_norm"] = " ".join(
            filter(None, [q.get("meta_norm"), joined_merged])).strip()
        applied += 1
    return applied


def _add_solution(question: dict[str, Any], source: str, text: Any) -> bool:
    """Keep a source's worked solution; first (highest precedence) is default."""
    if not text:
        return False
    entries = question.setdefault("solutions", [])
    if any(e.get("source") == source for e in entries):
        return False
    entries.append({"source": source, "text": text})
    if not question.get("solution"):
        question["solution"] = text
        question["solution_source"] = source
    return True


def _apply_vocational(questions: dict[str, dict[str, Any]],
                      paper: dict[str, Any]) -> None:
    """Index a vocational paper's qualification symbols and trade group.

    Symbols (``EE``, ``ELM`` …) are read from the exam text and folded into
    ``meta_norm`` together with the trade-group name, so a code query anchors
    the paper's questions instead of matching fuzzy text. Every full code also
    contributes its letters+digits form (``elm02``) and its digits in both
    padded and plain form (``02``/``2``), so ``elm 02`` and ``elm 2`` both
    anchor the same arkusz. Practical/scanned exams whose text never spells
    the code still get it from their id prefix (``elm02-2026-…``).
    """
    codes: set[str] = set()
    tokens: set[str] = set()
    for question in questions.values():
        text = question.get("text")
        if not text or "." not in text:
            continue
        full = vocational.codes_in(text)
        for symbol, digits in full:
            codes.add(symbol)
            tokens.update((symbol.lower(), symbol.lower() + digits,
                           digits, str(int(digits))))
        tokens.update(s.lower() for s in vocational.symbols_in(text))
    prefix = re.match(r"([a-z]{1,4})(\d{2})(?:[-_.]|$)", paper.get("id") or "", re.I)
    if prefix and prefix.group(1).upper() in vocational.KNOWN:
        symbol, digits = prefix.group(1).lower(), prefix.group(2)
        codes.add(symbol.upper())
        tokens.update((symbol, symbol + digits, digits, str(int(digits))))
    if not codes:
        return
    categories: list[str] = []
    for code in sorted(codes):
        categories.extend(vocational.SYMBOL_TO_CATEGORIES.get(code, ()))
    for category in dict.fromkeys(categories):
        tokens.update(normalize.search_text(category).split())
    # Add trade titles and aliases for all detected codes and symbols
    for code_str in list(tokens):
        if re.fullmatch(r"[a-z]{1,4}\d{2}", code_str):
            for trade in vocational.trades_for_code(code_str):
                tokens.update(normalize.search_text(trade.title).split())
    for symbol in sorted(codes):
        for trade in vocational.trades_for_symbol(symbol):
            tokens.update(normalize.search_text(trade.title).split())
    extra = " ".join(dict.fromkeys(tokens))
    if extra:
        for question in questions.values():
            question["meta_norm"] = f"{question.get('meta_norm') or ''} {extra}".strip()
    # remember the trade group for the paper page / diagnostics
    paper["_vocational"] = {"codes": sorted(codes),
                            "categories": list(dict.fromkeys(categories))}


def _apply_math(questions: dict[str, dict[str, Any]], paper: dict[str, Any],
                math_problems: dict[str, dict[str, Any]]) -> None:
    for number, override in math_problems.items():
        qid = f"{paper['id']}/zad/{number}"
        existing = questions.get(qid)
        if existing is None:
            existing = _base_question(paper, {"id": qid, "number": number})
            questions[qid] = existing
        existing["text"] = override["text"]
        existing["text_norm"] = override["text_norm"]
        # Never clear an official OCR answer: only fill a gap.
        if override.get("answer"):
            existing["answer"] = override["answer"]
        existing["ptype"] = override.get("ptype") or existing.get("ptype")
        if override.get("points") is not None:
            existing["points"] = override["points"]
        existing["needs_image"] = bool(override.get("needs_image"))
        existing["source"] = "matugen"


def _apply_site(question: dict[str, Any], data: dict[str, Any]) -> None:
    """Attach a correlated site description + solution to a PDF question."""
    if data.get("site_question"):
        question["text"] = f"{question.get('text') or ''}\n{data['site_question']}".strip()
        question["text_norm"] = " ".join(
            filter(None, [question.get("text_norm"),
                          normalize.search_text(data["site_question"])])
        ).strip()
        question["text_source"] = "site"
    if data.get("solution_image"):
        question["solution_image"] = data["solution_image"]


def _add_link(question: dict[str, Any], source: str, url: Any) -> None:
    """Link a hidden source's page instead of showing its content.

    The link rides in ``solutions`` as an entry without text: it never reaches
    the search text, and the UI renders it as a "Zobacz rozwiązanie na …" tab
    after every written solution.
    """
    if not url:
        return
    entries = question.setdefault("solutions", [])
    if not any(e.get("source") == source for e in entries):
        entries.append({"source": source, "url": str(url)})


def _enrich(question: dict[str, Any], source: str, data: dict[str, Any] | None,
            apply: Any) -> None:
    """Apply one source's enrichment, or only its link when the policy hides it."""
    if not data:
        return
    if source_policy.shows(source):
        apply(question, data)
    else:
        _add_link(question, source, data.get("source_url"))


def _apply_enrichments(questions: dict[str, dict[str, Any]],
                       site_enrich: dict[str, dict[str, Any]]) -> None:
    for question in questions.values():
        qid = question["id"]
        _enrich(question, "site", site_enrich.get(qid), _apply_site)


def _apply_ai_solutions(questions: dict[str, dict[str, Any]], paper: dict[str, Any],
                        available_solutions: set[str] | None = None) -> None:
    """Fill genuine gaps (no official answer/answer_text/solution_image) with
    solver-agent output from ``solutions/<paper_id>.json``, tagged
    ``source='ai'``. Never overrides an existing official or curated answer.
    """
    if available_solutions is not None:
        safe = paper["id"].replace("/", "_")
        if safe not in available_solutions:
            return
    sol = ai_solutions.load_paper(paper["id"])
    for number, entry in sol.get("questions", {}).items():
        if entry.get("status") != "solved":
            continue
        question = questions.get(f"{paper['id']}/zad/{number}")
        if question is None:
            continue
        if question.get("answer_text") or question.get("answer") or question.get("solution_image"):
            continue
        if entry.get("answer"):
            question["answer"] = entry["answer"]
            question["answer_source"] = "ai"
        _add_solution(question, "ai", entry.get("answer_text"))
        question["source"] = "ai"


#: Search text longer than this (segmentation failures, whole vocational
#: documents) is truncated for the index only: ts_rank_cd is diluted by huge
#: fields and the GIN/trigram index grows without adding useful matches.
MAX_SEARCH_TEXT = 20000


def _finalize_sources(q: dict[str, Any]) -> None:
    """Derive ``source`` and fold worked solutions into the search text.

    Authority for search/UI follows the official key text when present
    (``answer_text_source``), else the short answer, else the worked solution.
    This stops a weaker provenance that only filled a letter from demoting an
    official OCR rubric to "non-official".

    Worked solutions go to ``solution_norm`` (which feeds ``solution_vec``), a
    separate vector searched only as a last resort: a stray word in an
    explanation must not pull a task into an unrelated query, but a concept that
    only appears in a solution is still findable.
    """
    if q.get("answer_text") and q.get("answer_text_source"):
        q["source"] = q["answer_text_source"]
    else:
        q["source"] = (q.get("answer_source") or q.get("solution_source")
                       or q.get("source") or "ocr")
    # Some builders only set a single solution; normalize to a list.
    entries = q.get("solutions")
    if not isinstance(entries, list):
        entries = ([{"source": q.get("solution_source") or "", "text": q["solution"]}]
                   if q.get("solution") else [])
    extras = []
    for entry in entries:
        text = entry.get("text")
        if text:
            extra = normalize.search_text(text[:MAX_SEARCH_TEXT])
            if extra:
                extras.append(extra)
    q["solutions"] = json.dumps(entries, ensure_ascii=False) if entries else None
    if extras:
        joined = " ".join(filter(None, [q.get("solution_norm"), *extras])).strip()
        q["solution_norm"] = joined[:MAX_SEARCH_TEXT]
    # Split statistics out of the coarse "prawdopodobieństwo" topic and make
    # the derived labels searchable (search_vec is generated from text_norm).
    before = q.get("topics") or ""
    if q.get("subject") == "matematyka":
        refined = math_topics.refine_topics(before, q.get("text"), q.get("subject"))
    else:
        refined = before
    if refined and refined != before:
        known = {t.strip().lower() for t in before.split(",")}
        added = [t.strip() for t in refined.split(",")
                 if t.strip() and t.strip().lower() not in known]
        if added:
            q["text_norm"] = " ".join(
                filter(None, [q.get("text_norm"), *added])).strip()
    q["topics"] = refined
    text_norm = q.get("text_norm") or ""
    if len(text_norm) > MAX_SEARCH_TEXT:
        q["text_norm"] = text_norm[:MAX_SEARCH_TEXT].rsplit(" ", 1)[0]


def _site_paper_row(pid: str, meta: dict[str, Any], count: int) -> dict[str, Any]:
    return {
        "id": pid, "dir_name": pid, "subject": "matematyka",
        "subject_label": meta.get("title"), "category": "zbiory",
        "year": meta.get("year") or 0, "month": None, "level": meta.get("level"),
        "variant": None, "seq": 0, "exam_pdf": None, "key_pdf": None,
        "transcript_pdf": None, "source_sha256": None, "page_count": None,
        "engine": "svg", "question_count": count,
    }


def _site_question(paper: dict[str, Any], sq: dict[str, Any]) -> dict[str, Any]:
    text = sq.get("text") or ""
    number = str(sq["number"])
    return {
        "id": sq["id"], "paper_id": paper["id"], "number": number,
        "parent": number.split(".")[0], "sort": _sort_key(number),
        "points": None, "ptype": "open", "subject": "matematyka", "category": "zbiory",
        "year": paper["year"], "month": None, "level": paper["level"], "variant": None,
        "text": text, "text_norm": normalize.search_text(text),
        "meta_norm": _meta_norm(paper, {"number": number}),
        "answer": sq.get("answer"), "answer_text": None, "solution": None,
        "answer_source": "site" if sq.get("answer") else None,
        "answer_text_source": None, "solution_source": None,
        "topics_source": None, "text_source": "site",
        "answer_page": None,
        "page_from": None, "page_to": None, "y_from": None, "y_to": None,
        "needs_image": bool(sq.get("image")), "image": sq.get("image"),
        "solution_image": sq.get("solution_image"), "source": "site",
    }


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def build_rows(limit: int | None = None,  # noqa: C901
               user_topics: dict[str, str] | None = None,
               ) -> tuple[list[dict], list[dict], list[dict]]:
    inv = inventory.load_snapshot()
    papers = inv["papers"]
    if limit:
        papers = papers[:limit]

    math_data: dict[str, dict] = _load_json(MATH_IMPORT, {}).get("papers", {})
    site_data: dict[str, Any] = _load_json(
        SITE_IMPORT, {"papers": {}, "questions": [], "enrich": {}}
    )
    site_enrich: dict[str, dict[str, Any]] = site_data.get("enrich", {})

    paper_rows: list[dict] = []
    file_rows: dict[str, dict] = {}
    question_rows: list[dict] = []
    base_texts: dict[str, list[str]] = {}

    paper_ids = [p["id"] for p in papers]
    with ThreadPoolExecutor(max_workers=min(32, (os.cpu_count() or 4) * 4)) as pool:
        segments_map = dict(pool.map(_load_single_segment, paper_ids))

    ocr_meta = ocr.ensure_meta(p["source_sha256"] for p in papers if p.get("source_sha256"))
    available_solutions = (
        {p.stem for p in config.SOLUTIONS_ROOT.glob("*.json")}
        if config.SOLUTIONS_ROOT.exists() else set()
    )

    for paper in papers:
        if paper["subject"] == "informator":
            paper["subject"] = inventory.parse_paper_id(paper["id"])["subject"]
        row = _paper_row(paper, ocr_meta)
        meta_parts = _paper_meta_parts(paper)
        questions: dict[str, dict[str, Any]] = {}

        seg = segments_map.get(paper["id"])
        if seg:
            base_qs = [_base_question(paper, q, meta_parts) for q in seg.get("questions", [])]
            base_texts[paper["id"]] = [bq["text_norm"] for bq in base_qs]
            for bq in base_qs:
                questions[bq["id"]] = bq

        if paper["id"] in math_data:
            _apply_math(questions, paper, math_data[paper["id"]]["problems"])

        _apply_enrichments(questions, site_enrich)
        _apply_ai_solutions(questions, paper, available_solutions)

        if paper["category"] in ("informator-zawodowy", "egzamin-zawodowy"):
            _apply_vocational(questions, paper)

        if questions:
            row["question_count"] = len(questions)
            question_rows.extend(questions.values())
        paper_rows.append(row)

        for rec in paper["files"]:
            sha = rec["sha256"]
            entry = file_rows.get(sha)
            if entry is None:
                sha_bytes = bytes.fromhex(sha) if isinstance(sha, str) and sha else sha
                file_rows[sha] = {
                    "sha256": sha_bytes, "rel_path": rec["rel_path"],
                    "size": rec["size"], "kind": rec["kind"], "seen": 1,
                }
            else:
                entry["seen"] += 1

    # Site-only collections become pseudo-papers (category "zbiory").
    site_papers = site_data.get("papers", {})
    by_paper: dict[str, list[dict[str, Any]]] = {}
    for sq in site_data.get("questions", []):
        by_paper.setdefault(sq["paper_id"], []).append(sq)
    if not source_policy.shows("site"):
        by_paper = {}
    for pid, items in by_paper.items():
        meta = site_papers.get(pid, {"title": pid})
        paper_row = _site_paper_row(pid, meta, len(items))
        paper_rows.append(paper_row)
        question_rows.extend(_site_question(paper_row, sq) for sq in items)

    # Mark re-hosted duplicate papers (never delete): the weaker copy points at
    # the canonical one, so search/sitemaps can exclude it without a join.
    duplicates = dedup.duplicate_map(paper_rows, base_texts)
    if duplicates:
        for paper in paper_rows:
            if paper["id"] in duplicates:
                paper["duplicate_of"] = duplicates[paper["id"]]
        for q in question_rows:
            canonical = duplicates.get(q["paper_id"])
            if canonical:
                q["duplicate_of"] = canonical

    # Every source import is folded into the rows by now. Drop them (and the
    # segments) before the tagging passes below stack on top.
    del (inv, papers, segments_map, math_data, site_data, site_enrich,
         base_texts, ocr_meta)
    _release_memory()

    # Learn each topic's vocabulary from the questions the sources already
    # labelled, then tag the rest from their top non-filler words.
    vocab = topics_engine.mine_vocab(
        (q.get("subject"), q.get("text") or "",
         [t.strip() for t in (q.get("topics") or "").split(",") if t.strip()])
        for q in question_rows if q.get("topics"))
    _release_memory()

    # Fold the TypeSafe Jev tags (dział, difficulty, figure flag) onto the
    # corpus; Jev's label wins over a weak source one but keeps it as secondary.
    jev_tags = _load_jev_tags()
    counts = [0, 0, 0]
    _add_counts(counts, _finish_rows(question_rows, vocab, jev_tags, user_topics))
    if jev_tags:
        print(f"[load] jev tags applied: {counts[0]}", flush=True)
    if counts[1]:
        print(f"[load] meta-tags indexed: {counts[1]}", flush=True)
    if counts[2]:
        print(f"[load] community categories applied: {counts[2]}", flush=True)

    return (paper_rows, list(file_rows.values()), question_rows)


def _add_counts(total: list[int], counts: tuple[int, int, int]) -> None:
    for i, n in enumerate(counts):
        total[i] += n


def _finish_rows(rows: list[dict[str, Any]], vocab: dict[str, Any],
                 jev_tags: dict[str, dict[str, Any]],
                 user_topics: dict[str, str] | None) -> tuple[int, int, int]:
    """Per-row tagging once the vocabulary is known; rows are independent."""
    for q in rows:
        _finalize_sources(q)
        if not q.get("topics"):
            q["topics"] = topics_engine.classify(q.get("subject"), q.get("text"), vocab)
    tagged = _apply_jev_tags(rows, jev_tags) if jev_tags else 0
    # Hidden, machine-only meta-tags for every question (search reach + grouping).
    metas = _apply_meta_tags(rows, jev_tags)

    # Precompute topics_arr (text[]) and topic_paths (ltree[]) for fast indexed lookups
    for q in rows:
        raw_topics = q.get("topics")
        if raw_topics:
            items = [t.strip() for t in str(raw_topics).replace(";", ",").split(",") if t.strip()]
            q["topics_arr"] = items if items else None
            paths = taxonomy.topics_to_paths(q.get("subject"), items)
            q["topic_paths"] = paths if paths else None
        else:
            q["topics_arr"] = None
            q["topic_paths"] = None
    users = _apply_user_topics(rows, user_topics) if user_topics else 0
    return tagged, metas, users


def _copy(cur: psycopg.Cursor, table: str, fields: list[str], rows: Iterable[dict]) -> None:
    if not rows:
        return
    columns = ", ".join(fields)
    with cur.copy(f"COPY {table} ({columns}) FROM STDIN") as copy:
        for row in rows:
            copy.write_row([
                v.replace("\x00", "") if isinstance(v, str) and "\x00" in v else v
                for v in (row.get(f) for f in fields)
            ])


def _user_topic_prefs(conn) -> dict[str, str]:
    """Community-preferred topics (survive a reload; kept out of ``truncate``)."""
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT question_id, topic FROM question_user_topic")
            return {row[0]: row[1] for row in cur.fetchall()}
    except Exception:  # table missing on an older DB
        return {}


def _apply_user_topics(rows: list[dict[str, Any]], prefs: dict[str, str]) -> int:
    """Prefer the community topic but keep the source one after it."""
    applied = 0
    for row in rows:
        topic = prefs.get(row.get("id"))
        if not topic:
            continue
        existing = (row.get("topics") or "").strip()
        row["topics"] = topic if not existing else f"{topic}, {existing}"
        applied += 1
    return applied


def _group_rows(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Aggregate Jev groups from the tagged questions (one row per group)."""
    groups: dict[str, dict[str, Any]] = {}
    for q in rows:
        gid = q.get("jev_group")
        if not gid:
            continue
        entry = groups.get(gid)
        if entry is None:
            groups[gid] = {
                "id": gid, "label": q.get("group_label"), "subject": q.get("subject"),
                "topic": (q.get("topics") or "").split(",")[0].strip() or None,
                "method": q.get("solution_method"), "difficulty": q.get("difficulty"),
                "size": 1,
            }
        else:
            entry["size"] += 1
    return sorted(groups.values(), key=lambda g: -g["size"])


def _release_memory() -> None:
    gc.collect()
    with contextlib.suppress(OSError, AttributeError):
        ctypes.CDLL("libc.so.6").malloc_trim(0)


def run(limit: int | None = None) -> int:
    if textfold.enable():
        print("[load] native (Mojo) search_text enabled", flush=True)
    if native.build("fast_normalize") is not None:
        print("[load] native (Mojo) mojibake check enabled", flush=True)
    with db.connect() as conn:
        # One loader at a time. The advisory lock is held for the whole run —
        # the multi-GB row build included — so two concurrent loads can neither
        # interleave their staging/swap nor both hold ~2 GB of rows at once.
        print("[load] acquiring loader lock...", flush=True)
        db.acquire_load_lock(conn)
        try:
            db.init_tables(conn)
            # Community topics are folded in while building, so they are part
            # of the staged rows from the start.
            prefs = _user_topic_prefs(conn)
            paper_rows, file_rows, question_rows = build_rows(limit, prefs)
            _release_memory()
            paper_ids = {p["id"] for p in paper_rows}
            if len(paper_ids) != len(paper_rows):
                raise ValueError("duplicate paper ids would abort the COPY into papers")
            orphan = {q["paper_id"] for q in question_rows} - paper_ids
            if orphan:
                raise ValueError(
                    f"questions reference missing papers: {sorted(orphan)[:5]}")
            print(f"[load] {len(paper_rows)} papers, {len(question_rows)} questions, "
                  f"{len(file_rows)} unique files", flush=True)
            with conn.cursor() as cur:
                cur.execute("SET synchronous_commit = off")
                # Kept modest: the box has ~8 GB shared with live services, and a
                # 1GB budget with 4 workers pushed it into swap thrash.
                cur.execute("SET maintenance_work_mem = '512MB'")
                cur.execute("SET max_parallel_maintenance_workers = 2")
                cur.execute("SET work_mem = '256MB'")
            # Any staging schema left by a crashed loader is stale: we hold the
            # loader lock, so no other run is active.
            db.drop_stale_stages(conn)
            # A run-scoped schema: a concurrent or stale loader can never drop or
            # publish this run's tables. The site keeps serving the live tables
            # in public until the swap.
            stage = db.new_stage_schema()
            try:
                db.create_stage(conn, stage)
                print(f"[load] staging in {stage}", flush=True)
                print("[load] COPYing rows...", flush=True)
                t_c = time.perf_counter()
                with conn.cursor() as cur:
                    _copy(cur, "papers", PAPER_FIELDS, paper_rows)
                    _copy(cur, "files",
                          list(file_rows[0].keys()) if file_rows else [], file_rows)
                    _copy(cur, "questions", QUESTION_FIELDS, question_rows)
                    groups = _group_rows(question_rows)
                    if groups:
                        _copy(cur, "question_group", list(groups[0].keys()), groups)
                print(f"[load] COPY finished in {time.perf_counter() - t_c:.2f}s",
                      flush=True)
                # The row lists hold ~2 GB; free them before Postgres starts its
                # memory-hungry index builds so the two peaks don't stack.
                del paper_rows, file_rows, question_rows, groups, paper_ids
                _release_memory()

                print("[load] creating secondary indexes...", flush=True)
                t_i = time.perf_counter()
                db.create_indexes(conn)
                print(f"[load] indexes created in {time.perf_counter() - t_i:.2f}s",
                      flush=True)
                with conn.cursor() as cur:
                    cur.execute("ANALYZE questions")
                    cur.execute("ANALYZE papers")
                print("[load] swapping in the new corpus...", flush=True)
                db.swap_stage(conn, stage)
            except BaseException:
                # Never leave a half-built stage behind; the live corpus is
                # untouched (the swap is the only write to public).
                db.drop_stage(conn, stage)
                raise

            print("[load] refreshing search tokens...", flush=True)
            t_r = time.perf_counter()
            db.refresh_tokens(conn)
            print(f"[load] tokens refreshed in {time.perf_counter() - t_r:.2f}s",
                  flush=True)

            db.set_loaded_at(conn)
            with conn.cursor() as cur:
                cur.execute("ANALYZE search_token")
            print("[load] computing similar questions...", flush=True)
            t_s = time.perf_counter()
            similar.build(conn)
            print(f"[load] similar questions in {time.perf_counter() - t_s:.2f}s",
                  flush=True)
            counts = db.table_counts(conn)
        finally:
            with contextlib.suppress(Exception):
                db.release_load_lock(conn)
    print(f"[load] done: {counts}", flush=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Load index into PostgreSQL")
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()
    return run(limit=args.limit)


if __name__ == "__main__":
    raise SystemExit(main())
