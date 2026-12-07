"""Hierarchical taxonomy modeling and ltree path generation for matura.lol.

This module maps CKE informator content topics, subject-specific taxonomies,
and textbook problem structures into canonical hierarchical ltree paths.

ltree label constraints:
- Must consist of [A-Za-z0-9_]
- Max 256 chars per label
- Separated by '.'
Example paths:
  matematyka.algebra.wielomiany
  matematyka.prawdopodobienstwo_i_kombinatoryka.statystyka.odchylenie_standardowe
  biologia.komorka.organelle.mitochondria
  chemia.chemia_organiczna.weglowodory.alkany

This enables:
1. Exact and subtree hierarchy queries via ltree (`path <@ 'matematyka.algebra'`)
2. Instant GiST index lookups eliminating full-table regex scans
3. Parent/ancestor rollups for curriculum navigation and facets
"""

from __future__ import annotations

import re
import unicodedata

# Topic mapping dictionary to parent branches for major subjects
# Maps lower-cased / normalized topic tokens to their hierarchical ltree prefix
_TOPIC_PARENTS: dict[str, dict[str, str]] = {
    "matematyka": {
        "liczby": "liczby_i_dzialania",
        "liczby rzeczywiste": "liczby_i_dzialania",
        "wartosc bezwzgledna": "liczby_i_dzialania",
        "potegi": "liczby_i_dzialania",
        "pierwiastki": "liczby_i_dzialania",
        "logarytmy": "liczby_i_dzialania",
        "algebra": "algebra",
        "wyrazenia algebraiczne": "algebra",
        "wzory skroconego mnozenia": "algebra",
        "wielomiany": "algebra.wielomiany",
        "rownania": "rownania_i_nierownosci",
        "nierownosci": "rownania_i_nierownosci",
        "uklady rownan": "rownania_i_nierownosci",
        "rownanie kwadratowe": "rownania_i_nierownosci.kwadratowe",
        "nierownosc kwadratowa": "rownania_i_nierownosci.kwadratowe",
        "funkcje": "funkcje",
        "funkcja liniowa": "funkcje.liniowa",
        "funkcja kwadratowa": "funkcje.kwadratowa",
        "funkcja wykladnicza": "funkcje.wykladnicza",
        "funkcja logarytmiczna": "funkcje.logarytmiczna",
        "funkcja wymierna": "funkcje.wymierna",
        "ciagi": "ciagi",
        "ciag arytmetyczny": "ciagi.arytmetyczny",
        "ciag geometryczny": "ciagi.geometryczny",
        "granice": "analiza.granice",
        "pochodna": "analiza.pochodne",
        "optymalizacja": "analiza.optymalizacja",
        "trygonometria": "trygonometria",
        "planimetria": "geometria.planimetria",
        "trojkaty": "geometria.planimetria.trojkaty",
        "czworokaty": "geometria.planimetria.czworokaty",
        "okrag i kolo": "geometria.planimetria.okrag_i_kolo",
        "stereometria": "geometria.stereometria",
        "graniastoslupy": "geometria.stereometria.graniastoslupy",
        "ostroslupy": "geometria.stereometria.ostroslupy",
        "bryly obrotowe": "geometria.stereometria.bryly_obrotowe",
        "geometria analityczna": "geometria.analityczna",
        "kombinatoryka": "stochastyka.kombinatoryka",
        "prawdopodobienstwo": "stochastyka.prawdopodobienstwo",
        "statystyka": "stochastyka.statystyka",
        "srednia": "stochastyka.statystyka.srednia",
        "mediana": "stochastyka.statystyka.mediana",
        "odchylenie standardowe": "stochastyka.statystyka.odchylenie",
        "odchylenie przecietne": "stochastyka.statystyka.odchylenie",
        "wariancja": "stochastyka.statystyka.wariancja",
    },
    "biologia": {
        "chemizm zycia": "biochemia.chemizm_zycia",
        "komorka": "cytologia.komorka",
        "energia i metabolizm": "metabolizm",
        "fotosynteza": "metabolizm.fotosynteza",
        "oddychanie komorkowe": "metabolizm.oddychanie",
        "genetyka": "genetyka",
        "kwasy nukleinowe": "genetyka.kwasy_nukleinowe",
        "ekspresja genow": "genetyka.ekspresja",
        "dziedziczenie": "genetyka.dziedziczenie",
        "anatomia": "fizjologia_czlowieka",
        "fizjologia": "fizjologia_czlowieka",
        "uklad krazenia": "fizjologia_czlowieka.krazenie",
        "uklad nerwowy": "fizjologia_czlowieka.nerwowy",
        "uklad pokarmowy": "fizjologia_czlowieka.pokarmowy",
        "uklad oddechowy": "fizjologia_czlowieka.oddechowy",
        "ekologia": "ekologia",
        "ewolucjonizm": "ewolucja",
        "rosliny": "botanika",
        "zwierzeta": "zoologia",
    },
    "chemia": {
        "budowa atomu": "chemia_ogolna.budowa_atomu",
        "wiazania chemiczne": "chemia_ogolna.wiazania",
        "stechiometria": "stechiometria",
        "kinetyka i statyka": "termodynamika_i_kinetyka",
        "roztwory": "roztwory",
        "elektrochemia": "elektrochemia",
        "reakcje utleniania i redukcji": "redox",
        "nieorganiczna": "chemia_nieorganiczna",
        "metale": "chemia_nieorganiczna.metale",
        "niemetale": "chemia_nieorganiczna.niemetale",
        "organiczna": "chemia_organiczna",
        "weglowodory": "chemia_organiczna.weglowodory",
        "alkany": "chemia_organiczna.weglowodory.alkany",
        "alkeny": "chemia_organiczna.weglowodory.alkeny",
        "alkiny": "chemia_organiczna.weglowodory.alkiny",
        "areny": "chemia_organiczna.weglowodory.areny",
        "alkohole": "chemia_organiczna.pochodne.alkohole",
        "kwasy karboksylowe": "chemia_organiczna.pochodne.kwasy",
        "estry": "chemia_organiczna.pochodne.estry",
        "bialka": "chemia_organiczna.biomolekuly.bialka",
        "cukry": "chemia_organiczna.biomolekuly.cukry",
        "tluszcze": "chemia_organiczna.biomolekuly.tluszcze",
    },
    "fizyka": {
        "mechanika": "mechanika",
        "kinematyka": "mechanika.kinematyka",
        "dynamika": "mechanika.dynamika",
        "bryla sztywna": "mechanika.bryla_sztywna",
        "grawitacja": "grawitacja_i_astronomia",
        "astronomia": "grawitacja_i_astronomia",
        "termodynamika": "termodynamika",
        "elektrycznosc": "elektromagnetyzm.elektrostatyka_i_prad",
        "prad elektryczny": "elektromagnetyzm.prad",
        "magnetyzm": "elektromagnetyzm.pole_magnetyczne",
        "indukcja": "elektromagnetyzm.indukcja",
        "drgania": "fale_i_drgania.drgania",
        "fale": "fale_i_drgania.fale",
        "optyka": "optyka",
        "fizyka atomowa": "fizyka_wspolczesna.atomowa",
        "fizyka jadrowa": "fizyka_wspolczesna.jadrowa",
        "kwanty": "fizyka_wspolczesna.kwanty",
    },
}

