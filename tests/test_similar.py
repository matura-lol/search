from search_matugen import similar

DB_TASK = ("w trzech plikach tekstowych zapisano dane pierwszy wiersz kazdego z plikow jest "
           "wierszem naglowkowym a dane rozdzielono tabulatorami {}")
SCHOOL = "plik uczniowie txt zawiera dane uczniow klasy oceny nauczyciele przedmioty srednia ocen"
SHOP = "plik klienci txt zawiera dane klientow transakcje sklepy towary ceny kwota zakupow"
RECURSION = "funkcja rekurencyjna algorytm podaj wynik dzialania funkcji dla danych {}"


def test_similar_ranks_same_kind_of_task_and_skips_copies():
    rows = [
        ("czerwiec/zad/8", "informatyka-2026-czerwiec-matura-rozszerzona", DB_TASK.format(SCHOOL)),
        # the same task in the old-formula copy of the paper: not "similar", it's the same one
        ("czerwiec-stara/zad/6", "informatyka-2026-czerwiec-matura-stara-rozszerzona-2",
         DB_TASK.format(SCHOOL)),
        ("maj/zad/8", "informatyka-2026-maj-matura-rozszerzona", DB_TASK.format(SHOP)),
        ("2024/zad/1", "informatyka-2024-maj-matura-rozszerzona", SHOP),
        ("2023/zad/2", "informatyka-2023-maj-matura-rozszerzona", SCHOOL),
        ("maj/zad/1", "informatyka-2026-maj-matura-rozszerzona",
         RECURSION.format("liczby pierwsze")),
        ("2025/zad/2", "informatyka-2025-maj-matura-rozszerzona", RECURSION.format("ciag liczb")),
    ]
    out = similar.similar_for_subject(rows)
    picks = [i for i, _ in out["czerwiec/zad/8"]]
    assert "maj/zad/8" in picks
    assert "czerwiec-stara/zad/6" not in picks
    assert all(p not in picks for p in ("maj/zad/1", "2025/zad/2"))


def test_paper_key_groups_formula_copies():
    assert (similar._paper_key("informatyka-2026-czerwiec-matura-stara-rozszerzona-2")
            == similar._paper_key("informatyka-2026-czerwiec-matura-rozszerzona"))
