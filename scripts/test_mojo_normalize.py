#!/usr/bin/env python3
"""Parity + speed of src/mojo/fast_normalize.mojo against the Python normalize code.

Run from the repo root: PYTHONPATH=src .venv/bin/python scripts/test_mojo_normalize.py
"""
import sys
import time

from search_matugen import native, normalize

if native.build("fast_normalize") is None:
    sys.exit("no Mojo toolchain: nothing to compare")
fast_normalize = native.load("fast_normalize")
# normalize._looks_legacy uses the native module when it is built: force the
# Python implementation so the comparison is Python vs Mojo, not Mojo vs Mojo.
normalize._native_looks_legacy = False

TEST_TEXTS = [
    "To jest zwykły czysty tekst w języku polskim z polskimi znakami: ąęółśćżźń.",
    "Zadanie 1. (0-2 pkt) Oblicz wartość funkcji kwadratowej dla x = 3.",
    "Zwyk3y tekst z b3edem typu 3 zamiast l",
    "Mojibake: zdaj¹cy egzamin maturalny nale¿y wyranie zapisaæ.",
    "Tekst z superskryptem cm³ oraz m² bez mojibake.",
    "Kombinacja: ¿ ê \x9c \x9f oraz tekst polski.",
    "Plain ascii string without any special characters at all 1234567890.",
    "Control chars \x00\x05\x0c and newlines \r\n\t in the text string.",
]

print("\n--- Running Normalize Parity Verification ---")
for t in TEST_TEXTS:
    py_res = normalize._looks_legacy(t)
    mj_res = fast_normalize.looks_legacy(t)
    assert py_res == mj_res, f"looks_legacy mismatch for '{t}': py={py_res} != mojo={mj_res}"

    py_san = normalize.sanitize_text(t, 50)
    mj_san = fast_normalize.sanitize_text(t, 50)
    assert py_san == mj_san, f"sanitize_text mismatch for '{t}': py='{py_san}' != mojo='{mj_san}'"

print("All parity checks PASSED with 100% agreement!")

print("\n--- Running Performance Benchmark (50,000 iterations) ---")
N = 50000

t0 = time.perf_counter()
for _ in range(N):
    for t in TEST_TEXTS:
        normalize._looks_legacy(t)
t_py_looks = time.perf_counter() - t0

t0 = time.perf_counter()
for _ in range(N):
    for t in TEST_TEXTS:
        fast_normalize.looks_legacy(t)
t_mj_looks = time.perf_counter() - t0

print(f"_looks_legacy:  Python={t_py_looks:.3f}s | Mojo={t_mj_looks:.3f}s | Speedup: {t_py_looks / t_mj_looks:.1f}x")

t0 = time.perf_counter()
for _ in range(N):
    for t in TEST_TEXTS:
        normalize.sanitize_text(t, 50)
t_py_san = time.perf_counter() - t0

t0 = time.perf_counter()
for _ in range(N):
    for t in TEST_TEXTS:
        fast_normalize.sanitize_text(t, 50)
t_mj_san = time.perf_counter() - t0

print(f"sanitize_text:  Python={t_py_san:.3f}s | Mojo={t_mj_san:.3f}s | Speedup: {t_py_san / t_mj_san:.1f}x")