_SLUG_DISALLOWED = re.compile(r"[^a-z0-9_]+")
_UNDERSCORES = re.compile(r"_+")


def slugify_label(text: str) -> str:
    """Convert an arbitrary Polish string into a valid ltree label segment.

    Rules for PostgreSQL ltree labels:
    - Only [A-Za-z0-9_]
    - Must not begin or end with underscore
    - Max 256 chars
    """
    if not text:
        return ""
    # Normalize unicode (decompose accents, e.g. ł -> l, ą -> a)
    # Handle Polish specific characters first
    replacements = {
        "ł": "l", "Ł": "l",
        "ą": "a", "Ą": "a",
        "ć": "c", "Ć": "c",
        "ę": "e", "Ę": "e",
        "ń": "n", "Ń": "n",
        "ó": "o", "Ó": "o",
        "ś": "s", "Ś": "s",
        "ź": "z", "Ź": "z",
        "ż": "z", "Ż": "z",
    }
    s = text.strip().lower()
    for k, v in replacements.items():
        s = s.replace(k, v)
    # Decompose remaining diacritics
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    # Replace non-alphanumeric with underscores
    s = _SLUG_DISALLOWED.sub("_", s).strip("_")
    s = _UNDERSCORES.sub("_", s)
    # Truncate to safe length
    return s[:64]


def topic_to_path(subject: str | None, topic: str | None) -> str | None:
    """Build a canonical hierarchical ltree path from subject and topic.

    Example:
      subject='matematyka', topic='Wielomiany' -> 'matematyka.algebra.wielomiany'
      subject='biologia', topic='Mitochondria' -> 'biologia.cytologia.komorka.mitochondria'
    """
    if not topic or not subject:
        return None
    sub_slug = slugify_label(subject)
    if not sub_slug:
        return None

    # Check topic mapping
    subject_map = _TOPIC_PARENTS.get(subject.lower())
    topic_clean = topic.strip().lower()
    slug_top = slugify_label(topic)
    if not slug_top:
        return None

    # Look up direct match or partial match in subject_map
    parent_path: str | None = None
    if subject_map:
        # Direct lookup
        if topic_clean in subject_map:
            parent_path = subject_map[topic_clean]
        else:
            # Normalized lookup without diacritics
            slug_key = slug_top.replace("_", " ")
            for k, p in subject_map.items():
                if k in topic_clean or k == slug_key:
                    parent_path = p
                    break

    if parent_path:
        # If the parent_path already ends with the slugified topic, don't duplicate
        if parent_path.endswith(slug_top) or parent_path.split(".")[-1] == slug_top:
            return f"{sub_slug}.{parent_path}"
        return f"{sub_slug}.{parent_path}.{slug_top}"

    # Default fallback: subject.topic_slug
    return f"{sub_slug}.{slug_top}"


def topics_to_paths(subject: str | None, topics: str | list[str] | None) -> list[str]:
    """Convert multiple topics into deduplicated ltree paths.

    Returns a list of ltree path strings.
    """
    if not topics or not subject:
        return []
    if isinstance(topics, str):
        items = [t.strip() for t in topics.replace(";", ",").split(",") if t.strip()]
    else:
        items = [t.strip() for t in topics if t and t.strip()]

    paths: list[str] = []
    seen: set[str] = set()
    for item in items:
        p = topic_to_path(subject, item)
        if p and p not in seen:
            seen.add(p)
            paths.append(p)
    return paths
