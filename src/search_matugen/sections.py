"""Marker detection and section slicing shared by exams and answer keys.

CKE uses the same ``Zadanie N[.M]`` header convention in exam papers and in
their key documents, so the same code cuts both. Sections carry page and
y-coordinates so callers can also cut images.
"""

from __future__ import annotations

import re
from typing import Any

MARKER_RE = re.compile(
    r"^\s*Zadanie\s+(\d{1,2}(?:\.\d{1,2})?)\s*[.)]?\s*"
    r"(?:\((?:(?:0[\u2013\-])?(\d+)\s*(?:pkt|punkt\w*)?)\))?",
    re.IGNORECASE,
)
# Polish rozszerzona papers (and the essay part of podstawowa) label the
# composition tasks ``Temat 1.`` / ``Temat 2.`` instead of ``Zadanie``.
TEMAT_RE = re.compile(r"^\s*Temat\s+(\d{1,2})\s*[.)]?\s*", re.IGNORECASE)
# Vocational ``informator`` documents present worked sample tasks as
# ``Przykładowe zadanie N.`` (often each with an inline ``Odpowiedź
# prawidłowa: X``); the exam itself is a single ``Zadanie egzaminacyjne``.
# Later informators drop the number entirely.
EXAMPLE_RE = re.compile(
    r"^\s*Przyk[łl]adowe\s+zadanie\s+(\d{1,2})\s*[.)]?\s*", re.IGNORECASE
)
EXAMPLE_BARE_RE = re.compile(r"^\s*Przyk[łl]adowe\s+zadanie\s*[.)]?\s*$", re.IGNORECASE)
# Bilingual-class matura papers label tasks ``TASK 1. (5 points)``.
TASK_RE = re.compile(
    r"^\s*Task\s+(\d{1,2})\s*[.)]?\s*"
    r"(?:\(\s*(\d+)\s*(?:points?|pkt|punkt\w*)\s*\))?",
    re.IGNORECASE,
)
PRACTICAL_RE = re.compile(r"^\s*Zadanie\s+egzaminacyjne\s*[.:]?\s*$", re.IGNORECASE)
# Some trial papers (Politechnika Łódzka) number tasks only by their points:
# ``Zad. (1 pkt)`` — the numbers are implicit and sequential.
BARE_ZAD_RE = re.compile(
    r"^\s*Zad\.?\s*\(\s*(?:(?:0[\u2013\-])?(\d+)\s*(?:pkt|punkt\w*)?)\s*\)\s*$",
    re.IGNORECASE,
)
# Old papers (``historia``, ``wos`` …) bundle several ``Arkusz`` parts. The
# uppercase ``ARKUSZ I/II`` cover heading (unlike the mixed-case running page
# header) marks a part boundary so the last task of one part does not swallow
# the next part's cover and answer space.
ARKUSZ_RE = re.compile(r"^\s*ARKUSZ\s+([IVX]{1,4}|\d{1,2})\s*\.?\s*$")
# A ruled line of the blank answer space (dots/underscores), not task content.
_ANSWER_RULE_RE = re.compile(r"^[\s._\u2026\u00b7\u2022\u2013\u2014=]{4,}$")
_RULE_RUN = 5
MAX_MARKER_TAIL = 60


def _first_rule_block(flat: list, lo: int, hi: int) -> int | None:
    """Index of the first run of ``_RULE_RUN`` blank ruled lines in ``[lo, hi)``."""
    run = 0
    for i in range(lo, hi):
        if _ANSWER_RULE_RE.match(flat[i][2].get("t", "")):
            run += 1
            if run >= _RULE_RUN:
                return i - run + 1
        else:
            run = 0
    return None


def _line_marker(text: str) -> tuple[str, str, int | None] | None:
    """Classify one line as a task marker: ``(id, kind, points)`` or ``None``.

    Counter-based markers (unnumbered ``Zad.`` / ``Przykładowe zadanie``) come
    back with a ``__bare__`` / ``__example_bare__`` id for the caller to number.
    """
    match = MARKER_RE.match(text)
    if match and len(text[match.end():].strip()) <= MAX_MARKER_TAIL:
        return match.group(1), "zadanie", int(match.group(2)) if match.group(2) else None
    match = TASK_RE.match(text)
    if match and len(text[match.end():].strip()) <= MAX_MARKER_TAIL:
        return match.group(1), "zadanie", int(match.group(2)) if match.group(2) else None
    match = TEMAT_RE.match(text)
    if match and len(text[match.end():].strip()) <= MAX_MARKER_TAIL:
        return f"Temat {match.group(1)}", "temat", None
    match = EXAMPLE_RE.match(text)
    if match and len(text[match.end():].strip()) <= MAX_MARKER_TAIL:
        return f"P{match.group(1)}", "przyklad", None
    if EXAMPLE_BARE_RE.match(text):
        return "__example_bare__", "przyklad", None
    if PRACTICAL_RE.match(text):
        return "PE", "praktyczne", None
    match = BARE_ZAD_RE.match(text)
    if match:
        return "__bare__", "zadanie", int(match.group(1)) if match.group(1) else None
    return None


