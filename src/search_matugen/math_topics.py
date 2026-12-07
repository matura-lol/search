"""Split statistics out of the coarse mathematics "prawdopodobieństwo" topic.

The CKE dział is *"Kombinatoryka, rachunek prawdopodobieństwa i statystyka"*, so
the upstream sources tag every mean/median/mode task with the single label
"prawdopodobieństwo". This derives the statistics side (średnia, mediana,
dominanta, odchylenie standardowe, wariancja) from the task text so those tasks
are searchable and filterable as their own dział.

Dependency-free and deterministic; applied at load time for matematyka only.
"""

from __future__ import annotations

import re

#: Label -> regex over the (lower-cased, diacritics-kept) task text.
_PATTERNS: tuple[tuple[str, str], ...] = (
    ("średnia arytmetyczna", r"\bśredni\w*\s+arytmetyczn\w*"),
    ("średnia ważona", r"\bśredni\w*\s+ważon\w*"),
    ("średnia geometryczna", r"\bśredni\w*\s+geometryczn\w*"),
    ("średnia harmoniczna", r"\bśredni\w*\s+harmoniczn\w*"),
    ("mediana", r"\bmedian\w*"),
    ("dominanta", r"\b(?:dominant|modaln)\w*"),
    ("odchylenie standardowe", r"\b(?:odchyleni|odchyleń)\w*\s+standardow\w*"),
    ("odchylenie przeciętne", r"\b(?:odchyleni|odchyleń)\w*\s+przeciętn\w*"),
    ("wariancja", r"\bwariancj\w*"),
    ("kwartyl", r"\bkwartyl\w*"),
    ("percentyl", r"\bpercentyl\w*"),
    ("rozstęp", r"\brozstęp\w*"),
)
_COMPILED_PATTERNS = tuple((label, re.compile(pattern)) for label, pattern in _PATTERNS)
#: Generic "średnia" (not średniowiecze etc.), matched after the specific ones.
_MEAN_RE = re.compile(r"\bśredni(?:a|ą|e|ej|ich|ie|iego|iemu|im|imi)\b")
_MEAN_SPECIFIC = re.compile(
    r"\bśredni\w*\s+(?:arytmetyczn|ważon|geometryczn|harmoniczn)\w*")
#: A real probability cue keeps the "prawdopodobieństwo" label in place. Word
#: boundaries stop "kulisty"/"kartezjański"/"silnik" from counting.
_PROBABILITY_CUE = re.compile(
    r"prawdopodob|losow|rzuc|kostk|monet|\bkuli\b|\bkart(?:y|ach|ę|ą|om|ami)?\b|"
    r"bernoull|zdarzen|kombinacj|permutacj|silni[aeęy]\b|dwumian")

_STATS_KEYWORDS = (
    "średni", "median", "dominant", "modaln", "odchylen", "wariancj",
    "kwartyl", "percentyl", "rozstęp",
)


def statistics_topics(text: str | None) -> list[str]:
    """Statistics sub-topics present in ``text`` (``[]`` when none)."""
    if not text:
        return []
    low = text.lower()
    if not any(k in low for k in _STATS_KEYWORDS):
        return []
    found: list[str] = []
    for label, pattern in _COMPILED_PATTERNS:
        if pattern.search(low):
            found.append(label)
    if _MEAN_RE.search(low) and not _MEAN_SPECIFIC.search(low):
        found.append("średnia")
    return found


def refine_topics(topics: str | None, text: str | None,
                  subject: str | None) -> str | None:
    """Append statistics labels, dropping a bare "prawdopodobieństwo" label.

    Only touches tasks that clearly are statistics and carry no probability cue,
    so mixed tasks keep both sides.
    """
    if subject != "matematyka":
        return topics
    stats = statistics_topics(text)
    if not stats:
        return topics
    existing = [t.strip() for t in (topics or "").split(",") if t.strip()]
    if not _PROBABILITY_CUE.search((text or "").lower()):
        # Drop only the probability component; keep "… i kombinatoryka" etc.
        kept: list[str] = []
        for label in existing:
            parts = [p.strip() for p in label.split(" i ") if p.strip()]
            parts = [p for p in parts if "prawdopodob" not in p.lower()]
            if parts:
                kept.append(" i ".join(parts))
        existing = kept
    seen = {t.lower() for t in existing}
    for label in stats:
        if label.lower() not in seen:
            existing.append(label)
            seen.add(label.lower())
    if stats and "statystyka" not in seen:
        existing.append("statystyka")
    return ", ".join(existing) or None
