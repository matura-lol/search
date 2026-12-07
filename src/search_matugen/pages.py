"""Server-rendered question and paper pages.

The interactive app is a vanilla-JS SPA: the raw ``/`` HTML carries no question
text, so non-JS crawlers (Anthropic's, OpenAI's) and AI retrieval see nothing.
These routes render the full content as static HTML at stable path URLs — the
indexable/quotable surface — reusing the SPA's own CSS classes so the design is
identical. JSON-LD is embedded so search engines can parse the exam metadata.
"""

from __future__ import annotations

import html
import json
import random
import re
import time
from typing import Any
from urllib.parse import quote, urlencode

from search_matugen import ai_format, config, markdown, normalize, source_policy, vocational

#: Vocational papers are indexed under their qualification code as the subject
#: (``ee08``, ``au31``, ``m11`` …); everything else is a normal school subject.
_VOCATION_RE = re.compile(r"^([a-z]{1,4})(\d{1,3})$")

SITE_NAME = "matura.lol"

_THEME_JS = "/theme.js?v=5"
_STYLE_CSS = "/style.css?v=177"
_LEARN_CSS = "/learn.css?v=82"
_BROWSE_JS = "/browse.js?v=5"
_TOPBAR_JS = "/topbar.js?v=5"
_LEARN_JS = "/learn.js?v=38"
_APPTAB_JS = "/apptab.js?v=16"

_FAVICON_COLORS = ("#de5833", "#2f6fd0", "#2e8b57", "#8e44ad", "#d68910", "#0e7490")
_FAVICON_DESCENDERS = {"J", "Q"}

_FOOTER_LINKS = (
    ("/browse", "Przeglądaj arkusze", None),
    ("/statystyka", "Statystyka", None),
    ("/about", "O projekcie", None),
    ('https://discord.gg/UBMVWXDJwU', "Wsparcie na Discordzie", "_blank"),
    ("/privacy", "Polityka prywatności", None),
    ("/terms", "Regulamin", None),
    ("/docs", "Dokumentacja", None),
)

#: AEO/FAQ copy reused by the home page and its FAQPage structured data.
HOME_FAQ = (
    ("Czym jest matura.lol?",
     "Bezpłatna wyszukiwarka zadań szkolnych i egzaminacyjnych: matury, "
     "egzaminu ósmoklasisty, zbiorów zadań oraz arkuszy próbnych. Wpisujesz "
     "słowa z zadania albo filtrujesz po przedmiocie, roku, poziomie i dziale."),
    ("Skąd pochodzą zadania?",
     "Z oficjalnych arkuszy CKE i OKE. Tekst czytamy z warstwy tekstowej PDF, "
     "a gdy jej brak — z OCR. Link do oryginalnego arkusza jest na stronie "
     "każdego zadania."),
    ("Czy klucze i rozwiązania są oficjalne?",
     "Klucze oznaczone jako CKE są oficjalne. Odpowiedzi z innych serwisów są "
     "opisane jako nieoficjalne, a rozwiązania AI mają plakietkę „AI” i mogą "
     "zawierać błędy."),
    ("Czy korzystanie jest bezpłatne?",
     "Tak. Serwis nie wymaga konta, nie wyświetla reklam i nie ustawia "
     "ciasteczek śledzących."),
    ("Jak szybko znaleźć zadanie?",
     "Wpisz charakterystyczne słowa z treści, np. „logarytm” albo "
     "„fotosynteza”, i zawęź wyniki filtrami: przedmiot, rok, poziom, typ "
     "arkusza i dział."),
)


def _faq_ld() -> dict[str, Any]:
    return {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {"@type": "Question", "name": q,
             "acceptedAnswer": {"@type": "Answer", "text": a}}
            for q, a in HOME_FAQ
        ],
    }


def _breadcrumb_list_ld(items: list[tuple[str, str]]) -> dict[str, Any]:
    return {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": i + 1, "name": name,
             "item": f"{config.SITE_URL}{href}"}
            for i, (name, href) in enumerate(items)
        ],
    }

#: ``ocr`` is the official CKE key extracted from the source PDF. Everything
#: else is curated or model-generated and must not be presented as the
#: official answer.
_OFFICIAL_SOURCE = "ocr"
_SOURCE_NOTE = {
    "ai": "Rozwiązanie wygenerowane przez AI — może zawierać błędy, brak "
          "oficjalnego klucza CKE.",
    "site": "Odpowiedź ze zbioru zadań — źródło nieoficjalne.",
    "matugen": "Odpowiedź z opracowania — źródło nieoficjalne.",
}

#: Human labels for the solution switcher. The ``site`` SVG solution is the
#: default shown; the rest are ordered below it.
_SOLUTION_LABELS = {
    "site": "zbiór zadań",
    "ai": "AI",
    "matugen": "opracowanie",
    "ocr": "klucz CKE",
}


def _link_option(source: str, url: str) -> dict[str, Any]:
    """A hidden source's page, offered as a link tab instead of its content."""
    label = source_policy.LINK_LABELS.get(source, source or "źródło")
    return {"source": source, "label": label, "kind": "link", "url": url}


def _solution_text(source: str, text: Any, rec: dict[str, Any]) -> str:
    """A stored solution as Markdown; our AI solver's plain text is tidied first."""
    if source == "ai":
        return ai_format.tidy(str(text or ""), rec.get("subject"))
    return str(text or "")


def solution_options(rec: dict[str, Any]) -> list[dict[str, Any]]:
    """Every available solution as switchable options, best/default first.

    The ``site`` SVG solution is preferred as the default; a text solution
    follows. Structured as a list so more sources can be added without
    touching the UI.
    """
    options: list[dict[str, Any]] = []
    image = _media_url(rec.get("solution_image"))
    if image:
        options.append({"source": "site", "label": _SOLUTION_LABELS["site"],
                        "kind": "image", "image": image})
    raw = rec.get("solutions_raw")
    entries: list[dict[str, Any]] = []
    if isinstance(raw, str) and raw:
        try:
            parsed = json.loads(raw)
            entries = parsed if isinstance(parsed, list) else []
        except ValueError:
            entries = []
    links: list[dict[str, Any]] = []
    if entries:
        for entry in entries:
            source = entry.get("source") or ""
            if entry.get("url") and not entry.get("text"):
                links.append(_link_option(source, entry["url"]))
                continue
            options.append({
                "source": source,
                "label": _SOLUTION_LABELS.get(source, source or "rozwiązanie"),
                "kind": "text",
                "html": markdown.render(_solution_text(source, entry.get("text"), rec)),
            })
    elif rec.get("solution"):
        source = rec.get("solution_source") or ""
        options.append({
            "source": source,
            "label": _SOLUTION_LABELS.get(source, source or "rozwiązanie"),
            "kind": "text",
            "html": markdown.render(_solution_text(source, rec["solution"], rec)),
        })
    # Linked, never copied: written solutions come first, so a link is the
    # default tab only when there is nothing else.
    options.extend(links)
    return options


def needs_solving(rec: dict[str, Any]) -> bool:
    """True when a visitor has no solution to read: no image, no text.

    External link tabs alone don't count — they point elsewhere, so the
    on-demand solver still fires for such questions.
    """
    return not any(option["kind"] in ("image", "text")
                   for option in solution_options(rec))


def _link_name(key: str) -> str:
    """Label for a ``rozwiazanie-<source>`` link in the agent views."""
    source = key.removeprefix("rozwiazanie-")
    site = source_policy.LINK_LABELS.get(source, source)
    return f"rozwiązanie: {site} ({site} nie jest powiązany z matura.lol)"


def _external_markdown(rec: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Markdown solution sections and "Linki" lines for other sites' solutions."""
    sections: list[str] = []
    links: list[str] = []
    for option in external_solutions(rec):
        site = option["label"]
        sections += [f"## Rozwiązanie — {site}", "",
                     f"[Zobacz rozwiązanie na {site}]({option['url']}) — {site} nie jest "
                     "powiązany z matura.lol.", ""]
        links.append(f"- [{_link_name('rozwiazanie-' + option['source'])}]"
                     f"({option['url']})")
    return sections, links


def external_solutions(rec: dict[str, Any]) -> list[dict[str, Any]]:
    """Solution pages on other sites (linked, never copied), in tab order."""
    return [o for o in solution_options(rec) if o["kind"] == "link"]


def question_path(question_id: str) -> str:
    return "/question/" + quote(question_id, safe="/-._~")


def paper_path(paper_id: str) -> str:
    return "/paper/" + quote(paper_id, safe="-._~")


def _esc(value: Any) -> str:
    return html.escape(str(value)) if value is not None else ""


def _media_url(value: str | None) -> str | None:
    if not value:
        return None
    if value.startswith(("http://", "https://", "/")):
        return value
    return "/" + value


def _favicon(label: str) -> str:
    key = label or "?"
    digest = 0
    for char in key:
        digest = (digest * 31 + ord(char)) % 9973
    color = _FAVICON_COLORS[digest % len(_FAVICON_COLORS)]
    letter = key[0].upper() if key else "?"
    cls = "favicon descender" if letter in _FAVICON_DESCENDERS else "favicon"
    return (f'<span class="{cls}" style="background:{color}" aria-hidden="true">'
            f"{_esc(letter)}</span>")


def _breadcrumb_items(rec: dict[str, Any]) -> list[tuple[str, str]]:
    """(name, href) crumbs; hrefs are browse queries the SPA handles."""
    items = [("matura.lol", "/")]
    if rec.get("subject"):
        items.append((rec.get("subject_label") or rec["subject"],
                      f'/?subject={quote(str(rec["subject"]), safe="")}'))
    if rec.get("category"):
        items.append((rec.get("category_label") or rec["category"],
                      f'/?category={quote(str(rec["category"]), safe="")}'))
    if rec.get("year"):
        items.append((str(rec["year"]), f'/?year={rec["year"]}'))
    return items


def _breadcrumb(rec: dict[str, Any]) -> str:
    return " / ".join(f'<a href="{href}">{_esc(name)}</a>'
                      for name, href in _breadcrumb_items(rec))


def _breadcrumb_ld(rec: dict[str, Any]) -> dict[str, Any]:
    return {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": i + 1, "name": name,
             "item": f"{config.SITE_URL}{href}"}
            for i, (name, href) in enumerate(_breadcrumb_items(rec))
        ],
    }