def find_markers(pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Locate every ``Zadanie N`` / ``Temat N`` header line with its position."""
    markers: list[dict[str, Any]] = []
    seen: set[str] = set()
    bare_counter = 0
    example_bare_counter = 0
    arkusz_counter = 0
    for page in pages:
        page_no = page["page"]
        for line_idx, line in enumerate(page.get("lines", [])):
            text = line.get("t", "")
            if ARKUSZ_RE.match(text):
                arkusz_counter += 1
                markers.append({
                    "id": f"__arkusz_{arkusz_counter}",
                    "kind": "break",
                    "page": page_no,
                    "y0": line["b"][1],
                    "line_idx": line_idx,
                    "points": None,
                })
                continue

            hit = _line_marker(text)
            if hit is None:
                continue
            number, kind, points = hit
            if number == "__bare__":
                bare_counter += 1
                number = f"Z{bare_counter}"
            elif number == "__example_bare__":
                example_bare_counter += 1
                number = f"PB{example_bare_counter}"
            if number in seen:
                continue
            seen.add(number)
            markers.append({
                "id": number,
                "kind": kind,
                "page": page_no,
                "y0": line["b"][1],
                "line_idx": line_idx,
                "points": points,
            })
    return markers


def flatten_lines(pages: list[dict[str, Any]]) -> list[tuple[int, int, dict[str, Any]]]:
    flat: list[tuple[int, int, dict[str, Any]]] = []
    for page in pages:
        for line_idx, line in enumerate(page.get("lines", [])):
            flat.append((page["page"], line_idx, line))
    return flat


def slice_sections(
    pages: list[dict[str, Any]], markers: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Each marker's content up to the next marker, as text and location."""
    flat = flatten_lines(pages)
    index_of: dict[tuple[int, int], int] = {
        (page_no, line_idx): i for i, (page_no, line_idx, _line) in enumerate(flat)
    }
    page_start: dict[int, int] = {}
    for i, (page_no, _line_idx, _line) in enumerate(flat):
        page_start.setdefault(page_no, i)
    sections: list[dict[str, Any]] = []
    for i, marker in enumerate(markers):
        if marker.get("kind") == "break":
            continue
        start = index_of.get((marker["page"], marker["line_idx"]), 0)
        if i + 1 < len(markers):
            nxt = markers[i + 1]
            if nxt.get("kind") == "break" and nxt["page"] > marker["page"]:
                # A new ``Arkusz`` cover follows: end before its cover page so
                # the next part's instructions/answer space are not attached,
                # and crop the image at the blank ruled answer space.
                end = page_start.get(nxt["page"], len(flat))
                page_to, y_to = nxt["page"] - 1, None
                cut = _first_rule_block(flat, start + 1, end)
                if cut is not None:
                    page_to, y_to = flat[cut][0], flat[cut][2]["b"][1]
            else:
                end = index_of.get((nxt["page"], nxt["line_idx"]), len(flat))
                page_to, y_to = nxt["page"], nxt["y0"]
        else:
            end = len(flat)
            page_to, y_to = (flat[-1][0] if flat else marker["page"]), None
            # No next marker (last task in the document): without a bound the
            # image crop runs to the last page, swallowing blank answer/essay
            # space and grading tables. Stop at the same blank ruled-line
            # block used above for a new ``Arkusz`` part, when there is one.
            cut = _first_rule_block(flat, start + 1, end)
            if cut is not None:
                page_to, y_to = flat[cut][0], flat[cut][2]["b"][1]
        text = "\n".join(flat[j][2].get("t", "") for j in range(start, end))
        sections.append({
            "id": marker["id"],
            "points": marker["points"],
            "page_from": marker["page"],
            "page_to": page_to,
            "y_from": marker["y0"],
            "y_to": y_to,
            "text": text,
        })
    return sections
