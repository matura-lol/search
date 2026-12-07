"""Official matura dział taxonomies, extracted from the CKE informatory.

Each informator annotates its example tasks with ``Wymaganie szczegółowe`` →
``<Roman-numeral>. <dział>`` (the podstawa-programowa content areas). Parsing
those headings across every ``informator-maturalny`` PDF yields, per subject, the
authoritative list of działy. The general-skill headings (``wymagania ogólne``,
e.g. "Analiza i interpretacja historyczna") are dropped — they describe *how* a
task is approached, not *what* it is about, so they belong to the Jev solution
*method*, not the topic.

``build()`` writes ``data/jev/informator_topics.json`` (used by
:mod:`search_matugen.jev` to build the Choice criteria). A small curated
``_FALLBACK`` covers subjects whose informator headings OCR poorly (informatyka)
or that use a skill-based taxonomy (languages).
"""

from __future__ import annotations

import gzip
import json
import re
from pathlib import Path

from search_matugen import config, inventory

OUT = config.DATA_ROOT / "jev" / "informator_topics.json"

_ROMAN = re.compile(
    r"Wymagani[ae]\s+szczegółow\w*[^\n]{0,80}\n?\s*([IVXL]{1,5})\.\s*"
    r"([A-ZŻŹĆĄŚĘŁÓŃ][^\n]{2,90})",
    re.S,
)
_HEADING = re.compile(
    r"(?m)^\s*([IVXL]{1,5})\.\s*([A-ZŻŹĆĄŚĘŁÓŃ][^\n]{2,90}?)"
    r"\s*[.:]\s*(?:Zdający|Uczeń|Zdający|\[)"
)
#: Headings that describe a general exam skill, not a content area.
_GENERAL_SKILLS = {
    "wiedza geograficzna", "umiejętności i stosowanie wiedzy w praktyce",
    "pozyskiwanie, przetwarzanie oraz prezentowanie informacji",
    "pozyskiwanie, przetwarzanie i tworzenie informacji",
    "rozumowanie i zastosowanie nabytej wiedzy do rozwiązywania problemów",
    "opanowanie czynności praktycznych",
    "chronologia historyczna", "analiza i interpretacja historyczna",
    "tworzenie narracji historycznej", "historia jako nauka",
    "wykorzystanie i tworzenie informacji",
    "wykorzystanie i interpretowanie reprezentacji", "modelowanie matematyczne",
    "rozumowanie i argumentacja",
    "rozumienie, analizowanie i rozwiązywanie problemów",
    "programowanie i rozwiązywanie problemów z wykorzystaniem komputera oraz innych",
    "ocena zagrożeń i ograniczeń, docenianie społecznych",
    "wykorzystanie komputera oraz programów i gier edukacyjnych do poszerzania wiedzy",
    "rozwiązywanie problemów i podejmowanie",
    "rozumienie i argumentacja",
}
#: Structural headings that are not działy.
_NOT_CONTENT = {
    "wstęp", "wymagania egzaminacyjne", "podstawy prawne egzaminu",
    "struktura i forma egzaminu", "przykładowe arkusze i schematy oceniania",
    "matura w pytaniach uczniów", "spis treści", "zasady oceniania",
    "przykładowe zestawy na egzamin ustny", "przykładowe tematy na ustną część egzaminu",
}
_YEAR = re.compile(r"(20\d{2})")

