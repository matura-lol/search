"""SearXNG-style query syntax for the search box.

The raw query is parsed into structured filters before it reaches the query
pipeline, so the URL stays a single ``q`` parameter while the user can still
narrow the search:

* ``!bang``  — select a subject / category / level / question type, chainable
  (``!mat !pr funkcje`` → mathematics, rozszerzona). Unknown bangs fall through
  as ordinary words, exactly like SearXNG.
* ``"..."`` — a required phrase (``"ciag geometryczny"``).
* ``-word`` / ``-"a b"`` — exclude results containing the term or phrase.
* ``!!``    — "feeling lucky": jump to the first result.

Pure and dependency-free so it can be unit-tested without a database.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

#: Bang name -> (field, value). ``field`` is a :class:`ParsedQuery` attribute,
#: except the special ``"papers"`` marker which sets ``papers = True``.
_SUBJECT_BANGS: dict[str, tuple[str, ...]] = {
    "matematyka": ("mat", "matma", "matematyka", "math"),
    "biologia": ("bio", "biologia", "biol"),
    "chemia": ("chem", "chemia"),
    "fizyka": ("fiz", "fizyka", "phys"),
    "geografia": ("geo", "geografia", "geogr"),
    "historia": ("hist", "historia"),
    "wos": ("wos",),
    "jezyk-polski": ("pol", "polski", "jezyk-polski", "polish"),
    "jezyk-angielski": ("ang", "angielski", "jezyk-angielski", "english"),
    "jezyk-niemiecki": ("niem", "niemiecki"),
    "jezyk-hiszpanski": ("hiszp", "hiszpanski"),
    "jezyk-wloski": ("wlo", "wloski"),
    "jezyk-rosyjski": ("ros", "rosyjski"),
    "jezyk-francuski": ("franc", "francuski"),
    "informatyka": ("inf", "informatyka"),
    "filozofia": ("fil", "filozofia"),
    "historia-sztuki": ("sztuka", "historia-sztuki"),
    "historia-muzyki": ("muzyka", "historia-muzyki"),
    "egzamin-zawodowy": ("zawodowy", "zawodowe", "zaw"),
}
_CATEGORY_BANGS: dict[str, tuple[str, ...]] = {
    "matura": ("matura",),
    "probna": ("probna", "probne"),
    "egzamin-osmoklasisty": ("osmo", "osmoklasisty", "osmioklasisty"),
    "egzamin-gimnazjalny": ("gim", "gimnazjalny", "gimnazjum"),
    "informator-maturalny": ("informator",),
    "informator-zawodowy": ("informator-zawodowy",),
    "przykladowy": ("przykladowy", "przyklad"),
    "zbiory": ("zbiory", "zbior"),
}
_LEVEL_BANGS: dict[str, tuple[str, ...]] = {
    "podstawowa": ("pp", "podstawowa", "podstawa"),
    "rozszerzona": ("pr", "rozszerzona", "rozszerzenie"),
}
_PTYPE_BANGS: dict[str, tuple[str, ...]] = {
    "closed": ("zamkniete", "zamknieta", "closed", "mc"),
    "open": ("otwarte", "otwarta", "open"),
    "true_false": ("tf", "prawda-falsz", "prawda_falsz", "truefalse"),
}
_HAS_BANGS: dict[str, tuple[str, ...]] = {
    "answer": ("odpowiedz", "odpowiedzi", "answer", "klucz"),
    "solution": ("rozwiazanie", "rozwiazania", "solution", "rozwiaz"),
}
_SORT_BANGS: dict[str, tuple[str, ...]] = {
    "year": ("najnowsze", "nowe", "year", "newest"),
    "relevance": ("trafnosc", "relevance"),
}
#: A bare ``!pdf`` / ``!arkusz`` offers the whole papers to download.
_PAPERS_BANGS: tuple[str, ...] = ("pdf", "arkusz", "arkusze", "pobierz", "calosc")


def _build_lookup() -> dict[str, tuple[str, str]]:
    lookup: dict[str, tuple[str, str]] = {}
    for value, aliases in _SUBJECT_BANGS.items():
        for alias in aliases:
            lookup[alias] = ("subject", value)
    for value, aliases in _CATEGORY_BANGS.items():
        for alias in aliases:
            lookup[alias] = ("category", value)
    for value, aliases in _LEVEL_BANGS.items():
        for alias in aliases:
            lookup[alias] = ("level", value)
    for value, aliases in _PTYPE_BANGS.items():
        for alias in aliases:
            lookup[alias] = ("ptype", value)
    for value, aliases in _HAS_BANGS.items():
        for alias in aliases:
            lookup[alias] = ("has", value)
    for value, aliases in _SORT_BANGS.items():
        for alias in aliases:
            lookup[alias] = ("sort", value)
    for alias in _PAPERS_BANGS:
        lookup[alias] = ("papers", "")
    return lookup


_BANG_LOOKUP = _build_lookup()

#: A quoted token (optionally prefixed by ``-``) or a run of non-space text.
_TOKEN_RE = re.compile(r'-?"[^"]*"|\S+')
_QUOTED_RE = re.compile(r'^"([^"]*)"$')


@dataclass
class ParsedQuery:
    """Structured form of the raw query box text."""

    text: str = ""
    subject: str | None = None
    category: str | None = None
    source: str | None = None
    level: str | None = None
    ptype: str | None = None
    has: str | None = None
    sort: str | None = None
    papers: bool = False
    lucky: bool = False
    exclude: list[str] = field(default_factory=list)
    phrases: list[str] = field(default_factory=list)
    bangs: list[str] = field(default_factory=list)


def parse(query: str) -> ParsedQuery:
    """Split *query* into filters, phrases, exclusions and free text."""
    parsed = ParsedQuery()
    free: list[str] = []
    for raw in _TOKEN_RE.findall(query or ""):
        if raw == "!!":
            parsed.lucky = True
            continue
        if raw.startswith("!") and len(raw) > 1:
            name = raw[1:].lower().replace("_", "-")
            target = _BANG_LOOKUP.get(name)
            if target is not None:
                field_name, value = target
                if field_name == "papers":
                    parsed.papers = True
                else:
                    setattr(parsed, field_name, value)
                parsed.bangs.append(name)
                continue
            # An unknown bang is just a word (SearXNG behaves the same way).
        if raw.startswith('-"') and raw.endswith('"') and len(raw) > 3:
            parsed.exclude.append(raw[2:-1].strip())
            continue
        quoted = _QUOTED_RE.match(raw)
        if quoted is not None and quoted.group(1).strip():
            parsed.phrases.append(quoted.group(1).strip())
            continue
        if raw.startswith("-") and len(raw) > 1:
            parsed.exclude.append(raw[1:].strip())
            continue
        free.append(raw)
    parsed.text = " ".join(free)
    return parsed


#: Bangs offered by ``/api/suggest`` when the user types a bare ``!``.
_POPULAR_BANGS = ("matematyka", "biologia", "chemia", "fizyka", "polski",
                  "angielski", "matura", "probna", "osmo", "pr", "pdf")


def suggestions(prefix: str, limit: int = 8) -> list[str]:
    """Complete a ``!``-prefixed *prefix* (may include the leading ``!``)."""
    value = (prefix or "").lower().lstrip("!")
    if not value:
        return ["!" + name for name in _POPULAR_BANGS[:limit]]
    hits = [name for name in sorted(_BANG_LOOKUP) if name.startswith(value)]
    return ["!" + name for name in hits[:limit]]


def help_table() -> list[dict[str, str]]:
    """Every bang with its effect, for the docs page / discovery."""
    kind_labels = {
        "subject": "przedmiot", "category": "kategoria", "level": "poziom",
        "ptype": "typ zadania", "has": "materiał", "sort": "sortowanie",
        "papers": "całe arkusze", "source": "źródło",
    }
    rows: list[dict[str, str]] = []
    for alias, (kind, value) in sorted(_BANG_LOOKUP.items()):
        rows.append({"bang": "!" + alias, "kind": kind_labels.get(kind, kind),
                     "value": value})
    return rows