def _effective_answer(rec: dict[str, Any]) -> tuple[str | None, str | None]:
    """The answer used for authority: official key text first, then the letter.

    Authority follows the *field's* own provenance, so a weaker source that
    only filled a short letter cannot demote an official OCR rubric.
    """
    if rec.get("answer_text"):
        return rec["answer_text"], rec.get("answer_text_source") or rec.get("source")
    if rec.get("answer"):
        return str(rec["answer"]), rec.get("answer_source") or rec.get("source")
    return None, None


def _answer_ld(rec: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """Structured-data answer node; only the official CKE key is authoritative."""
    value, source = _effective_answer(rec)
    if not value:
        return None
    if source == _OFFICIAL_SOURCE:
        return "acceptedAnswer", {"@type": "Answer", "text": value}
    note = _SOURCE_NOTE.get(source or "", "Odpowiedź nieoficjalna.")
    return "suggestedAnswer", {"@type": "Answer", "text": f"{note} {value}"}


def _og_image(value: str | None) -> str:
    if value and value.startswith(("http://", "https://")):
        return value
    if value:
        return f"{config.SITE_URL}{value}"
    return f"{config.SITE_URL}/og.png"


def _search_form() -> str:
    return (
        '<form class="searchbox compact" action="/" method="get" role="search">'
        '<input type="search" name="q" autocomplete="off" aria-label="Szukaj zadań" '
        'placeholder="Szukaj zadania…" />'
        '<button type="submit" class="searchbtn" aria-label="Szukaj">'
        '<svg viewBox="0 0 24 24" aria-hidden="true">'
        '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.2-3.2"/></svg>'
        "</button></form>"
    )


def _ai_badge(rec: dict[str, Any]) -> str:
    if rec.get("source") != "ai":
        return ""
    return ('<span class="badge ai" title="Rozwiązanie wygenerowane przez AI, może '
            'zawierać błędy — brak oficjalnego klucza CKE dla tego zadania">AI</span>')


def _source_notice(rec: dict[str, Any]) -> str:
    """Disclose a non-official answer source (AI, site, matugen)."""
    _, source = _effective_answer(rec)
    if not source or source == _OFFICIAL_SOURCE:
        return ""
    note = _SOURCE_NOTE.get(source, "Źródło nieoficjalne.")
    cls = "ai-notice" if source == "ai" else "source-notice"
    return f'<p class="{cls}">{_esc(note)}</p>'


def _answer_label(rec: dict[str, Any]) -> str:
    _, source = _effective_answer(rec)
    if source == _OFFICIAL_SOURCE:
        return "klucz odpowiedzi"
    if source == "ai":
        return "odpowiedź (wygenerowane przez AI)"
    return "odpowiedź (źródło nieoficjalne)"


def _head(*, title: str, description: str, canonical: str,
          json_ld: list[dict[str, Any]], image: str | None = None,
          json_alt: str | None = None, og_type: str = "article") -> str:
    tags = [
        '<meta charset="utf-8" />',
        '<meta name="viewport" content="width=device-width, initial-scale=1, '
        'viewport-fit=cover" />',
        f"<title>{_esc(title)}</title>",
        f'<meta name="description" content="{_esc(description)}" />',
        '<meta name="robots" content="index,follow,max-image-preview:large,'
        'max-snippet:-1">',
        '<meta name="theme-color" media="(prefers-color-scheme: light)" '
        'content="#ffffff">',
        '<meta name="theme-color" media="(prefers-color-scheme: dark)" '
        'content="#14161a">',
        f'<link rel="canonical" href="{_esc(canonical)}">',
        f'<meta property="og:type" content="{_esc(og_type)}">',
        f'<meta property="og:title" content="{_esc(title)}">',
        f'<meta property="og:description" content="{_esc(description)}">',
        f'<meta property="og:url" content="{_esc(canonical)}">',
        f'<meta property="og:site_name" content="{SITE_NAME}">',
        '<meta property="og:locale" content="pl_PL">',
        f'<meta name="twitter:card" content="'
        f'{"summary_large_image" if image else "summary"}">',
        f'<meta property="og:image" content="{_esc(_og_image(image))}">',
        '<meta property="og:image:alt" content="matura.lol — zadanie egzaminacyjne">',
        f'<meta name="twitter:image" content="{_esc(_og_image(image))}">',
        '<meta name="twitter:image:alt" content="matura.lol — zadanie egzaminacyjne">',
        '<link rel="icon" href="/favicon.svg" type="image/svg+xml" />',
        f'<script src="{_THEME_JS}"></script>',
        f'<link rel="stylesheet" href="{_STYLE_CSS}" />',
        f'<link rel="stylesheet" href="{_LEARN_CSS}" />',
    ]
    if json_alt:
        tags.append(f'<link rel="alternate" type="application/json" '
                    f'href="{_esc(json_alt)}">')
    for block in json_ld:
        # Escape HTML-significant chars so a question containing "</script>"
        # cannot break out of the JSON-LD block (the escapes stay valid JSON).
        payload = (json.dumps(block, ensure_ascii=False, separators=(",", ":"))
                   .replace("<", "\\u003c").replace(">", "\\u003e")
                   .replace("&", "\\u0026"))
        tags.append(f'<script type="application/ld+json">{payload}</script>')
    return "\n  ".join(tags)


#: Legal disclaimer shown at the bottom of every page.
_FOOTER_DISCLAIMER = ("matura.lol · źródła: arkusze CKE i OKE (2002-2026). "
                      "Treści edukacyjne. Serwis nieoficjalny, niepowiązany z CKE ani OKE.")


def _footer() -> str:
    links = []
    for href, label, target in _FOOTER_LINKS:
        extra = ' target="_blank" rel="noopener"' if target else ""
        links.append(f'<a href="{href}"{extra}>{_esc(label)}</a>')
    return ('<footer class="footer">'
            f'<span>{_esc(_FOOTER_DISCLAIMER)}</span>'
            '<nav class="footer-links">' + "".join(links) + "</nav></footer>")


#: Mobile app tab bar — mirrors index.html and web/apptab.js (BAR_MARKUP).
#: Przeglądaj/Statystyka have their own tabs, so they stay out of the sheet.
_APP_TAB_BAR_MENU = (
    ('<a role="menuitem" href="/docs">Dokumentacja</a>'),
    ('<a role="menuitem" href="/about">O projekcie</a>'),
    ('<a role="menuitem" href="/privacy">Polityka prywatności</a>'),
    ('<a role="menuitem" href="/terms">Regulamin</a>'),
    ('<a role="menuitem" href="https://discord.gg/UBMVWXDJwU" target="_blank" '
     'rel="noopener">Wsparcie na Discordzie</a>'),
)


def _app_tab_bar() -> str:
    """Fixed bottom navigation on phones; hidden on desktop (CSS). Kept in
    sync with the SPA's index.html and the injected web/apptab.js bar.
    """
    return "\n".join([
        '  <nav class="apptabbar" id="apptabbar" aria-label="Nawigacja">',
        '    <a class="apptab" data-tab="home" href="/" aria-label="Szukaj" '
        'title="Szukaj">',
        '      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">'
        '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.3-3.3"/></svg>',
        "      <span>Szukaj</span>",
        "    </a>",
        '    <a class="apptab" data-tab="browse" href="/browse" '
        'aria-label="Przeglądaj arkusze" title="Przeglądaj">',
        '      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="1.9" stroke-linecap="round"><rect x="4" y="4" width="7" '
        'height="7" rx="2"/><rect x="13" y="4" width="7" height="7" rx="2"/>'
        '<rect x="4" y="13" width="7" height="7" rx="2"/><rect x="13" y="13" '
        'width="7" height="7" rx="2"/></svg>',
        "      <span>Przeglądaj</span>",
        "    </a>",
        '    <button class="apptab" data-tab="learn" type="button" '
        'aria-label="Tryb nauki" title="Tryb nauki">',
        '      <svg viewBox="0 0 24 24" fill="currentColor">'
        '<path d="M13.5.67s.74 2.65.74 4.8c0 2.06-1.35 3.73-3.41 3.73-2.07 0'
        '-3.63-1.67-3.63-3.73l.03-.36C5.21 7.51 4 10.62 4 14c0 4.42 3.58 8 8 8'
        's8-3.58 8-8C20 8.61 17.41 3.8 13.5.67zM11.71 19c-1.78 0-3.22-1.4'
        '-3.22-3.14 0-1.62 1.05-2.76 2.81-3.12 1.77-.36 3.6-1.21 4.62-2.58'
        '.39 1.29.59 2.65.59 4.04 0 2.65-2.15 4.8-4.8 4.8z"/></svg>',
        "      <span>Nauka</span>",
        "    </button>",
        '    <a class="apptab" data-tab="stats" href="/statystyka" '
        'aria-label="Statystyka" title="Statystyka">',
        '      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="1.9" stroke-linecap="round">'
        '<path d="M4 20V11M10 20V4M16 20v-6M21 20H3"/></svg>',
        "      <span>Statystyka</span>",
        "    </a>",
        '    <button class="apptab" data-tab="menu" type="button" '
        'aria-expanded="false" aria-haspopup="menu" aria-label="Więcej" '
        'title="Więcej">',
        '      <svg viewBox="0 0 24 24" fill="currentColor">'
        '<circle cx="12" cy="5" r="1.8"/><circle cx="12" cy="12" r="1.8"/>'
        '<circle cx="12" cy="19" r="1.8"/></svg>',
        "      <span>Więcej</span>",
        "    </button>",
        '    <div class="apptab-menu" id="apptab-menu" role="menu" hidden>',
        *("      " + item for item in _APP_TAB_BAR_MENU),
        "    </div>",
        "  </nav>",
    ])


def _shell(*, title: str, description: str, canonical: str,
           json_ld: list[dict[str, Any]], content: str,
           image: str | None = None, json_alt: str | None = None,
           og_type: str = "article") -> str:
    return "\n".join([
        "<!doctype html>",
        '<html lang="pl">',
        "<head>",
        "  " + _head(title=title, description=description, canonical=canonical,
                      json_ld=json_ld, image=image, json_alt=json_alt,
                      og_type=og_type),
        "</head>",
        "<body>",
        '  <a class="visually-hidden skip-link" href="#main">Przejdź do treści</a>',
        "  " + _topbar(),
        '  <main id="main" tabindex="-1">',
        content,
        "  </main>",
        "  " + _footer(),
        f'  <script src="{_TOPBAR_JS}" defer></script>',
        f'  <script src="{_LEARN_JS}" defer></script>',
        "  " + _app_tab_bar(),
        f'  <script src="{_APPTAB_JS}" defer></script>',
        "</body>",
        "</html>",
    ])


def _topbar() -> str:
    """The same topbar the SPA search page uses (logo + search + right chrome),
    copied from ``index.html`` so the rendered pages look and behave identically.
    """
    return '\n'.join([
        '  <header id="topbar" class="topbar">',
        '    <a class="logo-mark" id="home-link" href="/" aria-label="matura.lol — strona główna">'
        '<svg viewBox="0 0 64 64" role="img" aria-hidden="true">'
        '<rect x="4" y="4" width="56" height="56" rx="15" fill="#3b82f6"/>'
        '<circle cx="28" cy="28" r="12" fill="none" stroke="#fff" stroke-width="5"/>'
        '<path d="M37 37 L49 49" stroke="#fff" stroke-width="6" stroke-linecap="round"/>'
        '</svg></a>',
        "    " + _search_form(),
        '    <div class="topbar-right">',
        '      <div class="learn-cue topbar-cue" id="topbar-learn">',
        '        <button type="button" class="learn-cue-main" id="topbar-learn-main" '
        'aria-label="Tryb nauki — otwórz" title="Tryb nauki — otwórz">',
        '          <span class="learn-cue-fire" aria-hidden="true">',
        '            <svg class="learn-cue-flame" viewBox="0 0 40 48">',
        '              <path class="f-outer" d="M20 3 C21 10 24 13 26 10 C28 15 34 17 35 25 '
        'C36 35 29 46 20 46 C11 46 4 36 5 26 C6 18 12 15 13 8 C16 12 19 9 20 3 Z"/>',
        '              <path class="f-mid" d="M20 13 C21 18 25 19 26.5 17 C28 21 32 24 31.5 30 '
        'C31 37 26 43 20 43 C14 43 9 36 9.5 30 C10 24 14 21 14.5 15 C16.5 18 19 17 20 13 Z"/>',
        '              <path class="f-inner" d="M20 22 C21 26 24 27 25 25.5 C25.8 28.5 28 31 '
        '27.4 34.5 C26.8 38.5 23.5 41.5 20 41.5 C16.5 41.5 13.2 38.5 12.6 34.5 C12 31 14.2 '
        '28.5 15 25.5 C16 27 19 26 20 22 Z"/>',
        '              <path class="f-core" d="M20 30 C20.6 32 22.5 33 22.4 35.2 C22.3 37.6 '
        '21.2 39.2 20 39.2 C18.8 39.2 17.7 37.6 17.6 35.2 C17.5 33 19.4 32 20 30 Z"/>',
        "            </svg>",
        "          </span>",
        '          <span class="learn-cue-label">'
        '<span class="learn-cue-text">Tryb nauki</span></span>',
        "        </button>",
        '        <button type="button" class="learn-cue-x" id="topbar-learn-close" '
        'aria-label="Nie chcę trybu nauki" title="Nie chcę trybu nauki">',
        '          <svg viewBox="0 0 12 12" aria-hidden="true">'
        '<path d="M2.5 2.5 L9.5 9.5 M9.5 2.5 L2.5 9.5" stroke="currentColor" '
        'stroke-width="1.6" stroke-linecap="round"/></svg>',
        "        </button>",
        "      </div>",
        '      <a class="discord-link" href="https://discord.gg/UBMVWXDJwU" '
        'target="_blank" rel="noopener" aria-label="Wsparcie na Discordzie" '
        'title="Wsparcie na Discordzie">',
        '        <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">'
        '<path fill="currentColor" d="'
        'M20.317 4.3698a19.7913 19.7913 0 0 0-4.8851-1.5152.0741.0741 0 0 '
        '0-.0785.0371c-.211.3753-.4447.8648-.6083 1.2495-1.8447-.2762-3.68-.2762-5.4868 '
        '0-.1636-.3933-.4058-.8742-.6177-1.2495a.077.077 0 0 0-.0785-.037 19.7363 19.7363 0 0 '
        '0-4.8852 1.515.0699.0699 0 0 0-.0321.0277C.5334 9.0458-.319 13.5799.0992 '
        '18.0578a.0824.0824 0 0 0 .0312.0561c2.0528 1.5076 4.0413 2.4228 5.9929 3.0294a.0777.0777 '
        '0 0 0 .0842-.0276c.4616-.6304.8731-1.2952 1.226-1.9942a.076.076 0 0 '
        '0-.0416-.1057c-.6528-.2476-1.2743-.5495-1.8722-.8923a.077.077 0 0 '
        '1-.0076-.1277c.1258-.0943.2517-.1923.3718-.2914a.0743.0743 0 0 1 .0776-.0105c3.9278 '
        '1.7933 8.18 1.7933 12.0614 0a.0739.0739 0 0 1 '
        '.0785.0095c.1202.099.246.1981.3728.2924a.077.077 0 0 1-.0066.1276 12.2986 12.2986 0 0 '
        '1-1.873.8914.0766.0766 0 0 0-.0407.1067c.3604.698.7719 1.3628 1.225 1.9932a.076.076 0 0 0 '
        '.0842.0286c1.961-.6067 3.9495-1.5219 6.0023-3.0294a.077.077 0 0 0 '
        '.0313-.0552c.5004-5.177-.8382-9.6739-3.5485-13.6604a.061.061 0 0 0-.0312-.0286zM8.02 '
        '15.3312c-1.1825 0-2.1569-1.0857-2.1569-2.419 0-1.3332.9555-2.4189 2.157-2.4189 1.2108 0 '
        '2.1757 1.0952 2.1568 2.419 0 1.3332-.9555 2.4189-2.1569 2.4189zm7.9748 0c-1.1825 '
        '0-2.1569-1.0857-2.1569-2.419 0-1.3332.9554-2.4189 2.1569-2.4189 1.2108 0 2.1757 1.0952 '
        '2.1568 2.419 0 1.3332-.946 2.4189-2.1568 2.4189Z'
        '"/></svg>',
        "      </a>",
        '      <button type="button" class="themebtn" id="theme-toggle" '
        'aria-label="Przełącz motyw" title="Przełącz motyw">',
        '        <span class="theme-bento-bg" aria-hidden="true">',
        '          <svg class="theme-stars" viewBox="0 0 34 34" fill="none">',
        '            <path class="theme-star star-1" d="M8 7 L8.8 8.7 L10.5 9.5 L8.8 10.3 '
        'L8 12 L7.2 10.3 L5.5 9.5 L7.2 8.7 Z" fill="#ffeaa7"/>',
        '            <path class="theme-star star-2" d="M25.5 7.5 L26.2 8.8 L27.5 9.5 L26.2 10.2 '
        'L25.5 11.5 L24.8 10.2 L23.5 9.5 L24.8 8.8 Z" fill="#ffffff"/>',
        '            <path class="theme-star star-3" d="M7.5 23 L8.1 24.1 L9.2 24.6 L8.1 25.1 '
        'L7.5 26.2 L6.9 25.1 L5.8 24.6 L6.9 24.1 Z" fill="#ffd166"/>',
        '            <circle class="theme-star star-dot-2" cx="13" cy="5.5" r="0.8" '
        'fill="#ffeaa7"/>',
        '          </svg>',
        '          <svg class="theme-cloud-back" viewBox="0 0 34 34" fill="none">',
        '            <path d="M 5 17 C 4 17 3 15.5 3.5 14 C 4 12.5 5.5 11.5 7 12 '
        'C 8 10 10.5 9 13 9.5 C 15.5 10 17 12 17 13.5 C 18.5 13.5 19.5 14.5 19.5 16 '
        'C 19.5 17 18.5 17 18 17 Z" fill="#b9d6f3" opacity="0.95"/>',
        '          </svg>',
        '        </span>',
        '        <span class="theme-glyph">🌙</span>',
        '        <span class="theme-front-bg" aria-hidden="true">',
        '          <svg class="theme-cloud-front" viewBox="0 0 34 34" fill="none">',
        '            <path d="M 13 26 C 11.8 26 11 24.8 11.5 23.5 C 12 22 13.5 21 15 21.5 '
        'C 16 19.5 18.5 18.5 21 19 C 23.5 19.5 25 21.2 25 22.8 C 26.5 22.8 27.5 23.8 '
        '27.5 25.2 C 27.5 26 26.5 26 26 26 Z" fill="#ffffff"/>',
        '          </svg>',
        '        </span>',
        '      </button>',
        '      <div class="menu" id="topbar-menu">',
        '        <button type="button" class="menu-btn" aria-haspopup="menu" '
        'aria-expanded="false" aria-label="Menu" title="Menu">',
        '          <svg viewBox="0 0 24 24" aria-hidden="true">'
        '<circle cx="12" cy="5" r="1.7"/><circle cx="12" cy="12" r="1.7"/>'
        '<circle cx="12" cy="19" r="1.7"/></svg>',
        "        </button>",
        '        <div class="menu-list" role="menu" hidden>',
        '          <a role="menuitem" href="/browse">Przeglądaj arkusze</a>',
        '          <a role="menuitem" href="/statystyka">Statystyka</a>',
        '          <a role="menuitem" href="/docs">Dokumentacja</a>',
        '          <a role="menuitem" href="/about">O projekcie</a>',
        '          <a role="menuitem" href="/privacy">Polityka prywatności</a>',
        '          <a role="menuitem" href="/terms">Regulamin</a>',
        '          <a role="menuitem" href="https://discord.gg/UBMVWXDJwU" '
        'target="_blank" rel="noopener">Wsparcie na Discordzie</a>',
        "        </div>",
        "      </div>",
        "    </div>",
        "  </header>",
    ])


def _question_json_ld(rec: dict[str, Any], canonical: str,
                      updated: str | None = None) -> dict[str, Any]:
    text = " ".join((rec.get("text") or "").split())
    node: dict[str, Any] = {
        "@type": "Question",
        "name": (text[:300] or rec.get("subject_label") or "Zadanie"),
    }
    if text:
        node["text"] = text[:1000]
    answer = _answer_ld(rec)
    if answer:
        key, answer_node = answer
        node[key] = answer_node
        if key == "acceptedAnswer":
            node["answerCount"] = 1
    quiz: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "Quiz",
        "name": f"{rec.get('subject_label', '')} — zadanie {rec.get('number', '')}".strip(),
        "inLanguage": "pl",
        "url": canonical,
        "about": {"@type": "Thing",
                  "name": rec.get("subject_label") or rec.get("subject", "")},
        "hasPart": node,
    }
    if rec.get("level"):
        quiz["educationalLevel"] = rec["level"]
    if updated:
        quiz["dateModified"] = updated
    if rec.get("paper_id"):
        quiz["isPartOf"] = {
            "@type": "LearningResource",
            "name": rec.get("source_label", ""),
            "url": f"{config.SITE_URL}{paper_path(rec['paper_id'])}",
        }
    return quiz