#: Roman numeral → integer, for stable (canonical-order) output.
_ROMAN_VALUES = (
    ("XIX", 19), ("XVIII", 18), ("XVII", 17), ("XVI", 16), ("XV", 15),
    ("XIV", 14), ("XIII", 13), ("XII", 12), ("XI", 11), ("X", 10), ("IX", 9),
    ("VIII", 8), ("VII", 7), ("VI", 6), ("V", 5), ("IV", 4), ("III", 3),
    ("II", 2), ("I", 1),
)
#: Content działy the extraction misses (older informator wording, or a thin
#: newest one) but that the matura arkusze clearly use.
_ADDS: dict[str, list[str]] = {
    "matematyka": ["Granice"],
    "biologia": ["Ekologia"],
    "geografia": ["Transport i łączność", "Turystyka", "Usługi", "Rolnictwo"],
    "wos": [
        "Prawa człowieka i ich ochrona", "Integracja europejska",
        "Ład międzynarodowy", "Problemy współczesnego świata",
        "Gospodarka i rynek pracy", "Migracje i demografia",
    ],
    "historia-muzyki": [
        "Średniowiecze", "Renesans", "Barok", "Klasycyzm", "Romantyzm",
        "Muzyka XX wieku", "Formy muzyczne", "Analiza dzieła muzycznego",
    ],
    "filozofia": [
        "Logika", "Etyka", "Estetyka", "Epistemologia", "Metafizyka",
        "Filozofia polityki", "Historia filozofii",
    ],
    "historia-sztuki": [
        "Sztuka starożytna", "Sztuka średniowieczna", "Renesans", "Barok",
        "Klasycyzm", "XIX wiek", "XX wiek", "Analiza dzieła sztuki",
    ],
}
#: Subjects whose OCR headings are unreliable — curated from the informatory.
_FALLBACK: dict[str, list[str]] = {
    "informatyka": [
        "Rozumienie i analizowanie problemów", "Programowanie i algorytmika",
        "Struktury danych", "Bazy danych", "Sieci komputerowe",
        "Systemy operacyjne", "Bezpieczeństwo informatyczne",
        "Arkusz kalkulacyjny", "Grafika i multimedia", "Sprzęt komputerowy",
    ],
    "jezyk-polski": [
        "Czytanie ze zrozumieniem", "Analiza i interpretacja tekstu",
        "Wypowiedź argumentacyjna", "Wiedza o języku", "Wiedza o literaturze",
        "Środki stylistyczne", "Historia literatury",
    ],
    "jezyk-angielski": [
        "Rozumienie tekstu czytanego", "Rozumienie ze słuchu",
        "Znajomość środków językowych", "Wypowiedź pisemna", "Słownictwo",
        "Gramatyka",
    ],
    "jezyk-niemiecki": [
        "Rozumienie tekstu czytanego", "Rozumienie ze słuchu",
        "Znajomość środków językowych", "Wypowiedź pisemna", "Słownictwo",
        "Gramatyka",
    ],
    "jezyk-hiszpanski": [
        "Rozumienie tekstu czytanego", "Rozumienie ze słuchu",
        "Znajomość środków językowych", "Wypowiedź pisemna", "Słownictwo",
        "Gramatyka",
    ],
    "jezyk-wloski": [
        "Rozumienie tekstu czytanego", "Rozumienie ze słuchu",
        "Znajomość środków językowych", "Wypowiedź pisemna", "Słownictwo",
        "Gramatyka",
    ],
    "jezyk-rosyjski": [
        "Rozumienie tekstu czytanego", "Rozumienie ze słuchu",
        "Znajomość środków językowych", "Wypowiedź pisemna", "Słownictwo",
        "Gramatyka",
    ],
    "jezyk-francuski": [
        "Rozumienie tekstu czytanego", "Rozumienie ze słuchu",
        "Znajomość środków językowych", "Wypowiedź pisemna", "Słownictwo",
        "Gramatyka",
    ],
    "jezyk-ukrainski": [
        "Rozumienie tekstu czytanego", "Rozumienie ze słuchu",
        "Znajomość środków językowych", "Wypowiedź pisemna", "Słownictwo",
        "Gramatyka",
    ],
}
#: The same skill-based taxonomy serves every modern-language exam.
_LANGUAGE_TOPICS = _FALLBACK["jezyk-angielski"]
for _lang in ("jezyk-lacinski", "jezyk-litewski", "jezyk-bialoruski",
              "jezyk-kaszubski", "jezyk-lemkowski"):
    _FALLBACK.setdefault(_lang, list(_LANGUAGE_TOPICS))
_LANGUAGE_SUBJECTS = {
    "jezyk-polski", "jezyk-angielski", "jezyk-niemiecki", "jezyk-hiszpanski",
    "jezyk-wloski", "jezyk-francuski", "jezyk-rosyjski", "jezyk-ukrainski",
}


