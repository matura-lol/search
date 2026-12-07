"""Detect duplicate corpus papers without deleting anything.

Two kinds of overlap look identical by content but are not the same thing:

* **Legitimate shared banks / variants** — vocational ``informator-egzamin-
  zawodowy`` specialisations reuse the same generic tasks, and ``stara`` papers
  are a distinct exam. These must stay independent.
* **Re-hosts / mislabels** — the same CKE exam published under another year,
  session or category (e.g. ``chemia-2018-czerwiec-matura`` vs
  ``chemia-2020-kwiecien-probna``).

Only the latter are marked: the weaker paper gets ``duplicate_of`` pointing at
the canonical one. Nothing is deleted; the marker is denormalized onto papers
and questions so search/sitemaps can exclude duplicates without a join, and the
original ``/paper``/``/question`` URLs keep working.
"""

from __future__ import annotations

import hashlib
import os
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from search_matugen import normalize

MIN_SHARED = 5
MIN_CONTAINMENT = 0.6
MIN_TEXT = 40

_LEGIT_PREFIXES = ("informator-egzamin-zawodowy",)
_META_KEYS = ("subject", "category", "year", "month", "level")


def _text_hashes(texts: list[str]) -> set[bytes]:
    out: set[bytes] = set()
    for text in texts:
        norm = text if text.isascii() and text.islower() else normalize.search_text(text)
        norm = " ".join(norm.split())
        if len(norm) > MIN_TEXT:
            out.add(hashlib.sha1(norm.encode()).digest())
    return out


def _is_legit(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if a.get("variant") != b.get("variant"):
        return True  # stara/new-formula are distinct exams
    if all(str(x["id"]).startswith(_LEGIT_PREFIXES) for x in (a, b)):
        return True  # vocational shared task bank
    # Same subject/year/session/level: distinct papers.
    return all(a.get(k) == b.get(k) for k in _META_KEYS)


def _rank(paper: dict[str, Any]) -> tuple[int, int, int]:
    """Higher is more canonical: prefer a real matura paper, then newer, then id."""
    return (int(paper.get("category") == "matura"), paper.get("year") or 0,
            -len(str(paper["id"])))


def duplicate_map(papers: list[dict[str, Any]],
                  base_text_by_paper: dict[str, list[str]]) -> dict[str, str]:
    """Map each re-hosted paper id to its canonical paper id.

    ``base_text_by_paper`` must hold the *base segment* question texts (before
    any third-party text is appended) so enrichment does not create fake
    overlaps.
    """
    papers_by_id = {p["id"]: p for p in papers}
    ids = sorted(base_text_by_paper)
    if len(ids) > 100:
        with ThreadPoolExecutor(max_workers=min(16, (os.cpu_count() or 4) * 2)) as pool:
            hashes_list = list(pool.map(lambda pid: _text_hashes(base_text_by_paper[pid]), ids))
        hashes = dict(zip(ids, hashes_list, strict=True))
    else:
        hashes = {pid: _text_hashes(base_text_by_paper[pid]) for pid in ids}
    parent = {pid: pid for pid in ids}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    # Inverted index: hash -> list of paper ids (in sorted ids order)
    hash_to_papers: dict[str, list[str]] = {}
    for pid in ids:
        for h in hashes[pid]:
            hash_to_papers.setdefault(h, []).append(pid)

    # Count shared hashes per pair (p1 < p2 guaranteed)
    pair_counts: dict[tuple[str, str], int] = {}
    for pids in hash_to_papers.values():
        n = len(pids)
        if n < 2:
            continue
        for i in range(n):
            p1 = pids[i]
            for j in range(i + 1, n):
                pair = (p1, pids[j])
                pair_counts[pair] = pair_counts.get(pair, 0) + 1

    # Filter candidate pairs with >= MIN_SHARED and sort by (a, b)
    # Sorting ensures exact parity with itertools.combinations(ids, 2) evaluation order
    candidate_pairs = sorted(
        [pair for pair, count in pair_counts.items() if count >= MIN_SHARED]
    )

    for a, b in candidate_pairs:
        set_a, set_b = hashes[a], hashes[b]
        shared = pair_counts[(a, b)]
        if shared / min(len(set_a), len(set_b)) < MIN_CONTAINMENT:
            continue
        meta_a, meta_b = papers_by_id.get(a, {"id": a}), papers_by_id.get(b, {"id": b})
        if _is_legit(meta_a, meta_b):
            continue
        root_a, root_b = find(a), find(b)
        if root_a == root_b:
            continue
        meta_ra = papers_by_id.get(root_a, {"id": root_a})
        meta_rb = papers_by_id.get(root_b, {"id": root_b})
        if _rank(meta_ra) < _rank(meta_rb):
            root_a, root_b = root_b, root_a
        parent[root_b] = root_a

    return {pid: find(pid) for pid in ids if find(pid) != pid}