def _key_section(rec: dict[str, Any]) -> str:
    answer = rec.get("answer")
    answer_text = rec.get("answer_text")
    if not answer and not answer_text:
        return ('<details class="problem-section"><summary>klucz odpowiedzi</summary>'
                '<p class="hit-key">Brak oficjalnego klucza odpowiedzi dla tego '
                "zadania.</p></details>")
    body = [_source_notice(rec)]
    if answer:
        body.append(f'<p class="hit-key"><strong>Odpowiedź:</strong> {_esc(answer)}</p>')
    if answer_text:
        body.append(f'<div class="md hit-key">{markdown.render(answer_text)}</div>')
    return (f'<details class="problem-section">'
            f"<summary>{_answer_label(rec)}</summary>"
            + "".join(body) + "</details>")


def question_alt_text(rec: dict[str, Any], max_len: int = 150) -> str:
    """Concise, informative alt text for the question snippet (<150 chars).

    Adheres to accessibility guidelines (e.g. sh0ji Alt Text Guide):
    avoids redundant words like "obrazek" or "zdjęcie", preserves context
    (subject and question number), and includes the beginning of the text.
    """
    subj = rec.get("subject_label") or "Zadanie"
    number = str(rec.get("number") or "").strip()
    is_temat = number.lower().startswith("temat")
    prefix = f"{subj} — {number}" if is_temat else f"{subj} — zadanie {number}" if number else subj
    raw_text = " ".join(normalize.strip_markdown_images(rec.get("text") or "").split())
    if not raw_text:
        return f"{prefix}."
    avail = max_len - len(prefix) - 2
    if avail <= 20:
        return f"{prefix}."
    if len(raw_text) > avail:
        cut = raw_text[:avail]
        last_space = cut.rfind(" ")
        trimmed = (cut[:last_space] if last_space > 0 else cut).rstrip(".,;:- ")
        return f"{prefix}: {trimmed}…"
    return f"{prefix}: {raw_text}"


