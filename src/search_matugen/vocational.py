"""Polish vocational-exam taxonomy: qualification symbols -> trade categories.

The old-formula exams use short codes in the paper text (``EE.08``, ``ELM.01``,
``INF.03`` …). Searchers type the symbol (``elm``, ``ee``) or the trade name, so
we map symbols to the official trade groups and index both as metadata, letting
the symbol anchor a query like ``elm 2026`` instead of falling back to fuzzy
matches across every 2026 paper.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from search_matugen import normalize

#: Trade group -> qualification symbols (single-letter symbols are detected but
#: not used as query anchors: too ambiguous).
CATEGORIES: dict[str, tuple[str, ...]] = {
    "Administracyjno-Usługowy": ("AU", "DRM", "EKA", "FRK", "HAN", "MOD", "PGF", "SPL"),
    "Budowlany": ("BD", "BUD"),
    "Elektryczno-Elektroniczny": ("EE", "ELE", "ELM", "INF"),
    "Mechaniczny i Górniczo-Hutniczy": ("MG", "ELM", "GIW", "MEC", "MEP", "MOT", "TWO"),
    "Rolniczo-Leśny": ("RL", "LES", "OGR", "ROL"),
    "Turystyczno-Gastronomiczny": ("TG", "HGT", "SPC"),
    "Medyczno-Społeczny": ("MS", "BPO", "CHM", "MED", "SPO"),
    "Artystyczny": ("ST", "AUD"),
}

_SINGLE_LETTER = ("A", "B", "E", "M", "R", "T", "Z", "S")

#: Single-letter formulas map 1:1 to the 8 primary trade groups.
SINGLE_LETTER_TO_CATEGORY: dict[str, str] = {
    "A": "Administracyjno-Usługowy",
    "B": "Budowlany",
    "E": "Elektryczno-Elektroniczny",
    "M": "Mechaniczny i Górniczo-Hutniczy",
    "R": "Rolniczo-Leśny",
    "T": "Turystyczno-Gastronomiczny",
    "Z": "Medyczno-Społeczny",
    "S": "Artystyczny",
}

#: Lower-cased single-letter symbols; a glued token like ``m11`` / ``a01`` is a
#: qualification code (the old formula), while a bare letter is too ambiguous.
SINGLE_LETTERS: frozenset[str] = frozenset(s.lower() for s in _SINGLE_LETTER)

#: Every symbol we recognise when scanning exam text.
KNOWN: frozenset[str] = frozenset(_SINGLE_LETTER) | frozenset(
    symbol for symbols in CATEGORIES.values() for symbol in symbols)

#: symbol -> trade groups that use it (ELM belongs to two).
SYMBOL_TO_CATEGORIES: dict[str, tuple[str, ...]] = {}
for _category, _symbols in CATEGORIES.items():
    for _symbol in _symbols:
        SYMBOL_TO_CATEGORIES[_symbol] = (*SYMBOL_TO_CATEGORIES.get(_symbol, ()),
                                         _category)
for _sym, _cat in SINGLE_LETTER_TO_CATEGORY.items():
    SYMBOL_TO_CATEGORIES[_sym] = (*SYMBOL_TO_CATEGORIES.get(_sym, ()), _cat)

_SYMBOL_RE = re.compile(r"\b([A-Z]{2,4})\.\d{1,3}")
_CODE_RE = re.compile(r"\b([A-Z]{1,4})\.(\d{1,3})\b")

#: Lower-cased symbols safe to treat as query metadata.
QUERY_TOKENS: frozenset[str] = frozenset(
    symbol.lower() for symbols in CATEGORIES.values() for symbol in symbols)


@dataclass(frozen=True)
class Trade:
    slug: str
    title: str
    category: str
    codes: tuple[str, ...]
    symbols: tuple[str, ...]
    aliases: tuple[str, ...]

    @property
    def query_str(self) -> str:
        """Simple tsquery string for this trade (e.g. 'technik & informatyk')."""
        tokens = normalize.search_text(self.title).split()
        return " & ".join(tokens)


#: Canonical Polish technical trades (zawody) and their associated qualifications.
TRADES: tuple[Trade, ...] = (
    Trade(
        slug="technik-informatyk",
        title="Technik informatyk",
        category="Elektryczno-Elektroniczny",
        codes=("inf02", "inf03", "ee08", "ee09", "e12", "e13", "e14"),
        symbols=("INF", "EE", "E"),
        aliases=("technik informatyk", "informatyk"),
    ),
    Trade(
        slug="technik-programista",
        title="Technik programista",
        category="Elektryczno-Elektroniczny",
        codes=("inf03", "inf04"),
        symbols=("INF",),
        aliases=("technik programista", "programista"),
    ),
    Trade(
        slug="technik-teleinformatyk",
        title="Technik teleinformatyk",
        category="Elektryczno-Elektroniczny",
        codes=("inf07", "inf08", "ee10", "ee11", "e15", "e16"),
        symbols=("INF", "EE", "E"),
        aliases=("technik teleinformatyk", "teleinformatyk"),
    ),
    Trade(
        slug="technik-mechatronik",
        title="Technik mechatronik",
        category="Mechaniczny i Górniczo-Hutniczy",
        codes=("elm03", "elm06", "ee02", "ee21", "e03", "e18", "e19"),
        symbols=("ELM", "EE", "E"),
        aliases=("technik mechatronik", "mechatronik"),
    ),
    Trade(
        slug="technik-elektronik",
        title="Technik elektronik",
        category="Elektryczno-Elektroniczny",
        codes=("elm02", "elm05", "ee03", "ee22", "e06", "e20"),
        symbols=("ELM", "EE", "E"),
        aliases=("technik elektronik", "elektronik"),
    ),
    Trade(
        slug="technik-elektryk",
        title="Technik elektryk",
        category="Elektryczno-Elektroniczny",
        codes=("ele02", "ele05", "ee05", "ee26", "e07", "e08", "e24"),
        symbols=("ELE", "EE", "E"),
        aliases=("technik elektryk", "elektryk"),
    ),
    Trade(
        slug="technik-automatyk",
        title="Technik automatyk",
        category="Elektryczno-Elektroniczny",
        codes=("elm01", "elm04"),
        symbols=("ELM",),
        aliases=("technik automatyk", "automatyk"),
    ),
    Trade(
        slug="technik-logistyk",
        title="Technik logistyk",
        category="Administracyjno-Usługowy",
        codes=("spl01", "spl04", "au22", "au32", "a30", "a31", "a32"),
        symbols=("SPL", "AU", "A"),
        aliases=("technik logistyk", "logistyk"),
    ),
    Trade(
        slug="technik-spedytor",
        title="Technik spedytor",
        category="Administracyjno-Usługowy",
        codes=("spl05", "au31", "a28"),
        symbols=("SPL", "AU", "A"),
        aliases=("technik spedytor", "spedytor"),
    ),
    Trade(
        slug="technik-ekonomista",
        title="Technik ekonomista",
        category="Administracyjno-Usługowy",
        codes=("eka04", "eka05", "au35", "au36", "a35", "a36"),
        symbols=("EKA", "AU", "A"),
        aliases=("technik ekonomista", "ekonomista"),
    ),
    Trade(
        slug="technik-rachunkowosci",
        title="Technik rachunkowości",
        category="Administracyjno-Usługowy",
        codes=("eka05", "eka07", "au36", "au65", "a36", "a65"),
        symbols=("EKA", "AU", "A"),
        aliases=("technik rachunkowosci", "rachunkowosc", "rachunkowosci"),
    ),
    Trade(
        slug="technik-pojazdow-samochodowych",
        title="Technik pojazdów samochodowych",
        category="Mechaniczny i Górniczo-Hutniczy",
        codes=("mot05", "mot06", "mg12", "mg18", "mg43", "m12", "m18", "m42"),
        symbols=("MOT", "MG", "M"),
        aliases=("technik pojazdow samochodowych", "technik samochodowy", "mechanik samochodowy"),
    ),
    Trade(
        slug="technik-mechanik",
        title="Technik mechanik",
        category="Mechaniczny i Górniczo-Hutniczy",
        codes=("mec03", "mec05", "mec08", "mec09", "mg17", "mg19", "mg20", "m17", "m19", "m44"),
        symbols=("MEC", "MG", "M"),
        aliases=("technik mechanik", "mechanik"),
    ),
    Trade(
        slug="technik-budownictwa",
        title="Technik budownictwa",
        category="Budowlany",
        codes=("bud12", "bud14", "bd14", "bd30", "b18", "b33"),
        symbols=("BUD", "BD", "B"),
        aliases=("technik budownictwa", "budownictwo"),
    ),
    Trade(
        slug="technik-geodeta",
        title="Technik geodeta",
        category="Budowlany",
        codes=("bud18", "bud19", "bd31", "bd32", "b34", "b36"),
        symbols=("BUD", "BD", "B"),
        aliases=("technik geodeta", "geodeta"),
    ),
    Trade(
        slug="technik-grafiki-i-poligrafii-cyfrowej",
        title="Technik grafiki i poligrafii cyfrowej",
        category="Administracyjno-Usługowy",
        codes=("pgf04", "pgf05", "au54", "au55", "a54", "a55"),
        symbols=("PGF", "AU", "A"),
        aliases=("technik grafiki i poligrafii cyfrowej", "technik grafik"),
    ),
    Trade(
        slug="technik-hotelarstwa",
        title="Technik hotelarstwa",
        category="Turystyczno-Gastronomiczny",
        codes=("hgt03", "hgt06", "tg12", "tg13", "t11", "t12"),
        symbols=("HGT", "TG", "T"),
        aliases=("technik hotelarstwa", "hotelarstwo"),
    ),
    Trade(
        slug="technik-zywienia-i-uslug-gastronomicznych",
        title="Technik żywienia i usług gastronomicznych",
        category="Turystyczno-Gastronomiczny",
        codes=("hgt02", "hgt12", "tg07", "tg16", "t06", "t15"),
        symbols=("HGT", "TG", "T"),
        aliases=("technik zywienia i uslug gastronomicznych", "technik zywienia",
                 "technik gastronomii", "gastronomia"),
    ),
    Trade(
        slug="technik-weterynarii",
        title="Technik weterynarii",
        category="Rolniczo-Leśny",
        codes=("rol11", "rol12", "rl10", "rl11", "r09", "r10"),
        symbols=("ROL", "RL", "R"),
        aliases=("technik weterynarii", "weterynaria"),
    ),
    Trade(
        slug="technik-rolnik",
        title="Technik rolnik",
        category="Rolniczo-Leśny",
        codes=("rol04", "rol10", "rl03", "rl16", "r03", "r16"),
        symbols=("ROL", "RL", "R"),
        aliases=("technik rolnik", "rolnik", "rolnictwo"),
    ),
    Trade(
        slug="technik-lesnik",
        title="Technik leśnik",
        category="Rolniczo-Leśny",
        codes=("les01", "les02", "rl13", "rl14", "r13", "r14"),
        symbols=("LES", "RL", "R"),
        aliases=("technik lesnik", "lesnik"),
    ),
    Trade(
        slug="technik-uslug-fryzjerskich",
        title="Technik usług fryzjerskich",
        category="Administracyjno-Usługowy",
        codes=("frk01", "frk03", "au21", "au26", "a19", "a23", "a01"),
        symbols=("FRK", "AU", "A"),
        aliases=("technik uslug fryzjerskich", "technik fryzjer", "fryzjer", "fryzjerstwo"),
    ),
    Trade(
        slug="technik-uslug-kosmetycznych",
        title="Technik usług kosmetycznych",
        category="Administracyjno-Usługowy",
        codes=("frk04", "au61", "au62", "a61", "a62"),
        symbols=("FRK", "AU", "A"),
        aliases=("technik uslug kosmetycznych", "technik kosmetyk", "kosmetyczka"),
    ),
    Trade(
        slug="technik-farmaceutyczny",
        title="Technik farmaceutyczny",
        category="Medyczno-Społeczny",
        codes=("med07", "ms17", "z19"),
        symbols=("MED", "MS", "Z"),
        aliases=("technik farmaceutyczny", "farmaceutyczny"),
    ),
    Trade(
        slug="technik-masazysta",
        title="Technik masażysta",
        category="Medyczno-Społeczny",
        codes=("med10", "ms01", "z01"),
        symbols=("MED", "MS", "Z"),
        aliases=("technik masazysta", "masazysta"),
    ),
    Trade(
        slug="technik-optyk",
        title="Technik optyk",
        category="Mechaniczny i Górniczo-Hutniczy",
        codes=("mep02", "mg30", "m30"),
        symbols=("MEP", "MG", "M"),
        aliases=("technik optyk", "optyk"),
    ),
)

CODE_TO_TRADES: dict[str, list[Trade]] = {}
SYMBOL_TO_TRADES: dict[str, list[Trade]] = {}
for _trade in TRADES:
    for _code in _trade.codes:
        CODE_TO_TRADES.setdefault(_code.lower(), []).append(_trade)
    for _sym in _trade.symbols:
        SYMBOL_TO_TRADES.setdefault(_sym.upper(), []).append(_trade)


def trades_for_code(code: str) -> list[Trade]:
    """Trades that train for the given qualification code (e.g. 'inf03')."""
    return CODE_TO_TRADES.get(code.lower(), [])


def trades_for_symbol(symbol: str) -> list[Trade]:
    """Trades that use the given qualification symbol (e.g. 'INF', 'EE')."""
    return SYMBOL_TO_TRADES.get(symbol.upper(), [])


def trade_tokens() -> list[str]:
    """Folded tokens for every trade/profession title and alias."""
    toks: list[str] = []
    for trade in TRADES:
        toks.extend(normalize.search_text(trade.title).split())
        for alias in trade.aliases:
            toks.extend(normalize.search_text(alias).split())
    # Exclude single-letter conjunctions ('i', 'w', 'o') so they don't pollute metadata tokens
    return [t for t in dict.fromkeys(toks) if len(t) > 1]


_TECHNIK_FORMS = frozenset({
    "technik", "technika", "technikiem", "techniku", "technicy", "technikow",
})

_TRADE_STEMS: dict[str, str] = {
    "informatyk": "technik-informatyk",
    "programist": "technik-programista",
    "teleinformatyk": "technik-teleinformatyk",
    "mechatronik": "technik-mechatronik",
    "elektronik": "technik-elektronik",
    "elektryk": "technik-elektryk",
    "automatyk": "technik-automatyk",
    "logistyk": "technik-logistyk",
    "spedytor": "technik-spedytor",
    "spedycj": "technik-spedytor",
    "ekonomist": "technik-ekonomista",
    "ekonomi": "technik-ekonomista",
    "rachunkow": "technik-rachunkowosci",
    "samochod": "technik-pojazdow-samochodowych",
    "pojazdow": "technik-pojazdow-samochodowych",
    "mechanik": "technik-mechanik",
    "budownictw": "technik-budownictwa",
    "budowlan": "technik-budownictwa",
    "geodet": "technik-geodeta",
    "geodezj": "technik-geodeta",
    "grafik": "technik-grafiki-i-poligrafii-cyfrowej",
    "poligrafi": "technik-grafiki-i-poligrafii-cyfrowej",
    "hotelarstw": "technik-hotelarstwa",
    "hotel": "technik-hotelarstwa",
    "gastronom": "technik-zywienia-i-uslug-gastronomicznych",
    "zywien": "technik-zywienia-i-uslug-gastronomicznych",
    "weterynar": "technik-weterynarii",
    "rolnik": "technik-rolnik",
    "rolnictw": "technik-rolnik",
    "lesnik": "technik-lesnik",
    "lesnictw": "technik-lesnik",
    "fryzjer": "technik-uslug-fryzjerskich",
    "kosmetycz": "technik-uslug-kosmetycznych",
    "farmaceut": "technik-farmaceutyczny",
    "farmacj": "technik-farmaceutyczny",
    "masazyst": "technik-masazysta",
    "optyk": "technik-optyk",
}

_SLUG_TO_TRADE: dict[str, Trade] = {t.slug: t for t in TRADES}

_UNAMBIGUOUS_STEMS: frozenset[str] = frozenset({
    "mechatronik", "teleinformatyk", "spedytor", "spedycj", "logistyk",
    "programist",
})

_VOCATIONAL_CONTEXT_TOKENS: frozenset[str] = frozenset({
    "arkusz", "arkusza", "arkusze", "arkuszy", "arkuszem",
    "zawodowy", "zawodowa", "zawodowe", "zawodowego", "zawodowej",
    "zawodowym", "zawodowych", "zawodowymi",
    "kwalifikacja", "kwalifikacji", "kwalifikacje",
})


def find_trade(tokens: list[str]) -> tuple[Trade | None, list[str]]:
    """Detect a vocational trade/profession from query tokens.

    Returns ``(matched_trade, matched_trade_tokens)``.
    """
    technik_tok = next((t for t in tokens if t in _TECHNIK_FORMS), None)
    has_voc_context = (
        bool(technik_tok)
        or bool(set(tokens) & _VOCATIONAL_CONTEXT_TOKENS)
        or any(
            t.startswith(("praktyczn", "pisemn", "ustn", "teoretyczn"))
            and not t.endswith("ie")
            for t in tokens
        )
    )

    for i, token in enumerate(tokens):
        if token in _TECHNIK_FORMS:
            continue
        for stem, slug in _TRADE_STEMS.items():
            if token.startswith(stem):
                # When "technik" is present, any matching trade stem is accepted.
                if technik_tok:
                    matched = [technik_tok, token]
                    # Also include adjacent qualifier like "samochodowych"
                    # in "pojazdow samochodowych"
                    if i + 1 < len(tokens) and tokens[i + 1].startswith("samochod"):
                        matched.append(tokens[i + 1])
                    return _SLUG_TO_TRADE[slug], matched
                # Unambiguous vocational trade words match even without "technik".
                if stem in _UNAMBIGUOUS_STEMS:
                    return _SLUG_TO_TRADE[slug], [token]
                # Ambiguous words (informatyk, mechanik, elektryk...) require vocational context.
                if has_voc_context:
                    return _SLUG_TO_TRADE[slug], [token]

    return None, []


def symbols_in(text: str | None) -> set[str]:
    """Upper-case qualification symbols (``EE``, ``ELM``) found in the text."""
    return {m.group(1) for m in _SYMBOL_RE.finditer(text or "")
            if m.group(1) in KNOWN}


def codes_in(text: str | None) -> set[tuple[str, str]]:
    """Full ``(symbol, digits)`` codes found in the text. The digits are
    zero-padded to two places as they are printed (``EE.8`` -> ``08``)."""
    codes: set[tuple[str, str]] = set()
    for m in _CODE_RE.finditer(text or ""):
        symbol, digits = m.group(1), m.group(2)
        if symbol in KNOWN:
            codes.add((symbol, digits.zfill(2)))
    return codes


def category_tokens() -> list[str]:
    """Folded tokens for every trade-group name (for ``meta_norm``)."""
    tokens: list[str] = []
    for category in CATEGORIES:
        tokens.extend(normalize.search_text(category).split())
    # Exclude single-letter conjunctions ('i', 'w', 'o')
    return [t for t in dict.fromkeys(tokens) if len(t) > 1]
