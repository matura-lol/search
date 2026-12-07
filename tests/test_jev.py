"""Offline tests for the TypeSafe Jev tagging integration (no network)."""

from __future__ import annotations

import json


def test_jev_parse_answers_maps_all_primitives():
    from search_matugen import jev

    answers = {
        "dzial": {"type": "choice", "choice": "planimetria", "confidence": 0.9,
                  "probabilities": {"planimetria": 0.9, "inne": 0.1}},
        "trudnosc": {"type": "score", "score": 3.4, "confidence": 0.7,
                     "legend": {"0": "bardzo łatwe"}},
        "metoda": {"type": "choice", "choice": "rachunek",
                   "probabilities": {"rachunek": 1.0}},
        "forma": {"type": "choice", "choice": "liczba",
                  "probabilities": {"liczba": 1.0}},
        "wymaga_rachunku": {"type": "noul", "noul": 0.97},
        "wymaga_dowodu": {"type": "noul", "noul": 0.05},
    }
    tag = jev.parse_answers(answers)
    assert tag["topic"] == "planimetria"
    assert tag["difficulty"] == 3
    assert tag["difficulty_label"] == "trudne"
    assert tag["method"] == "rachunek"
    assert tag["answer_form"] == "liczba"
    assert tag["capabilities"]["wymaga_rachunku"] == 0.97


def test_jev_capability_vector_shape_and_difficulty():
    from search_matugen import jev

    tag = jev.parse_answers({
        "metoda": {"type": "choice", "choice": "rachunek",
                   "probabilities": {"rachunek": 1.0}},
        "forma": {"type": "choice", "choice": "liczba",
                  "probabilities": {"liczba": 1.0}},
        "trudnosc": {"type": "score", "score": 4.0},
    })
    vec = jev.capability_vector(tag)
    assert len(vec) == jev.VECTOR_DIMS
    assert vec[-1] == 1.0  # difficulty normalised to the top of the scale
    assert max(vec) <= 1.0


def test_jev_group_is_stable_and_capability_sensitive():
    from search_matugen import jev

    base = jev.parse_answers({
        "dzial": {"type": "choice", "choice": "planimetria"},
        "metoda": {"type": "choice", "choice": "rachunek"},
        "trudnosc": {"type": "score", "score": 2.0},
        "wymaga_rachunku": {"type": "noul", "noul": 0.9},
    })
    same = jev.parse_answers({
        "dzial": {"type": "choice", "choice": "planimetria"},
        "metoda": {"type": "choice", "choice": "rachunek"},
        "trudnosc": {"type": "score", "score": 2.0},
        "wymaga_rachunku": {"type": "noul", "noul": 0.8},
    })
    other = jev.parse_answers({
        "dzial": {"type": "choice", "choice": "planimetria"},
        "metoda": {"type": "choice", "choice": "dowod"},
        "trudnosc": {"type": "score", "score": 2.0},
    })
    gid, label = jev.group_of(base, "matematyka")
    assert jev.group_of(same, "matematyka")[0] == gid
    assert jev.group_of(other, "matematyka")[0] != gid
    assert "planimetria" in label


def test_jev_topic_criteria_cover_curated_and_fallback():
    from search_matugen import jev

    philosophy = jev.topic_criteria("filozofia")
    assert any(t.lower() == "logika" for t in philosophy) and "inne" in philosophy
    vocational = jev.topic_criteria("a01", "egzamin-zawodowy")
    assert "bezpieczeństwo i higiena pracy" in vocational
    generic = jev.topic_criteria("nieznany", None)
    assert "inne" in generic


def test_informator_topics_fallback_is_available():
    from search_matugen import informator_topics

    labels = informator_topics.topic_labels("informatyka")
    assert "Programowanie i algorytmika" in labels
    assert informator_topics._clean("Funkcje. Zdający:") == "Funkcje"