def _question_media(rec: dict[str, Any]) -> str:
    image = _media_url(rec.get("image"))
    if not image:
        return ""
    alt = _esc(question_alt_text(rec))
    return (
        '<div class="problem-media-wrap">'
        '<img src="' + _esc(image) + '" alt="" decoding="async" '
        'aria-describedby="problem-text-body" />'
        '<details class="alt-details">'
        '<summary class="alt-btn" aria-label="Pokaż opis alternatywny obrazu" '
        'title="Pokaż opis alternatywny (alt text)">ALT</summary>'
        '<div class="alt-popover" role="dialog" aria-label="Opis alternatywny">'
        '<div class="alt-popover-head">'
        '<span class="alt-popover-title">Opis alternatywny (alt)</span>'
        '</div>'
        f'<p class="alt-popover-text">{alt}</p>'
        '<a class="alt-popover-link" href="#problem-text-body">'
        'Przejdź do pełnej treści (tekst) ↓</a>'
        '</div>'
        '</details>'
        '</div>'
    )


def _solution_panel(option: dict[str, Any], rec: dict[str, Any] | None = None) -> str:
    if option["kind"] == "image":
        num = f" zadania {rec.get('number', '')}" if rec and rec.get("number") else ""
        alt = _esc(f"Rozwiązanie graficzne{num}.")
        return ('<div class="svg-wrap">'
                f'<img src="{_esc(option["image"])}" alt="{alt}" '
                'loading="lazy" decoding="async" /></div>')
    if option["kind"] == "link":
        site = _esc(option["label"])
        return ('<p class="sol-link"><a class="btn primary" '
                f'href="{_esc(option["url"])}" rel="noopener nofollow" target="_blank">'
                f'Zobacz rozwiązanie na {site} →</a></p>'
                f'<p class="source-notice">{site} nie jest powiązany z matura.lol.</p>')
    return f'<div class="md hit-key">{option["html"]}</div>'


def _solutions_block(rec: dict[str, Any]) -> str:
    """One "rozwiązanie" section; multiple sources become switchable tabs."""
    options = solution_options(rec)
    if not options:
        return ""
    if len(options) == 1:
        return ('<details class="problem-section">'
                "<summary>rozwiązanie</summary>"
                f'<p class="source-notice">źródło: {_esc(options[0]["label"])}</p>'
                + _solution_panel(options[0], rec) + "</details>")
    name = "sol-" + quote(rec["id"], safe="")
    inputs, labels, panels = [], [], []
    for i, option in enumerate(options, start=1):
        inputs.append(f'<input type="radio" name="{_esc(name)}" '
                      f'id="{_esc(name)}-{i}"{" checked" if i == 1 else ""}>')
        labels.append(f'<label for="{_esc(name)}-{i}">{_esc(option["label"])}</label>')
        panels.append('<div class="sol-panel">' + _solution_panel(option, rec) + "</div>")
    return ('<details class="problem-section"><summary>rozwiązanie</summary>'
            '<div class="sol-tabs">' + "".join(inputs)
            + '<div class="sol-tablist">' + "".join(labels) + "</div>"
            + '<div class="sol-panels">' + "".join(panels) + "</div>"
            + "</div></details>")



def pending_solve_snippet(question_id: str) -> str:
    """Placeholder "rozwiązanie" section that polls /api/solve-status.

    Injected into a question page when the visit just queued the on-demand
    solver; the page also carries an "rozwiązuje…" badge in the badges row.
    When the worker stores the AI solution, the page reloads and the
    server-rendered key/solution appear in their normal places.
    """
    qid = _esc(quote(question_id, safe=""))
    return (
        '<details class="problem-section" open id="ai-pending" data-qid="'
        + qid + '"><summary>rozwiązanie</summary>'
        '<p class="source-notice">Rozwiązanie generowane przez AI — '
        'pojawi się tu za chwilę…</p></details>'
        '<script>(function () {'
        '  var el = document.getElementById("ai-pending"),'
        '      badge = document.getElementById("ai-solving");'
        '  if (!el) return;'
        '  var qid = el.dataset.qid, polls = 0;'
        '  var timer = setInterval(function () {'
        '    if (++polls > 75) { clearInterval(timer); return; }'
        '    fetch("/api/solve-status/" + qid, {cache: "no-store"})'
        '      .then(function (r) { return r.json(); })'
        '      .then(function (s) {'
        '        if (s.state === "solved") { clearInterval(timer);'
        '          var tin = s.tokens_in || 0, tout = s.tokens_out || 0,'
        '              fmt = function (n) { return n.toLocaleString("pl-PL"); },'
        '              W = 46,'
        '              row = function (label, val) {'
        '                var mid = label + ": " + val;'
        '                return ("│ " + mid).padEnd(W - 1) + "│"; },'
        '              title = "┌─ matura.lol — API usage".padEnd(W - 1, "─") + "┐",'
        '              bottom = "└".padEnd(W - 1, "─") + "┘",'
        '              rows = ['
        '                row("source", "AI · Vibe key"),'
        '                s.model ? row("model", s.model) : "",'
        '                row("tokens in", fmt(tin) + "  (+ weryfikacja)"),'
        '                row("tokens out", fmt(tout)),'
        '                row("total", fmt(tin + tout))'
        '              ].filter(Boolean),'
        '              box = title + "\\n" + rows.join("\\n") + "\\n" + bottom;'
        '          console.log(box);'
        '          location.reload(); }'
        '        else if (s.state === "error") { clearInterval(timer);'
        '          var p = el.querySelector("p");'
        '          if (p) p.textContent ='
        '            "Nie udało się wygenerować rozwiązania —'
        ' odśwież stronę później."; }'
        '        else if (s.state === "none") { clearInterval(timer);'
        '          try { if (!sessionStorage.getItem("ai-solve-retry"'
        '            + location.pathname)) {'
        '            sessionStorage.setItem("ai-solve-retry"'
        '            + location.pathname, "1"); location.reload(); } }'
        '          catch (e) {} }'
        '      })'
        '      .catch(function () {});'
        '  }, 4000);'
        '})();</script>'
    )


