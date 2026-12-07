#!/usr/bin/env python3
"""Exercise core modules of search_matugen for cProfile and py-spy line/function profiling."""

from __future__ import annotations

import cProfile
import pstats
import sys
import tempfile
from pathlib import Path

from search_matugen import markdown, nlq, normalize, taxonomy, textfold, topics_engine, vocational

SAMPLE_TEXTS = [
    "Oblicz wartość wyrażenia $x^2 + 2x + 1$ dla $x = 3$.",
    "Wyznacz dziedzinę funkcji $f(x) = \\frac{\\sqrt{x-1}}{x^2 - 4}$.",
    "Zadanie 1. (0-2 pkt) Rozwiąż równanie kwadratowe $2x^2 - 5x + 2 = 0$.",
    "English text with polish diacritics: ąęółśćżźń ŁĄĘÓŚĆŻŹŃ.",
    "Legacy mojibake sample ¿ ê \x9c \x9f cm³",
    "W zawodach technik informatyk kwalifikacja INF.02 oraz INF.03.",
]

MARKDOWN_FRAGMENTS = [
    "### Zadanie 1\nRozwiązanie:\n$x = 2$ lub $x = -3$\n\n* Pierwszy krok\n* Drugi krok",
    "Wzór na deltę: $\\Delta = b^2 - 4ac$.",
    "Układ równań:\n$$\\begin{cases} x + y = 5 \\\\ 2x - y = 1 \\end{cases}$$",
]

QUERIES = [
    "funkcja kwadratowa maj 2024",
    "ciąg arytmetyczny rozszerzenie",
    "prawdopodobieństwo warunkowe",
    "INF.02 zadanie praktyczne",
    "optymalizacja pochodna",
    "biologia fotosynteza",
]


def run_work() -> None:
    for _ in range(500):
        for text in SAMPLE_TEXTS:
            normalize.clean_display(text)
            normalize.search_text(text)
            normalize._looks_legacy(text)
            normalize.sanitize_text(text, 100)
            textfold.fold(text)

    for _ in range(200):
        for md in MARKDOWN_FRAGMENTS:
            markdown.render(md)

    for _ in range(500):
        for q in QUERIES:
            tokens = q.split()
            nlq.subject_hint(tokens)
            for t in tokens:
                nlq.token_stem(t)
                nlq.is_domain_anchor(t)
                nlq.is_instruction(t)

    for _ in range(200):
        vocational.trades_for_code("INF.02")
        taxonomy.topic_to_path("Matematyka", "Funkcje")
        topics_engine.classify("Matematyka", "Wyznacz dziedzinę funkcji $f(x) = \\sqrt{x-1}.")


def main() -> int:
    print("Running cProfile analysis...")
    pr = cProfile.Profile()
    pr.enable()
    run_work()
    pr.disable()

    ps = pstats.Stats(pr).sort_stats("cumulative")
    ps.print_stats(40)
    out = Path(tempfile.gettempdir()) / "profile_stats.prof"
    ps.dump_stats(str(out))
    print(f"Saved profile stats to {out}")
    print("Note: cProfile inflates code that makes many small calls; time run_work() "
          "without the profiler for real numbers.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
