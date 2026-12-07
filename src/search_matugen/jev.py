"""Tag every question with TypeSafe Jev (System One) through OpenCode Zen.

Jev returns typed decisions instead of text, so each question state is one call
carrying several atomic questions:

* ``dzial`` (Choice) - the question's dział from the subject's taxonomy;
* ``trudnosc`` (Score) - difficulty 0..4;
* ``metoda`` (Choice) - *how* the task is solved, a cross-subject taxonomy;
* ``forma`` (Choice) - the expected answer form;
* ten ``Noul`` capability flags (calculation, proof, source analysis, data
  interpretation, experiment, programming, factual recall, drawing, explanation,
  conceptual knowledge), plus ``zgodny_przedmiot``.

The answers become a :data:`VECTOR_DIMS`-dimensional **capability vector**
(method and form probability masses + capability values + difficulty), stored on
the question. Topic, method, answer form and difficulty become facets/filters,
and the discrete signature (topic, method, difficulty, capability bits) yields a
stable ``group_id`` so precomputed groups of related problems can be surfaced in
search without any per-request work.

Tags land in ``data/jev/tags.jsonl`` (one JSON object per question id) and are
folded onto the corpus by :mod:`search_matugen.load`. The stage is resumable: an
id already in the file is skipped unless ``--force`` is given.

Auth: the key comes from ``JEV_API_KEY`` (or ``TYPESAFE_API_KEY`` /
``OPENCODE_API_KEY``) or ``--api-key``. ``JEV_MODEL`` / ``--model`` defaults to
``jev-1.13`` (the ``-free`` alias may be disabled on a given key).
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from search_matugen import config, informator_topics, metatags, topics_engine

DEFAULT_URL = "https://opencode.ai/zen/v1/systemone"
DEFAULT_MODEL = "jev-1.13"
TAGS_PATH = config.DATA_ROOT / "jev" / "tags.jsonl"
CHECKS_PATH = config.DATA_ROOT / "jev" / "answer_checks.jsonl"
MISMATCH_PATH = config.DATA_ROOT / "jev" / "mismatches.jsonl"
REASSIGN_PATH = config.DATA_ROOT / "jev" / "reassignments.jsonl"
LOG_PATH = config.DATA_ROOT / "jev" / "jev-tag.log"

#: Below this probability Jev thinks the stored answer does not fit the task;
#: such rows are written to the mismatch ledger for review. Kept low because the
#: stored "answer" is often a CKE marking scheme (rubric + examples), which a
#: strict answer-fit question scores conservatively.
MISMATCH_THRESHOLD = 0.2

#: Difficulty levels, easiest first; the Score index maps onto this legend.
DIFFICULTY_LABELS = ("bardzo łatwe", "łatwe", "średnie", "trudne", "bardzo trudne")

#: How a task is solved, independent of subject — the grouping backbone.
METHODS = {
    "rachunek": "obliczenia, przekształcenia algebraiczne, wyznaczanie wartości",
    "dowod": "dowód lub uzasadnienie matematyczne/logiczne",
    "analiza_zrodla": "analiza tekstu, źródła historycznego lub literackiego",
    "interpretacja_danych": "odczyt i interpretacja wykresu, tabeli, danych",
    "doswiadczenie": "opis doświadczenia, obserwacji, eksperymentu",
    "rysunek_techniczny": "projekt, schemat, rysunek techniczny, konstrukcja",
    "algorytm": "algorytm, programowanie, pseudokod, złożoność",
    "wypowiedz": "wypowiedź pisemna, rozprawka, list, esej",
    "gramatyka": "gramatyka, składnia, słownictwo, tłumaczenie",
    "fakty": "odtworzenie wiedzy faktograficznej, nazwy, daty, definicje",
    "inne": "żadna z powyższych metod",
}
#: Expected answer form.
ANSWER_FORMS = {
    "liczba": "liczba lub wynik liczbowy",
    "wyrazenie": "wyrażenie, wzór lub równanie",
    "wybor": "wybór jednej z podanych odpowiedzi (A/B/C/D)",
    "prawda_falsz": "prawda/fałsz lub tak/nie",
    "krotka_odpowiedz": "krótka odpowiedź tekstowa (słowo, zdanie)",
    "wypracowanie": "dłuższa wypowiedź pisemna",
    "dowod": "dowód lub pełne uzasadnienie",
    "rysunek": "rysunek, wykres lub schemat",
    "kod": "kod, pseudokod lub algorytm",
    "inne": "żadna z powyższych form",
}
#: Noul capability flags — each is one vector dimension.
CAPABILITIES = {
    "wymaga_rachunku": "Czy do rozwiązania potrzebne są obliczenia lub przekształcenia?",
    "wymaga_dowodu": "Czy trzeba przeprowadzić dowód lub pełne uzasadnienie?",
    "wymaga_analizy_tekstu": "Czy trzeba przeanalizować tekst lub źródło?",
    "wymaga_interpretacji_danych": (
        "Czy trzeba odczytać lub zinterpretować wykres, tabelę lub dane?"
    ),
    "wymaga_doswiadczenia": "Czy zadanie dotyczy doświadczenia, obserwacji lub eksperymentu?",
    "wymaga_programowania": "Czy trzeba napisać lub przeanalizować algorytm/kod?",
    "wymaga_wiedzy_faktograficznej": (
        "Czy trzeba przypomnieć sobie konkretne fakty, daty, nazwy lub definicje?"
    ),
    "wymaga_rysunku": "Czy potrzebny jest rysunek, wykres lub schemat?",
    "wymaga_wyjasnienia": "Czy trzeba coś wyjaśnić lub opisać słowami?",
    "wymaga_pojec": "Czy kluczowa jest znajomość i rozumienie pojęć?",
}
#: Vector layout: methods, then forms, then capabilities, then difficulty.
VECTOR_DIMS = len(METHODS) + len(ANSWER_FORMS) + len(CAPABILITIES) + 1

_UA = "matura.lol-jev/1.0 (+https://matura.lol)"
_SLUG_RE = re.compile(r"[^a-z0-9]+")

#: Per-subject dział taxonomies for questions the lexical rules do not cover.
_EXTRA_TOPICS: dict[str, dict[str, str]] = {
    "filozofia": {
        "logika": "logika, wnioskowanie, sylogizm",
        "etyka": "etyka, moralność, wartości",
        "estetyka": "estetyka, sztuka, piękno",
        "epistemologia": "poznanie, prawda, wiedza",
        "metafizyka": "byt, ontologia, metafizyka",
        "filozofia polityki": "państwo, sprawiedliwość, ustrój",
        "historia filozofii": "myśliciele, nurty, epoki filozofii",
        "inne": "żadna z powyższych kategorii",
    },
    "historia-sztuki": {
        "sztuka starożytna": "Egipt, Grecja, Rzym, antyk",
        "sztuka średniowieczna": "romanizm, gotyk, ikony",
        "renesans": "renesans, quattrocento, cinquecento",
        "barok": "barok, rokoko",
        "klasycyzm": "klasycyzm, oświecenie",
        "XIX wiek": "romantyzm, realizm, impresjonizm, secesja",
        "XX wiek": "modernizm, awangarda, sztuka współczesna",
        "analiza dzieła": "opis i analiza dzieła sztuki",
        "inne": "żadna z powyższych kategorii",
    },
    "jezyk-niemiecki": {
        "gramatyka": "Grammatik, Zeiten, Fälle, Präpositionen",
        "słownictwo": "Wortschatz, Wortbildung, Kollokationen",
        "czytanie": "Textverständnis, Leseverstehen",
        "pisanie": "Schreiben, E-Mail, Aufsatz",
        "rozumienie ze słuchu": "Hörverstehen",
        "kultura": "Landeskunde, Kultur",
        "inne": "żadna z powyższych kategorii",
    },
    "jezyk-hiszpanski": {
        "gramatyka": "gramática, tiempos, modos",
        "słownictwo": "vocabulario, colocaciones",
        "czytanie": "comprensión lectora",
        "pisanie": "expresión escrita",
        "rozumienie ze słuchu": "comprensión auditiva",
        "kultura": "cultura, civilización",
        "inne": "żadna z powyższych kategorii",
    },
    "jezyk-wloski": {
        "gramatyka": "grammatica, tempi, modi",
        "słownictwo": "lessico, collocazioni",
        "czytanie": "comprensione scritta",
        "pisanie": "produzione scritta",
        "rozumienie ze słuchu": "comprensione orale",
        "kultura": "cultura, civiltà",
        "inne": "żadna z powyższych kategorii",
    },
}
#: Cross-subject papers pick a discipline, not a sub-topic.
_CROSS_SUBJECT_TOPICS = {
    "przyrodniczy": {
        "biologia": "biologia", "chemia": "chemia", "fizyka": "fizyka",
        "geografia": "geografia", "inne": "żadna z powyższych",
    },
    "matematyczno-przyrodniczy": {
        "matematyka": "matematyka", "biologia": "biologia", "chemia": "chemia",
        "fizyka": "fizyka", "geografia": "geografia", "inne": "żadna z powyższych",
    },
    "humanistyczny": {
        "język polski": "język polski", "historia": "historia", "wos": "wos",
        "filozofia": "filozofia", "historia sztuki": "historia sztuki",
        "inne": "żadna z powyższych",
    },
    "historia-i-wos": {
        "historia": "historia", "wos": "wos", "inne": "żadna z powyższych",
    },
    "jezyk-polski-i-matematyka": {
        "język polski": "język polski", "matematyka": "matematyka",
        "inne": "żadna z powyższych",
    },
    "wiedza-o-spoleczenstwie": {
        "prawo": "prawo", "samorząd": "samorząd", "społeczeństwo": "społeczeństwo",
        "polityka": "polityka", "gospodarka": "gospodarka",
        "Unia Europejska": "Unia Europejska", "inne": "żadna z powyższych",
    },
}
#: Vocational papers share one generic technical taxonomy.
_VOCATIONAL_TOPICS = {
    "przepisy i dokumentacja": "przepisy, normy, dokumentacja techniczna, procedury",
    "obliczenia techniczne": "obliczenia, dobór parametrów, bilans, wymiarowanie",
    "projektowanie": "projekt, rysunek techniczny, konstrukcja, schemat",
    "technologia i procesy": "proces technologiczny, obróbka, montaż, wytwarzanie",
    "diagnostyka i pomiary": "pomiary, przyrządy, diagnostyka, badanie",
    "obsługa i eksploatacja": "obsługa maszyn, urządzeń, instalacji",
    "naprawa i serwis": "usterka, naprawa, konserwacja, serwis",
    "bezpieczeństwo i higiena pracy": "bhp, zagrożenia, ochrona, pierwsza pomoc",
    "organizacja pracy": "planowanie, koszty, logistyka, zarządzanie",
    "inne": "żadna z powyższych kategorii",
}
_GENERIC_TOPICS = {
    "teoria i definicje": "pojęcia, definicje, wyjaśnianie, opis",
    "obliczenia": "zadanie rachunkowe, wyznaczanie wartości, obliczenia",
    "analiza i interpretacja": "interpretacja tekstu, danych, wykresu, źródła",
    "zastosowanie praktyczne": "zastosowanie wiedzy w praktyce",
    "inne": "żadna z powyższych kategorii",
}


def topic_criteria(subject: str | None, category: str | None = None) -> dict[str, str]:
    """The ``Choice`` criteria for a question's dział, per subject/category.

    The CKE informator taxonomy wins where it exists (matura subjects), so the
    labels match the official działy; the lexical rule engine backs it up.
    """
    official = informator_topics.topic_labels(subject)
    if len(official) >= 2:
        return {**{label: label for label in official},
                "inne": "żadna z powyższych kategorii"}
    key = subject or ""
    if key in _EXTRA_TOPICS:
        return _EXTRA_TOPICS[key]
    if key in _CROSS_SUBJECT_TOPICS:
        return _CROSS_SUBJECT_TOPICS[key]
    curated = topics_engine.topic_criteria(subject)
    if curated:
        return {**curated, "inne": "żadna z powyższych kategorii"}
    if category in ("egzamin-zawodowy", "informator-zawodowy"):
        return _VOCATIONAL_TOPICS
    return _GENERIC_TOPICS


def build_state(q: dict[str, Any]) -> dict[str, Any]:
    """The Jev *state*: the task plus just enough paper context to locate it."""
    return {
        "przedmiot": q.get("subject"),
        "poziom": q.get("level"),
        "kategoria": q.get("category"),
        "punkty": q.get("points"),
        "zadanie": (q.get("text") or "")[:6000],
    }


def build_questions(q: dict[str, Any], criteria: dict[str, str]) -> dict[str, Any]:
    subject = q.get("subject") or "przedmiot"
    questions: dict[str, Any] = {
        "dzial": {
            "type": "choice",
            "instructions": "Do którego działu należy to zadanie? Wybierz najlepiej pasujący.",
            "criteria": criteria,
        },
        "trudnosc": {
            "type": "score",
            "instructions": (
                "Jak trudne jest to zadanie dla przeciętnego ucznia zdającego ten egzamin?"
            ),
            "criteria": list(DIFFICULTY_LABELS),
        },
        "metoda": {
            "type": "choice",
            "instructions": "Jak przede wszystkim rozwiązuje się to zadanie?",
            "criteria": METHODS,
        },
        "forma": {
            "type": "choice",
            "instructions": "Jakiej formy odpowiedzi wymaga to zadanie?",
            "criteria": ANSWER_FORMS,
        },
        "poziom_bloom": {
            "type": "choice",
            "instructions": "Który poziom myślenia najlepiej opisuje to zadanie?",
            "criteria": {
                "zapamiętanie": "przypomnienie faktu, daty, definicji, wzoru",
                "zrozumienie": "wyjaśnienie, opis, interpretacja pojęcia",
                "zastosowanie": "użycie znanej metody lub wzoru do obliczenia",
                "analiza": "rozłożenie problemu, wnioskowanie, dowodzenie",
                "ocena": "ocena, uzasadnienie stanowiska, tworzenie rozwiązania",
            },
        },
        "czas": {
            "type": "score",
            "instructions": "Ile czasu potrzebuje przeciętny uczeń na to zadanie?",
            "criteria": ["do 2 minut", "3-5 minut", "6-10 minut", "11-20 minut",
                         "powyżej 20 minut"],
        },
        "wymaga_tablic": {
            "type": "noul",
            "instructions": (
                "Czy do rozwiązania potrzebne są tablice/wzory (karta wzorów)?"
            ),
        },
        "wymaga_kalkulatora": {
            "type": "noul",
            "instructions": "Czy do rozwiązania potrzebny jest kalkulator?",
        },
        "zgodny_przedmiot": {
            "type": "noul",
            "instructions": f"Czy to zadanie rzeczywiście dotyczy przedmiotu: {subject}?",
        },
    }
    for name, instruction in CAPABILITIES.items():
        questions[name] = {"type": "noul", "instructions": instruction}
    return questions


def parse_answers(answers: dict[str, Any]) -> dict[str, Any]:
    """Flatten Jev's typed answers into a compact tag record."""
    tag: dict[str, Any] = {}
    dzial = answers.get("dzial") or {}
    if dzial.get("choice"):
        tag["topic"] = dzial["choice"]
        tag["topic_confidence"] = dzial.get("confidence")
        tag["topic_probs"] = dzial.get("probabilities")
    trudnosc = answers.get("trudnosc") or {}
    if trudnosc.get("score") is not None:
        level = max(0, min(len(DIFFICULTY_LABELS) - 1, round(float(trudnosc["score"]))))
        tag["difficulty"] = level
        tag["difficulty_label"] = DIFFICULTY_LABELS[level]
        tag["difficulty_confidence"] = trudnosc.get("confidence")
    metoda = answers.get("metoda") or {}
    if metoda.get("choice"):
        tag["method"] = metoda["choice"]
        tag["method_probs"] = metoda.get("probabilities")
    forma = answers.get("forma") or {}
    if forma.get("choice"):
        tag["answer_form"] = forma["choice"]
        tag["form_probs"] = forma.get("probabilities")
    caps: dict[str, float] = {}
    for name in CAPABILITIES:
        value = (answers.get(name) or {}).get("noul")
        if value is not None:
            caps[name] = value
    if caps:
        tag["capabilities"] = caps
        if "wymaga_rysunku" in caps:
            tag["visual"] = caps["wymaga_rysunku"]
    bloom = answers.get("poziom_bloom") or {}
    if bloom.get("choice"):
        tag["bloom"] = list(metatags.BLOOM).index(bloom["choice"]) \
            if bloom["choice"] in metatags.BLOOM else None
    czas = answers.get("czas") or {}
    if czas.get("score") is not None:
        tag["time_band"] = max(0, min(len(metatags.TIME_BANDS) - 1,
                                      round(float(czas["score"]))))
    tablice = answers.get("wymaga_tablic") or {}
    if tablice.get("noul") is not None:
        tag["needs_formula_sheet"] = tablice["noul"]
    kalkulator = answers.get("wymaga_kalkulatora") or {}
    if kalkulator.get("noul") is not None:
        tag["needs_calculator"] = kalkulator["noul"]
    przedmiot = answers.get("zgodny_przedmiot") or {}
    if przedmiot.get("noul") is not None:
        tag["subject_ok"] = przedmiot["noul"]
    return tag