def test_load_applies_jev_tags_and_groups():
    from search_matugen import load

    question = {"id": "p/zad/1", "subject": "matematyka", "topics": "algebra",
                "meta_norm": "matematyka matura", "needs_image": False}
    tags = {"p/zad/1": {
        "topic": "planimetria", "difficulty": 2, "difficulty_label": "średnie",
        "method": "rachunek", "answer_form": "liczba", "visual": 0.9,
        "group_id": "matematyka/planimetria/rachunek/2/1",
        "group_label": "planimetria · rachunek · średnie",
    }}
    assert load._apply_jev_tags([question], tags) == 1
    assert question["topics"].startswith("planimetria")
    assert "algebra" in question["topics"]  # source label kept as secondary
    assert question["difficulty"] == 2
    assert question["solution_method"] == "rachunek"
    assert question["jev_group"] == "matematyka/planimetria/rachunek/2/1"
    assert question["needs_image"] is True
    assert "planimetria" in question["meta_norm"]
    groups = load._group_rows([question])
    assert groups[0]["id"] == "matematyka/planimetria/rachunek/2/1"
    assert groups[0]["size"] == 1


def test_db_schema_has_jev_columns_and_group_table():
    from search_matugen import db

    assert "solution_method" in db.SCHEMA
    assert "question_group" in db.SCHEMA
    assert "difficulty" in db.SCHEMA
    assert "meta_tags" in db.SCHEMA


def test_metatags_commands_and_hidden_jev_tags():
    from search_matugen import metatags

    tags = metatags.deterministic("Wykaż, że liczba jest podzielna przez 3. Narysuj wykres.")
    assert "dowod" in tags and "narysuj" in tags and "wykres" in tags
    hidden = metatags.from_tag({"bloom": 3, "time_band": 2,
                                "needs_formula_sheet": 0.9, "needs_calculator": 0.1})
    assert "analiza" in hidden and "tablice" in hidden and "kalkulator" not in hidden
    assert metatags.merge(["a", "b"], ["b", "c"]) == ["a", "b", "c"]


def test_jev_mismatch_ledger_filters_and_orders(tmp_path):
    from search_matugen import jev

    path = tmp_path / "checks.jsonl"
    path.write_text(
        '{"id": "a", "answer_ok": 0.05}\n'
        '{"id": "b", "answer_ok": 0.9}\n'
        '{"id": "c", "answer_ok": 0.1}\n',
        encoding="utf-8")
    mismatches = jev._load_mismatches(path)
    assert list(mismatches) == ["a", "c"]  # worst first, good row dropped


def test_jev_candidates_prefer_same_group():
    from search_matugen import jev

    pool = [
        {"id": "o", "_answer": "x", "_group": "g/m/1/1", "_topic": "m", "_subject": "s"},
        {"id": "g1", "_answer": "y", "_group": "g/m/1/1", "_topic": "m", "_subject": "s"},
        {"id": "g2", "_answer": "z", "_group": "g/m/1/1", "_topic": "m", "_subject": "s"},
        {"id": "g3", "_answer": "w", "_group": "g/m/1/1", "_topic": "m", "_subject": "s"},
        {"id": "t1", "_answer": "v", "_group": "other", "_topic": "m", "_subject": "s"},
        {"id": "t2", "_answer": "u", "_group": "other2", "_topic": "m", "_subject": "s"},
    ]
    orphan = pool[0]
    tag = {"group_id": "g/m/1/1", "topic": "m", "subject": "s"}
    picks = jev._candidates_for(orphan["id"], tag, pool)
    assert {c["id"] for c in picks} == {"g1", "g2", "g3"}


def test_jev_reassignments_are_greedy_and_confirmed(tmp_path, monkeypatch):
    from search_matugen import jev

    monkeypatch.setattr(jev, "REASSIGN_PATH", tmp_path / "reassign.jsonl")
    mismatches = {"q1": 0.05, "q2": 0.15, "q3": 0.25}
    proposals = {
        "q1": {"to": "q1", "from": "shared", "confirm": 0.9},
        "q2": {"to": "q2", "from": "shared", "confirm": 0.9},   # same answer: rejected
        "q3": {"to": "q3", "from": "other", "confirm": 0.3},    # low confirm: rejected
    }
    accepted = jev._write_reassignments(mismatches, proposals)
    assert accepted == 1
    rows = [json.loads(line) for line in jev.REASSIGN_PATH.read_text(
        encoding="utf-8").splitlines()]
    assert rows == [{"to": "q1", "from": "shared", "confirm": 0.9}]