def _roman_value(num: str) -> int:
    for roman, value in _ROMAN_VALUES:
        if num == roman:
            return value
    # OCR "IIII" for IV, or another variant: greedy longest-prefix parse.
    value = 0
    rest = num
    for roman, amount in _ROMAN_VALUES:
        while rest.startswith(roman):
            value += amount
            rest = rest[len(roman):]
    return value or 99


def _clean(name: str) -> str:
    for cut in (":", ". Zdający", ". Uczeń", ". Zdając", " [", ". "):
        name = name.split(cut)[0]
    return name.strip().rstrip(".").strip()


def _text(paper: dict) -> str:
    sha = paper.get("source_sha256")
    if not sha:
        return ""
    try:
        path = config.OCR_ROOT / sha[:2] / f"{sha}.json.gz"
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            doc = json.load(handle)
    except OSError:
        return ""
    return "\n".join(
        "\n".join(line.get("t", "") for line in page.get("lines", []))
        for page in doc.get("pages", []))


def extract() -> dict[str, list[str]]:
    """Content działy per subject, parsed from the newest matura informator."""
    inv = inventory.load_snapshot()
    newest: dict[str, dict] = {}
    for paper in inv["papers"]:
        if paper.get("category") != "informator-maturalny":
            continue
        subject = paper.get("subject")
        if not subject or subject in _LANGUAGE_SUBJECTS or subject == "egzamin-maturalny":
            continue
        # Prefer a full informator over an aneks, then the newest year.
        found = _YEAR.search(paper["id"])
        year = int(found.group(1)) if found else 0
        aneks = 0 if "aneks" in paper["id"] else 1
        key = (aneks, year)
        if subject not in newest or key > newest[subject][0]:
            newest[subject] = (key, paper)

    by_subject: dict[str, list[str]] = {}
    for subject, (_, paper) in newest.items():
        text = _text(paper)
        if not text:
            continue
        roman: dict[str, str] = {}
        for num, raw in _ROMAN.findall(text):
            name = _clean(raw)
            if len(name) >= 4 and name.lower() not in _GENERAL_SKILLS \
                    and name.lower() not in _NOT_CONTENT:
                roman.setdefault(num, name)
        if len(roman) < 4:
            # Fall back to headings that introduce a criteria list ("… Zdający:").
            roman = {}
            for num, raw in _HEADING.findall(text):
                name = _clean(raw)
                if len(name) >= 4 and name.lower() not in _GENERAL_SKILLS \
                        and name.lower() not in _NOT_CONTENT:
                    roman.setdefault(num, name)
        if roman:
            ordered: list[str] = []
            for r in sorted(roman, key=_roman_value):
                if roman[r] not in ordered:
                    ordered.append(roman[r])
            by_subject[subject] = ordered
    return by_subject


def build() -> dict[str, list[str]]:
    """Merge extracted działy with the curated additions and persist the JSON."""
    topics = extract()
    for subject, labels in _ADDS.items():
        bucket = topics.setdefault(subject, [])
        for label in labels:
            if label not in bucket:
                bucket.append(label)
    for subject, labels in _FALLBACK.items():
        # A thin extraction (informatory that OCR poorly) yields to the curated list.
        if len(topics.get(subject, [])) < 4:
            topics[subject] = list(labels)
    topics = {s: labels for s, labels in topics.items() if labels}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(topics, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    return topics


def topic_labels(subject: str | None) -> list[str]:
    """The official działy for a subject (from the built JSON, else fallback)."""
    key = subject or ""
    try:
        data = json.loads(OUT.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = {}
    if key in data:
        return list(data[key])
    if key in _FALLBACK:
        return list(_FALLBACK[key])
    return []


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(
        description="Extract matura dział taxonomies from the CKE informatory")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()
    global OUT
    if args.out:
        OUT = Path(args.out)
    topics = build()
    for subject, labels in sorted(topics.items()):
        print(f"[informator] {subject}: {len(labels)} działy")
    print(f"[informator] -> {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