#: Tile colours for topic-matched questions, mirroring the PDF carousel pool.
_RELATED_COLORS = ("#ef6f6c", "#f2a65a", "#6cc5a3", "#6a9bd8", "#b58bd8",
                   "#e6c15a", "#7fd18a", "#e58fb1", "#8fd0e0", "#c9a66b")


def _related_panel(related: list[dict[str, Any]] | None) -> str:
    """2x2 bento of same-topic questions, pinned to the right of the task.

    Each tile shows the question image when there is one; otherwise a coloured
    block (the same palette the PDF carousel uses). The first two *działy* ride
    on the image as squircles with a coloured shadow; the link is named for AT.

    Tile colours are a fresh shuffle per render, so no colour repeats in the
    same slot on refresh.
    """
    if not related:
        return ""
    palette = random.sample(_RELATED_COLORS, len(_RELATED_COLORS))
    cards = []
    for i, q in enumerate(related):
        number = q.get("number", "")
        kind = "Temat" if str(number).lower().startswith("temat") else "Zadanie"
        label = f"{kind} {number}".strip()
        all_topics = [t.strip() for t in (q.get("topics") or "").split(",") if t.strip()]
        topics = all_topics[:2]
        aria = label + (f" — {', '.join(all_topics)}" if all_topics else "")
        image = _media_url(q.get("image"))
        if image:
            inner = (f'<img class="related-card-img" src="{_esc(image)}" alt="" '
                     'loading="lazy" decoding="async" />')
        else:
            inner = '<span class="related-card-fill" aria-hidden="true"></span>'
        if topics:
            pills = "".join(f'<span class="related-tag">{_esc(t)}</span>' for t in topics)
            if len(all_topics) > len(topics):
                pills += (f'<span class="related-tag more">+'
                          f"{len(all_topics) - len(topics)}</span>")
            inner += f'<span class="related-card-tags" aria-hidden="true">{pills}</span>'
        card_cls = "related-card has-img" if image else "related-card"
        color = palette[i % len(palette)]
        cards.append(
            f'<a class="{card_cls}" href="{question_path(q["id"])}" '
            f'aria-label="{_esc(aria)}" style="--c:{color}">{inner}</a>'
        )
    return ('<aside class="related" aria-labelledby="related-heading">'
            '<div class="related-box">'
            '<div class="related-head">'
            '<h2 class="related-title" id="related-heading">Podobne zadania</h2>'
            '</div>'
            '<div class="related-grid">' + "".join(cards) + "</div>"
            "</div></aside>")


def _topic_pills(rec: dict[str, Any]) -> str:
    """The *działy* line as clickable squircles that filter the SPA by topic."""
    topics = [t.strip() for t in (rec.get("topics") or "").split(",") if t.strip()]
    if not topics:
        return ""
    pills = "".join(
        f'<a class="topic-pill" href="/?topic={quote(t, safe="")}">{_esc(t)}</a>'
        for t in topics
    )
    return f'<div class="hit-topics">działy: {pills}</div>'


#: The Duck.ai mark used by "Zapytaj AI" (same SVG as ``DUCK_AI_LOGO`` in web/app.js).
_DUCK_AI_LOGO = (
    '<svg class="ask-ai-logo" viewBox="0 0 14 14" aria-hidden="true" focusable="false"><path '
    'fill="currentColor" d="m 0.9818,7.0182 q 0,-2.6087 1.7047523,-4.31345 Q 4.3913046,1 7.00'
    '00002,1 9.6086959,1 11.313448,2.70475 13.0182,4.4095 13.0182,7.0182 q 0,2.20829 -1.24974'
    '7,3.79778 Q 10.518706,12.40546 8.3710821,12.8908 8.2618809,12.68453 7.9646109,12.25986 7'
    '.667341,11.83519 7.5460063,11.58038 q 0.7765419,0.31547 1.0434782,0.31547 0.1941355,0 0.'
    '1941355,-0.60667 0,-1.12841 -0.2062689,-1.12841 -0.3033367,0 -1.1769464,0.66734 0,-0.169'
    '87 -0.1820021,-0.1456 l -0.060667,0 Q 6.8422654,9.8453 6.8422654,9.19009 q 0,-0.182 0.03'
    '64,-0.364 1.1162791,0.546 1.7957533,0.546 0.3761375,0 1.1344793,-0.2184 0.758342,-0.2184'
    ' 0.758342,-0.4732 0,-0.15774 -0.206269,-0.15774 -0.31547,0 -0.9100103,0.0849 -0.59454,0.'
    '0849 -0.9100101,0.0849 -0.3276037,0 -0.7219414,-0.16987 -0.3943377,-0.16987 -0.3943377,-'
    '0.46107 0,-0.0607 0.0182,-0.091 0.0182,-0.0303 0.054601,-0.0364 0.0364,-0.006 0.072801,0'
    ' 0.0364,0.006 0.097068,0.0121 0.060667,0.006 0.1092012,0.006 0.1092012,0 0.3154701,0.030'
    '3 0.206269,0.0303 0.3033367,0.0303 0.3761376,0 1.5409505,-0.44287 1.164813,-0.44287 1.16'
    '4813,-0.68554 0,-0.1456 -0.224469,-0.20627 -0.224469,-0.0607 -0.418605,-0.0607 -0.169868'
    ',0 -0.5096055,0.091 -0.3397371,0.091 -0.7401416,0.2184 -0.4004044,0.1274 -0.5338726,0.16'
    '38 0.048534,-0.24267 0.048534,-0.38827 0,-0.57027 -0.3033367,-1.32861 Q 8.1162799,4.6155'
    ' 7.7158754,4.2515 7.3882718,3.9603 6.8422657,3.8511 6.5025286,3.41429 5.7805873,3.05635 '
    '5.0586459,2.69842 4.5005064,2.69842 q -0.1092012,0 -0.3336704,0.0425 -0.2244692,0.0425 -'
    '0.2851365,0.0546 l -0.2669363,0.37614 0.072801,0.0121 q 0.084934,0 0.2608696,-0.0243 0.1'
    '759353,-0.0243 0.2608695,-0.0243 0.4125379,0 0.9464105,0.16987 -0.3397371,0.16987 -0.594'
    '5399,0.23053 -0.024267,0.0121 -0.1577351,0.0303 -0.1334681,0.0182 -0.2244691,0.0364 -0.0'
    '91001,0.0182 -0.1698686,0.0728 -0.078867,0.0546 -0.078867,0.13953 0.6794742,-0.0728 1.01'
    '92113,-0.0728 0.4610718,0 0.7280081,0.0849 -0.9342771,0.1092 -1.437816,0.64307 -0.503538'
    '9,0.53387 -0.5035389,1.46815 0,0.32761 0.048534,0.60667 0.2305359,1.45602 0.8857432,4.34'
    '379 0.4004045,1.86855 0.4489383,2.06269 L 5.1314461,13 Q 3.1900912,12.39333 2.0859456,10'
    '.74924 0.9818,9.10516 0.9818,7.0182 Z M 4.4155715,5.51365 q 0,0.0728 0.0364,0.1456 -0.01'
    '2134,-0.19413 0.2184024,-0.33974 0.2305359,-0.1456 0.4368049,-0.1456 0.097068,0 0.242669'
    '3,0.0607 -0.1213346,-0.15773 -0.3518705,-0.15773 -0.206269,0 -0.3943378,0.11526 -0.18806'
    '87,0.11527 -0.1880687,0.32154 z m 0.4004044,0.91001 q 0,-0.15773 0.1274015,-0.28514 0.12'
    '74014,-0.1274 0.2851365,-0.1274 0.157735,0 0.2851365,0.1274 0.1274014,0.12741 0.1274014,'
    '0.28514 0,0.15774 -0.1274014,0.28514 Q 5.3862489,6.8362 5.2285139,6.8362 5.0707788,6.836'
    '2 4.9433774,6.7088 4.8159759,6.5814 4.8159759,6.42366 Z M 5.3013147,6.29019 q 0,0.0971 0'
    '.1092012,0.0971 0.1092012,0 0.1092012,-0.0971 0,-0.1092 -0.1092012,-0.1092 -0.1092012,0 '
    '-0.1092012,0.1092 z M 7.3397373,5.23458 q 0.097068,-0.15773 0.4489383,-0.15773 0.1577351'
    ',0 0.4004045,0.12133 -0.1213347,-0.26694 -0.4246714,-0.26694 -0.3761375,0 -0.4246714,0.3'
    '0334 z m 0.2790698,0.94641 q 0,-0.1456 0.1092012,-0.24874 0.1092012,-0.10313 0.2426694,-'
    '0.10313 0.1456016,0 0.2487361,0.10313 0.1031344,0.10314 0.1031344,0.24874 0,0.13347 -0.1'
    '031344,0.24267 -0.1031345,0.1092 -0.2487361,0.1092 -0.1334682,0 -0.2426694,-0.1092 Q 7.6'
    '188071,6.31446 7.6188071,6.18099 Z M 8.0434785,6.05966 q 0,0.0971 0.084934,0.0971 0.0970'
    '68,0 0.097068,-0.0971 0,-0.0849 -0.097068,-0.0849 -0.084934,0 -0.084934,0.0849 z"/></svg'
    '>'
)


