"""Local, dependency-free reranker for the two-stage search.

The lexical stage fetches a wider candidate set; this module re-scores it with
cheap, explainable features computed from columns already selected. No model,
no GPU, no extra service — it runs in-process on the request.

Rows must carry the base SQL rank and the raw ``text_norm``/``meta_norm`` at
``n_cols``, ``n_cols + 1`` and ``n_cols + 2`` respectively.
"""

from __future__ import annotations

from typing import Any

from search_matugen import nlq

#: Synonyms across query tokens and candidate texts
#: (chemistry, astronomy, Polish literature motifs, Roman numerals).
_SYNONYM_STEMS: dict[str, tuple[str, ...]] = nlq.SYNONYM_EXPANSIONS

FEATURE_WEIGHTS = {
    "base": 1.0,
    "coverage": 0.8,
    "anchor": 1.0,
    "meta": 0.3,
    "phrase": 0.8,
    "length": 0.05,
    "quality": 0.05,
    "excerpt": 0.5,
}


def _prefix_hits(tokens: list[str], text: str) -> int:
    if not tokens or not text:
        return 0
    padded = f" {text} "
    count = 0
    for token in tokens:
        stem = nlq.token_stem(token)
        synonyms = _SYNONYM_STEMS.get(stem, (stem,)) if stem else (token,)
        if f" {token}" in padded or any(bool(s) and f" {s}" in padded for s in synonyms):
            count += 1
    return count


def score_rows(rows: list[tuple[Any, ...]], tokens: list[str], n_cols: int,
               quality_indices: tuple[int, ...],
               ) -> list[tuple[float, dict[str, float]]]:
    """Score every row in place (same order): ``(total, feature contributions)``.

    The total is the reranker's relative score (higher is better); the
    contributions map each feature to its signed share of the total, which the
    API can surface as ``ranking_score_details``.
    """
    if not rows:
        return []
    if not tokens:
        return [(0.0, {}) for _ in rows]
    ranks = [float(row[n_cols] or 0.0) for row in rows]
    max_rank = max(ranks) or 1.0
    phrase = " ".join(tokens)
    anchors = [t for t in tokens if nlq.is_domain_anchor(t)]
    scored: list[tuple[float, dict[str, float]]] = []
    for i, row in enumerate(rows):
        text = row[n_cols + 1] or ""
        meta = row[n_cols + 2] or ""
        sol = row[13] if len(row) > 13 and isinstance(row[13], str) else ""
        all_text = f" {text} {sol} "
        coverage = max(_prefix_hits(tokens, text), _prefix_hits(tokens, all_text)) / len(tokens)
        meta_coverage = _prefix_hits(tokens, meta) / len(tokens)
        has_phrase = 0.0
        if phrase and (phrase in text or phrase in sol):
            has_phrase = 1.0
        elif len(tokens) >= 2:
            bigrams = [f"{tokens[k]} {tokens[k+1]}" for k in range(len(tokens) - 1)]
            if any(bg in text or bg in sol for bg in bigrams):
                has_phrase = 0.5
        has_excerpt = 1.0 if (
            len(text) >= 300
            and any(m in text for m in ("„", '"', "—", " - ", "fragment", "akapit", "tekst"))
        ) or len(text) >= 800 else 0.0
        length_penalty = 1.0 / (1.0 + len(text) / 2000.0) if not has_excerpt else 1.0
        quality = 1.0 if any(row[j] for j in quality_indices) else 0.0
        anchor_score = 0.0
        if anchors:
            padded_all = f" {text} {meta} {sol} "
            has_anchor = False
            for a in anchors:
                stem = nlq.token_stem(a)
                syns = _SYNONYM_STEMS.get(stem, (stem,)) if stem else (a,)
                if f" {a}" in padded_all or any(bool(s) and f" {s}" in padded_all for s in syns):
                    has_anchor = True
                    break
            anchor_score = FEATURE_WEIGHTS["anchor"] if has_anchor else -3.0
        contributions = {
            "base": FEATURE_WEIGHTS["base"] * (ranks[i] / max_rank),
            "coverage": FEATURE_WEIGHTS["coverage"] * coverage,
            "anchor": anchor_score,
            "meta": FEATURE_WEIGHTS["meta"] * meta_coverage,
            "phrase": FEATURE_WEIGHTS["phrase"] * has_phrase,
            "length": FEATURE_WEIGHTS["length"] * length_penalty,
            "quality": FEATURE_WEIGHTS["quality"] * quality,
            "excerpt": FEATURE_WEIGHTS["excerpt"] * has_excerpt,
        }
        scored.append((sum(contributions.values()), contributions))
    return scored


def rerank_scored(rows: list[tuple[Any, ...]], tokens: list[str], n_cols: int,
                  quality_indices: tuple[int, ...], limit: int,
                  ) -> tuple[list[tuple[Any, ...]], list[tuple[float, dict[str, float]]]]:
    """Reorder candidates; return the top *limit* rows and their scores."""
    if not rows:
        return [], []
    scored = score_rows(rows, tokens, n_cols, quality_indices)
    order = sorted(range(len(rows)), key=lambda i: scored[i][0], reverse=True)[:limit]
    return [rows[i] for i in order], [scored[i] for i in order]


def rerank(rows: list[tuple[Any, ...]], tokens: list[str], n_cols: int,
           quality_indices: tuple[int, ...], limit: int) -> list[tuple[Any, ...]]:
    """Reorder candidates by base rank + coverage + phrase + quality - length."""
    return rerank_scored(rows, tokens, n_cols, quality_indices, limit)[0]