def capability_vector(tag: dict[str, Any]) -> list[float]:
    """The stored capability/solution vector: method + form + caps + difficulty."""
    method_probs = tag.get("method_probs") or {}
    form_probs = tag.get("form_probs") or {}
    caps = tag.get("capabilities") or {}
    vec = [float(method_probs.get(name, 0.0)) for name in METHODS]
    vec += [float(form_probs.get(name, 0.0)) for name in ANSWER_FORMS]
    vec += [float(caps.get(name, 0.0)) for name in CAPABILITIES]
    vec.append((tag.get("difficulty") or 0) / max(1, len(DIFFICULTY_LABELS) - 1))
    return [round(v, 4) for v in vec]


def _slug(text: str, width: int = 40) -> str:
    slug = _SLUG_RE.sub("-", text.lower()).strip("-")
    return slug[:width].strip("-")


def group_of(tag: dict[str, Any], subject: str | None) -> tuple[str, str]:
    """Stable ``(group_id, label)`` from the discrete Jev signature."""
    topic = tag.get("topic") or "inne"
    method = tag.get("method") or "inne"
    level = int(tag.get("difficulty") or 0)
    caps = tag.get("capabilities") or {}
    bits = 0
    for i, name in enumerate(CAPABILITIES):
        if caps.get(name, 0.0) >= 0.6:
            bits |= 1 << i
    gid = f"{_slug(subject or 'inne', 24)}/{_slug(topic)}/{_slug(method)}/{level}/{bits:x}"
    label = f"{topic} · {method} · {DIFFICULTY_LABELS[level]}"
    return gid, label