def _ask_ai_link(question_id: str) -> str:
    """"Zapytaj AI" + disclaimer, exactly like the search view's (web/app.js askAiButton).

    matura.lol is not affiliated with duck.ai; this only opens their chat with the
    question link so the model can read and explain it.
    """
    prompt = ("Przeczytaj proszę to i wytłumacz jak rozwiązać "
              f"https://matura.lol/question/{quote(question_id, safe='')}")
    params = {
        "ia": "chat", "duckai": "1", "home": "1", "prompt": "1",
        "origin": "funnel_home_website", "t": "h_",
        "we_feature_name": "search-from-homepage",
        "we_started_at": time.strftime("%H-%M-%S_000"),
        "q": prompt, "model": "gpt-5.6-luna", "reasoning": "low",
    }
    url = "https://duck.ai/chat?" + urlencode(params)
    return (f'<a class="ask-ai" data-qid="{_esc(question_id)}" href="{_esc(url)}" '
            'target="_blank" rel="noopener" '
            'title="Otwórz w Duck.ai. matura.lol nie jest powiązany z duck.ai — '
            'link tylko przekierowuje." '
            'aria-label="Zapytaj AI (Duck.ai) — otwiera się w nowej karcie">'
            f'{_DUCK_AI_LOGO}<span>Zapytaj AI</span></a>'
            '<span class="ask-ai-note">matura.lol nie jest powiązane z duck.ai</span>')


def render_question(rec: dict[str, Any], paper: dict[str, Any] | None = None,
                    prev: dict[str, Any] | None = None,
                    next_: dict[str, Any] | None = None,
                    updated: str | None = None,
                    related: list[dict[str, Any]] | None = None) -> str:
    canonical = f"{config.SITE_URL}{question_path(rec['id'])}"
    number = rec.get("number", "")
    is_temat = str(number).lower().startswith("temat")
    kind = "temat" if is_temat else "zadanie"
    label = rec.get("subject_label", "")
    heading = f"{label} — {kind} {number}"
    title = f"{heading} ({rec.get('year')}) · {SITE_NAME}"
    desc = " ".join((rec.get("text") or "").split())[:300] or rec.get("source_label", "")

    paper_link = paper_path(rec["paper_id"]) if rec.get("paper_id") else "/"
    paper_label = _esc(paper.get("source_label") if paper else rec.get("source_label", ""))
    qid = _esc(rec["id"])

    actions = []
    if rec.get("page_from"):
        actions.append(
            f'<a class="primary-link" href="/pdf/{_esc(rec["paper_id"])}'
            f'#page={rec["page_from"]}" target="_blank" rel="noopener">'
            f'oryginalny arkusz — PDF (str. {rec["page_from"]}) →</a>')
    actions.append(f'<a class="primary-link" href="/api/question/{qid}">dane JSON →</a>')
    actions.append(
        f'<a class="primary-link" href="/?problem={qid}">otwórz w wyszukiwarce →</a>')
    actions.append(_ask_ai_link(rec["id"]))

    nav = []
    if prev:
        nav.append(f'<a class="back" href="{question_path(prev["id"])}">'
                   f'← zadanie {_esc(prev["number"])}</a>')
    if next_:
        nav.append(f'<a class="back" href="{question_path(next_["id"])}">'
                   f'zadanie {_esc(next_["number"])} →</a>')

    points = (f'<span class="badge">{rec["points"]} pkt</span>'
              if rec.get("points") else "")
    ptype = f'<span class="badge">{_esc(rec.get("ptype", ""))}</span>'
    ans_badge = (f'<span class="badge answer">odpowiedź: {_esc(rec["answer"])}</span>'
                 if rec.get("answer") else "")
    badges = points + ptype + ans_badge + _ai_badge(rec)
    topic_line = _topic_pills(rec)

    media = _question_media(rec)
    if media:
        text_block = (
            '<div class="problem-text">'
            '<details class="problem-section">'
            f'<summary>Treść (tekst)</summary>'
            '<div class="md hit-key" id="problem-text-body">'
            f'{markdown.render(rec.get("text"))}</div></details>'
            + _solutions_block(rec)
            + _key_section(rec)
            + f'<p class="hit-actions">{" ".join(actions)}</p>'
            + "</div>"
        )
        body = ('<div class="problem-grid">'
                f'<div class="problem-media">{media}</div>{text_block}</div>')
    else:
        text_html = markdown.render(rec.get("text"))
        body = (
            '<div class="problem-text problem-no-media">'
            f'<details class="problem-section" open><summary>Treść</summary>'
            f'<div class="md hit-key" id="problem-text-body">{text_html}</div>'
            '</details>'
            + _solutions_block(rec)
            + _key_section(rec)
            + f'<p class="hit-actions">{" ".join(actions)}</p>'
            + '</div>'
        )

    head = ('<div class="hit-head">' + _favicon(label)
            + f'<span class="hit-url">{_breadcrumb(rec)}</span></div>')
    lines = [
        f'    <article class="problem{" has-related" if related else ""}">',
        f'      <a class="back" href="{paper_link}">← {paper_label or "arkusz"}</a>',
        f"      {head}",
        f'      <h1 class="problem-title">{_esc(heading)}</h1>',
        f'      <div class="hit-badges">{badges}</div>',
        f"      {topic_line}",
        f"      {body}",
    ]
    panel = _related_panel(related)
    if panel:
        lines.append("      " + panel)
    if nav:
        lines.append('      <nav class="qnav" aria-label="Sąsiednie zadania">'
                     + " ".join(nav) + "</nav>")
    if updated:
        lines.append('<p class="hit-updated">Ostatnia aktualizacja danych: '
                     + _esc(updated) + "</p>")
    lines.append("    </article>")
    return _shell(title=title, description=desc, canonical=canonical,
                  json_ld=[_question_json_ld(rec, canonical, updated),
                           _breadcrumb_ld(rec)],
                  content="\n".join(lines),
                  image=_media_url(rec.get("image")),
                  json_alt=f"/api/question/{quote(rec['id'], safe='/-._~')}")


def _solutions_markdown(rec: dict[str, Any]) -> list[tuple[str, str]]:
    """(label, markdown) for every solution, keeping the sources' own LaTeX."""
    parts: list[tuple[str, str]] = []
    raw = rec.get("solutions_raw")
    entries: list[dict[str, Any]] = []
    if isinstance(raw, str) and raw:
        try:
            parsed = json.loads(raw)
            entries = parsed if isinstance(parsed, list) else []
        except ValueError:
            entries = []
    for entry in entries:
        source = entry.get("source") or ""
        text = _solution_text(source, entry.get("text"), rec).strip()
        if text:
            parts.append((_SOLUTION_LABELS.get(source, source or "rozwiązanie"), text))
    if not parts and rec.get("solution"):
        source = rec.get("solution_source") or ""
        parts.append((_SOLUTION_LABELS.get(source, source or "rozwiązanie"),
                      _solution_text(source, rec["solution"], rec).strip()))
    image = _media_url(rec.get("solution_image"))
    if image:
        parts.append((_SOLUTION_LABELS["site"],
                      f"![Rozwiązanie]({config.SITE_URL}{image})"))
    return parts


def _answer_markdown(rec: dict[str, Any]) -> str:
    value, source = _effective_answer(rec)
    if not value:
        return ""
    if source == _OFFICIAL_SOURCE:
        return f"**Odpowiedź (oficjalny klucz CKE):** {value}"
    note = _SOURCE_NOTE.get(source or "", "Źródło nieoficjalne.")
    return f"**Odpowiedź:** {value}\n\n_{note}_"


def render_question_json(rec: dict[str, Any],
                         related: list[dict[str, Any]] | None = None,
                         updated: str | None = None) -> dict[str, Any]:
    """The question page as JSON for AI assistants: the Markdown page's content."""
    canonical = f"{config.SITE_URL}{question_path(rec['id'])}"
    number = rec.get("number", "")
    kind = "temat" if str(number).lower().startswith("temat") else "zadanie"
    label = rec.get("subject_label") or rec.get("subject") or ""
    qid_path = quote(rec["id"], safe="/-._~")

    def absolute(md: str | None) -> str | None:
        # Markdown image/link targets like (/img/...) mean nothing outside the site.
        return re.sub(r"\]\(/(?!/)", f"]({config.SITE_URL}/", md) if md else md

    links = {"page": canonical,
             "json": f"{config.SITE_URL}/api/question/{qid_path}",
             "search": f"{config.SITE_URL}/?problem={quote(rec['id'], safe='')}"}
    if rec.get("page_from"):
        paper_id = quote(str(rec["paper_id"]), safe="-._~")
        links["pdf"] = f"{config.SITE_URL}/pdf/{paper_id}#page={rec['page_from']}"
    for option in external_solutions(rec):
        links[f"rozwiazanie-{option['source']}"] = option["url"]
    return {
        "source": "matura.lol",
        "citation": "Przy cytowaniu podaj matura.lol i link do strony zadania.",
        "url": canonical,
        "id": rec["id"],
        "title": f"{label} — {kind} {number}".strip(),
        "paper": rec.get("source_label") or None,
        "subject": label or None,
        "year": rec.get("year") or None,
        "level": rec.get("level") or None,
        "type": rec.get("ptype") or None,
        "points": rec.get("points") or None,
        "topics": rec.get("topics") or None,
        "text_title": "Treść",
        "text": absolute((rec.get("text") or "").strip()),
        "solutions": [{"label": solution_label, "text": absolute(text)}
                      for solution_label, text in _solutions_markdown(rec)],
        "external_solutions": [
            {"site": o["label"], "url": o["url"],
             "note": f"Rozwiązanie na {o['label']} ({o['label']} nie jest powiązany "
                     "z matura.lol)."}
            for o in external_solutions(rec)],
        "answer": absolute(_answer_markdown(rec)) or None,
        "links": links,
        "related": [
            {"title": ("Temat " if str(q.get("number", "")).lower().startswith("temat")
                       else "Zadanie ") + str(q.get("number", "")),
             "url": f"{config.SITE_URL}{question_path(q['id'])}",
             "snippet": " ".join(normalize.strip_markdown_images(q.get("text")).split())[:160]}
            for q in related or []
        ],
        "updated": updated,
    }


