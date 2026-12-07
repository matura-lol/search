"""Elasticsearch-style highlighting: ``<em>``-wrapped fragments around matches.

Pure and dependency-free. The search folds diacritics and matches by prefix, so
highlighting does the same: a query token marks any word it is a prefix of
(inflections included) and synonyms are honoured. The text around the tags is
HTML-escaped, so a fragment is safe to inject as HTML.
"""

from __future__ import annotations

import html
import re

from search_matugen import nlq, normalize

#: A word: letters (Latin-1 + Latin Extended-A/B cover Polish) and digits.
_WORD_RE = re.compile(r"[0-9A-Za-z\u00c0-\u024f]+")

DEFAULT_PRE = "<em>"
DEFAULT_POST = "</em>"


def _matches(folded: str, tokens: list[str]) -> bool:
    for token in tokens:
        stem = nlq.token_stem(token)
        candidates = nlq.SYNONYM_EXPANSIONS.get(stem, (stem,)) if stem else (token,)
        for candidate in candidates:
            if len(candidate) >= 2 and folded.startswith(candidate):
                return True
    return False


def _snap_start(text: str, start: int) -> int:
    if start <= 0:
        return 0
    space = text.rfind(" ", 0, start)
    return space + 1 if space != -1 else 0


def _snap_end(text: str, end: int) -> int:
    if end >= len(text):
        return len(text)
    space = text.find(" ", end)
    return space if space != -1 else len(text)


def _windows(text: str, spans: list[tuple[int, int]], size: int,
             max_fragments: int) -> list[tuple[int, int]]:
    length = len(text)
    groups: list[tuple[int, int]] = []
    current: list[int] | None = None
    for start, end in spans:
        if current is None:
            current = [start, end]
        elif end - current[0] <= size:
            current[1] = end
        else:
            groups.append((current[0], current[1]))
            if len(groups) >= max_fragments:
                current = None
                break
            current = [start, end]
    if current is not None and len(groups) < max_fragments:
        groups.append((current[0], current[1]))

    windows: list[tuple[int, int]] = []
    for start, end in groups:
        left = max(0, start - size // 3)
        right = min(length, left + size)
        if end - start < size:
            left = max(0, right - size)
        windows.append((_snap_start(text, left), _snap_end(text, right)))
    return windows


def _render(text: str, spans: list[tuple[int, int]], start: int, end: int,
            pre: str, post: str) -> str:
    parts: list[str] = []
    pos = start
    for span_start, span_end in spans:
        clip_start, clip_end = max(span_start, start), min(span_end, end)
        if clip_start >= clip_end:
            continue
        if clip_start > pos:
            parts.append(html.escape(text[pos:clip_start]))
        parts.append(pre + html.escape(text[clip_start:clip_end]) + post)
        pos = clip_end
    if pos < end:
        parts.append(html.escape(text[pos:end]))
    fragment = "".join(parts)
    if start > 0:
        fragment = "…" + fragment
    if end < len(text):
        fragment = fragment + "…"
    return fragment


def fragments(text: str | None, tokens: list[str], *, pre: str = DEFAULT_PRE,
              post: str = DEFAULT_POST, fragment_size: int = 150,
              number_of_fragments: int = 1) -> list[str]:
    """Highlighted fragments of *text* around the *tokens* (empty when no match)."""
    text = " ".join((text or "").split())
    if not text or not tokens:
        return []
    spans = [(m.start(), m.end()) for m in _WORD_RE.finditer(text)
             if _matches(normalize.search_text(m.group(0)), tokens)]
    if not spans:
        return []
    windows = _windows(text, spans, fragment_size, number_of_fragments)
    return [_render(text, spans, start, end, pre, post) for start, end in windows]
