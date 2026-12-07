#!/usr/bin/env python3
"""Parity + speed of src/mojo/fast_nlq.mojo against the Python nlq lookups.

fast_nlq is not wired into the app: the indexed, cached Python lookups in nlq
are faster (about 6 vs 34 us per uncached call). This script keeps the module
honest if it is developed further.
Run from the repo root: PYTHONPATH=src .venv/bin/python scripts/test_mojo_nlq.py
"""
import sys
import time

from search_matugen import native, nlq

if native.build("fast_nlq") is None:
    sys.exit("no Mojo toolchain: nothing to compare")
fast_nlq = native.load("fast_nlq")

print("Initializing MojoNLQ...")
subjects = list(nlq.SUBJECT_KEYWORDS.keys())
kw_lists = [list(nlq.SUBJECT_KEYWORDS[s]) for s in subjects]
suffixes = list(nlq._STEM_SUFFIXES)
endings = list(nlq._SHORT_KW_ENDINGS)
generic = list(nlq.GENERIC_CLASS_WORDS)

mojo_nlq = fast_nlq.MojoNLQ(subjects, kw_lists, suffixes, endings, generic)
print("MojoNLQ initialized successfully!")

TEST_TOKENS = [
    "funkcja", "funkcji", "kwadratowa", "kwadratowej", "ciag", "ciagu", "arytmetyczny",
    "kwas", "salicylowy", "kwasu", "prosta", "prostopadla", "trojkat", "rownanie",
    "fotosynteza", "mitoza", "enzym", "enzymu", "dna", "wektor", "wektora",
    "kras", "krasow", "krasinski", "krasick", "aspiryna", "optymalizacja",
    "pochodna", "pochodnej", "INF.02", "granica", "nieskonczonosc", "kat",
]

TEST_QUERIES = [
    ["funkcja", "kwadratowa", "maj", "2024"],
    ["ciag", "arytmetyczny", "rozszerzenie"],
    ["prawdopodobienstwo", "warunkowe"],
    ["kwas", "salicylowy", "aspiryna"],
    ["prosta", "prostopadla", "punkt"],
    ["fotosynteza", "swiatlo", "chlorofil"],
    ["trojkat", "rownoramienny", "kat"],
]

print("\n--- Running Parity Verification ---")
for t in TEST_TOKENS:
    py_stem = nlq.token_stem(t)
    mj_stem = mojo_nlq.token_stem(t)
    assert py_stem == mj_stem, (
        f"token_stem mismatch for '{t}': py='{py_stem}' != mojo='{mj_stem}'"
    )

    py_anchor = nlq.is_domain_anchor(t)
    mj_anchor = mojo_nlq.is_domain_anchor(t)
    assert py_anchor == mj_anchor, (
        f"is_domain_anchor mismatch for '{t}': py={py_anchor} != mojo={mj_anchor}"
    )

for q in TEST_QUERIES:
    py_hint = nlq.subject_hint(q)
    mj_hint = mojo_nlq.subject_hint(q)
    assert py_hint == mj_hint, f"subject_hint mismatch for {q}: py={py_hint} != mojo={mj_hint}"

    analysis = mojo_nlq.analyze_query(q)
    assert analysis["subject_hint"] == py_hint
    assert analysis["stems"] == [nlq.token_stem(tok) for tok in q]
    assert analysis["anchors"] == [nlq.is_domain_anchor(tok) for tok in q]

print("All parity checks PASSED with 100% agreement!")

print("\n--- Running Performance Benchmark (10,000 iterations) ---")
N = 10000

t0 = time.perf_counter()
for _ in range(N):
    for t in TEST_TOKENS[:5]:
        nlq.token_stem(t)
t_py = time.perf_counter() - t0

t0 = time.perf_counter()
for _ in range(N):
    for t in TEST_TOKENS[:5]:
        mojo_nlq.token_stem(t)
t_mj = time.perf_counter() - t0

print(f"token_stem:       Python={t_py:.3f}s | Mojo={t_mj:.3f}s | Speedup: {t_py / t_mj:.1f}x")

t0 = time.perf_counter()
for _ in range(N):
    for t in TEST_TOKENS[:5]:
        nlq.is_domain_anchor(t)
t_py_anchor = time.perf_counter() - t0

t0 = time.perf_counter()
for _ in range(N):
    for t in TEST_TOKENS[:5]:
        mojo_nlq.is_domain_anchor(t)
t_mj_anchor = time.perf_counter() - t0

print(f"is_domain_anchor: Python={t_py_anchor:.3f}s | Mojo={t_mj_anchor:.3f}s | Speedup: {t_py_anchor / t_mj_anchor:.1f}x")

t0 = time.perf_counter()
for _ in range(N):
    for q in TEST_QUERIES[:3]:
        nlq.subject_hint(q)
t_py_hint = time.perf_counter() - t0

t0 = time.perf_counter()
for _ in range(N):
    for q in TEST_QUERIES[:3]:
        mojo_nlq.subject_hint(q)
t_mj_hint = time.perf_counter() - t0

print(f"subject_hint:     Python={t_py_hint:.3f}s | Mojo={t_mj_hint:.3f}s | Speedup: {t_py_hint / t_mj_hint:.1f}x")

t0 = time.perf_counter()
for _ in range(N):
    for q in TEST_QUERIES[:3]:
        nlq.subject_hint(q)
        [nlq.token_stem(t) for t in q]
        [nlq.is_domain_anchor(t) for t in q]
t_py_batch = time.perf_counter() - t0

t0 = time.perf_counter()
for _ in range(N):
    for q in TEST_QUERIES[:3]:
        mojo_nlq.analyze_query(q)
t_mj_batch = time.perf_counter() - t0

print(f"analyze_query:    Python={t_py_batch:.3f}s | Mojo={t_mj_batch:.3f}s | Speedup: {t_py_batch / t_mj_batch:.1f}x")