def render_question_simple_html(rec: dict[str, Any],
                                related: list[dict[str, Any]] | None = None,
                                updated: str | None = None) -> str:
    """The question page as bare HTML (no JS/CSS) for DuckAssist and Duck.ai."""
    d = render_question_json(rec, related=related, updated=updated)

    def html_of(md: str | None) -> str:
        # The renderer only keeps same-origin /img/ images: render the relative
        # Markdown, then make its URLs absolute for an off-site reader.
        rel = (md or "").replace(f"]({config.SITE_URL}/", "](/")
        out_html = markdown.render(rel)
        return re.sub(r'(src|href)="/(?!/)', rf'\1="{config.SITE_URL}/', out_html)

    facts = [("arkusz", d["paper"]), ("rok", d["year"]), ("poziom", d["level"]),
             ("typ", d["type"]), ("punkty", d["points"]), ("działy", d["topics"])]
    out = [
        "<!doctype html>", '<html lang="pl"><head><meta charset="utf-8">',
        f"<title>{_esc(d['title'])} · matura.lol</title>",
        f'<link rel="canonical" href="{_esc(d["url"])}"></head><body>',
        f"<h1>{_esc(d['title'])}</h1>",
        f'<p>Źródło: <a href="{_esc(d["url"])}">matura.lol</a>. {_esc(d["citation"])}</p>',
        "<ul>" + "".join(f"<li>{name}: {_esc(value)}</li>" for name, value in facts if value)
        + "</ul>",
        f"<h2>{_esc(d['text_title'])}</h2>", html_of(d["text"]),
    ]
    for solution in d["solutions"]:
        out += [f"<h2>Rozwiązanie — {_esc(solution['label'])}</h2>",
                html_of(solution["text"])]
    for ext in d["external_solutions"]:
        out += [f"<h2>Rozwiązanie — {_esc(ext['site'])}</h2>",
                f'<p><a href="{_esc(ext["url"])}">Zobacz rozwiązanie na '
                f'{_esc(ext["site"])}</a> — {_esc(ext["note"])}</p>']
    if d["answer"]:
        out += ["<h2>Odpowiedź</h2>", html_of(d["answer"])]
    names = {"page": "strona zadania", "pdf": "oryginalny arkusz — PDF",
             "json": "dane JSON", "search": "otwórz w wyszukiwarce"}
    out += ["<h2>Linki</h2>", "<ul>" + "".join(
        f'<li><a href="{_esc(url)}">{names.get(key, _esc(_link_name(key)))}</a></li>'
        for key, url in d["links"].items()) + "</ul>"]
    if d["related"]:
        out += ["<h2>Podobne zadania</h2>", "<ul>" + "".join(
            f'<li><a href="{_esc(q["url"])}">{_esc(q["title"])}</a> — {_esc(q["snippet"])}</li>'
            for q in d["related"]) + "</ul>"]
    if d["updated"]:
        out.append(f"<p>Ostatnia aktualizacja danych: {_esc(d['updated'])}</p>")
    out.append("</body></html>")
    return "\n".join(out)


def render_question_markdown(rec: dict[str, Any],
                             related: list[dict[str, Any]] | None = None,
                             updated: str | None = None) -> str:
    """The question page as raw Markdown for AI assistants and text clients."""
    canonical = f"{config.SITE_URL}{question_path(rec['id'])}"
    number = rec.get("number", "")
    kind = "temat" if str(number).lower().startswith("temat") else "zadanie"
    label = rec.get("subject_label") or rec.get("subject") or ""
    out = [
        f"# {label} — {kind} {number}".strip(),
        "",
        f"> Źródło: matura.lol — {canonical}",
        "> Wersja Markdown strony zadania (dla asystentów AI). Przy cytowaniu "
        "podaj matura.lol i link powyżej.",
        "",
    ]
    meta = []
    if rec.get("source_label"):
        meta.append(f"- arkusz: {rec['source_label']}")
    if rec.get("year"):
        meta.append(f"- rok: {rec['year']}")
    if rec.get("level"):
        meta.append(f"- poziom: {rec['level']}")
    if rec.get("ptype"):
        meta.append(f"- typ: {rec['ptype']}")
    if rec.get("points"):
        meta.append(f"- punkty: {rec['points']}")
    if rec.get("topics"):
        meta.append(f"- działy: {rec['topics']}")
    out += [*meta, ""]
    out += ["## Treść", "", (rec.get("text") or "").strip(), ""]
    for solution_label, text in _solutions_markdown(rec):
        out += [f"## Rozwiązanie — {solution_label}", "", text, ""]
    external_sections, external_links = _external_markdown(rec)
    out += external_sections
    answer = _answer_markdown(rec)
    if answer:
        out += ["## Odpowiedź", "", answer, ""]
    links = []
    if rec.get("page_from"):
        paper_id = quote(str(rec["paper_id"]), safe="-._~")
        links.append(f"- [oryginalny arkusz — PDF]"
                     f"({config.SITE_URL}/pdf/{paper_id}#page={rec['page_from']})")
    qid_path = quote(rec["id"], safe="/-._~")
    links.extend(external_links)
    links.append(f"- [dane JSON]({config.SITE_URL}/api/question/{qid_path})")
    links.append(f"- [otwórz w wyszukiwarce]"
                 f"({config.SITE_URL}/?problem={quote(rec['id'], safe='')})")
    out += ["## Linki", "", *links, ""]
    if related:
        out += ["## Podobne zadania", ""]
        for q in related:
            qnum = q.get("number", "")
            qkind = "Temat" if str(qnum).lower().startswith("temat") else "Zadanie"
            clean_text = normalize.strip_markdown_images(q.get("text"))
            snippet = " ".join(clean_text.split())[:160]
            out.append(f"- [{qkind} {qnum}]({config.SITE_URL}{question_path(q['id'])})"
                       f" — {snippet}")
        out.append("")
    if updated:
        out += [f"_Ostatnia aktualizacja danych: {updated}_", ""]
    return "\n".join(out)


def _paper_json_ld(meta: dict[str, Any], questions: list[dict[str, Any]],
                   canonical: str, updated: str | None = None) -> dict[str, Any]:
    items = [
        {
            "@type": "ListItem",
            "position": i + 1,
            "url": f"{config.SITE_URL}{question_path(q['id'])}",
            "name": f"Zadanie {q.get('number')}",
        }
        for i, q in enumerate(questions)
    ]
    quiz: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "Quiz",
        "name": meta.get("source_label", ""),
        "inLanguage": "pl",
        "url": canonical,
        "about": {"@type": "Thing",
                  "name": meta.get("subject_label") or meta.get("subject", "")},
        "hasPart": {"@type": "ItemList", "numberOfItems": len(items),
                    "itemListElement": items},
    }
    if meta.get("level"):
        quiz["educationalLevel"] = meta["level"]
    if updated:
        quiz["dateModified"] = updated
    return quiz


def _paper_breadcrumb_ld(meta: dict[str, Any]) -> dict[str, Any]:
    subject = meta.get("subject_label") or meta.get("subject", "")
    items: list[tuple[str, str]] = [("matura.lol", "/")]
    if meta.get("subject"):
        items.append((subject, f"/?subject={quote(str(meta['subject']), safe='')}"))
    items.append((meta.get("source_label", "") or meta["id"], paper_path(meta["id"])))
    return _breadcrumb_list_ld(items)


def _paper_items(meta: dict[str, Any], questions: list[dict[str, Any]]) -> str:
    source = _esc(meta.get("source_label", ""))
    items = []
    for q in questions:
        image = _media_url(q.get("image"))
        img_tag = (
            f'<img src="{_esc(image)}" alt="" '
            'loading="lazy" decoding="async" />'
            if image else ""
        )
        number = q.get("number", "")
        kind = "Temat" if str(number).lower().startswith("temat") else "Zadanie"
        clean_text = normalize.strip_markdown_images(q.get("text"))
        snippet = _esc(" ".join(clean_text.split())[:220])
        badges = []
        if q.get("points"):
            badges.append(f'<span class="badge">{q["points"]} pkt</span>')
        badges.append(f'<span class="badge">{_esc(q.get("ptype", ""))}</span>')
        if q.get("answer"):
            badges.append(f'<span class="badge answer">odpowiedź: {_esc(q["answer"])}</span>')
        badges.append(_ai_badge(q))
        items.append(
            f'<a class="paper-item" href="{question_path(q["id"])}">'
            '<div class="paper-item-body">'
            f'<div class="hit-url">{source}</div>'
            f'<div class="paper-item-title">{kind} {_esc(number)}</div>'
            f'<p class="hit-snippet">{snippet}</p>'
            f'<div class="hit-badges">{"".join(badges)}</div>'
            f"</div>{img_tag}</a>"
        )
    return "".join(items)