def _post(url: str, api_key: str, payload: dict[str, Any], timeout: float = 90.0,
          retries: int = 8) -> dict[str, Any]:
    """POST one System One call, retrying rate limits and transient failures."""
    body = json.dumps(payload).encode()
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": _UA,
    }
    last: Exception | None = None
    for attempt in range(retries):
        req = urllib.request.Request(url, data=body, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            last = exc
            if exc.code not in (429, 500, 502, 503, 504):
                detail = exc.read().decode("utf-8", "replace")[:300]
                raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc
            retry_after = exc.headers.get("Retry-After")
            delay = float(retry_after) if retry_after else 2.0 ** attempt
        except (urllib.error.URLError, TimeoutError) as exc:
            last = exc
            delay = 2.0 ** attempt
        time.sleep(min(delay, 60.0))
    raise RuntimeError(f"request failed after {retries} attempts: {last}")


def _existing_ids(path: Path) -> set[str]:
    done: set[str] = set()
    if not path.exists():
        return done
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                done.add(json.loads(line)["id"])
            except (json.JSONDecodeError, KeyError):
                continue
    return done


def tag_question(q: dict[str, Any], url: str, api_key: str, model: str) -> dict[str, Any]:
    criteria = topic_criteria(q.get("subject"), q.get("category"))
    payload = {
        "state": build_state(q),
        "model": model,
        "questions": build_questions(q, criteria),
    }
    resp = _post(url, api_key, payload)
    tag = parse_answers(resp.get("answers") or {})
    tag["id"] = q["id"]
    tag["subject"] = q.get("subject")
    tag["model"] = resp.get("model", model)
    tag["input_tokens"] = (resp.get("usage") or {}).get("input_tokens")
    tag["vector"] = capability_vector(tag)
    gid, label = group_of(tag, q.get("subject"))
    tag["group_id"] = gid
    tag["group_label"] = label
    return tag


def _questions_from_db(subjects: list[str] | None, categories: list[str] | None,
                       max_questions: int | None) -> list[dict[str, Any]]:
    """The tag targets, straight from the loaded corpus (fast, exact ids)."""
    from search_matugen import db

    clauses = ["text IS NOT NULL", "text <> ''"]
    values: list[Any] = []
    if subjects:
        clauses.append("subject = ANY(%s)")
        values.append(list(subjects))
    if categories:
        clauses.append("category = ANY(%s)")
        values.append(list(categories))
    where = " AND ".join(clauses)
    limit = "LIMIT %s" if max_questions else ""
    sql = (
        "SELECT id, subject, category, level, points, text FROM questions "
        f"WHERE {where} ORDER BY subject, paper_id, sort NULLS LAST {limit}"
    )
    if max_questions:
        values.append(max_questions)
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute(sql, values)
        keys = ("id", "subject", "category", "level", "points", "text")
        return [dict(zip(keys, row, strict=True)) for row in cur.fetchall()]


def run(jobs: int = 16, subjects: list[str] | None = None,
        categories: list[str] | None = None, force: bool = False,
        model: str | None = None, api_key: str | None = None,
        url: str | None = None, max_questions: int | None = None) -> int:
    api_key = api_key or os.environ.get("JEV_API_KEY") or os.environ.get(
        "TYPESAFE_API_KEY") or os.environ.get("OPENCODE_API_KEY")
    if not api_key:
        print("[jev] no API key: set JEV_API_KEY or pass --api-key", flush=True)
        return 2
    model = model or os.environ.get("JEV_MODEL", DEFAULT_MODEL)
    url = url or os.environ.get("JEV_URL", DEFAULT_URL)

    question_rows = _questions_from_db(subjects, categories, max_questions)
    print(f"[jev] model={model} questions={len(question_rows)}", flush=True)

    TAGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    done = set() if force else _existing_ids(TAGS_PATH)
    todo = [q for q in question_rows if q["id"] not in done]
    print(f"[jev] model={model} questions={len(question_rows)} todo={len(todo)} "
          f"(skipping {len(done)} already tagged)", flush=True)
    if not todo:
        return 0

    lock = threading.Lock()
    ok = failed = 0
    tokens = 0
    started = time.monotonic()
    with TAGS_PATH.open("a", encoding="utf-8") as out, \
            LOG_PATH.open("a", encoding="utf-8") as log, \
            ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        futures = {pool.submit(tag_question, q, url, api_key, model): q for q in todo}
        for i, future in enumerate(as_completed(futures), 1):
            q = futures[future]
            try:
                tag = future.result()
            except Exception as exc:  # per-question isolation
                failed += 1
                msg = f"[jev] {q['id']} failed: {exc}"
            else:
                with lock:
                    out.write(json.dumps(tag, ensure_ascii=False) + "\n")
                    out.flush()
                ok += 1
                tokens += tag.get("input_tokens") or 0
                msg = None
            if msg and failed <= 20:
                print(msg, flush=True)
                log.write(msg + "\n")
            if i % 25 == 0 or i == len(todo):
                rate = i / max(time.monotonic() - started, 1e-6)
                eta = (len(todo) - i) / rate if rate else 0
                msg = (f"[jev] {i}/{len(todo)} ({failed} failed, {rate:.1f}/s, "
                       f"ETA {eta/60:.0f}m, ~{tokens} tokens)")
                print(msg, flush=True)
                log.write(msg + "\n")
                log.flush()
    print(f"[jev] done: {ok} tagged, {failed} failed, ~{tokens} input tokens "
          f"-> {TAGS_PATH}", flush=True)
    return 0


def _questions_for_check(categories: list[str] | None, subjects: list[str] | None,
                         max_questions: int | None) -> list[dict[str, Any]]:
    """Questions that carry an answer or solution, for the verification pass."""
    from search_matugen import db

    clauses = [
        "text IS NOT NULL", "text <> ''",
        "((answer_text IS NOT NULL AND answer_text <> '') "
        "OR (answer IS NOT NULL AND answer <> '') "
        "OR (solution IS NOT NULL AND solution <> ''))",
    ]
    values: list[Any] = []
    if categories:
        clauses.append("category = ANY(%s)")
        values.append(list(categories))
    if subjects:
        clauses.append("subject = ANY(%s)")
        values.append(list(subjects))
    where = " AND ".join(clauses)
    limit = "LIMIT %s" if max_questions else ""
    sql = (
        "SELECT id, subject, category, level, text, answer, answer_text, solution "
        f"FROM questions WHERE {where} ORDER BY subject, paper_id, sort NULLS LAST {limit}"
    )
    if max_questions:
        values.append(max_questions)
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute(sql, values)
        keys = ("id", "subject", "category", "level", "text", "answer",
                "answer_text", "solution")
        return [dict(zip(keys, row, strict=True)) for row in cur.fetchall()]


def check_question(q: dict[str, Any], url: str, api_key: str,
                   model: str) -> dict[str, Any]:
    """Ask Jev whether the stored answer/solution really belongs to the task."""
    answer = (q.get("answer_text") or q.get("answer") or "")[:2500]
    solution = (q.get("solution") or "")[:4000]
    payload = {
        "state": {
            "przedmiot": q.get("subject"),
            "zadanie": (q.get("text") or "")[:6000],
            "zapisana_odpowiedz": answer,
            "zapisane_rozwiazanie": solution,
        },
        "model": model,
        "questions": {
            "poprawnosc": {
                "type": "noul",
                "instructions": (
                    "Czy zapisana odpowiedź (lub klucz i rozwiązanie) pasuje do tego "
                    "zadania i jest merytorycznie poprawna? Uwzględnij, że klucz bywa "
                    "zapisany jako zasady oceniania z przykładami odpowiedzi — wtedy "
                    "oceń, czy opisuje poprawne rozwiązanie tego zadania. Wskaż niską "
                    "wartość tylko przy realnej pomyłce: odpowiedź dotyczy innego "
                    "zadania, jest błędna, oderwana od treści lub sprzeczna z treścią."
                ),
            },
        },
    }
    resp = _post(url, api_key, payload)
    record: dict[str, Any] = {
        "id": q["id"], "subject": q.get("subject"),
        "answer_ok": (resp.get("answers") or {}).get("poprawnosc", {}).get("noul"),
        "model": resp.get("model", model),
        "input_tokens": (resp.get("usage") or {}).get("input_tokens"),
        "answer": answer[:300], "solution": solution[:300],
    }
    return record


def run_check(jobs: int = 12, categories: list[str] | None = None,
              subjects: list[str] | None = None, force: bool = False,
              model: str | None = None, api_key: str | None = None,
              url: str | None = None, max_questions: int | None = None) -> int:
    """Verify stored answers/solutions with Jev; log the mismatches it finds."""
    api_key = api_key or os.environ.get("JEV_API_KEY") or os.environ.get(
        "TYPESAFE_API_KEY") or os.environ.get("OPENCODE_API_KEY")
    if not api_key:
        print("[jev] no API key: set JEV_API_KEY or pass --api-key", flush=True)
        return 2
    model = model or os.environ.get("JEV_MODEL", DEFAULT_MODEL)
    url = url or os.environ.get("JEV_URL", DEFAULT_URL)

    rows = _questions_for_check(categories, subjects, max_questions)
    CHECKS_PATH.parent.mkdir(parents=True, exist_ok=True)
    done = set() if force else _existing_ids(CHECKS_PATH)
    todo = [q for q in rows if q["id"] not in done]
    print(f"[jev-check] questions={len(rows)} todo={len(todo)} "
          f"(skipping {len(done)})", flush=True)
    if not todo:
        return 0

    lock = threading.Lock()
    ok = failed = flagged = 0
    with CHECKS_PATH.open("a", encoding="utf-8") as checks, \
            MISMATCH_PATH.open("a", encoding="utf-8") as mismatches, \
            ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        futures = {pool.submit(check_question, q, url, api_key, model): q for q in todo}
        for i, future in enumerate(as_completed(futures), 1):
            q = futures[future]
            try:
                record = future.result()
            except Exception as exc:  # per-question isolation
                failed += 1
                if failed <= 20:
                    print(f"[jev-check] {q['id']} failed: {exc}", flush=True)
                continue
            with lock:
                checks.write(json.dumps(record, ensure_ascii=False) + "\n")
                checks.flush()
                value = record.get("answer_ok")
                if value is not None and value < MISMATCH_THRESHOLD:
                    mismatches.write(json.dumps(record, ensure_ascii=False) + "\n")
                    mismatches.flush()
                    flagged += 1
            ok += 1
            if i % 25 == 0 or i == len(todo):
                print(f"[jev-check] {i}/{len(todo)} ({failed} failed, "
                      f"{flagged} mismatches)", flush=True)
    print(f"[jev-check] done: {ok} checked, {failed} failed, {flagged} mismatches "
          f"-> {MISMATCH_PATH}", flush=True)
    return 0


def _load_mismatches(path: Path | None = None) -> dict[str, float]:
    """``id -> answer_ok`` for rows Jev flagged as mismatches, worst first."""
    path = path or CHECKS_PATH
    out: dict[str, float] = {}
    if not path.exists():
        return out
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            value = rec.get("answer_ok")
            if rec.get("id") and value is not None and value < MISMATCH_THRESHOLD:
                out[rec["id"]] = value
    return dict(sorted(out.items(), key=lambda kv: kv[1]))


def _load_tag_index(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """``id -> {group_id, topic, subject}`` from the Jev tag ledger."""
    path = path or TAGS_PATH
    out: dict[str, dict[str, Any]] = {}
    if not path.exists():
        return out
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("id"):
                out[rec["id"]] = {
                    "group_id": rec.get("group_id"), "topic": rec.get("topic"),
                    "subject": rec.get("subject"),
                }
    return out


def _answer_records(ids: list[str]) -> dict[str, dict[str, Any]]:
    """Question text + stored answer/solution for the given ids."""
    from search_matugen import db

    if not ids:
        return {}
    out: dict[str, dict[str, Any]] = {}
    with db.connect() as conn, conn.cursor() as cur:
        for i in range(0, len(ids), 1000):
            batch = ids[i:i + 1000]
            cur.execute(
                "SELECT id, subject, category, text, answer, answer_text, solution "
                "FROM questions WHERE id = ANY(%s)", (batch,))
            for (qid, subject, category, text, answer, answer_text,
                 solution) in cur.fetchall():
                out[qid] = {"id": qid, "subject": subject, "category": category,
                            "text": text, "answer": answer or "",
                            "answer_text": answer_text or "", "solution": solution or ""}
    return out


def _answer_blob(rec: dict[str, Any]) -> str:
    return (rec.get("answer_text") or rec.get("answer")
            or rec.get("solution") or "").strip()


def _candidates_for(orphan_id: str, tag: dict[str, Any],
                    pool: list[dict[str, Any]], limit: int = 8) -> list[dict[str, Any]]:
    """Related candidate answers: same Jev group, widening to subject+topic."""
    group = tag.get("group_id")
    subject, topic = tag.get("subject"), tag.get("topic")
    same_group = [r for r in pool if r["id"] != orphan_id
                  and r.get("_group") == group and r["_answer"]]
    if len(same_group) >= 3:
        return same_group[:limit]
    same_topic = [r for r in pool if r["id"] != orphan_id and r["_answer"]
                  and r.get("_subject") == subject and r.get("_topic") == topic
                  and r not in same_group]
    widened = same_group + same_topic
    if len(widened) >= 3:
        return widened[:limit]
    same_subject = [r for r in pool if r["id"] != orphan_id and r["_answer"]
                    and r.get("_subject") == subject and r not in widened]
    return (widened + same_subject)[:limit]


def _choose_answer(url: str, api_key: str, model: str, orphan: dict[str, Any],
                   candidates: list[dict[str, Any]]) -> dict[str, Any]:
    """Ask Jev which candidate answer fits the orphan question."""
    criteria = {c["id"]: c["_answer"][:280] for c in candidates}
    criteria["zadna"] = "żadna z tych odpowiedzi nie pasuje do zadania"
    payload = {
        "state": {
            "zadanie": (orphan.get("text") or "")[:6000],
            "zapisana_odpowiedz": _answer_blob(orphan)[:2000],
        },
        "model": model,
        "questions": {
            "dopasowanie": {
                "type": "choice",
                "instructions": (
                    "Która z podanych odpowiedzi najlepiej pasuje do tego zadania? "
                    "Wybierz odpowiedź, która je poprawnie rozwiązuje; jeśli żadna "
                    "nie pasuje, wybierz 'zadna'."
                ),
                "criteria": criteria,
            },
            "pewnosc": {
                "type": "noul",
                "instructions": "Czy wybrana odpowiedź na pewno poprawnie rozwiązuje zadanie?",
            },
        },
    }
    resp = _post(url, api_key, payload)
    answers = resp.get("answers") or {}
    choice = (answers.get("dopasowanie") or {}).get("choice")
    return {
        "choice": choice,
        "confidence": (answers.get("dopasowanie") or {}).get("confidence"),
        "confirm": (answers.get("pewnosc") or {}).get("noul"),
        "input_tokens": (resp.get("usage") or {}).get("input_tokens"),
        "model": resp.get("model", model),
    }


def _build_pool(mismatches: dict[str, float],
                tags: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    pool: list[dict[str, Any]] = []
    for qid, rec in _answer_records(list(mismatches)).items():
        blob = _answer_blob(rec)
        if not blob:
            continue
        tag = tags.get(qid, {})
        rec["_answer"] = blob
        rec["_group"] = tag.get("group_id")
        rec["_topic"] = tag.get("topic")
        rec["_subject"] = tag.get("subject") or rec.get("subject")
        pool.append(rec)
    return pool


def _select_orphans(pool: list[dict[str, Any]], mismatches: dict[str, float],
                    categories: list[str] | None, subjects: list[str] | None,
                    done: set[str], max_questions: int | None) -> list[dict[str, Any]]:
    orphans = [r for r in pool if r["id"] in mismatches and r.get("text")
               and r["id"] not in done]
    if categories:
        wanted = set(categories)
        orphans = [r for r in orphans if r.get("category") in wanted]
    if subjects:
        wanted = set(subjects)
        orphans = [r for r in orphans if r.get("_subject") in wanted]
    return orphans[:max_questions] if max_questions else orphans


def _collect_proposals(orphans: list[dict[str, Any]], pool: list[dict[str, Any]],
                       tags: dict[str, dict[str, Any]], url: str, api_key: str,
                       model: str, jobs: int) -> tuple[dict[str, dict[str, Any]], int]:
    proposals: dict[str, dict[str, Any]] = {}
    tokens = 0
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as executor:
        futures = {}
        for orphan in orphans:
            candidates = _candidates_for(orphan["id"], tags.get(orphan["id"], {}), pool)
            if candidates:
                futures[executor.submit(
                    _choose_answer, url, api_key, model, orphan, candidates)] = \
                    (orphan, candidates)
        for i, future in enumerate(as_completed(futures), 1):
            orphan, candidates = futures[future]
            try:
                result = future.result()
            except Exception as exc:  # per-orphan isolation
                print(f"[jev-reassign] {orphan['id']} failed: {exc}", flush=True)
                continue
            tokens += result.get("input_tokens") or 0
            choice = result.get("choice")
            ids = {c["id"] for c in candidates}
            if choice and choice != "zadna" and choice in ids:
                proposals[orphan["id"]] = {
                    "to": orphan["id"], "from": choice,
                    "question": (orphan.get("text") or "")[:300],
                    "answer": next(c["_answer"] for c in candidates
                                   if c["id"] == choice)[:300],
                    "confidence": result.get("confidence"),
                    "confirm": result.get("confirm"),
                    "model": result.get("model"),
                    "input_tokens": result.get("input_tokens"),
                }
            if i % 25 == 0 or i == len(futures):
                print(f"[jev-reassign] matched {i}/{len(futures)}", flush=True)
    return proposals, tokens


def _write_reassignments(mismatches: dict[str, float],
                         proposals: dict[str, dict[str, Any]]) -> int:
    """Greedy one-to-one: worst mismatches first, each candidate answer used once."""
    used: set[str] = set()
    accepted = 0
    with REASSIGN_PATH.open("a", encoding="utf-8") as out:
        for orphan_id in sorted(mismatches, key=lambda k: mismatches[k]):
            proposal = proposals.get(orphan_id)
            if not proposal or proposal["from"] in used:
                continue
            if (proposal.get("confirm") or 0) < 0.5:
                continue
            used.add(proposal["from"])
            out.write(json.dumps(proposal, ensure_ascii=False) + "\n")
            out.flush()
            accepted += 1
    return accepted


def run_reassign(jobs: int = 12, categories: list[str] | None = None,
                 subjects: list[str] | None = None, force: bool = False,
                 model: str | None = None, api_key: str | None = None,
                 url: str | None = None, max_questions: int | None = None) -> int:
    """Match mismatched answers to the questions they actually solve.

    Mismatches from ``jev-check`` form a shared pool. For each orphan question
    Jev picks the best-fitting candidate from its related questions; a greedy
    one-to-one pass consumes each candidate answer at most once (it leaves the
    pool), and a confirmation ``Noul`` must approve the pairing. Proposals land
    in ``data/jev/reassignments.jsonl`` for review — the corpus is never mutated.
    """
    api_key = api_key or os.environ.get("JEV_API_KEY") or os.environ.get(
        "TYPESAFE_API_KEY") or os.environ.get("OPENCODE_API_KEY")
    if not api_key:
        print("[jev-reassign] no API key", flush=True)
        return 2
    model = model or os.environ.get("JEV_MODEL", DEFAULT_MODEL)
    url = url or os.environ.get("JEV_URL", DEFAULT_URL)

    mismatches = _load_mismatches()
    if not mismatches:
        print("[jev-reassign] no mismatches: run `jev-check` first", flush=True)
        return 0
    REASSIGN_PATH.parent.mkdir(parents=True, exist_ok=True)
    pool = _build_pool(mismatches, _load_tag_index())
    done = set() if force else _existing_ids(REASSIGN_PATH)
    orphans = _select_orphans(pool, mismatches, categories, subjects, done,
                              max_questions)
    print(f"[jev-reassign] mismatches={len(mismatches)} pool={len(pool)} "
          f"orphans={len(orphans)}", flush=True)
    if not orphans:
        return 0
    proposals, tokens = _collect_proposals(orphans, pool, _load_tag_index(),
                                           url, api_key, model, jobs)
    accepted = _write_reassignments(mismatches, proposals)
    print(f"[jev-reassign] done: {accepted} reassignments -> {REASSIGN_PATH} "
          f"(~{tokens} tokens)", flush=True)
    return 0


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Tag questions with TypeSafe Jev")
    parser.add_argument("--jobs", type=int, default=16, help="parallel API calls")
    parser.add_argument("--only-subject", action="append", default=None,
                        help="only this subject (repeatable)")
    parser.add_argument("--category", action="append", default=None,
                        help="only this category, e.g. matura (repeatable)")
    parser.add_argument("--max-questions", type=int, default=None,
                        help="cap the number of questions this run (dev)")
    parser.add_argument("--force", action="store_true", help="re-tag known ids")
    parser.add_argument("--model", default=None)
    parser.add_argument("--api-key", default=None)
    parser.add_argument("--url", default=None)
    args = parser.parse_args()
    return run(jobs=args.jobs, subjects=args.only_subject, categories=args.category,
               force=args.force, model=args.model, api_key=args.api_key,
               url=args.url, max_questions=args.max_questions)


if __name__ == "__main__":
    raise SystemExit(main())
