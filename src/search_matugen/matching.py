"""Meilisearch-style query controls: typo-tolerance tiers and matching strategy.

Pure helpers (no database, no FastAPI) so they can be unit-tested offline and
reused by the query pipeline in :mod:`search_matugen.server`.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

#: Supported ``matchingStrategy`` values (Meilisearch: ``last`` | ``all`` |
#: ``frequency``). ``last`` is the default and preserves the historical
#: progressive relaxation of the query pipeline.
STRATEGIES: tuple[str, ...] = ("last", "all", "frequency")


def typo_budget(token: str, one_min: int, two_min: int) -> int:
    """How many edits to tolerate in *token* (0, 1 or 2).

    Mirrors Meilisearch's ``minWordSizeForTypos``: words shorter than *one_min*
    are never corrected, words in ``[one_min, two_min)`` tolerate one edit, and
    words of *two_min* or more characters tolerate two.
    """
    length = len(token)
    if length < one_min:
        return 0
    if length < two_min:
        return 1
    return 2


def order_by_frequency(
    attempts: Sequence[Any],
    text_tokens: Sequence[str],
    frequencies: dict[str, int],
) -> list[Any]:
    """Reorder relaxed attempts so the most frequent terms are dropped first.

    The ``frequency`` matching strategy (Meilisearch) removes the query words
    that occur most often in the corpus before rarer, more discriminating ones.
    Full-AND attempts (which drop nothing) keep their place at the front; every
    other attempt is ordered by the summed corpus frequency of the tokens it
    omits, descending. Ties keep their original order (stable sort).
    """
    wanted = set(text_tokens)
    if not wanted or len(attempts) < 2:
        return list(attempts)

    def sort_key(indexed: tuple[int, Any]) -> tuple[int, int, int]:
        index, attempt = indexed
        dropped = wanted - set(attempt[1])
        if not dropped:
            return (0, 0, index)
        return (1, -sum(frequencies.get(token, 0) for token in dropped), index)

    return [attempt for _, attempt in sorted(enumerate(attempts), key=sort_key)]