_LEVEL_LABELS = {"rozszerzona": "poziom rozszerzony", "podstawowa": "poziom podstawowy"}


def render_paper(meta: dict[str, Any], questions: list[dict[str, Any]],
                 updated: str | None = None) -> str:
    canonical = f"{config.SITE_URL}{paper_path(meta['id'])}"
    title = f"{meta.get('source_label', '')} · wszystkie zadania · {SITE_NAME}"
    desc = (f"{len(questions)} zadań z arkusza {meta['id']} — treści, obrazy "
            "i klucze odpowiedzi.")

    pdf = ""
    if meta.get("exam_pdf"):
        pdf = ('<p class="hit-actions"><a class="primary-link" '
               f'href="/pdf/{_esc(meta["id"])}" target="_blank" rel="noopener">'
               "oryginalny arkusz — cały PDF →</a></p>")

    source = _esc(meta.get("source_label", ""))
    crumb = _esc("matura.lol / " + str(meta.get("source_label", "")))
    items = _paper_items(meta, questions)
    lines = [
        '    <article class="problem">',
        '      <a class="back" href="/">← strona główna</a>',
        f'      <div class="hit-head">{_favicon(meta.get("subject_label", ""))}'
        f'<span class="hit-url">{crumb}</span></div>',
        f'      <h1 class="problem-title">{source}</h1>',
        '      <div class="hit-badges">',
        f'        <span class="badge">{len(questions)} zadań</span>',
        f'        <a class="badge" href="/?paper={_esc(meta["id"])}">w wyszukiwarce</a>',
        "      </div>",
        f"      {pdf}",
        f'      <div class="paper-list">{items}</div>',
    ]
    if updated:
        lines.append(f'      <p class="hit-updated">Ostatnia aktualizacja danych: '
                     f"{_esc(updated)}</p>")
    lines.append("    </article>")
    return _shell(title=title, description=desc, canonical=canonical,
                  json_ld=[_paper_json_ld(meta, questions, canonical, updated),
                           _paper_breadcrumb_ld(meta)],
                  content="\n".join(lines),
                  json_alt=f"/api/paper/{quote(meta['id'], safe='-._~')}")


def _browse_paper(p: dict[str, Any]) -> str:
    file_name = (p.get("exam_pdf") or "").rsplit("/", 1)[-1]
    search = " ".join(filter(None, [
        p.get("subject_label", ""), p.get("category_label", ""),
        p.get("source_label", ""), p.get("level") or "", file_name,
        str(p.get("year") or ""),
    ])).lower()
    badges = [f'<span class="badge">{p.get("question_count", 0)} zadań</span>']
    if file_name:
        badges.append(f'<span class="badge">{_esc(file_name)}</span>')
    return (
        f'<a class="paper-item" href="{paper_path(p["id"])}" '
        f'data-search="{_esc(search)}">'
        '<div class="paper-item-body">'
        f'<div class="hit-url">{_esc(p.get("subject_label", ""))}</div>'
        f'<div class="paper-item-title">{_esc(p.get("source_label", p["id"]))}</div>'
        f'<div class="hit-badges">{"".join(badges)}</div>'
        "</div></a>"
    )


def render_browse(subjects: list[dict[str, Any]],
                  papers: list[dict[str, Any]],
                  updated: str | None = None) -> str:
    """Crawlable hub: filterable subject chips plus papers grouped by category."""
    canonical = f"{config.SITE_URL}/browse"
    title = f"Przeglądaj arkusze i zadania · {SITE_NAME}"
    desc = ("Wszystkie przedmioty i najnowsze arkusze egzaminacyjne z zadaniami, "
            "kluczami odpowiedzi i rozwiązaniami.")

    def _chip(s: dict[str, Any]) -> str:
        return (
            f'<a class="badge browse-chip" href="/?subject='
            f'{quote(str(s["id"]), safe="")}" data-search="'
            f'{_esc((str(s.get("label", s["id"])) + " " + str(s["id"])).lower())}">'
            f'{_esc(s.get("label", s["id"]))}'
            f'<span class="browse-count">{s.get("count", 0)}</span></a>'
        )

    # Most "subjects" are qualification codes (ee08, au31, m11 …). Keep the real
    # school subjects as a compact chip row and collapse the codes into per-trade
    # accordions, so the page opens as a handful of sections instead of 600 tags.
    general: list[dict[str, Any]] = []
    vocations: dict[str, list[dict[str, Any]]] = {}
    for s in subjects:
        sid = str(s.get("id") or "")
        if not sid:
            continue
        match = _VOCATION_RE.fullmatch(sid)
        if not match:
            general.append(s)
            continue
        symbol, digits = match.group(1).upper(), match.group(2)
        trades = vocational.SYMBOL_TO_CATEGORIES.get(symbol)
        group = trades[0] if trades else "Pozostałe kwalifikacje"
        vocations.setdefault(group, []).append(
            {"id": sid, "label": f"{symbol}.{digits.zfill(2)}", "count": s.get("count", 0)})

    general_chips = "".join(_chip(s) for s in general)
    ordered_vocations = sorted(
        vocations.items(),
        key=lambda kv: (kv[0] == "Pozostałe kwalifikacje",
                        -sum(v["count"] for v in kv[1])))
    vocation_groups = "".join(
        '<details class="browse-group"><summary>'
        f'<span class="browse-group-name">{_esc(group)}</span>'
        f'<span class="browse-count">{len(items)}</span></summary>'
        f'<div class="browse-chips">{"".join(_chip(s) for s in items)}</div>'
        "</details>"
        for group, items in ordered_vocations
    )

    # Group the papers by exam category so the list reads as a handful of
    # sections instead of one long wall; browse.js filters and opens matches.
    grouped: dict[str, list[dict[str, Any]]] = {}
    for p in papers:
        grouped.setdefault(p.get("category_label") or "Inne", []).append(p)
    groups = "".join(
        '<details class="browse-group"><summary>'
        f'<span class="browse-group-name">{_esc(cat)}</span>'
        f'<span class="browse-count">{len(items)}</span></summary>'
        f'<div class="paper-list">{"".join(_browse_paper(p) for p in items)}</div>'
        "</details>"
        for cat, items in grouped.items()
    )

    faq_items = "".join(
        f'<details class="faq-item"><summary>{_esc(q)}</summary>'
        f"<p>{_esc(a)}</p></details>"
        for q, a in HOME_FAQ
    )
    updated_line = (f'<p class="hit-updated">Ostatnia aktualizacja danych: '
                    f"{_esc(updated)}</p>" if updated else "")
    content = "\n".join([
        '    <article class="problem">',
        '      <div class="hit-head"><span class="hit-url">'
        "matura.lol / arkusze</span></div>",
        '      <h1 class="problem-title">Przeglądaj arkusze egzaminacyjne</h1>',
        "      <p>Wybierz przedmiot albo otwórz cały arkusz. Każdy arkusz ma "
        "listę zadań z treścią, obrazem i odnośnikiem do klucza lub "
        "rozwiązania. Szukaj po nazwie przedmiotu, roku, poziomie albo kodzie "
        "kwalifikacji.</p>",
        '      <div class="browse-filter">'
        '<input id="browse-filter" type="search" autocomplete="off" '
        'aria-label="Filtruj przedmioty i arkusze" '
        'placeholder="Filtruj przedmioty i arkusze — np. matematyka 2025 rozszerzona">'
        '<button type="button" id="browse-clear" class="browse-clear" hidden>Wyczyść</button>'
        "</div>",
        '      <p class="browse-empty" id="browse-empty" hidden>'
        "Brak dopasowań. Spróbuj innego hasła.</p>",
        '      <section class="browse-section" id="browse-subjects"><h2>Przedmioty</h2>'
        f'<div class="browse-chips">{general_chips}</div></section>',
        '      <section class="browse-section" id="browse-vocations">'
        "<h2>Kwalifikacje zawodowe</h2>"
        '<p class="browse-note">Kody pogrupowane branżami — rozwiń grupę albo '
        "użyj filtra powyżej.</p>"
        f'<div class="browse-groups">{vocation_groups}</div></section>',
        '      <section class="browse-section" id="browse-papers"><h2>Najnowsze arkusze</h2>'
        f'<div class="browse-groups">{groups}</div></section>',
        '      <section class="browse-section"><h2>Jak to działa</h2>'
        "<ol class=\"home-steps\">"
        "<li>Wpisz słowa z treści zadania albo wybierz przedmiot, rok i dział.</li>"
        "<li>Otwórz wynik, żeby zobaczyć pełną treść, obraz i klucz lub "
        "rozwiązanie.</li>"
        "<li>Przejrzyj cały arkusz z listą wszystkich zadań.</li>"
        "</ol></section>",
        '      <section class="browse-section"><h2>Najczęstsze pytania</h2>'
        f'<div class="faq">{faq_items}</div></section>',
        f"      {updated_line}",
        "    </article>",
        f'    <script src="{_BROWSE_JS}" defer></script>',
    ])
    page_ld: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "CollectionPage",
        "name": title,
        "inLanguage": "pl",
        "url": canonical,
    }
    if updated:
        page_ld["dateModified"] = updated
    json_ld = [
        page_ld,
        _faq_ld(),
        _breadcrumb_list_ld([("matura.lol", "/"), ("Arkusze", "/browse")]),
    ]
    return _shell(title=title, description=desc, canonical=canonical,
                  json_ld=json_ld, content=content, json_alt="/api/facets",
                  og_type="website")
