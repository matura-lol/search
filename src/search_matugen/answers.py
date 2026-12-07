"""Answer-key parsing: slice a key PDF by problem markers and pull answers.

CKE keys mostly use the same ``Zadanie N[.M]`` headers as the exam, so a key
can be cut into sections with the same marker logic as the questions. Closed
tasks usually expose a single letter; open tasks keep the rubric / model-answer
prose as text.

Older keys (~2010s "Model odpowiedzi i schemat oceniania" documents, common in
geografia/biologia/chemia/historia/wos) drop the ``Zadanie`` heading entirely
and are a 4-column table instead: ``Nr zad. | Poprawna/przykładowa odpowiedź |
Pkt | Kryterium oceniania``, e.g. a row reading ``2.1 Leśniczówka Stara Piła``.
When the standard marker scan finds nothing, ``find_markers_tabular`` falls
back to treating leftmost-column ``N[.M]``-led lines as markers.
"""

from __future__ import annotations

import re
from typing import Any

from search_matugen.sections import find_markers, slice_sections

_TABULAR_MARKER_RE = re.compile(r"^\s*(\d{1,2}(?:\.\d{1,2})?)[.\s]")
_TABULAR_COLUMN_SLACK = 20.0


def find_markers_tabular(pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fallback marker scan for table-formatted keys (no ``Zadanie`` headings).

    Each row's problem number sits in the leftmost column; rationale text
    wrapped onto further lines is indented further right. Per page, only
    number-led lines close to the page's minimum x among such candidates are
    treated as row starts, so indented continuation lines (and stray digits
    in other columns, e.g. the ``Pkt`` range ``0-1``) aren't mistaken for
    markers.
    """
    markers: list[dict[str, Any]] = []
    seen: set[str] = set()
    for page in pages:
        page_no = page["page"]
        candidates = []
        for line_idx, line in enumerate(page.get("lines", [])):
            match = _TABULAR_MARKER_RE.match(line.get("t", ""))
            if not match:
                continue
            candidates.append((line["b"][0], line_idx, match.group(1), line))
        if not candidates:
            continue
        col_x = min(c[0] for c in candidates)
        for x0, line_idx, number, line in candidates:
            if x0 > col_x + _TABULAR_COLUMN_SLACK:
                continue
            if number in seen:
                continue
            seen.add(number)
            markers.append({
                "id": number,
                "page": page_no,
                "y0": line["b"][1],
                "line_idx": line_idx,
                "points": None,
            })
    return markers

_LETTER_HINT = re.compile(
    r"(?:poprawna\s+odpowied[źzŸ]|odpowied[źzŸ]\s+prawid[łl³]ow\w*|odpowied[źzŸ]|answer)"
    r"\s*[:\-\u2013]?\s*\(?\s*([A-E])\b",
    re.IGNORECASE,
)
_INLINE_PAIR = re.compile(r"\b(\d{1,2}(?:\.\d{1,2})?)\s*[.:)]?\s*([A-E])\b")
_SOLO_LETTER = re.compile(r"(?<![A-Za-z])([A-E])(?![A-Za-z])")
_MULTI = re.compile(r"\b([A-E])(?:\s*,\s*([A-E])){2,}")


def extract_inline_answer(text: str) -> str | None:
    """Letter from an explicit inline key phrase (``Odpowiedź prawidłowa: C``).

    Unlike :func:`extract_letters` this never falls back to guessing a lone
    letter, so it is safe to run over a question that also lists the A-D
    options (vocational ``Przykładowe zadanie`` items carry their own key).
    """
    if not text:
        return None
    hint = _LETTER_HINT.search(text)
    return hint.group(1) if hint else None


def extract_letters(text: str) -> str | None:
    """Best-effort single/multi letter answer from a key section."""
    if not text:
        return None
    hint = _LETTER_HINT.search(text)
    if hint:
        return hint.group(1)
    multi = _MULTI.search(text)
    if multi:
        return ", ".join(re.findall(r"[A-E]", multi.group(0)))
    letters = _SOLO_LETTER.findall(text)
    compact = len(re.sub(r"\s+", "", text))
    if 1 <= len(letters) <= 3 and compact <= 400:
        unique = list(dict.fromkeys(letters))
        return ", ".join(unique)
    return None


# Flat two-column key rows: a bare number in the leftmost column and the
# answer in a right column (Politechnika Łódzka trial papers and similar).
_NUMBER_ROW_RE = re.compile(r"^\s*(\d{1,2})\s*(?:[.\-\u2013]\s*(?:\d+\s*pkt)?)?\s*$")
_COLUMN_LEFT_SLACK = 20.0
_COLUMN_Y_TOL = 6.0


def parse_key_columns(pages: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Pair ``number | answer`` rows of a two-column key by vertical position.

    The task numbers sit in the leftmost x-cluster; each numeric row is paired
    with the line(s) to its right that share its y-centre.
    """
    out: dict[str, dict[str, Any]] = {}
    for page in pages:
        lines = [ln for ln in page.get("lines", []) if ln.get("t", "").strip()]
        numeric = [(m.group(1), ln)
                   for ln in lines if (m := _NUMBER_ROW_RE.match(ln["t"]))]
        if len(numeric) < 3:
            continue
        min_x = min(ln["b"][0] for _, ln in numeric)
        for number, line in numeric:
            x0 = line["b"][0]
            if x0 > min_x + _COLUMN_LEFT_SLACK:
                continue
            centre = (line["b"][1] + line["b"][3]) / 2
            answers = [ln for ln in lines
                       if ln["b"][0] > x0 + _COLUMN_LEFT_SLACK
                       and abs((ln["b"][1] + ln["b"][3]) / 2 - centre) <= _COLUMN_Y_TOL]
            answers.sort(key=lambda ln: ln["b"][0])
            text = "\n".join(ln["t"] for ln in answers).strip()
            if not text:
                continue
            out.setdefault(number, {
                "text": text,
                "letters": extract_letters(text),
                "page_from": page["page"],
                "page_to": page["page"],
                "y_from": line["b"][1],
            })
    return out


def parse_key(pages: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Map problem number -> section text / letters / source location."""
    standard = find_markers(pages)
    tabular = find_markers_tabular(pages)
    # Prefer whichever scan actually captures the document: a table-formatted
    # key has no real ``Zadanie`` headings, but a stray prose mention (e.g.
    # "por. zadanie 3") can still give `standard` a spurious marker or two.
    markers = tabular if len(tabular) > len(standard) else standard
    sections = slice_sections(pages, markers)
    out: dict[str, dict[str, Any]] = {}
    for section in sections:
        text = section["text"]
        out[section["id"]] = {
            "text": text,
            "letters": extract_letters(text),
            "page_from": section["page_from"],
            "page_to": section["page_to"],
            "y_from": section["y_from"],
        }
    # Two-column numeric tables (``1 | B``) have no marker text to slice; use
    # the column pairing when it captures more rows than the marker scan.
    columns = parse_key_columns(pages)
    if len(columns) > len(out):
        out = columns
    else:
        for number, entry in columns.items():
            out.setdefault(number, entry)
    return out


def lookup(keys: dict[str, dict[str, Any]], number: str) -> dict[str, Any] | None:
    """Find the key section for a question, falling back to its parent number."""
    if number in keys:
        return keys[number]
    parent = number.split(".")[0]
    if parent in keys:
        return keys[parent]
    # Unnumbered ``Zad.`` questions are relabelled ``Z<n>``; a key written as a
    # plain ``n`` table still matches them.
    if parent[:1] == "Z" and parent[1:] in keys:
        return keys[parent[1:]]
    return None


def _inline_pairs(text: str) -> dict[str, str]:
    return dict(_INLINE_PAIR.findall(text))


def parse_key_inline(text: str) -> dict[str, str]:
    """Pull ``1.1 B`` style pairs out of a flat answer table."""
    return _inline_pairs(text)
