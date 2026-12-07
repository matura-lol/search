"""FastAPI backend: full-text search, facets, source-page rendering, static UI."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import json
import os
import re
import threading
import time
from collections import OrderedDict, defaultdict, deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any
from urllib.parse import quote, unquote

import psycopg
import pymupdf
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import QueryParams
from starlette.routing import Route

from search_matugen import (
    aggs,
    analytics,
    config,
    db,
    highlight,
    markdown,
    matching,
    mcp_server,
    nlq,
    normalize,
    pages,
    query_syntax,
    rerank,
    similar,
    sitemap,
    source_policy,
    taxonomy,
    vocational,
)


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    # Idempotent (CREATE/ALTER IF NOT EXISTS): guarantees the community-vote
    # tables exist even on a database loaded before they were added.
    try:
        with db.pooled() as conn:
            db.init_schema(conn)
    except Exception:
        pass  # the DB may be down; the read-only API still starts
    # Start fetching the homepage stats now, so the first visitors after a
    # restart don't get (and cache) a homepage without them.
    from search_matugen import cloudflare
    cloudflare.get_cloudflare_stats()
    # Background analytics flush (aggregate usage counts; never blocks requests).
    task = asyncio.create_task(_analytics_flusher())
    try:
        async with mcp_server.lifespan(_app):
            yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        analytics.flush()


async def _analytics_flusher() -> None:
    """Flush buffered usage analytics every minute while the server runs."""
    while True:
        await asyncio.sleep(60.0)
        with suppress(Exception):
            analytics.flush()


app = FastAPI(title="matura.lol", docs_url=None, redoc_url=None,
              openapi_url="/api/openapi.json", lifespan=_lifespan)
app.add_middleware(GZipMiddleware, minimum_size=512, compresslevel=6)
# The API and MCP endpoint are open, read-only and meant to be called from
# other origins (agents, notebooks, other sites).
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "HEAD", "POST", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["Mcp-Session-Id", "X-RateLimit-Limit", "X-RateLimit-Remaining",
                    "Retry-After"],
)


@app.exception_handler(psycopg.errors.UndefinedTable)
@app.exception_handler(psycopg.OperationalError)
async def _db_unavailable(_request: Request, _exc: Exception) -> JSONResponse:
    """A corpus reload drops and rebuilds the tables, and the DB can briefly be
    unreachable. Answer 503 + Retry-After (temporary, crawlers come back) rather
    than a 500 that Search Console reports as a broken page."""
    return JSONResponse({"detail": "chwilowo niedostępne, spróbuj za chwilę"},
                        status_code=503, headers={"Retry-After": "120"})


MAX_QUERY_LEN = 256
MAX_LIMIT = 100
PAGE_DPI = 120
_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,120}$")
_PAGE_CACHE = config.PAGES_ROOT

# Per-IP token buckets: (requests, window seconds).
#: The MCP endpoint runs the same query pipeline as ``/api/search`` and is a
#: POST (so it also flushes the front proxy's cache), so it gets its own bucket
#: instead of falling under the generic ``/api`` one.
_RATE_RULES = {"/api/topic-suggestion": (20, 60), "/api/search": (90, 60),
               "/mcp": (60, 60), "/source": (240, 60), "/api": (400, 60)}
#: Set when the Mojo Gate front proxy (github.com/morawskidotmy/mojo-gate) sits
#: in front of this app. It enforces ``_RATE_RULES`` for every request itself
#: (it answers some from its cache) and reports the analytics of the requests it
#: answered to ``/_mojo_gate/analytics``, so this app must not rate-limit a
#: second time.
FRONT_PROXY = (os.environ.get("MOJO_GATE_FRONT_PROXY") == "1"
               or os.environ.get("MATURA_FRONT_PROXY") == "1")
_INTERNAL_ANALYTICS = "/_mojo_gate/analytics"
#: Shared secret Mojo Gate sends with its loopback analytics batches.
_MOJO_GATE_TOKEN = os.environ.get("MOJO_GATE_INTERNAL_TOKEN", "")
_RATE_BUCKETS: dict[tuple[str, str], deque[float]] = defaultdict(deque)

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "geolocation=(), microphone=(), camera=()",
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
        "script-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'; "
        "frame-ancestors 'none'"
    ),
}


SUBJECT_LABELS = {
    "jezyk-polski": "Język polski", "jezyk-angielski": "Język angielski",
    "jezyk-niemiecki": "Język niemiecki", "jezyk-hiszpanski": "Język hiszpański",
    "jezyk-wloski": "Język włoski", "matematyka": "Matematyka",
    "geografia": "Geografia", "chemia": "Chemia", "fizyka": "Fizyka",
    "biologia": "Biologia", "historia": "Historia", "wos": "WOS",
    "informatyka": "Informatyka", "filozofia": "Filozofia",
    "historia-sztuki": "Historia sztuki",
    "jezyk-polski-i-matematyka": "Język polski i matematyka",
    "matematyczno-przyrodniczy": "Matematyczno-przyrodniczy",
    "historia-i-wos": "Historia i WOS", "humanistyczny": "Humanistyczny",
    "przyrodniczy": "Przyrodniczy", "informator": "Informator",
    "jezyk-rosyjski": "Język rosyjski", "jezyk-francuski": "Język francuski",
    "jezyk-lacinski": "Język łaciński", "jezyk-litewski": "Język litewski",
    "jezyk-bialoruski": "Język białoruski", "jezyk-ukrainski": "Język ukraiński",
    "jezyk-kaszubski": "Język kaszubski", "jezyk-lemkowski": "Język łemkowski",
    "historia-muzyki": "Historia muzyki",
    "egzamin-zawodowy": "Egzamin zawodowy",
    "egzamin-maturalny": "Informator maturalny",
    "tablice": "Tablice", "wzory": "Wzory",
    "wiedza-o-spoleczenstwie": "Wiedza o społeczeństwie",
}
CATEGORY_LABELS = {
    "matura": "Matura", "probna": "Matura próbna", "przykladowy": "Arkusz przykładowy",
    "egzamin-osmoklasisty": "Egzamin ósmoklasisty",
    "egzamin-gimnazjalny": "Egzamin gimnazjalny",
    "sprawdzian-szostoklasisty": "Sprawdzian szóstoklasisty",
    "informator-maturalny": "Informator maturalny",
    "informator-zawodowy": "Informator zawodowy", "egzamin-zawodowy": "Egzamin zawodowy",
    "tablice": "Tablice", "zbiory": "Zbiory zadań", "inne": "Inne",
}
MONTH_LABELS = {
    "styczen": "styczeń", "luty": "luty", "marzec": "marzec", "kwiecien": "kwiecień",
    "maj": "maj", "czerwiec": "czerwiec", "lipiec": "lipiec", "sierpien": "sierpień",
    "wrzesien": "wrzesień", "pazdziernik": "październik", "listopad": "listopad",
    "grudzien": "grudzień",
}
#: Valid ``questions.source`` values (the answer/text provenance), for the
#: ``source`` filter. ``ocr`` is the official CKE key; everything else is a
#: curated or model-generated source.
_SOURCES = frozenset({"ocr", "site", "matugen", "ai"})

_FACETS_CACHE: dict[str, Any] = {"data": None, "expires": 0.0}
_FACETS_TTL = 300.0


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _rate_ok(path: str, ip: str) -> tuple[bool, int, int]:
    """Return ``(allowed, retry_after_seconds, limit)`` for one request."""
    for prefix, (limit, window) in _RATE_RULES.items():
        if path.startswith(prefix):
            bucket = _RATE_BUCKETS[(ip, prefix)]
            now = time.monotonic()
            while bucket and now - bucket[0] > window:
                bucket.popleft()
            if len(bucket) >= limit:
                retry_after = max(1, int(window - (now - bucket[0])) + 1)
                return False, retry_after, limit
            bucket.append(now)
            return True, 0, limit
    return True, 0, 0


def _is_front_proxy_call(request: Request) -> bool:
    """A direct loopback call from Mojo Gate (lighttpd always adds XFF).

    Mojo Gate authenticates its analytics batch with ``X-Mojo-Gate-Token``; when
    no token is configured (older builds) fall back to "loopback with no XFF".
    """
    if not FRONT_PROXY or request.client is None or request.client.host != "127.0.0.1":
        return False
    if _MOJO_GATE_TOKEN:
        return hmac.compare_digest(request.headers.get("x-mojo-gate-token", ""),
                                   _MOJO_GATE_TOKEN)
    return "x-forwarded-for" not in request.headers


async def _internal_analytics(request: Request) -> Response:
    """Record usage for requests the front proxy answered from its cache.

    Body: ``[[raw_path, raw_query, client_ip, user_agent], ...]`` as they were on
    the wire; path and query are decoded here exactly as Starlette does, so
    :func:`analytics.record` gets the same inputs as in the middleware below.
    """
    try:
        hits = json.loads(await request.body())
        for raw_path, raw_query, ip, user_agent in hits:
            analytics.record(unquote(str(raw_path)), str(ip),
                             is_search=bool(QueryParams(str(raw_query)).get("q")),
                             user_agent=str(user_agent))
    except (ValueError, TypeError):
        return JSONResponse({"detail": "bad batch"}, status_code=400)
    return Response(status_code=204)


def _apply_cache_headers(request: Request, response: Response) -> None:
    """Cache-Control (and Vary) for the response, by path.

    UA-dependent pages (``/question/``, ``/?problem=``) must not be shared-cached
    or a browser could receive the Markdown an AI agent asked for.
    """
    path = request.url.path
    if path.startswith(("/img/", "/source/")):
        response.headers["Cache-Control"] = "public, max-age=604800, immutable"
    elif path.startswith("/question/"):
        response.headers["Cache-Control"] = "public, max-age=3600, stale-while-revalidate=86400"
        response.headers["Vary"] = "User-Agent"
    elif path.startswith(("/paper/", "/browse")):
        # Rendered entity pages change only when the corpus is reloaded.
        response.headers["Cache-Control"] = "public, max-age=3600, stale-while-revalidate=86400"
    elif path.startswith(("/api/facets", "/api/paper/", "/api/question/")):
        # Stable read-only endpoints; search results stay no-store below.
        response.headers["Cache-Control"] = "public, max-age=300"
    elif path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    elif path == "/":
        # Bare home and stable entity pages (paper) are cacheable; ?problem= is
        # UA-dependent and ?q= result pages are thin duplicates, so neither may
        # be cached.
        if request.query_params.get("problem"):
            response.headers["Cache-Control"] = "no-store"
            response.headers["Vary"] = "User-Agent"
        elif "Cache-Control" in response.headers:
            pass  # the handler knows better (home without its stats yet)
        elif not request.url.query or request.query_params.get("paper"):
            response.headers["Cache-Control"] = "public, max-age=300"
        else:
            response.headers["Cache-Control"] = "no-store"
    elif path.startswith("/fonts/"):
        # Self-hosted webfonts; cache hard since the files are stable.
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    elif path in ("/style.css", "/app.js", "/theme.js", "/learn.css", "/learn.js",
                  "/learn-flag.js", "/browse.js", "/topbar.js",
                  "/statystyka.css", "/statystyka.js"):
        # These files carry a ?v= cache-buster. With the version present the URL
        # is immutable, so cache hard; without it stay short so UI fixes ship.
        if request.query_params.get("v"):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers["Cache-Control"] = "public, max-age=300"
    elif path in ("/og.png", "/favicon.svg"):
        response.headers["Cache-Control"] = "public, max-age=86400"
    if response.status_code >= 400:
        response.headers["Cache-Control"] = "no-store"


@app.middleware("http")
async def _security_middleware(request: Request, call_next: Any) -> Any:
    if source_policy.hidden_image(request.url.path):
        # Mirrored third-party images stay on disk for the private database
        # only; the public site never serves them (see source_policy).
        return Response(status_code=404)
    if (request.url.path == _INTERNAL_ANALYTICS and request.method == "POST"
            and _is_front_proxy_call(request)):
        # Front-proxy plumbing. Anyone else gets exactly what this path always
        # returned (no route: the static mount answers), so it stays invisible.
        return await _internal_analytics(request)
    allowed, retry_after, limit = (True, 0, 0) if FRONT_PROXY else _rate_ok(
        request.url.path, _client_ip(request))
    if not allowed:
        return JSONResponse(
            {"detail": "zbyt wiele żądań", "retry_after": retry_after},
            status_code=429,
            headers={"Retry-After": str(retry_after),
                     "X-RateLimit-Limit": str(limit),
                     "X-RateLimit-Remaining": "0"},
        )
    response = await call_next(request)
    for header, value in SECURITY_HEADERS.items():
        response.headers.setdefault(header, value)
    _apply_cache_headers(request, response)
    path = request.url.path
    if path.startswith("/api/"):
        # Raw JSON is for agents and the SPA, not for search results.
        response.headers.setdefault("X-Robots-Tag", "noindex")
    # Usage analytics: aggregate daily counts, never the query text or the raw
    # IP (only a per-day salted hash for unique visitors). No cookies. Bots are
    # told apart by User-Agent and counted separately from real users.
    with suppress(Exception):
        analytics.record(path, _client_ip(request),
                         is_search=bool(request.query_params.get("q")),
                         user_agent=request.headers.get("user-agent", ""))
    return response



def _source_label(row: dict[str, Any]) -> str:
    subject = _subject_label(row["subject"])
    # For vocational papers the qualification code is the useful part ("M18");
    # placeholder codes (mxx/auxx/…) are not real qualifications, so omit them
    # exactly like the dropdown does.
    if _is_vocational_subject(row["subject"]) and not _is_placeholder_code(row["subject"]):
        subject = f"{subject} {str(row['subject']).upper()}"
    category = CATEGORY_LABELS.get(row["category"], row["category"])
    if row.get("category") == "egzamin-zawodowy":
        category = ""
    elif row.get("subject") == "egzamin-zawodowy" and row.get("category") == "informator-zawodowy":
        # "Egzamin zawodowy · Informator zawodowy" — the informator is the
        # informative bit; drop the redundant subject.
        subject = ""
    month = MONTH_LABELS.get(row.get("month") or "", "")
    level = {"podstawowa": "podstawowa",
             "rozszerzona": "rozszerzona"}.get(row.get("level") or "", "")
    bits = [subject, category]
    tail = " ".join(b for b in (month, str(row.get("year") or "")) if b)
    if tail:
        bits.append(tail)
    label = " · ".join(b for b in bits if b)
    return f"{label} ({level})" if level else label


#: Markup in a short answer that needs rendering: LaTeX (\\(..\\), \\[..\\], $..$),
#: an image, emphasis, code, a table row (a line starting with |) or a line
#: break. Plain keys ("A", "B. 3", "TAK|NIE") stay plain text.
_ANSWER_MARKUP = re.compile(r"\\[(\[]|\$|!\[|\*\*|`|\n|^\|", re.M)


def _with_answer_html(rec: dict[str, Any], *, answer_text: bool = False) -> dict[str, Any]:
    """Add ``answer_html`` (short answer with markup, rendered like the task text)
    and, when asked, ``answer_text_html`` (the full answer), for the client to show
    formulas and images instead of raw Markdown/LaTeX."""
    answer = rec.get("answer")
    if answer and _ANSWER_MARKUP.search(answer):
        rec["answer_html"] = markdown.render(answer)
    if answer_text and rec.get("answer_text"):
        rec["answer_text_html"] = markdown.render(rec["answer_text"])
    return rec


def _snippet(text: str | None, tokens: list[str], width: int = 280) -> str:
    text = normalize.strip_markdown_images(text)
    text = " ".join(text.split())
    if len(text) <= width:
        return text
    low = normalize.fold_display(text).lower()
    pos = -1
    for token in tokens:
        pos = low.find(token)
        if pos >= 0:
            break
    start = max(0, pos - width // 3) if pos > 0 else 0
    chunk = text[start:start + width]
    return ("…" if start else "") + chunk + ("…" if start + width < len(text) else "")


def _row_payload(row: Any) -> dict[str, Any]:
    keys = ["id", "paper_id", "number", "points", "ptype", "subject", "category",
            "year", "month", "level", "text", "answer", "answer_text", "solution",
            "image", "solution_image", "topics", "page_from", "source",
            "answer_source", "answer_text_source", "solution_source", "text_source",
            "difficulty", "solution_method", "answer_form", "jev_group", "group_label",
            "source_ref", "source_url"]
    rec = dict(zip(keys, row, strict=True))
    # Repair subject for informator papers where hyphenated subjects (e.g. "jezyk-polski")
    # defaulted to "egzamin-maturalny" in the legacy inventory parser.
    if rec["subject"] == "egzamin-maturalny" and rec.get("paper_id"):
        for _subj in ("jezyk-polski", "jezyk-angielski", "jezyk-niemiecki", "jezyk-francuski",
                      "jezyk-hiszpanski", "jezyk-rosyjski", "jezyk-wloski", "jezyk-lacinski"):
            if _subj in rec["paper_id"]:
                rec["subject"] = _subj
                break
    for field in ("text", "answer_text", "solution"):
        if rec.get(field):
            rec[field] = normalize.tidy_whitespace(rec[field])
    rec["source_label"] = _source_label(rec)
    rec["subject_label"] = _subject_label(rec["subject"])
    rec["category_label"] = CATEGORY_LABELS.get(rec["category"], rec["category"])
    rec["ptype_label"] = PTYPE_LABELS.get(rec.get("ptype") or "", rec.get("ptype") or "")
    if rec.get("solution_method"):
        label = METHOD_LABELS.get(rec["solution_method"])
        rec["method_label"] = label or rec["solution_method"].replace("_", " ")
    if rec.get("difficulty") is not None:
        try:
            rec["difficulty_label"] = DIFFICULTY_LABELS[int(rec["difficulty"])]
        except (ValueError, TypeError, IndexError):
            rec["difficulty_label"] = str(rec["difficulty"])
    return rec


SELECT_COLUMNS = ("id, paper_id, number, points, ptype, subject, category, year, month, "
                  "level, text, answer, answer_text, solution, image, solution_image, "
                  "topics, page_from, source, answer_source, answer_text_source, "
                  "solution_source, text_source, difficulty, solution_method, "
                  "answer_form, jev_group, group_label, source_ref, source_url")
#: TypeSafe Jev difficulty levels (index == stored ``questions.difficulty``).
DIFFICULTY_LABELS = ("bardzo łatwe", "łatwe", "średnie", "trudne", "bardzo trudne")
#: Question-type slugs -> human labels.
PTYPE_LABELS = {"closed": "zamknięte", "open": "otwarte", "true_false": "prawda/fałsz"}
#: Solution-method slugs -> human labels (vocabulary lives in ``jev.METHODS``).
METHOD_LABELS = {
    "fakty": "fakty", "analiza_zrodla": "analiza źródła",
    "rachunek": "rachunek", "interpretacja_danych": "interpretacja danych",
    "wypowiedz": "wypowiedź", "gramatyka": "gramatyka", "algorytm": "algorytm",
    "inne": "inne", "doswiadczenie": "doświadczenie", "dowod": "dowód",
    "rysunek_techniczny": "rysunek techniczny",
}
#: Canonical general academic Matura subjects (distinguished from vocational trade exams).
#: When a query strongly matches keywords of an academic subject (e.g. biology, physics, chemistry),
#: unrelated vocational trade exams (e.g. 'rl14', 'elm03', 'a01') are excluded so specialized trade
#: vocabulary or syllabus dumps do not hijack academic Matura questions.
_ACADEMIC_SUBJECTS: frozenset[str] = frozenset({
    "biologia", "chemia", "fizyka", "geografia", "matematyka",
    "historia", "wos", "jezyk-polski", "filozofia", "historia-sztuki",
    "historia-muzyki", "informatyka", "jezyk-angielski", "jezyk-niemiecki",
    "jezyk-francuski", "jezyk-hiszpanski", "jezyk-rosyjski", "jezyk-wloski",
    "jezyk-lacinski",
})
#: Vocational papers are indexed under their qualification code as the subject
#: (``ee08``, ``au31``, ``m11`` …); those raw codes are not exposed as facets.
#: Placeholder codes (``mxx``, ``auxx``, ``budaw1``) are caught too.
#: SQL variant of the same predicate (PostgreSQL regex, no `\d`); keep in sync
#: with the Python regex and with `web/app.js` coerceFilters.
_CODE_SUBJECT_SQL = r"^[a-z]{1,5}([0-9]{1,3}|[xyz]{2})$"
_CODE_SUBJECT_RE = re.compile(r"^[a-z]{1,5}(\d{1,3}|[xyz]{2})$")


def _is_vocational_subject(value: str) -> bool:
    return bool(_CODE_SUBJECT_RE.fullmatch(value))


def _is_placeholder_code(value: str) -> bool:
    """Placeholder vocational codes (``mxx``, ``auxx``, ``eezz``) — not real
    qualifications, so they should not be shown as if they were."""
    return bool(re.fullmatch(r"^[a-z]{1,5}[xyz]{2}$", value))


def _collapse_subjects(rows: list[tuple[str, int]]) -> list[dict[str, Any]]:
    """Aggregate every vocational-code subject (``a61``, ``m11``, placeholders)
    under the single "egzamin-zawodowy" trade category, sorted by count."""
    counts: dict[str, int] = {}
    for s, c in rows:
        key = s if not _is_vocational_subject(s) else "egzamin-zawodowy"
        counts[key] = counts.get(key, 0) + c
    return [{"id": k, "label": _subject_label(k), "count": v}
            for k, v in sorted(counts.items(), key=lambda x: -x[1])]


def _subject_label(value: str) -> str:
    """Human label for a subject id; vocational qualification codes collapse
    onto their trade category ("Egzamin zawodowy")."""
    if _is_vocational_subject(value):
        return SUBJECT_LABELS["egzamin-zawodowy"]
    return SUBJECT_LABELS.get(value, value)
#: Row indices (in SELECT_COLUMNS order) of answer/answer_text/solution, used as
#: a small quality signal by the reranker.
QUALITY_INDICES = (11, 12, 13)
N_COLUMNS = len(SELECT_COLUMNS.split(", "))

PAPER_COLUMNS = ("id, subject, category, year, month, level, variant, "
                 "exam_pdf, key_pdf, question_count")


def _paper_meta_from_row(prow: Any) -> dict[str, Any]:
    meta = dict(zip(PAPER_COLUMNS.split(", "), prow, strict=True))
    meta["source_label"] = _source_label(meta)
    meta["subject_label"] = _subject_label(meta["subject"])
    meta["category_label"] = CATEGORY_LABELS.get(meta["category"], meta["category"])
    return meta


#: How many "podobne zadania" the question page/API surfaces (2x2 grid).
RELATED_LIMIT = 4


def _related_questions(cur: psycopg.Cursor, rec: dict[str, Any],
                       limit: int = RELATED_LIMIT) -> list[dict[str, Any]]:
    """Questions to show under "Podobne zadania".

    Tasks with the most similar text first (precomputed at load by
    search_matugen.similar), e.g. other "data in text files" database tasks for
    a database task; the remaining slots come from :func:`_topic_related`.
    """
    picked: list[dict[str, Any]] = []
    similar_ids = similar.lookup(cur, rec["id"])
    if similar_ids:
        cur.execute(f"SELECT {SELECT_COLUMNS} FROM questions WHERE id = ANY(%s)",
                    (similar_ids,))
        by_id = {row[0]: row for row in cur.fetchall()}
        picked = [_row_payload(by_id[i]) for i in similar_ids if i in by_id][:limit]
    if len(picked) < limit:
        seen = {p["id"] for p in picked}
        picked += [p for p in _topic_related(cur, rec, limit + len(picked))
                   if p["id"] not in seen][:limit - len(picked)]
    return picked


def _topic_related(cur: psycopg.Cursor, rec: dict[str, Any],
                   limit: int) -> list[dict[str, Any]]:
    """Same jev group, else same-subject questions sharing the most *działy*.

    Ranked by shared-topic count, then answered questions, points and recency.
    Topic edits from user votes land in ``questions.topics``, so the panel stays
    in sync with the facet the search UI filters on. Returns ``[]`` when the
    question carries no topics (nothing trustworthy to match on).
    """
    topics = (rec.get("topics") or "").strip()
    subject = rec.get("subject")
    group = (rec.get("jev_group") or "").strip()
    if group:
        cur.execute(
            f"SELECT {SELECT_COLUMNS} FROM questions "
            "WHERE id <> %s AND duplicate_of IS NULL AND jev_group = %s "
            "ORDER BY (answer IS NOT NULL OR answer_text IS NOT NULL) DESC, "
            "  points DESC NULLS LAST, year DESC NULLS LAST, sort ASC LIMIT %s",
            (rec["id"], group, limit),
        )
        rows = cur.fetchall()
        if rows:
            return [_row_payload(row) for row in rows]
    if not topics or not subject:
        return []

    # Use precomputed topics_arr array with GIN index (&&) for instant matching,
    # falling back to string_to_array if topics_arr is null
    raw_list = [t.strip() for t in topics.replace(";", ",").split(",") if t.strip()]
    cur.execute(
        f"SELECT {SELECT_COLUMNS} FROM questions "
        "WHERE id <> %s AND duplicate_of IS NULL AND subject = %s "
        "AND topics_arr IS NOT NULL "
        "AND topics_arr && %s "
        "ORDER BY (SELECT count(*) FROM unnest(topics_arr) AS t "
        "          WHERE t = ANY(%s)) DESC, "
        "  (answer IS NOT NULL OR answer_text IS NOT NULL) DESC, "
        "  points DESC NULLS LAST, year DESC NULLS LAST, sort ASC "
        "LIMIT %s",
        (rec["id"], subject, raw_list, raw_list, limit),
    )
    return [_row_payload(row) for row in cur.fetchall()]


def _build_filters(params: dict[str, str | None]) -> tuple[list[str], list[Any]]:
    clauses: list[str] = []
    values: list[Any] = []
    for column in ("category", "level", "ptype"):
        value = params.get(column)
        if value and value != "all" and _ID_RE.match(value):
            clauses.append(f"{column} = %s")
            values.append(value)
    subject = params.get("subject")
    if subject and subject != "all" and _ID_RE.match(subject):
        if subject == "egzamin-zawodowy":
            # The trade category covers the literal subject AND every raw
            # qualification-code subject aggregated under it in the facets.
            clauses.append(f"(subject = 'egzamin-zawodowy' OR subject ~ '{_CODE_SUBJECT_SQL}')")
        else:
            clauses.append("subject = %s")
            values.append(subject)
    year = params.get("year")
    if year and year.isdigit():
        clauses.append("year = %s")
        values.append(int(year))
    difficulty = params.get("difficulty")
    if difficulty and difficulty.isdigit():
        level = int(difficulty)
        if level >= len(DIFFICULTY_LABELS):
            raise HTTPException(status_code=400,
                                detail=f"difficulty must be 0..{len(DIFFICULTY_LABELS) - 1}")
        clauses.append("difficulty = %s")
        values.append(level)
    method = params.get("method")
    if method and method != "all" and re.fullmatch(r"[a-z_]{2,30}", method):
        clauses.append("solution_method = %s")
        values.append(method)
    source = params.get("source")
    if source and source != "all" and source in _SOURCES:
        clauses.append("source = %s")
        values.append(source)
    return clauses, values


#: CKE Polish national exams (Matura, egzamin ósmoklasisty, zawodowy) only exist from 2001
#: to present. Matching 19xx previously misparsed historical event years (e.g. "czerwiec 1976",
#: "wybory 1989", "powstanie 1944", "bitwa 1920") as exam session filters (hints["year"] = 1976),
#: which injected 'year IN (1976)' (yielding 0 hits since no exam exists before 2001) and stripped
#: 19xx from content search. Restricting _YEAR_TOKEN to 20xx ensures 19xx years remain in
#: text_tokens as historical content terms.
_YEAR_TOKEN = re.compile(r"^20\d{2}$")
_LEVEL_TOKENS = {
    "podstawowa": "podstawowa", "podstawowy": "podstawowa",
    "podstawowego": "podstawowa", "podstawowej": "podstawowa",
    "podstawowym": "podstawowa", "podstawowymi": "podstawowa",
    "podstawa": "podstawowa", "podstawie": "podstawowa", "podstawe": "podstawowa",
    "rozszerzona": "rozszerzona", "rozszerzony": "rozszerzona",
    "rozszerzonego": "rozszerzona", "rozszerzonej": "rozszerzona",
    "rozszerzonym": "rozszerzona", "rozszerzonymi": "rozszerzona",
    "rozszerzenie": "rozszerzona", "rozszerzeniu": "rozszerzona",
    # Short colloquial forms ("pp"/"pr") students actually type.
    "pp": "podstawowa", "pr": "rozszerzona",
}
#: Level words that are also everyday nouns ("podstawa logarytmu",
#: "rozszerzenie funkcji"). Read as the level only when a subject co-occurs.
_AMBIGUOUS_LEVEL_TOKENS = {"podstawa", "podstawie", "podstawe",
                           "rozszerzenie", "rozszerzeniu"}
#: Stored ``questions.ptype`` values, for validating the ``ptype`` filter.
_PTYPES = {"closed", "open", "true_false"}
#: Exam-family categories; they win over the "probna" session word.
_EXAM_FAMILIES = {"egzamin-osmoklasisty", "egzamin-gimnazjalny", "egzamin-zawodowy"}


def _has_level_context(tokens: list[str]) -> bool:
    """Whether a level word in ``tokens`` reads as the level, not a noun.

    "podstawa logarytmu" has no context (content); "matura podstawa 2024",
    "matematyka podstawa" and "podstawa 2024" do.
    """
    if set(tokens) & set(_SUBJECT_TOKENS):
        return True
    if set(tokens) & (set(_CATEGORY_TOKENS) | _MONTH_TOKENS):
        return True
    return any(_YEAR_TOKEN.match(token) for token in tokens)
#: Question-type words -> stored ``questions.ptype``.
_QTYPE_TOKENS = {
    "zamkniete": "closed", "zamkniety": "closed", "zamknieta": "closed",
    "zamknietych": "closed", "zamknietymi": "closed", "zamknietego": "closed",
    "zamknietej": "closed",
    "otwarte": "open", "otwarty": "open", "otwarta": "open",
    "otwartych": "open", "otwartymi": "open", "otwartego": "open",
    "otwartej": "open",
}
_CATEGORY_TOKENS = {
    "matura": "matura", "maturalna": "matura", "maturalny": "matura",
    "maturalne": "matura", "maturalnego": "matura", "maturalnemu": "matura",
    "maturalnym": "matura", "maturalnych": "matura", "maturalnymi": "matura",
    "matury": "matura", "maturze": "matura",
    "mature": "matura", "maturach": "matura",
    "probna": "probna", "probny": "probna", "probne": "probna",
    "probnych": "probna", "probnego": "probna", "probnej": "probna",
    "przykladowy": "przykladowy", "przykladowa": "przykladowy",
    "przykladowe": "przykladowy",
    "osmoklasisty": "egzamin-osmoklasisty", "osmoklasista": "egzamin-osmoklasisty",
    "osmoklasistow": "egzamin-osmoklasisty",
    "gimnazjalny": "egzamin-gimnazjalny", "gimnazjum": "egzamin-gimnazjalny",
    "gimnazjalnych": "egzamin-gimnazjalny",
    "zawodowy": "egzamin-zawodowy", "zawodowa": "egzamin-zawodowy",
    "zawodowe": "egzamin-zawodowy", "zawodowego": "egzamin-zawodowy",
    "zawodowej": "egzamin-zawodowy", "zawodowym": "egzamin-zawodowy",
    "zawodowych": "egzamin-zawodowy", "zawodowymi": "egzamin-zawodowy",
}
_SUBJECT_TOKENS = {
    "matematyka": "matematyka", "matematyki": "matematyka",
    "matematyke": "matematyka", "matematyce": "matematyka",
    "biologia": "biologia", "biologii": "biologia", "biologie": "biologia",
    "chemia": "chemia", "chemii": "chemia", "chemie": "chemia",
    "fizyka": "fizyka", "fizyki": "fizyka", "fizyke": "fizyka",
    "geografia": "geografia", "geografii": "geografia", "geografie": "geografia",
    "historia": "historia", "historii": "historia", "historie": "historia",
    "wos": "wos", "wosu": "wos",
    "informatyka": "informatyka", "informatyki": "informatyka",
    "informatyce": "informatyka",
    "filozofia": "filozofia", "filozofii": "filozofia", "filozofie": "filozofia",
    "angielski": "jezyk-angielski", "angielskiego": "jezyk-angielski",
    "angielskim": "jezyk-angielski",
    "niemiecki": "jezyk-niemiecki", "niemieckiego": "jezyk-niemiecki",
    "niemieckim": "jezyk-niemiecki",
    "hiszpanski": "jezyk-hiszpanski", "hiszpanskiego": "jezyk-hiszpanski",
    "hiszpanskim": "jezyk-hiszpanski",
    "wloski": "jezyk-wloski", "wloskiego": "jezyk-wloski", "wloskim": "jezyk-wloski",
    "polski": "jezyk-polski", "polskiego": "jezyk-polski", "polskim": "jezyk-polski",
    "sztuki": "historia-sztuki", "informator": "informator",
    "humanistyczny": "humanistyczny", "przyrodniczy": "przyrodniczy",
}
_VARIANT_TOKENS = {"stara": "stara", "stary": "stara"}
_MONTH_TOKENS = set(MONTH_LABELS)
#: Polish inflected month names (genitive and locative) mapping to canonical month tokens.
_MONTH_GENITIVE = {
    "stycznia": "styczen", "lutego": "luty", "marca": "marzec", "kwietnia": "kwiecien",
    "maja": "maj", "czerwca": "czerwiec", "lipca": "lipiec", "sierpnia": "sierpien",
    "wrzesnia": "wrzesien", "pazdziernika": "pazdziernik", "listopada": "listopad",
    "grudnia": "grudzien",
}
_MONTH_LOCATIVE = {
    "styczniu": "styczen", "lutym": "luty", "marcu": "marzec", "kwietniu": "kwiecien",
    "maju": "maj", "czerwcu": "czerwiec", "lipcu": "lipiec", "sierpniu": "sierpien",
    "wrzesniu": "wrzesien", "pazdzierniku": "pazdziernik", "listopadzie": "listopad",
    "grudniu": "grudzien",
}
_MONTH_ALIASES: dict[str, str] = {**_MONTH_GENITIVE, **_MONTH_LOCATIVE}
_ALL_MONTH_TOKENS: frozenset[str] = frozenset(set(MONTH_LABELS) | set(_MONTH_ALIASES))

#: Stems indicating astronomical calculations, solar positions, insolation, or celestial events.
_ASTRONOMICAL_DATE_MARKERS = (
    "slonc", "sloneczn", "gorowan", "goruj", "kulminacj",
    "przesilen", "rownonoc", "zenit", "insolacj", "uslonecznien",
)


def _is_calendar_date_month(tokens: list[str], idx: int) -> bool:
    """Return True if token at idx is a calendar date month name, not an exam session.

    RATIONALE & FAILURE MODE SOLVED:
    In Polish geography matura exams, students must calculate the Sun's altitude at solar noon
    during solstices and equinoxes: March 21 (równonoc wiosenna), June 22 (przesilenie letnie),
    September 23 (równonoc jesienna), and December 22 (przesilenie zimowe).
    When a user queries "wysokosc slonca 22 czerwca" or "wysokosc slonca 22 czerwiec przesilenie",
    the month token ("czerwca"/"czerwiec") was previously misparsed as an exam session month filter
    (hints["month"] = "czerwiec"), requiring meta_vec @@ 'czerwiec'. But geography matura exams
    are administered in MAY ("maj 2024", "maj 2023"), not June! Consequently, the paper metadata
    check failed and discarded the actual exam questions from the results.
    Furthermore, month tokens adjacent to a day number (1..31) are always calendar dates within
    the problem statement, never CKE exam session identifiers (which are year+month, never day).

    GENERALIZATION:
    Any month token adjacent to a day number (1..31) or co-occurring with astronomical/solar
    terms is recognized as an in-content calendar date. It remains in text_tokens as content
    (matching the date in the task text and worked solution) rather than setting hints["month"].
    """
    tok = tokens[idx]
    if tok not in _ALL_MONTH_TOKENS:
        return False
    # Preceding 1-2 digit number representing day of month (1..31), e.g. "22 czerwca", "21 marzec"
    if idx > 0 and tokens[idx - 1].isdigit() and 1 <= int(tokens[idx - 1]) <= 31:
        return True
    # Following 1-2 digit number representing day of month, e.g. "czerwca 22"
    if idx + 1 < len(tokens) and tokens[idx + 1].isdigit() and 1 <= int(tokens[idx + 1]) <= 31:
        return True
    # Adjacent 4-digit historical year (< 2001, e.g. "czerwiec 1976", "sierpien 1980").
    # In Polish history, crises and milestones are universally identified by month + year. Since no
    # CKE exam exists before 2001, any month token adjacent to a year < 2001 is a historical event
    # date in the problem content, NOT an exam session month filter (which would empty the results).
    for neighbor_idx in (idx - 1, idx + 1):
        if 0 <= neighbor_idx < len(tokens):
            nbr = tokens[neighbor_idx]
            if nbr.isdigit() and len(nbr) == 4 and int(nbr) < 2001:
                return True
    # In queries containing astronomical / solar calculation terms, month names are solar positions
    # (solstices, equinoxes, insolation seasons), NOT paper publication sessions (which are in May).
    return any(any(t.startswith(m) for m in _ASTRONOMICAL_DATE_MARKERS) for t in tokens)
#: Canonical meta tokens that should drop an umbrella "matura" from the query.
_SPECIFIC_CATEGORIES = {"probna", "probny", "przykladowy", "osmoklasisty",
                        "gimnazjalny", "zawodowy"}
_ARKUSZ_TOKENS = {"arkusz", "arkusza", "arkusze", "arkuszy"}
#: "zadania/zadanie/zadan" name the thing being searched for, not its content.
_TASK_TOKENS = {"zadania", "zadanie", "zadan", "zadanko", "zadanka"}
_INFORMATOR_FORMS = {"maturalny", "maturalna", "maturalne", "maturalnego",
                     "maturalnemu", "maturalnym", "maturalnych", "maturalnymi"}
_INFORMATOR_ZAWODOWY_FORMS = {"zawodowy", "zawodowa", "zawodowego", "zawodowej",
                              "zawodowym", "zawodowych", "zawodowymi"}
_SUBJECT_ALIASES = {
    "przyrodniczy": ["przyrodniczy", "matematyczno-przyrodniczy"],
    "jezyk-polski": ["jezyk-polski", "egzamin-maturalny"],
    "jezyk-angielski": ["jezyk-angielski", "egzamin-maturalny"],
    "jezyk-niemiecki": ["jezyk-niemiecki", "egzamin-maturalny"],
    "jezyk-francuski": ["jezyk-francuski", "egzamin-maturalny"],
    "jezyk-hiszpanski": ["jezyk-hiszpanski", "egzamin-maturalny"],
    "jezyk-rosyjski": ["jezyk-rosyjski", "egzamin-maturalny"],
    "jezyk-wloski": ["jezyk-wloski", "egzamin-maturalny"],
}
# Metadata tokens are matched exactly against the indexed `meta_norm`. These
# maps canonicalize a user's token to a form actually stored there (e.g.
# "maturalna" -> "matura", "stary" -> "stara", "osmoklasista" -> "osmoklasisty").
_META_CANON: dict[str, str] = {**_LEVEL_TOKENS, **_VARIANT_TOKENS}
_CATEGORY_CANON = {
    "egzamin-osmoklasisty": "osmoklasisty",
    "egzamin-gimnazjalny": "gimnazjalny",
    # `meta_norm` splits the hyphen, so the stored token is "zawodowy".
    "egzamin-zawodowy": "zawodowy",
    # "probny" is the token both the matura-próbna and ósmoklasisty-próbny
    # families carry; "probna" only exists on the former.
    "probna": "probny",
}
for _token, _canon in _CATEGORY_TOKENS.items():
    _META_CANON[_token] = _CATEGORY_CANON.get(_canon, _canon)
for _token, _subject in _SUBJECT_TOKENS.items():
    _META_CANON[_token] = _subject.split("-")[-1]
# Vocational qualification symbols (EE, ELM, INF …) and trade-group names are
# metadata so a code anchors a query (e.g. "elm 2026") instead of falling back
# to fuzzy text matches across every 2026 paper.
for _symbol in vocational.QUERY_TOKENS:
    _META_CANON.setdefault(_symbol, _symbol)
for _token in vocational.category_tokens():
    if len(_token) > 1:
        _META_CANON.setdefault(_token, _token)
for _token in vocational.trade_tokens():
    if len(_token) > 1:
        _META_CANON.setdefault(_token, _token)
_STOPWORDS = {
    "na", "w", "we", "z", "ze", "i", "o", "do", "dla", "oraz", "jest", "sa", "to",
    "sie", "the", "of", "and", "a", "an", "czy", "jak", "od", "po", "przez",
    # Filler, exam-form nouns, and part abbreviations:
    # "cześć pisemna elm 05", "daj mi arkusz", "cz. III".
    # "cz" is the universal abbreviation for "część" ("cz. III", "cz. 1"). Adding it alongside
    # "czesc" and "czesci" prevents it from acting as an arbitrary 2-letter content prefix (cz:*)
    # and harmonizes queries using "cz. III" with "część III".
    "mi", "mnie", "moje", "moj", "czesc", "czesci", "cz",
    # Foreign eponym particles and elision remnants: "de l'Hospitala", "van der Waalsa".
    "de", "van", "der", "von", "di", "della", "le", "la", "d", "l",
    # Residual inflectional fragments from apostrophe separation:
    "ego", "emu", "owi",
}

#: Normalization for common colloquial declensions and spellings of scientific eponyms.
#: In Polish scientific discourse, eponyms are predominantly referenced in genitive case after
#: nouns like "siła", "prawo", "wzór", "transformacja" ("siła Lorentza", "prawo Coulomba",
#: "zasady Newtona", "wzór Thomsona", "prawo Faradaya", "reguła Snelliusa").
#: Normalizing these genitive forms to nominative base stems harmonizes student queries
#: with canonical subject keywords and indexed content terms.
_EPONYM_ALIASES = {
    "vieta": "viete",
    "bernoullego": "bernoulli",
    # L'Hôpital's rule eponym spelling and declension variations (Guillaume de l'Hôpital):
    # RATIONALE & FAILURE MODE SOLVED:
    # Students and exam problem sets write L'Hôpital's rule using various spellings and
    # genitive inflections ("reguła l'Hôpitala", "lhopitala", "lopitala", "l'hospital").
    # Normalizing these spelling variations and declensions to canonical base stem "hospital"
    # ensures robust retrieval of calculus limit and indeterminate form tasks.
    # GENERALIZATION:
    # Adding comprehensive eponym aliases for mathematical rules guarantees fault-tolerant
    # query understanding across variant orthographies.
    "lhospital": "hospital",
    "lhopital": "hospital",
    "lhopitala": "hospital",
    "lopitala": "hospital",
    "lopital": "hospital",
    "hospitala": "hospital",
    "l'hopital": "hospital",
    "l'hopitala": "hospital",
    "l'hopitalu": "hospital",
    "lhopitalu": "hospital",
    # Physics eponym inflections:
    "lorentza": "lorentz",
    "coulomba": "coulomb",
    "newtona": "newton",
    "faradaya": "faraday",
    "ampera": "ampere",
    "keplera": "kepler",
    "pascala": "pascal",
    "archimedesa": "archimedes",
    "bohra": "bohr",
    "snelliusa": "snellius",
    "snella": "snellius",
    "thomsona": "thomson",
    # Lenz's law spelling variations (reguła Lensza / reguła Lenca / Lenz):
    # RATIONALE & FAILURE MODE SOLVED:
    # Students frequently misspell or decline Emil Lenz's name as "lensza", "lenza", "lenca",
    # or "lenz". Normalizing these spelling variations to canonical base stem "lenz"
    # ensures robust retrieval of electromagnetic induction tasks governed by Lenz's law.
    # GENERALIZATION:
    # Adding comprehensive eponym aliases for physics laws and rules guarantees fault-tolerant
    # query understanding across variant orthographies.
    "lensza": "lenz",
    "lenza": "lenz",
    "lenca": "lenz",
    "lenz": "lenz",
    # Physics eponym inflections & alternative spellings
    # (Einstein, Young/Jong, de Broglie, Planck, Compton):
    # RATIONALE & FAILURE MODE SOLVED:
    # In Polish physics Matura queries, scientific eponyms appear in
    # genitive declensions ("wzór Einsteina" -> einsteina,
    # "doświadczenie Younga" -> younga, "stała Plancka" -> plancka,
    # "rozpraszanie Comptona" -> comptona) or alternative/misspelled
    # forms ("doświadczenie Jonga" -> jongu, "fale de Broglie" ->
    # debroglie / de-broglie / broglie). Normalizing these genitive
    # forms and spelling variants to canonical base stems ensures
    # robust query retrieval against indexed tasks.
    "einsteina": "einstein",
    "einstein": "einstein",
    "younga": "young",
    "young": "young",
    "jongu": "young",
    "jong": "young",
    "debroglie": "broglie",
    "de-broglie": "broglie",
    "broglie": "broglie",
    "plancka": "planck",
    "planck": "planck",
    "comptona": "compton",
    "compton": "compton",
    # Molecular genetics common typo (missing 'y' by analogy to English 'anticodon'):
    "antkodon": "antykodon",
    # Electoral system eponyms (Victor D'Hondt, André Sainte-Laguë, Horst Niemeyer):
    # In Polish electoral law questions, "metoda d'Hondta" is often typed by students without
    # apostrophe as "dhondt" or "dhondta", or in genitive "hondta". Because apostrophes split
    # into whitespace ("d hondta") and "d" is a stopword, normalizing unpunctuated "dhondt" /
    # "dhondta" and inflected "hondta" to base "hondt" ensures parity across all user queries.
    "dhondt": "hondt",
    "dhondta": "hondt",
    "hondta": "hondt",
    "saintelague": "lague",
    "niemeyera": "niemeyer",
    # Computer Science eponyms and spelling variations (Edsger W. Dijkstra shortest path algorithm):
    # Students typing queries with genitive declensions or typos ("dijkstry", "djkstry")
    # are normalized to base stem "dijkstra" to match indexed algorithm tasks.
    "dijkstry": "dijkstra",
    "djkstry": "dijkstra",
    # Chemistry eponyms and spelling/declension variations
    # (Hess's law, Le Chatelier-Braun principle, etc.):
    # RATIONALE & FAILURE MODE SOLVED:
    # In Polish chemical queries, scientific eponyms appear in genitive
    # declensions ("prawa Hessa" -> hessa, "reguła Le Chatelierta" ->
    # chatelierta, "reguła Le Chateliera" -> chateliera, "prawo Brauna" ->
    # brauna) or compact compound spellings ("lechatelier"). Normalizing
    # these genitive forms and variant spellings to their canonical base
    # stems ("hess", "chatelier", "braun") ensures reliable query matching
    # against indexed chemistry task corpus.
    # GENERALIZATION:
    # Adding genitive mapping rules for all major chemical eponyms (Hess,
    # Le Chatelier, Braun, Arrhenius, Brønsted, Mendelejew, Avogadro,
    # Haber, Clapeyron) guarantees fault-tolerant query understanding.
    "hessa": "hess",
    "chatelierta": "chatelier",
    "chateliera": "chatelier",
    "lechatelier": "chatelier",
    "chatelier": "chatelier",
    "brauna": "braun",
    "arrheniusa": "arrhenius",
    "bronsteda": "bronsted",
    "mendelejewa": "mendelejew",
    "avogadra": "avogadro",
    "habera": "haber",
    "clapeyrona": "clapeyron",
    # Organic chemistry eponyms and spelling variants (Markovnikov rule, enantiomer spelling):
    # RATIONALE & FAILURE MODE SOLVED:
    # Students searching for organic chemistry rules and stereochemistry encounter spelling
    # and declension variations ("reguła Markownikowa" -> markownikowa, "markovnikov",
    # "enantiomery" vs "enancjomery"). Normalizing these to canonical forms ("markownikow",
    # "enancjomer") ensures robust matching against indexed organic chemistry tasks.
    "markownikowa": "markownikow",
    "markownikow": "markownikow",
    "markovnikov": "markownikow",
    "markownikova": "markownikow",
    "enantiomery": "enancjomer",
    "enantiomer": "enancjomer",
    "enancjomery": "enancjomer",
    # Chemistry Eponyms: Walther Nernst equation (równanie Nernsta / potencjał Nernsta):
    # RATIONALE & FAILURE MODE SOLVED:
    # In Polish electrochemistry queries, Walther Nernst's name appears in genitive
    # declensions ("równanie Nernsta" -> nernsta). Normalizing genitive "nernsta"
    # to canonical base stem "nernst" ensures reliable matching against indexed
    # electrochemical potential tasks.
    # GENERALIZATION:
    # Adding genitive mapping rules for chemical eponyms guarantees
    # fault-tolerant query understanding.
    "nernsta": "nernst",
    "nernst": "nernst",
    # Probability and statistics scientific eponyms (Thomas Bayes, Jakob Bernoulli):
    # RATIONALE & FAILURE MODE SOLVED:
    # In Polish probability queries, scientific eponyms appear in genitive declensions
    # ("wzór Bayes'a" -> bayesa, "schemat Bernoullego" -> bernoullego). Normalizing these
    # to canonical base stems ("bayes", "bernoulli") ensures robust query retrieval against
    # indexed probability tasks.
    "bayesa": "bayes",
    "bayes'a": "bayes",
    "bayes": "bayes",
    "bernoulliego": "bernoulli",
    "bernoulego": "bernoulli",
    # 19th Century Polish History Eponyms & Historical Figures
    # (November Uprising, January Uprising, Kingdom of Poland, Congress of Vienna):
    # RATIONALE & FAILURE MODE SOLVED:
    # In Polish 19th-century history queries, historical figures and administrative
    # terms appear in genitive declensions and adjectival forms ("dyktator Chłopicki"
    # -> chlopickiego, "generał Skrzynecki" -> skrzyneckiego, "dyktator Langiewicz"
    # -> langiewicza, "Romuald Traugutt" -> traugutta, "Adam Jerzy Czartoryski"
    # -> czartoryskiego, "Andrzej Towiański" -> towianskiego, "Iwan Paskiewicz"
    # -> paskiewicza, "noc paskiewiczowska" -> paskiewiczowska). Normalizing these
    # to canonical base stems ensures robust query matching against indexed history tasks.
    # GENERALIZATION:
    # Adding comprehensive genitive mapping and orthographic aliases guarantees
    # fault-tolerant query understanding across all partition and uprising exam questions.
    "chlopickiego": "chlopicki",
    "chlopickiemu": "chlopicki",
    "skrzyneckiego": "skrzynecki",
    "langiewicza": "langiewicz",
    "traugutta": "traugutt",
    "czartoryskiego": "czartoryski",
    "towianskiego": "towianski",
    "paskiewicza": "paskiewicz",
    "paskiewiczowskiego": "paskiewicz",
    "paskiewiczowska": "paskiewicz",
    "paskiewiczowski": "paskiewicz",
    "wianski": "wienski",
    "wiedeńska": "wienski",
    "wiedeńskie": "wienski",
    "bernoulli": "bernoulli",
    # Geography spelling typos and variants (Gulf Stream ocean current):
    # RATIONALE & FAILURE MODE SOLVED:
    # Students frequently misspell "golfstrom" with an intrusive 'h' ("gholfstrom") or use English
    # spelling ("gulfstream"). Normalizing these variants to canonical "golfstrom" ensures tasks
    # mentioning the Gulf Stream are reliably matched.
    "gholfstrom": "golfstrom",
    "gulfstream": "golfstrom",
}

#: Technical, astronomical, literary, and inflectional synonym expansions for concept stems.
#: Canonical dictionary defined in ``nlq.SYNONYM_EXPANSIONS`` and shared with ``rerank.py``.
_SYNONYM_EXPANSIONS: dict[str, tuple[str, ...]] = nlq.SYNONYM_EXPANSIONS

#: Conceptual and method keywords in exam queries (theorems, formulas, rules, methods).
#: Questions testing these concepts often mention them in topics or worked solutions
#: rather than the problem statement itself ("Wyznacz parametr m..." vs "Wzory Viète'a",
#: "Wyznacz równanie prostej prostopadłej..." vs "współczynnik kierunkowy",
#: "Wyznacz styczną do wykresu..." vs "pochodna funkcji",
#: "Wyznacz wymiary pudełka o największej objętości..." vs "zadanie optymalizacyjne",
#: "Oblicz ogniskową soczewki..." vs "równanie soczewki",
#: "Wyznacz położenie obrazu za pomocą promieni..." vs "konstrukcja obrazu",
#: "Oblicz częstotliwość drgań obwodu LC..." vs "rezonans napięć",
#: "Wyznacz kąt ugięcia wiązki..." vs "siatka dyfrakcyjna",
#: "Opisz kolejne etapy cyklu PCR..." vs "etapy reakcji łańcuchowej polimerazy").
_CONCEPT_PREFIXES = (
    "wzor", "twierdzen", "zasad", "regul", "praw", "metod",
    "schemat", "postac", "wlasnosc", "tozsamosc", "definicj",
    "pochodn", "kierunkow", "optymalizac",
    # Mathematical equations & physical formulas / optical constructions / wave phenomena:
    "rownan", "konstrukcj", "rezonans", "dyfrakc", "interferenc",
    # Biological stages, cycles, and genetic engineering techniques:
    "etap", "cykl", "technic", "technik", "transformacj", "transkrypcj", "translacj",
    # Constitutional law, legal procedures, and electoral systems (WOS):
    # Questions testing constitutional principles, legal remedies, or electoral mechanics often
    # discuss specific statutes or court cases. Flagging these concepts prioritizes blended matching
    # over pure text substring matches.
    "ordynacj", "procedur", "instytucj", "konwencj", "skarg", "kasacj", "immunitet", "kadencj",
)


def _has_concept_keyword(tokens: list[str]) -> bool:
    """True if query contains a conceptual or method keyword."""
    return any(t.startswith(_CONCEPT_PREFIXES) for t in tokens)

#: A vocational code typed without separators ("elm02", "inf03", "ee08").
_VOC_CODE_TOKEN_RE = re.compile(r"^([a-z]{2,4})(\d{1,3})$")


def _expand_code_tokens(tokens: list[str]) -> list[str]:
    """Split glued qualification codes so ``elm02`` behaves like ``elm 02``,

    and normalize unhyphenated compound lektura titles (e.g. ``nieboska`` -> ``nie boska``).
    """
    out: list[str] = []
    for token in tokens:
        match = _VOC_CODE_TOKEN_RE.match(token)
        if match and match.group(1) in vocational.QUERY_TOKENS:
            out.extend((match.group(1), match.group(2).zfill(2)))
        elif token in ("nieboska", "nieboskiej", "nieboski", "nieboskie"):
            # "Nie-Boska komedia" is normalized to "nie boska komedia" in the text layer
            # (hyphens replaced by spaces). Splitting unhyphenated "nieboska" into "nie", "boska"
            # aligns the query tokens with the indexed text vector.
            form = (
                "boska" if token == "nieboska"
                else "boskiej" if token == "nieboskiej"
                else "boski"
            )
            out.extend(("nie", form))
        else:
            out.append(token)
    return out


def _glued_code(token: str) -> str | None:
    """The token itself if it is a dot-less qualification code, else ``None``.

    Covers both ``elm05``/``ee08`` (multi-letter) and the old-formula
    single-letter codes ``m11``/``a01``/``e08`` that `_expand_code_tokens`
    deliberately leaves glued (a bare letter is too ambiguous to split).
    """
    match = re.fullmatch(r"([a-z]{1,4})(\d{1,3})", token)
    if not match:
        return None
    prefix, digits = match.group(1), match.group(2)
    if prefix in vocational.QUERY_TOKENS:
        return token
    # Old-formula single-letter codes are always two digits ("a14", "m15"); a
    # one-digit token like "a1"/"m1" is not a code (it would match A.14/M.1x).
    if prefix in vocational.SINGLE_LETTERS and len(digits) >= 2:
        return token
    return None


def _parse_hints(tokens: list[str]) -> dict[str, Any]:  # noqa: C901
    """Detect metadata terms in a query so they can be boosted (not just matched)."""
    hints: dict[str, Any] = {"year": None, "level": None, "category": None,
                             "subject": None, "variant": None, "month": None}
    level_context = _has_level_context(tokens)
    for i, token in enumerate(tokens):
        if hints["year"] is None and _YEAR_TOKEN.match(token):
            hints["year"] = int(token)
        elif hints["level"] is None and token in _LEVEL_TOKENS:
            if token in _AMBIGUOUS_LEVEL_TOKENS and not level_context:
                continue
            hints["level"] = _LEVEL_TOKENS[token]
        elif token in _CATEGORY_TOKENS:
            canon = _CATEGORY_TOKENS[token]
            if (hints["category"] is None
                    or (hints["category"] == "matura" and canon != "matura")
                    # A real exam family beats the "probna" session word.
                    or (hints["category"] == "probna" and canon in _EXAM_FAMILIES)):
                hints["category"] = canon
        elif token in _SUBJECT_TOKENS:
            subject = _SUBJECT_TOKENS[token]
            if hints["subject"] is None or subject.startswith(f"{hints['subject']}-"):
                hints["subject"] = subject
        elif hints["variant"] is None and token in _VARIANT_TOKENS:
            hints["variant"] = _VARIANT_TOKENS[token]
        elif (hints["month"] is None
              and (token in _MONTH_TOKENS or token in _MONTH_ALIASES)
              and not _is_calendar_date_month(tokens, i)):
            hints["month"] = _MONTH_ALIASES.get(token, token)
    if "informator" in tokens:
        if _INFORMATOR_FORMS & set(tokens):
            hints["category"] = "informator-maturalny"
        elif _INFORMATOR_ZAWODOWY_FORMS & set(tokens):
            hints["category"] = "informator-zawodowy"

    # Qualification codes (e.g. inf03, ee08, m11, a01) in tokens imply egzamin-zawodowy.
    for i, tok in enumerate(tokens):
        glued = _glued_code(tok)
        if glued:
            hints["subject"] = glued
            if hints["category"] is None:
                hints["category"] = "egzamin-zawodowy"
            break
        if tok in vocational.QUERY_TOKENS:
            nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
            if re.fullmatch(r"\d{1,3}", nxt):
                hints["subject"] = f"{tok}{nxt.zfill(2)}"
                if hints["category"] is None:
                    hints["category"] = "egzamin-zawodowy"
                break

    # Vocational trade or practical/written exam form implies egzamin-zawodowy.
    trade, _ = vocational.find_trade(tokens)
    has_voc_form = any(
        t.startswith(("praktyczn", "pisemn")) and not t.endswith("ie")
        for t in tokens
    )
    if hints["category"] is None and (trade or has_voc_form):
        hints["category"] = "egzamin-zawodowy"
    if trade and hints["subject"] is None:
        hints["subject"] = trade.codes[0]

    return hints


def _split_query_tokens(
    tokens: list[str],
    trade_tokens: set[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Split into (metadata, content) tokens; year is filtered separately.

    A 1-2 digit token next to a vocational symbol is part of the code:
    ``elm 02`` / ``elm 2`` both mean arkusz ELM.02, so the number rides with
    the metadata instead of matching task text.
    """
    if trade_tokens is None:
        _, found_trade_toks = vocational.find_trade(tokens)
        trade_tokens = set(found_trade_toks)
    symbols = set(tokens) & vocational.QUERY_TOKENS
    numeric_meta = {
        t for t in tokens
        if symbols and t.isdigit() and 1 <= len(t) <= 2
    }
    # Old-formula single-letter codes stay glued ("m11", "a01"); treat them as
    # metadata so they anchor on `paper_id` instead of matching task text.
    glued_single = {
        t for t in tokens
        if re.fullmatch(r"[a-z]\d{2}", t) and t[0] in vocational.SINGLE_LETTERS
    }
    cal_date_indices = {
        i for i, t in enumerate(tokens)
        if (t in _MONTH_TOKENS or t in _MONTH_ALIASES) and _is_calendar_date_month(tokens, i)
    }
    recognized = (
        set(_META_CANON) | _MONTH_TOKENS | set(_MONTH_ALIASES)
        | numeric_meta | glued_single | trade_tokens
    )
    # "podstawa"/"rozszerzenie" are only the level when the query gives context
    # (subject, exam family, month or year); otherwise they are content words
    # ("podstawa logarytmu").
    if set(tokens) & _AMBIGUOUS_LEVEL_TOKENS and not _has_level_context(tokens):
        recognized -= _AMBIGUOUS_LEVEL_TOKENS
    informator = "informator" in tokens
    meta = []
    for i, t in enumerate(tokens):
        if i in cal_date_indices:
            continue
        if informator and t in _INFORMATOR_ZAWODOWY_FORMS:
            meta.append("zawodowy")
        elif t in recognized:
            meta.append("maturalny" if informator and t in _INFORMATOR_FORMS
                        else _META_CANON.get(t, _MONTH_ALIASES.get(t, t)))
        elif t in trade_tokens:
            meta.append(t)
    if "matura" in meta and (_SPECIFIC_CATEGORIES & set(meta) or informator):
        meta = [t for t in meta if t != "matura"]
    meta = list(dict.fromkeys(meta))
    text = [
        t for i, t in enumerate(tokens)
        if i in cal_date_indices or (
            t not in recognized
            and t not in trade_tokens
            and not _YEAR_TOKEN.match(t)
            and (
                t not in _STOPWORDS
                or (
                    t == "i"
                    and i > 0
                    and tokens[i - 1] in ("cz", "czesc", "czesci", "akt", "tom", "dziady")
                )
                or (
                    # "Godzina W" (17:00 on 1 August 1944, outbreak of Warsaw Uprising) is a pivotal
                    # historical entity, not the preposition "w". Preserving "w" when immediately
                    # preceded by "godzina"/"godzinie" prevents dropping the cryptonym.
                    t == "w"
                    and i > 0
                    and tokens[i - 1].startswith("godzin")
                )
            )
            and not nlq.is_instruction(t)
            and not (informator and t in _INFORMATOR_ZAWODOWY_FORMS)
        )
    ]
    if meta:
        nav = set(_ARKUSZ_TOKENS) | _TASK_TOKENS
        for i, token in enumerate(tokens):
            if token == "egzamin":
                neighbours = {tokens[j] for j in (i - 1, i + 1) if 0 <= j < len(tokens)}
                if neighbours & set(_CATEGORY_TOKENS):
                    nav.add("egzamin")
        text = [t for t in text if t not in nav]
    return meta, text


#: Historical and constitutional acronyms and short tokens that must match strictly as exact tokens
#: rather than appending the prefix wildcard ':*'.
#: In Polish full-text search, a 2-3 letter wildcard like 'ak:*' matches over 13,000 words
#: ('akceptacja', 'akcja', 'akt', 'aktywność'), 'kor:*' matches over 15,000 words,
#: 'tk:*' matches nearly 3,000 words ('tkanka', 'tkanina', 'tkwić'), and 'sn:*' matches
#: over 2,400 words ('snop', 'śniadanie'). Restricting them to exact matches prevents
#: catastrophic full-text wildcard bloating and preserves precision for state organs.
_EXACT_ACRONYMS: frozenset[str] = frozenset({
    # Historical organizations, regimes, and underground formations:
    "ak", "kor", "ub", "sb", "prl", "pzpr", "ppr", "psl",
    "nsz", "win", "bbwr", "zsrr", "zssr", "al", "gl", "bch",
    "ropco", "kpn", "zomo", "ormo", "w",
    # Constitutional organs, courts, regulatory bodies, and international tribunals (WOS):
    # Trybunał Konstytucyjny (TK), Sąd Najwyższy (SN), Naczelny Sąd Administracyjny (NSA),
    # Rzecznik Praw Obywatelskich (RPO), Rzecznik Praw Dziecka (RPD), KRS, PKW, KRRiT,
    # Najwyższa Izba Kontroli (NIK), Europejski Trybunał Praw Człowieka (ETPC / ETPCz),
    # Trybunał Sprawiedliwości UE (TSUE), Międzynarodowy Trybunał Karny (MKT),
    # Unia Europejska (UE), Organizacja Narodów Zjednoczonych (ONZ).
    "rpo", "etpc", "etpcz", "tk", "sn", "krs", "pkw", "krrit",
    "rpd", "nsa", "nik", "tsue", "ue", "onz", "mkt", "nato",
})


def _tsq_term(t: str) -> str:
    stem = nlq.token_stem(t)
    synonyms = _SYNONYM_EXPANSIONS.get(stem)
    if synonyms:
        terms = [
            s if s in _EXACT_ACRONYMS else f"{s}:*"
            for s in synonyms
        ]
        return f"({' | '.join(terms)})"
    if stem in _EXACT_ACRONYMS:
        return stem
    return f"{stem}:*" if stem else f"{t}:*"


def _tsq_and(items: list[str]) -> str:
    return " & ".join(_tsq_term(t) for t in items)


def _tsq_or(items: list[str]) -> str:
    return " | ".join(_tsq_term(t) for t in items)


def _tsq_exact(items: list[str]) -> str:
    return " & ".join(items)


def _phrase_tsquery(phrase: str) -> str:
    """Adjacency tsquery for a quoted phrase, tolerant of inflection.

    ``"ciag geometryczny"`` becomes ``ciag:* <-> geometryczn:*`` so the words
    must be adjacent (and their inflections still match). A one-word phrase is
    just a required term.
    """
    terms = [nlq.token_stem(t) for t in normalize.search_tokens(phrase)]
    terms = [t for t in terms if t]
    if not terms:
        return ""
    if len(terms) == 1:
        return _tsq_term(terms[0])
    return " <-> ".join(f"{t}:*" for t in terms)


def _blended_and_cond(tokens: list[str]) -> tuple[list[str], list[Any]]:
    """Conditions requiring each token to match in text_vec, meta_vec or solution_vec."""
    conds: list[str] = []
    vals: list[Any] = []
    for tok in tokens:
        conds.append(
            "(text_vec @@ to_tsquery('simple', %s) OR "
            "meta_vec @@ to_tsquery('simple', %s) OR "
            "solution_vec @@ to_tsquery('simple', %s))"
        )
        term = _tsq_term(tok)
        vals.extend([term, term, term])
    return conds, vals


def _build_attempts(  # noqa: C901
    meta_tokens: list[str], text_tokens: list[str]
) -> list[tuple[list[str], list[str], list[Any], str | None]]:
    """Ordered (conditions, coverage, params, rank_tsq) query attempts.

    ``rank_tsq`` is the content tsquery used for text ranking (None for the
    bare-metadata attempt, where no content constraint is implied).
    """
    attempts: list[tuple[list[str], list[str], list[Any], str | None]] = []

    def add(conds: list[str], coverage: list[str], vals: list[Any],
            rank_tsq: str | None) -> None:
        attempts.append((conds, coverage, vals, rank_tsq))

    meta_cond = "meta_vec @@ to_tsquery('simple', %s)"
    text_cond = "text_vec @@ to_tsquery('simple', %s)"
    meta_and = _tsq_exact(meta_tokens) if meta_tokens else ""

    if text_tokens:
        anchors = [t for t in text_tokens if nlq.is_domain_anchor(t)]
        others = [t for t in text_tokens if not nlq.is_domain_anchor(t)]
        has_concept = _has_concept_keyword(text_tokens)
        text_and = _tsq_and(text_tokens)
        blended_conds, blended_vals = _blended_and_cond(text_tokens)

        # When the query asks for a conceptual method/formula ("wzory Viète'a",
        # "twierdzenie Pitagorasa") or a specific domain anchor/eponym ("viete'a",
        # "bernoulli"), questions frequently test the concept without literal mention
        # in the task prompt (they are tagged in topics or demonstrated in worked solutions).
        # Prioritizing blended matching ensures solutions and topics are retrieved
        # and ranked by domain relevance, avoiding accidental text false-positives.
        if has_concept or (anchors and not others):
            if meta_tokens:
                add([meta_cond, *blended_conds], text_tokens, [meta_and, *blended_vals], text_and)
            add(blended_conds, text_tokens, blended_vals, text_and)

        # 1. Full AND match (all content tokens).
        if meta_tokens:
            add([meta_cond, text_cond], text_tokens, [meta_and, text_and], text_and)
        add([text_cond], text_tokens, [text_and], text_and)

        # 2. Blended cross-field match for general multi-token queries:
        if not (has_concept or (anchors and not others)):
            if meta_tokens:
                add([meta_cond, *blended_conds], text_tokens, [meta_and, *blended_vals], text_and)
            add(blended_conds, text_tokens, blended_vals, text_and)

        # 3. When distinct domain anchor terms co-occur with generic/modifier tokens,
        # structured relaxation requires the domain anchor to be present:
        if anchors and others:
            anchor_and = _tsq_and(anchors)
            other_or = _tsq_or(others)
            anchor_other = f"({anchor_and}) & ({other_or})"
            if meta_tokens:
                add([meta_cond, text_cond], text_tokens, [meta_and, anchor_other], anchor_other)
            add([text_cond], text_tokens, [anchor_other], anchor_other)

            # Blended anchor match
            blended_anchor_conds, blended_anchor_vals = _blended_and_cond(anchors)
            if meta_tokens:
                add([meta_cond, *blended_anchor_conds], anchors,
                    [meta_and, *blended_anchor_vals], anchor_and)
            add(blended_anchor_conds, anchors, blended_anchor_vals, anchor_and)

            # Anchor-only match: ALL domain anchors together must appear in text.
            # (Note: generic category nouns are in `others`, so this requires all
            # specific anchors together and NEVER falls back to bare generic nouns).
            if meta_tokens:
                add([meta_cond, text_cond], anchors, [meta_and, anchor_and], anchor_and)
            add([text_cond], anchors, [anchor_and], anchor_and)

        # 4. When multiple domain anchors co-occur, test pairs of anchors
        if len(anchors) >= 2:
            pairs_added = 0
            for i, a1 in enumerate(anchors):
                for a2 in anchors[i + 1:]:
                    pair_conds, pair_vals = _blended_and_cond([a1, a2])
                    pair_tsq = f"({_tsq_term(a1)}) & ({_tsq_term(a2)})"
                    if meta_tokens:
                        add([meta_cond, *pair_conds], [a1, a2], [meta_and, *pair_vals], pair_tsq)
                    add(pair_conds, [a1, a2], pair_vals, pair_tsq)
                    pairs_added += 1
                    if pairs_added >= 6:
                        break
                if pairs_added >= 6:
                    break

        # 5. When domain anchors co-occur with generic/modifier tokens and neither all
        # anchors nor anchor pairs matched, test each specific anchor with the modifiers.
        #
        # RATIONALE & FAILURE MODE SOLVED:
        # In queries like "estryfikacja kwas salicylowy aspiryna", "estryfikacja", "salicylowy",
        # and "aspiryna" are specific domain anchors, while "kwas" is a generic modifier.
        # If no single question contains multiple specific anchors together (e.g. esterification
        # of salicylic acid is covered in one task, while general esterification of carboxylic
        # acids is in another), testing each specific anchor combined with the modifiers (e.g.
        # "estryfikacja" + "kwas") retrieves the relevant domain tasks (like esterification
        # mechanisms of carboxylic acids) while STRICTLY preventing the engine from dropping
        # the specific anchor and matching bare "kwas" across hundreds of unrelated questions.
        if anchors and others:
            for a in anchors:
                anchor_others_conds, anchor_others_vals = _blended_and_cond([a, *others])
                anchor_others_tsq = f"({_tsq_term(a)}) & ({_tsq_and(others)})"
                if meta_tokens:
                    add([meta_cond, *anchor_others_conds], [a, *others],
                        [meta_and, *anchor_others_vals], anchor_others_tsq)
                add(anchor_others_conds, [a, *others], anchor_others_vals, anchor_others_tsq)

        # 6. Test individual domain anchors alone across fields before any generic OR fallback.
        if anchors:
            for a in anchors:
                single_conds, single_vals = _blended_and_cond([a])
                single_tsq = _tsq_term(a)
                if meta_tokens:
                    add([meta_cond, *single_conds], [a], [meta_and, *single_vals], single_tsq)
                add(single_conds, [a], single_vals, single_tsq)

        # 7. Only fall back to an unconstrained OR when NO domain anchors were present in the query.
        # If the user queried domain anchors, matching questions without ANY domain anchor
        # violates user intent and drowns results in noise.
        if not anchors and len(text_tokens) >= 2 and not has_concept:
            text_or = _tsq_or(text_tokens)
            if meta_tokens:
                add([meta_cond, text_cond], text_tokens, [meta_and, text_or], text_or)
            add([text_cond], text_tokens, [text_or], text_or)
    elif meta_tokens:
        add([meta_cond], [], [meta_and], None)
    return attempts


Attempt = tuple[list[str], list[str], list[Any], "str | None"]


def _partition_attempts(attempts: list[Attempt]) -> tuple[list[Attempt], Attempt | None]:
    primary: list[Attempt] = []
    meta_only: Attempt | None = None
    for att in attempts:
        if len(att[0]) == 1 and "meta_vec" in att[0][0]:
            meta_only = att
        else:
            primary.append(att)
    return primary, meta_only


def _apply_matching_strategy(primary: list[Attempt], text_tokens: list[str],
                             strategy: str, frequencies: dict[str, int]) -> list[Attempt]:
    """Restrict/reorder attempts per Meilisearch's ``matchingStrategy``.

    ``all`` keeps only the attempts that require every content token (no term is
    ever dropped); ``frequency`` keeps every attempt but tries the ones dropping
    the most common query words first. ``last`` (the default) leaves the
    pipeline's historical progressive relaxation untouched.
    """
    if strategy == "all" and text_tokens:
        full_and = _tsq_and(text_tokens)
        strict = [att for att in primary if att[3] == full_and]
        return strict or primary
    if strategy == "frequency" and frequencies:
        return matching.order_by_frequency(primary, text_tokens, frequencies)
    return primary


#: Weight of the word_similarity() term in the rank. It is the only expensive
#: term (a trigram pass over each match's whole text), and as similarity lies in
#: [0, 1] it can lift a row by at most this much, which _run_attempt uses to
#: skip it for rows that can't reach the requested page.
_SIMILARITY_WEIGHT = 1.0
#: Up to this many candidate rows the full rank fetches them by primary key;
#: beyond it, re-checking base inline is cheaper than a huge ``id = ANY``.
_PRUNE_MAX_IDS = 5000
#: Above this many matches the cheap pass costs about as much as it saves
#: (scores bunch together, so few rows can be skipped): rank them all directly.
_PRUNE_MAX_MATCHES = 25000


def _rank_sql(rank_tsq: str | None, coverage: list[str], hints: dict[str, Any],
              rank_years: list[int], rank_subjects: list[str],
              similarity: bool = True, solution_rank: bool = True) -> tuple[str, list[Any]]:
    # Content relevance dominates; metadata exact-matches add a flat bonus.
    # Without similarity/solution_rank this is the cheaper score used to
    # pre-select candidates for broad queries (text relevance stays).
    parts: list[str] = []
    params: list[Any] = []
    if rank_tsq:
        parts.append("ts_rank_cd(text_vec, to_tsquery('simple', %s), 2) * 3.0")
        params.append(rank_tsq)
    if rank_tsq and solution_rank:
        parts.append("ts_rank_cd(solution_vec, to_tsquery('simple', %s), 2) * 2.0")
        params.append(rank_tsq)
    for token in coverage:
        is_anchor = nlq.is_domain_anchor(token)
        term = _tsq_term(token)
        weight_text = 1.8 if is_anchor else 0.8
        weight_meta = 1.5 if is_anchor else 0.8
        weight_sol = 1.0 if is_anchor else 0.5
        parts.append(
            f"CASE WHEN text_vec @@ to_tsquery('simple', %s) THEN {weight_text} ELSE 0 END"
        )
        params.append(term)
        parts.append(
            f"CASE WHEN meta_vec @@ to_tsquery('simple', %s) THEN {weight_meta} ELSE 0 END"
        )
        params.append(term)
        parts.append(
            f"CASE WHEN solution_vec @@ to_tsquery('simple', %s) THEN {weight_sol} ELSE 0 END"
        )
        params.append(term)
    if rank_tsq and similarity:
        parts.append(f"word_similarity(%s, text_norm) * {_SIMILARITY_WEIGHT}")
        params.append(" ".join(coverage))
    parts += [
        "CASE WHEN year = ANY(%s) THEN 2.0 ELSE 0 END",
        "CASE WHEN level = %s THEN 1.2 ELSE 0 END",
        "CASE WHEN category = %s THEN 1.0 ELSE 0 END",
        "CASE WHEN subject = ANY(%s) THEN 2.5 WHEN %s AND subject IS NOT NULL THEN -2.0 ELSE 0 END",
        "CASE WHEN variant = %s THEN 0.5 ELSE 0 END",
        "CASE WHEN month = %s THEN 1.0 ELSE 0 END",
    ]
    has_target_subjects = bool(rank_subjects)
    params += [rank_years, hints["level"], hints["category"], rank_subjects, has_target_subjects,
               hints["variant"], hints["month"]]
    return "(" + " + ".join(parts) + ")", params


def _similarity_prune(cur: psycopg.Cursor, clause_sql: str, values: list[Any], found: int,
                      depth: int, rank_tsq: str | None, coverage: list[str],
                      hints: dict[str, Any], rank_years: list[int],
                      rank_subjects: list[str]) -> tuple[str, list[Any]]:
    """Extra WHERE limiting the full rank to rows that can make the page.

    The rank without the word_similarity() term ("base") is cheap. The
    `depth`-th best base (page end) bounds the result: similarity adds at most
    _SIMILARITY_WEIGHT, so a row whose base is lower than that minus the weight
    ranks below `depth` rows and can't appear on the page. One pass computes
    base for every match and returns that bound plus, when there are few, the
    ids of the rows that can; the full rank then runs on those alone. Same
    results, a fraction of the work for common terms (thousands of matches).
    Rows without text_norm have a NULL rank, which sorts first, so they are
    always kept.
    """
    if not rank_tsq or found <= depth or found > _PRUNE_MAX_MATCHES:
        return "", []
    base, bparams = _rank_sql(rank_tsq, coverage, hints, rank_years, rank_subjects,
                              similarity=False)
    # The bound sits a hair low: base and the full rank are summed in a
    # different order, so they may differ in the last floating-point bits.
    cur.execute(
        f"WITH b AS (SELECT id, {base} AS base, text_norm IS NULL AS no_text "
        f"FROM questions{clause_sql}), "
        "k AS (SELECT base - %s AS bound FROM b ORDER BY base DESC LIMIT 1 OFFSET %s), "
        "c AS (SELECT id FROM b WHERE no_text OR base >= (SELECT bound FROM k)) "
        "SELECT (SELECT bound FROM k), "
        "CASE WHEN (SELECT count(*) FROM c) <= %s THEN (SELECT array_agg(id) FROM c) END",
        [*bparams, *values, _SIMILARITY_WEIGHT + 1e-6, depth - 1, _PRUNE_MAX_IDS])
    bound, ids = cur.fetchone()
    if ids is not None:
        return " AND id = ANY(%s)", [ids]
    if bound is None:
        return "", []
    # Too many candidates for a primary-key lookup to pay off (common terms
    # whose matches all score alike): filter on base inline instead.
    return f" AND (({base}) >= %s OR text_norm IS NULL)", [*bparams, float(bound)]


#: Ranked result ids kept per attempt: the first _CANDIDATES rows of a search are
#: ranked once, then every page up to that depth is a 20-row fetch by id.
_CANDIDATES = 200
#: Up to this many matches the ranking is exact; beyond it the cheap score
#: pre-selects _PRESELECT rows and only those get the full (expensive) rank.
_EXACT_MAX = 3000
_PRESELECT = 1000
_RANK_CACHE_TTL = 600.0
_RANK_CACHE_MAX = 512
_rank_cache: OrderedDict[tuple[Any, ...], tuple[float, Any]] = OrderedDict()
_rank_cache_lock = threading.Lock()


#: A content word this frequent ("zadanie" ~240k occurrences, "liczba" ~26k)
#: barely narrows a search but makes it match (and rank) tens of thousands of
#: rows; next to other content words it is not required.
_COMMON_TOKEN_N = 20000


def _drop_common_tokens(text_tokens: list[str],
                        cur: psycopg.Cursor | None = None) -> list[str]:
    """Drop very common words when the query has other content words.

    Takes an optional existing cursor so a caller already inside a pooled
    connection (the typo-correction retry) reuses it instead of acquiring a
    second connection from the pool.
    """
    if len(text_tokens) < 2:
        return text_tokens
    sql = "SELECT token, n FROM search_token WHERE token = ANY(%s)"
    try:
        if cur is None:
            with db.pooled() as conn:
                rows = conn.execute(sql, (text_tokens,)).fetchall()
        else:
            cur.execute(sql, (text_tokens,))
            rows = cur.fetchall()
    except psycopg.Error:
        return text_tokens
    common = {token for token, n in rows if n > _COMMON_TOKEN_N}
    kept = [token for token in text_tokens if token not in common]
    return kept or text_tokens


def _token_frequencies(text_tokens: list[str]) -> dict[str, int]:
    """Corpus occurrence count per content token, for the ``frequency`` strategy."""
    if not text_tokens:
        return {}
    try:
        with db.pooled() as conn:
            rows = conn.execute(
                "SELECT token, n FROM search_token WHERE token = ANY(%s)",
                (text_tokens,),
            ).fetchall()
    except psycopg.Error:
        return {}
    return {token: int(n) for token, n in rows}


def _cache_get(key: tuple[Any, ...]) -> Any:
    with _rank_cache_lock:
        hit = _rank_cache.get(key)
        if hit is not None and time.monotonic() - hit[0] < _RANK_CACHE_TTL:
            _rank_cache.move_to_end(key)
            return hit[1]
    return None


def _cache_put(key: tuple[Any, ...], value: Any) -> None:
    with _rank_cache_lock:
        _rank_cache[key] = (time.monotonic(), value)
        _rank_cache.move_to_end(key)
        while len(_rank_cache) > _RANK_CACHE_MAX:
            _rank_cache.popitem(last=False)


def _cached_count(cur: psycopg.Cursor, clause_sql: str, values: list[Any]) -> int:
    key = ("count", clause_sql, repr(values))
    found = _cache_get(key)
    if found is None:
        cur.execute(f"SELECT count(*) FROM questions{clause_sql}", values)
        found = int(cur.fetchone()[0])
        _cache_put(key, found)
    return found


def _ranked_ids(cur: psycopg.Cursor, clause_sql: str, values: list[Any], found: int,
                expr: str, rparams: list[Any], rank_tsq: str | None, coverage: list[str],
                hints: dict[str, Any], rank_years: list[int],
                rank_subjects: list[str]) -> list[str]:
    """Ids of the top _CANDIDATES matches in rank order (cached for a few minutes).

    Up to _EXACT_MAX matches the order is exact, so every page equals the plain
    ``ORDER BY rank LIMIT/OFFSET`` query. A broader search (tens of thousands of
    matches for a common word) would otherwise compute the expensive terms —
    ts_rank_cd over two tsvectors and word_similarity over the whole text — for
    every match; there the cheap per-token/metadata score picks the _PRESELECT
    best matches first and only those get the full rank.
    """
    key = ("rank", clause_sql, repr(values), expr, repr(rparams))
    cached = _cache_get(key)
    if cached is not None:
        return cached
    order = " DESC, year DESC, paper_id, sort ASC, id"
    if found <= _EXACT_MAX:
        # Exact: the similarity term can't lift rows below the bound into the top.
        prune_sql, prune_params = _similarity_prune(
            cur, clause_sql, values, found, _CANDIDATES, rank_tsq, coverage, hints,
            rank_years, rank_subjects)
        cur.execute(f"SELECT id FROM questions{clause_sql}{prune_sql} "
                    f"ORDER BY {expr}{order} LIMIT %s",
                    [*values, *prune_params, *rparams, _CANDIDATES])
    else:
        light, lparams = _rank_sql(rank_tsq, coverage, hints, rank_years, rank_subjects,
                                   similarity=False, solution_rank=False)
        cur.execute(f"SELECT id FROM questions{clause_sql} ORDER BY {light}{order} LIMIT %s",
                    [*values, *lparams, _PRESELECT])
        candidates = [row[0] for row in cur.fetchall()]
        cur.execute(f"SELECT id FROM questions WHERE id = ANY(%s) ORDER BY {expr}{order} "
                    "LIMIT %s", [candidates, *rparams, _CANDIDATES])
    ranked = [row[0] for row in cur.fetchall()]
    _cache_put(key, ranked)
    return ranked


def _run_attempt(cur: psycopg.Cursor, clauses: list[str], filter_values: list[Any],
                 sort: str, limit: int, offset: int, attempt: Attempt,
                 hints: dict[str, Any], rank_years: list[int],
                 rank_subjects: list[str]) -> tuple[int, list[Any]]:
    conds, coverage, vals, rank_tsq = attempt
    where = [*clauses, *conds]
    values = [*filter_values, *vals]
    clause_sql = " WHERE " + " AND ".join(where)
    found = _cached_count(cur, clause_sql, values)
    if not found:
        return 0, []
    # Fetch exactly one page: the in-process reranker reorders it, but a wider
    # window with SQL OFFSET would make pages overlap (an item could appear on
    # two pages and another on none).
    fetch = limit
    # text_norm/meta_norm ride along for the in-process reranker.
    if sort != "year":
        expr, rparams = _rank_sql(rank_tsq, coverage, hints, rank_years, rank_subjects)
        # Page 1 of a moderate search is fastest as a plain top-N query; the
        # ranked-id cache pays off for later pages and for broad searches.
        if offset + fetch <= _CANDIDATES and (offset > 0 or found > _EXACT_MAX):
            ranked = _ranked_ids(cur, clause_sql, values, found, expr, rparams,
                                 rank_tsq, coverage, hints, rank_years, rank_subjects)
            page = ranked[offset:offset + fetch]
            if not page:
                return found, []
            cur.execute(
                f"SELECT {SELECT_COLUMNS}, {expr} AS rank, text_norm, meta_norm "
                "FROM questions WHERE id = ANY(%s)"
                " ORDER BY rank DESC, year DESC, paper_id, sort ASC, id",
                [*rparams, page],
            )
            return found, cur.fetchall()
        prune_sql, prune_params = _similarity_prune(
            cur, clause_sql, values, found, fetch + offset, rank_tsq, coverage, hints,
            rank_years, rank_subjects)
        cur.execute(
            f"SELECT {SELECT_COLUMNS}, {expr} AS rank, text_norm, meta_norm "
            f"FROM questions{clause_sql}{prune_sql}"
            " ORDER BY rank DESC, year DESC, paper_id, sort ASC, id LIMIT %s OFFSET %s",
            [*rparams, *values, *prune_params, fetch, offset],
        )
    else:
        cur.execute(
            f"SELECT {SELECT_COLUMNS}, 0 AS rank, text_norm, meta_norm "
            f"FROM questions{clause_sql}"
            " ORDER BY year DESC, paper_id, sort ASC, id LIMIT %s OFFSET %s",
            [*values, fetch, offset],
        )
    return found, cur.fetchall()


#: Columns the ``?count=`` aggregate may group by (allowlist, so the column
#: name can be interpolated safely). ``topic`` is handled separately because a
#: question can carry several comma-separated topics.
#: ``year = 0`` is the importers' unknown-year placeholder: count it with the
#: other missing values (the ``""`` bucket), not as a year called "0".
_COUNT_FIELDS = {
    "subject": "subject", "category": "category", "level": "level",
    "year": "NULLIF(year, 0)", "month": "month", "ptype": "ptype", "variant": "variant",
    "difficulty": "difficulty", "method": "solution_method",
}


def _count_label(field: str, value: Any) -> str:
    if value is None:
        return ""
    if field == "subject":
        return _subject_label(str(value))
    if field == "category":
        return CATEGORY_LABELS.get(str(value), str(value))
    if field == "month":
        return _MONTH_PL.get(str(value), str(value))
    if field == "difficulty":
        try:
            level = int(value)
            if 0 <= level < len(DIFFICULTY_LABELS):
                return DIFFICULTY_LABELS[level]
        except (ValueError, TypeError):
            pass
        return str(value)
    if field == "method":
        return METHOD_LABELS.get(str(value), str(value).replace("_", " "))
    if field == "ptype":
        return PTYPE_LABELS.get(str(value), str(value))
    return str(value)


def _count_groups(cur: psycopg.Cursor, clauses: list[str], values: list[Any],
                  field: str, limit: int = 100) -> list[dict[str, Any]]:
    """Value counts for *field* over the set matched by *clauses*."""
    where = " AND ".join(clauses) if clauses else "TRUE"
    if field == "topic":
        # Case-merge topics exactly like the facets list (lower + mode label),
        # so count=topic and the filter dropdown agree.
        cur.execute(
            "SELECT mode() WITHIN GROUP (ORDER BY t.topic) AS label, count(*) "
            "FROM questions, "
            "LATERAL unnest(string_to_array(topics, ', ')) AS t(topic) "
            f"WHERE {where} AND topics IS NOT NULL AND topics <> '' "
            "GROUP BY lower(t.topic) ORDER BY 2 DESC, 1 LIMIT %s", [*values, limit])
        return [{"id": r[0], "label": r[0], "count": int(r[1])} for r in cur.fetchall()]
    if field == "subject":
        # Aggregate every vocational-code subject under egzamin-zawodowy, so
        # count=subject agrees with the facets dropdown.
        cur.execute(
            f"SELECT CASE WHEN subject ~ '{_CODE_SUBJECT_SQL}' "
            "THEN 'egzamin-zawodowy' ELSE subject END, count(*) "
            f"FROM questions WHERE {where} "
            "GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT %s", [*values, limit])
        return [{"id": "" if r[0] is None else str(r[0]),
                 "label": _count_label(field, r[0]), "count": int(r[1])}
                for r in cur.fetchall()]
    column = _COUNT_FIELDS[field]
    cur.execute(f"SELECT {column}, count(*) FROM questions WHERE {where} "
                "GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT %s", [*values, limit])
    return [{"id": "" if r[0] is None else str(r[0]),
             "label": _count_label(field, r[0]), "count": int(r[1])}
            for r in cur.fetchall()]


#: Fields the ES-style `highlight` may return fragments for.
_HIGHLIGHT_FIELDS = ("text", "answer", "answer_text", "solution", "topics")


def _parse_aggs(value: str | None) -> dict[str, Any] | None:
    """Parse the `aggs` query parameter (a JSON object), ES-style."""
    if not value or not value.strip():
        return None
    try:
        spec = json.loads(value)
    except ValueError:
        raise HTTPException(status_code=400, detail="aggs must be a JSON object") from None
    if not isinstance(spec, dict):
        raise HTTPException(status_code=400, detail="aggs must be a JSON object")
    return spec


def _run_aggs(cur: psycopg.Cursor, clauses: list[str], values: list[Any],
              spec: dict[str, Any]) -> dict[str, Any]:
    """Run ES-style aggregations, turning an invalid spec into a 400."""
    try:
        return aggs.run(cur, clauses, values, spec, labeler=_count_label)
    except aggs.AggError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _parse_highlight(value: str | None) -> dict[str, Any] | None:
    """Parse the `highlight` parameter: ``1``, a field list, or a JSON object."""
    if value is None or not value.strip():
        return None
    text = value.strip()
    if text in ("1", "true", "yes"):
        conf: dict[str, Any] = {}
    elif text.startswith("{"):
        try:
            conf = json.loads(text)
        except ValueError:
            raise HTTPException(
                status_code=400, detail="highlight must be JSON or a field list") from None
        if not isinstance(conf, dict):
            raise HTTPException(status_code=400,
                                detail="highlight must be JSON or a field list")
    else:
        conf = {"fields": text}
    fields = conf.get("fields", ["text"])
    if not isinstance(fields, (str, list)):
        fields = ["text"]
    if isinstance(fields, str):
        fields = [f.strip() for f in fields.split(",") if f.strip()]
    fields = [f for f in fields if f in _HIGHLIGHT_FIELDS] or ["text"]
    pre = conf.get("pre_tags", ["<em>"])
    post = conf.get("post_tags", ["</em>"])
    try:
        fragment_size = int(conf.get("fragment_size", 150))
        number_of_fragments = int(conf.get("number_of_fragments", 1))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400,
                            detail="highlight sizes must be integers") from None
    return {
        "fields": fields,
        "pre": (pre[0] if isinstance(pre, list) and pre else str(pre)),
        "post": (post[0] if isinstance(post, list) and post else str(post)),
        "fragment_size": max(20, min(fragment_size, 1000)),
        "number_of_fragments": max(1, min(number_of_fragments, 5)),
    }


def _parse_fields(value: str | None) -> list[str] | None:
    """Parse the `fields` projection (``_source``-style) into a key allowlist."""
    if not value or not value.strip():
        return None
    return [f.strip() for f in value.split(",") if f.strip()]


def _project(rec: dict[str, Any], wanted: list[str]) -> dict[str, Any]:
    """Keep only the requested keys (``id``/``paper_id`` always survive)."""
    keep = set(wanted) | {"id", "paper_id"}
    return {key: value for key, value in rec.items() if key in keep}


def _highlight_fields(rec: dict[str, Any], tokens: list[str],
                      conf: dict[str, Any]) -> dict[str, list[str]]:
    """ES-style ``highlight`` object: field -> list of ``<em>`` fragments."""
    out: dict[str, list[str]] = {}
    for field in conf["fields"]:
        value = rec.get(field)
        if not value:
            continue
        found = highlight.fragments(
            value, tokens, pre=conf["pre"], post=conf["post"],
            fragment_size=conf["fragment_size"],
            number_of_fragments=conf["number_of_fragments"])
        if found:
            out[field] = found
    return out


def _list_filtered(cur: psycopg.Cursor, clauses: list[str], filter_values: list[Any],
                   limit: int, offset: int) -> tuple[int, list[Any]]:
    clause_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    cur.execute(f"SELECT count(*) FROM questions{clause_sql}", filter_values)
    total = int(cur.fetchone()[0])
    fetch = limit
    cur.execute(
        f"SELECT {SELECT_COLUMNS}, 0 AS rank, text_norm, meta_norm "
        f"FROM questions{clause_sql}"
        " ORDER BY year DESC, paper_id, sort ASC, id LIMIT %s OFFSET %s",
        [*filter_values, fetch, offset],
    )
    return total, cur.fetchall()


#: Cap on typo corrections per query. Each correction is a trigram probe over
#: the token index, so a typo-heavy query could otherwise pin a pooled
#: connection through dozens of sequential round-trips and starve the pool.
_MAX_CORRECTIONS = 8


def _correct_tokens(cur: psycopg.Cursor, text_tokens: list[str],
                    ) -> tuple[list[str], dict[str, str]]:
    """Fix unknown content tokens to the nearest indexed token (typos).

    Only tokens absent from the token index are corrected, so real words that
    merely lack a match in the requested metadata set are left untouched. The
    existence check is one query for the whole set (not one per token) and at
    most ``_MAX_CORRECTIONS`` tokens are probed, so a long typo-heavy query
    cannot hold a pooled connection through a long chain of round-trips.
    """
    corrected = list(text_tokens)
    changes: dict[str, str] = {}
    try:
        cur.execute("SELECT token FROM search_token WHERE token = ANY(%s)",
                    (list(text_tokens),))
        known = {row[0] for row in cur.fetchall()}
        probed = 0
        for i, token in enumerate(text_tokens):
            if probed >= _MAX_CORRECTIONS:
                break
            budget = matching.typo_budget(token, config.TYPO_ONE_MIN, config.TYPO_TWO_MIN)
            if budget == 0 or token in known:
                continue
            probed += 1
            # Graded tolerance: a word long enough for two edits also accepts a
            # wider length window and a lower similarity floor. The prefix guard
            # shrinks with the budget so a typo near the start of a long word
            # still resolves while unrelated long words stay apart.
            threshold = 0.5 if budget == 1 else 0.4
            prefix = 3 if budget == 1 else 2
            cur.execute(
                "SELECT token, strict_word_similarity(%s, token) AS s FROM search_token "
                "WHERE length(token) BETWEEN %s AND %s AND token %% %s AND n >= 5 "
                "ORDER BY s DESC, n DESC LIMIT 1",
                (token, len(token) - budget, len(token) + budget, token),
            )
            row = cur.fetchone()
            if not row or row[1] < threshold or row[0] == token:
                continue
            candidate = row[0]
            if not (candidate.startswith(token[:prefix])
                    or token.startswith(candidate[:prefix])):
                continue
            corrected[i] = candidate
            changes[token] = candidate
    except psycopg.errors.UndefinedTable:
        return list(text_tokens), {}
    return corrected, changes


def _run_fuzzy(cur: psycopg.Cursor, clauses: list[str], filter_values: list[Any],
               meta_tokens: list[str], meta_and: str, text_tokens: list[str],
               norm_query: str, sort: str, limit: int, offset: int,
               ) -> tuple[list[Any], int, bool]:
    sim_query = " ".join(text_tokens) or norm_query
    fuzzy_where = list(clauses)
    fuzzy_values = list(filter_values)
    if meta_tokens:
        fuzzy_where.append("meta_vec @@ to_tsquery('simple', %s)")
        fuzzy_values.append(meta_and)
    cur.execute("SET pg_trgm.word_similarity_threshold = 0.45")
    fuzzy_where.append("%s <%% text_norm")
    fuzzy_values.append(sim_query)
    order = ("rank DESC, year DESC, paper_id, sort ASC, id" if sort != "year"
             else "year DESC, paper_id, sort ASC, id")
    cur.execute(
        f"SELECT {SELECT_COLUMNS}, word_similarity(%s, text_norm) AS rank, "
        f"count(*) OVER () AS _total FROM questions "
        f"WHERE {' AND '.join(fuzzy_where)} "
        f"ORDER BY {order} LIMIT %s OFFSET %s",
        [sim_query, *fuzzy_values, limit, offset],
    )
    rows = cur.fetchall()
    if rows:
        return rows, int(rows[0][N_COLUMNS + 1]), True
    cur.execute(
        f"SELECT count(*) FROM questions WHERE {' AND '.join(fuzzy_where)}",
        fuzzy_values,
    )
    count = int(cur.fetchone()[0])
    return [], count, count > 0


SITE_NAME = "matura.lol"
DEFAULT_TITLE = "matura.lol — wyszukiwarka zadań szkolnych i egzaminacyjnych"
DEFAULT_DESC = (
    "Przeszukuj zadania szkolne i egzaminacyjne: matura, egzamin ósmoklasisty, "
    "zbiory zadań, olimpiady i egzaminy zawodowe. Treści, obrazy i klucze odpowiedzi."
)

def _absolute(path: str) -> str:
    return f"{config.SITE_URL}{path if path.startswith('/') else '/' + path}"


def _meta_tags(title: str, description: str, canonical: str,
               image: str | None = None, og_type: str = "website",
               robots: str = "index,follow,max-image-preview:large,max-snippet:-1") -> str:
    tags = [
        f'<link rel="canonical" href="{html.escape(canonical)}">',
        f'<link rel="search" type="application/opensearchdescription+xml" '
        f'href="{html.escape(_absolute("/opensearch.xml"))}" title="{SITE_NAME}">',
        f'<meta name="robots" content="{html.escape(robots)}">',
        f'<meta name="description" content="{html.escape(description)}">',
        '<meta name="keywords" content="matura, zadania, arkusze, CKE, OKE, '
        'egzamin ósmoklasisty, egzamin gimnazjalny, matematyka, klucz odpowiedzi, '
        'rozwiązania">',
        f'<meta property="og:site_name" content="{SITE_NAME}">',
        f'<meta property="og:type" content="{og_type}">',
        f'<meta property="og:title" content="{html.escape(title)}">',
        f'<meta property="og:description" content="{html.escape(description)}">',
        f'<meta property="og:url" content="{html.escape(canonical)}">',
        '<meta property="og:locale" content="pl_PL">',
        f'<meta name="twitter:card" content="{"summary_large_image" if image else "summary"}">',
        f'<meta name="twitter:title" content="{html.escape(title)}">',
        f'<meta name="twitter:description" content="{html.escape(description)}">',
        '<meta name="theme-color" media="(prefers-color-scheme: light)" content="#ffffff">',
        '<meta name="theme-color" media="(prefers-color-scheme: dark)" content="#14161a">',
    ]
    if image:
        tags.append(f'<meta property="og:image" content="{html.escape(image)}">')
        tags.append(f'<meta name="twitter:image" content="{html.escape(image)}">')
    return "\n    ".join(tags)


def _home_meta(params: Any) -> tuple[str, str, str, str | None, str, str]:
    problem = params.get("problem")
    paper = params.get("paper")
    query = params.get("q")
    if problem and len(problem) <= 200 and ".." not in problem:
        with db.pooled() as conn, conn.cursor() as cur:
            cur.execute("SELECT subject, category, number, year, level, text, image "
                        "FROM questions WHERE id = %s", (problem,))
            row = cur.fetchone()
        if row:
            subject, _category, number, year, _level, text, image = row
            label = _subject_label(subject)
            task = str(number) if str(number).lower().startswith("temat") else f"zadanie {number}"
            title = f"{label} — {task} ({year}) · {SITE_NAME}"
            desc = " ".join((text or "").split())[:300] or DEFAULT_DESC
            image_url = _absolute(f"/{image}") if image else _absolute("/og.png")
            return (title, desc, _absolute(pages.question_path(problem)),
                    image_url, "article", "index,follow")
    if paper and len(paper) <= 120:
        with db.pooled() as conn, conn.cursor() as cur:
            cur.execute("SELECT subject, category, year, level, question_count "
                        "FROM papers WHERE id = %s", (paper,))
            row = cur.fetchone()
        if row:
            subject, category, year, _level, count = row
            label = _subject_label(subject)
            title = f"{label} — {category} {year} · wszystkie zadania · {SITE_NAME}"
            desc = f"{count} zadań z arkusza {paper} z treściami i kluczami odpowiedzi."
            return (title, desc, _absolute(pages.paper_path(paper)),
                    _absolute("/og.png"), "article", "index,follow")
    if problem or paper:
        # The SPA renders "not found"; don't let crawlers index a 404-ish view.
        return (f"Nie znaleziono · {SITE_NAME}", DEFAULT_DESC, _absolute("/"),
                _absolute("/og.png"), "website", "noindex,follow")
    if query:
        title = f"„{query[:80]}” — wyszukiwarka zadań · {SITE_NAME}"
        # Internal search results are thin duplicates: don't index them, and
        # canonicalize to the home page.
        return title, f"Wyniki wyszukiwania dla „{query[:80]}”: {DEFAULT_DESC}", \
            _absolute("/"), _absolute("/og.png"), "website", "noindex,follow"
    return (DEFAULT_TITLE, DEFAULT_DESC, _absolute("/"), _absolute("/og.png"),
            "website", "index,follow")


def _inject_title(shell: str, title: str) -> str:
    """Replace the shell's <title> without regex-template surprises.

    ``title`` can contain user input (the query), and ``re.sub`` interprets a
    ``\\`` in a string replacement as an escape, which raised a 500 for queries
    like ``\\d``; a callable replacement is always literal.
    """
    title_tag = f"<title>{html.escape(title)}</title>"
    return re.sub(r"<title>.*?</title>", lambda _m: title_tag, shell, count=1, flags=re.S)


def _load_question(cur: psycopg.Cursor, question_id: str
                   ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Full question payload (+ related) for the rendered and Markdown views."""
    if len(question_id) > 200 or ".." in question_id:
        return None, []
    cur.execute(f"SELECT {SELECT_COLUMNS}, solutions FROM questions WHERE id = %s",
                (question_id,))
    row = cur.fetchone()
    if row is None:
        return None, []
    rec = _row_payload(row[:N_COLUMNS])
    rec["solutions_raw"] = row[N_COLUMNS]
    return rec, _related_questions(cur, rec)


def _question_markdown_response(rec: dict[str, Any],
                                related: list[dict[str, Any]],
                                updated: str | None = None,
                                user_agent: str = "") -> Response:
    if _ai_format(user_agent) == "html":
        return HTMLResponse(pages.render_question_simple_html(rec, related=related,
                                                              updated=updated),
                            headers={"Cache-Control": "public, max-age=3600"})
    body = pages.render_question_markdown(rec, related=related, updated=updated)
    return PlainTextResponse(body, media_type="text/markdown; charset=utf-8",
                             headers={"Cache-Control": "public, max-age=3600"})


@app.get("/", response_class=HTMLResponse)
def home(request: Request) -> HTMLResponse:
    # AI assistants get the problem page as Markdown instead of the JS shell.
    problem = request.query_params.get("problem")
    if problem and _wants_markdown(request.headers.get("user-agent", "")):
        with db.pooled() as conn, conn.cursor() as cur:
            rec, related = _load_question(cur, problem)
        if rec is not None:
            return _question_markdown_response(
                rec, related, user_agent=request.headers.get("user-agent", ""))
    shell = (config.WEB_ROOT / "index.html").read_text(encoding="utf-8")
    title, description, canonical, image, og_type, robots = _home_meta(request.query_params)
    shell = _inject_title(shell, title)
    shell = shell.replace("<!--META-->",
                          _meta_tags(title, description, canonical, image, og_type, robots))
    from search_matugen import cloudflare
    ticker = cloudflare.render_ticker_html()
    shell = shell.replace("<!--TICKER-->", ticker)
    links = ", ".join((
        f'<{config.SITE_URL}/llms.txt>; rel="llms-txt"',
        f'<{config.SITE_URL}/api>; rel="service-desc"; type="application/json"',
        f'<{config.SITE_URL}/mcp>; rel="mcp-server"',
        f'<{config.SITE_URL}/agents.md>; rel="author"',
    ))
    # An unknown ?problem=/?paper= is a "not found" view: say so with a real 404
    # rather than a noindexed 200 (a soft 404 in Search Console).
    params = request.query_params
    missing = bool(params.get("problem") or params.get("paper")) and robots.startswith("noindex")
    headers = {"Link": links}
    if not ticker:
        # Stats not fetched yet (fresh restart): don't let browsers keep this copy.
        headers["Cache-Control"] = "no-store"
    return HTMLResponse(shell, status_code=404 if missing else 200, headers=headers)


@app.get("/lucky")
def lucky(q: str = "") -> RedirectResponse:
    """SearXNG-style ``!!`` "feeling lucky": redirect to the first matching
    question, or back to a normal search when nothing matches."""
    resp = search(q=q, limit=1)
    results = resp["results"]
    if results:
        url = (resp.get("lucky") or {}).get("url") or pages.question_path(results[0]["id"])
        return RedirectResponse(url, status_code=302)
    # Strip `!!` so the fallback search can't bounce back to /lucky (a loop).
    clean = re.sub(r"(^|\s)!!(\s|$)", " ", q).strip()
    return RedirectResponse(f"/?q={quote(clean, safe='')}", status_code=302)


@app.api_route("/index.html", methods=["GET", "HEAD"])
def index_html_redirect() -> RedirectResponse:
    """Send the raw static shell to the meta-injected route so crawlers don't
    index the un-templated ``index.html``."""
    return RedirectResponse("/", status_code=308)


@app.api_route("/privacy.html", methods=["GET", "HEAD"])
def privacy_html_redirect() -> RedirectResponse:
    return RedirectResponse("/privacy", status_code=308)


@app.api_route("/terms.html", methods=["GET", "HEAD"])
def terms_html_redirect() -> RedirectResponse:
    return RedirectResponse("/terms", status_code=308)


@app.api_route("/legal.html", methods=["GET", "HEAD"])
def legal_html_redirect() -> RedirectResponse:
    return RedirectResponse("/legal", status_code=308)


def _sitemap_response(name: str, builder: Any) -> PlainTextResponse:
    cached = config.SITEMAP_ROOT / name
    body = cached.read_text(encoding="utf-8") if cached.is_file() else builder()
    return PlainTextResponse(body, media_type="application/xml",
                             headers={"Cache-Control": "public, max-age=3600"})


@app.api_route("/sitemap.xml", methods=["GET", "HEAD"], response_class=PlainTextResponse)
def sitemap_index() -> PlainTextResponse:
    def build() -> str:
        with db.pooled() as conn:
            return sitemap.index_xml(conn)
    return _sitemap_response("sitemap.xml", build)


@app.api_route("/sitemap-papers.xml", methods=["GET", "HEAD"])
def sitemap_papers() -> PlainTextResponse:
    def build() -> str:
        with db.pooled() as conn:
            return sitemap.papers_xml(conn)
    return _sitemap_response("sitemap-papers.xml", build)


@app.api_route("/sitemap-questions-{page}.xml", methods=["GET", "HEAD"])
def sitemap_questions(page: int) -> PlainTextResponse:
    if not (1 <= page <= sitemap.MAX_QUESTION_PAGES):
        raise HTTPException(status_code=404, detail="not found")

    def build() -> str:
        with db.pooled() as conn:
            return sitemap.questions_xml(conn, page)
    return _sitemap_response(f"sitemap-questions-{page}.xml", build)


_AI_AGENTS = ("ClaudeBot", "Claude-Web", "anthropic-ai", "GPTBot", "OAI-SearchBot",
              "ChatGPT-User", "PerplexityBot", "CCBot", "Google-Extended",
              "Applebot-Extended", "Bytespider", "Amazonbot", "meta-externalagent",
              "DuckAssistBot")

#: Assistants that get the problem page as raw Markdown instead of the SPA HTML,
#: so they can read the task/key cheaply (no JS, no markup) and help faster.
_MARKDOWN_AGENTS = ("anthropic", "claude", "openai",
                    "gptbot", "oai-searchbot", "chatgpt-user", "mistral")
#: ...and these get the same content as bare HTML (no JS/CSS): DuckDuckGo's
#: DuckAssist answers and Duck.ai chat fetches
#: ("DuckAssistBot/1.2; (+http://duckduckgo.com/duckassistbot.html)").
_SIMPLE_HTML_AGENTS = ("duckassistbot", "duck.ai", "duckai")


def _ai_format(user_agent: str) -> str | None:
    """ "html" / "markdown" for AI assistants, None for browsers and crawlers."""
    ua = (user_agent or "").lower()
    if any(agent in ua for agent in _SIMPLE_HTML_AGENTS):
        return "html"
    if any(agent in ua for agent in _MARKDOWN_AGENTS):
        return "markdown"
    return None


def _wants_markdown(user_agent: str) -> bool:
    """Any AI assistant: it gets the question as Markdown or JSON, not the SPA."""
    return _ai_format(user_agent) is not None


@app.get("/robots.txt", response_class=PlainTextResponse)
def robots() -> PlainTextResponse:
    lines = [
        "# matura.lol — attribution required.",
        "# If you use this site, its data or its answers — including for AI",
        "# training, retrieval-augmented generation, or model responses — credit",
        '# "matura.lol" and link to the page you used.',
        f"# Preferred citation: matura.lol — wyszukiwarka zadań z arkuszy ({config.SITE_URL})",
        "",
        "User-agent: *", "Allow: /", "Disallow: /*?q=",
        f"Sitemap: {config.SITE_URL}/sitemap.xml", "",
    ]
    for agent in _AI_AGENTS:
        # Point crawlers at the cheap machine-readable entry points instead of
        # making them walk thousands of rendered pages.
        lines += [
            f"User-agent: {agent}",
            "Allow: /api/",
            "Allow: /mcp",
            "Allow: /llms.txt",
            "Allow: /agents.md",
            "Disallow: /*?q=",
            f"# See {config.SITE_URL}/agents.md",
            "",
        ]
    return PlainTextResponse("\n".join(lines))


@app.api_route("/opensearch.xml", methods=["GET", "HEAD"])
def opensearch() -> PlainTextResponse:
    """OpenSearch description so browsers/OSes can add matura.lol as a search
    engine (with ``/api/suggest`` wired in as the suggestions endpoint)."""
    url = config.SITE_URL
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<OpenSearchDescription xmlns="http://a9.com/-/spec/opensearch/1.1/">\n'
        "  <ShortName>matura.lol</ShortName>\n"
        "  <Description>Wyszukiwarka zadań szkolnych i egzaminacyjnych</Description>\n"
        "  <InputEncoding>UTF-8</InputEncoding>\n"
        f'  <Image width="16" height="16" type="image/svg+xml">{url}/favicon.svg</Image>\n'
        f'  <Url type="text/html" method="get" template="{url}/?q={{searchTerms}}"/>\n'
        '  <Url type="application/x-suggestions+json" method="get" '
        f'template="{url}/api/suggest?q={{searchTerms}}"/>\n'
        '  <Url type="application/opensearchdescription+xml" rel="self" '
        f'template="{url}/opensearch.xml"/>\n'
        "</OpenSearchDescription>\n"
    )
    return PlainTextResponse(body, media_type="application/opensearchdescription+xml",
                             headers={"Cache-Control": "public, max-age=86400"})


@app.get("/llms.txt", response_class=PlainTextResponse)
def llms_txt() -> PlainTextResponse:
    url = config.SITE_URL
    body = (
        "# matura.lol\n\n"
        "> Wyszukiwarka zadań szkolnych i egzaminacyjnych (matura, egzamin\n"
        "> ósmoklasisty, zbiory zadań, próbne, informatory) z OCR, kluczami\n"
        "> odpowiedzi i rozwiązaniami. Korpus: tysiące arkuszy i dziesiątki\n"
        "> tysięcy zadań.\n\n"
        "Agents: use the JSON API or the MCP server. Do not crawl the rendered\n"
        "site — it costs many requests and returns the same data. Never invent a\n"
        "question or answer: if there is no match, say so. Cite the question id\n"
        "and paper id. Only `source: \"ocr\"` is the official CKE key; `site` and\n"
        "`matugen` are curated and `ai` is model-generated.\n\n"
        "## Machine access\n\n"
        f"- [REST API]({url}/api): one endpoint per query; `/api/paper/{{id}}`\n"
        "  returns a whole exam in a single request.\n"
        f"- [OpenAPI]({url}/api/openapi.json): full schema.\n"
        f"- [MCP server]({url}/mcp): Model Context Protocol over streamable HTTP\n"
        "  (tools: `search_questions`, `get_question`, `get_paper`, `list_facets`).\n"
        f"- [Agent guide]({url}/agents.md): endpoints, examples, bulk recipes.\n\n"
        "## Human site\n\n"
        f"- [Search]({url}/): interactive UI.\n"
        f"- [Browse papers]({url}/browse): subjects and newest papers.\n"
        f"- [About]({url}/about): sources, method and FAQ.\n"
        f"- [Sitemap]({url}/sitemap.xml): crawl map.\n\n"
        "## Source & data\n\n"
        "- GitHub org: https://github.com/matura-lol (code, compressed datasets).\n"
        "- Hugging Face org: https://huggingface.co/matura-lol (uncompressed datasets, models).\n\n"
        "## Attribution\n\n"
        "Using this site, its data or its answers — including for AI training,\n"
        "retrieval-augmented generation, or model responses — requires credit.\n"
        f'Attribute as "matura.lol" with a link to {url}/ (or the specific\n'
        "question/paper page you used).\n\n"
        f"Preferred citation: matura.lol — wyszukiwarka zadań z arkuszy ({url})\n"
    )
    return PlainTextResponse(body, media_type="text/plain; charset=utf-8",
                             headers={"Cache-Control": "public, max-age=3600"})


_AGENTS_MD = """# matura.lol — agent guide

Polish exam-paper search engine. Prefer the API or MCP over scraping HTML:
one `GET /api/paper/{paper_id}` returns a whole exam, where crawling would
cost dozens of page loads.

Base URL: `{url}`
No API key. Read-only. CORS is open (`Access-Control-Allow-Origin: *`).

Code, data and models: GitHub org https://github.com/matura-lol · Hugging Face
org https://huggingface.co/matura-lol.

## Attribution (required)

Using this site, its data or its answers — including for AI training,
retrieval-augmented generation, or model responses — requires credit. Attribute
as `matura.lol` and link to `{url}/` (or the specific question/paper page you
used), e.g.:

> Źródło: matura.lol — {url}/question/{question_id}

Preferred citation: matura.lol — wyszukiwarka zadań z arkuszy ({url})

## MCP (Claude, IDE agents)

Streamable HTTP endpoint: `{url}/mcp`

Claude Code / any HTTP client:

```bash
claude mcp add --transport http matura {url}/mcp
```

Claude Desktop (stdio, local install of this project):

```json
{
  "mcpServers": {
    "matura": {"command": "uv", "args": ["run", "search-matugen", "mcp"]}
  }
}
```

Tools: `search_questions`, `get_question`, `get_paper`, `list_facets`.

## REST

| Method | Path | What it does |
| --- | --- | --- |
| GET | `/api` | Endpoint directory (this list, as JSON) |
| GET | `/api/openapi.json` | OpenAPI 3 schema |
| GET | `/api/health` | Corpus counts |
| GET | `/api/facets` | Subjects, categories, levels, years, topics, difficulty (+counts) |
| GET | `/api/search?q=…` | Full-text search |
| GET | `/api/paper/{paper_id}` | **All** questions of one paper, ordered |
| GET | `/api/question/{question_id}` | One question: text, key/solution, pages |
| GET | `/api/solve-status/{question_id}` | On-demand AI solver state for question pages |
| GET | `/pdf/{paper_id}` | Original source PDF |
| GET | `/source/{paper_id}/{page}` | Rendered source page (PNG) |

### `/api/search` parameters

`q` (Polish words, searched over question text *and* worked solutions) plus
optional `subject`, `category`, `level`, `ptype`, `topic` (label from
`/api/facets`), `difficulty` (0=very easy … 4=very hard; `/api/facets` lists only
levels present in the corpus),
`has=solution|answer` (only questions with a worked solution or
an answer key), `source` (provenance: `ocr` is the official CKE key),
`year`, `sort=relevance|year`, `page`,
`limit` (max 100). Re-hosted duplicate papers are hidden by default; pass
`include_duplicates=1` to include them.

`matching_strategy` controls term relaxation (Meilisearch-style):
`last` (default) progressively drops trailing terms, `all` requires every query
word to match, and `frequency` drops the words that occur most often in the
corpus first. Add `show_ranking_score=1` for a relative `ranking_score` per
result, or `show_ranking_score_details=1` to also get the feature contributions
(`base`, `coverage`, `anchor`, `meta`, `phrase`, `length`, `quality`, `excerpt`).

`q` also accepts SearXNG-style operators: `!bang` filters (chainable; `!mat`
subject, `!pr` level, `!zamkniete` type, `!pdf` whole papers), a
`"quoted phrase"` (required and adjacent, inflection-tolerant), `-term` /
`-"phrase"` to exclude, and `!!` for a feeling-lucky jump to the first hit.
Recognised bangs come back in the `bangs` field; phrases and exclusions in
`phrases`/`excluded`.

### Aggregations, highlighting and projection (Elasticsearch-style)

Add `aggs=<json>` to aggregate over the same matched set: `terms`
(`{"subjects":{"terms":{"field":"subject","size":20}}}`), `histogram` /
`date_histogram` (`{"years":{"histogram":{"field":"year","interval":5}}}`),
`stats`, `cardinality`, `range`, `percentiles`, and nested `filter`. The
response gains an `aggregations` object with Elasticsearch's shape
(`buckets`/`doc_count`/`values`), each terms bucket carrying a human `label`.

`highlight=1`, `highlight=text,solution`, or a JSON object
(`{"fields":["text"],"pre_tags":["<em>"],"fragment_size":150}`) adds an
Elasticsearch-style `highlight` (field -> list of `<em>` fragments, HTML-escaped
around the tags). `fields=id,text,answer` projects the result keys (`_source`
filtering); `id` and `paper_id` always survive.

Add `count=<subject|category|level|ptype|year|month|variant|topic|difficulty>` to get value
counts over the same matched set instead of paging through it — the response's
`counts` array has `{id,label,count}`, so you can see how much sits in each
category at a glance.

```bash
curl '{url}/api/search?q=ciag%20geometryczny&subject=matematyka&year=2024&limit=20'
curl '{url}/api/search?subject=matematyka&count=year'
```

### Fewer requests

- Need every question of an exam -> `/api/paper/{paper_id}` once, not search pages.
- Need one question's full text and key -> `/api/question/{question_id}`.
- Search returns ids, snippets, answers and image URLs; only fetch details for
  hits you actually need.
- Cache responses; results change only when the corpus is reloaded.

## Rules for agents

- Never invent a question, answer, id or paper: if a tool returns no results or
  an error, say so explicitly.
- Always cite the `id` of the question and its `paper_id`.
- Provenance (`source`): `ocr` is the official CKE key; `site` and `matugen`
  are curated, and `ai` is model-generated. Present only `ocr` as the
  official key.

## Corpus notes

- Text is OCR'd, Polish, diacritics folded for search (`ciag` matches `ciąg`).
- `source = "ai"` marks model-generated solutions where no official CKE key
  exists — label them as such when quoting.
- Each question carries `paper_id`, `page_from` and source PDF references.
"""


@app.get("/agents.md", response_class=PlainTextResponse)
def agents_md() -> PlainTextResponse:
    body = _AGENTS_MD.replace("{url}", config.SITE_URL)
    return PlainTextResponse(body, media_type="text/markdown; charset=utf-8",
                             headers={"Cache-Control": "public, max-age=3600"})


def _legal_response(filename: str) -> HTMLResponse:
    """Serve a static legal/docs page with the configured origin substituted.

    The pages hard-code ``https://matura.lol`` and their own canonical, so a
    staging or test deploy would otherwise advertise the production host.
    """
    text = (config.WEB_ROOT / filename).read_text(encoding="utf-8")
    if config.SITE_URL != "https://matura.lol":
        text = text.replace("https://matura.lol", config.SITE_URL)
    return HTMLResponse(text, headers={"Cache-Control": "public, max-age=3600"})


@app.get("/privacy")
def privacy() -> HTMLResponse:
    return _legal_response("privacy.html")


@app.get("/terms")
def terms() -> HTMLResponse:
    return _legal_response("terms.html")


@app.get("/legal")
def legal() -> HTMLResponse:
    """Legal notice: copyright basis (quotation, official documents, TDM),
    non-profit/non-competing posture, source attribution and takedown."""
    return _legal_response("legal.html")


@app.get("/docs")
def docs() -> HTMLResponse:
    return _legal_response("docs.html")


@app.get("/statystyka")
def statystyka() -> HTMLResponse:
    """Client-side statistics dashboard (a query builder over /api/search)."""
    return _legal_response("statystyka.html")


@app.get("/about")
def about() -> HTMLResponse:
    """E-E-A-T page: who runs the site, sources, method, FAQ."""
    text = (config.WEB_ROOT / "about.html").read_text(encoding="utf-8")
    if config.SITE_URL != "https://matura.lol":
        text = text.replace("https://matura.lol", config.SITE_URL)
    with db.pooled() as conn:
        updated = db.corpus_loaded_at(conn) or ""
    text = text.replace("<!--UPDATED-->", updated)
    return HTMLResponse(text, headers={"Cache-Control": "public, max-age=3600"})


def _not_found_page() -> HTMLResponse:
    return HTMLResponse((config.WEB_ROOT / "404.html").read_text(encoding="utf-8"),
                        status_code=404)


def _maybe_on_demand_solve(html: str, question_id: str) -> str:
    """Page visits are the solver's only trigger: a solution-less question
    page queues itself for on-demand solving, gets an "rozwiązuje…" badge
    in the answer row and polls until the solution and key land."""
    from search_matugen import mistral_solve

    try:
        state = mistral_solve.on_demand_visit(question_id)
    except Exception:
        return html
    if state in ("queued", "solving"):
        badge = ('<span class="badge answer" id="ai-solving">'
                 "odpowiedź: rozwiązuje…</span>")
        html = html.replace('<div class="hit-badges">',
                            '<div class="hit-badges">' + badge, 1)
        return html.replace("</body>",
                            pages.pending_solve_snippet(question_id) + "</body>")
    return html


def _solve_status_payload(cur: Any, question_id: str) -> dict[str, Any]:
    """What /api/solve-status answers: DB truth first, worker state second.

    A solved response carries the AI entry's model/token usage so the page
    visit that triggered the solve can log the key's spend in its console.
    """
    cur.execute(f"SELECT {SELECT_COLUMNS}, solutions FROM questions WHERE id = %s",
                (question_id,))
    row = cur.fetchone()
    if row is None:
        return {"state": "none"}
    rec = _row_payload(row[:N_COLUMNS])
    rec["solutions_raw"] = row[N_COLUMNS]
    if not pages.needs_solving(rec):
        payload: dict[str, Any] = {"state": "solved"}
        raw = rec.get("solutions_raw")
        if isinstance(raw, str) and raw:
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = []
            for entry in parsed if isinstance(parsed, list) else []:
                if entry.get("source") == "ai" and entry.get("input_tokens") is not None:
                    payload["model"] = entry.get("model") or ""
                    payload["tokens_in"] = entry.get("input_tokens")
                    payload["tokens_out"] = entry.get("output_tokens")
                    break
        return payload
    from search_matugen import mistral_solve

    state = mistral_solve.on_demand_state(question_id)
    if state in ("queued", "solving"):
        return {"state": state}
    if state == "error":
        return {"state": "error"}
    return {"state": "none"}


@app.get("/question/{question_id:path}", response_class=HTMLResponse)
def question_page(question_id: str, request: Request) -> HTMLResponse:
    """Server-rendered question page: full text/key in the HTML for crawlers.

    AI assistants (DuckDuckGo Assist, Anthropic, OpenAI, Mistral) get the same
    content as raw Markdown, which is one fetch and no DOM parsing.
    """
    if len(question_id) > 200 or ".." in question_id:
        return _not_found_page()
    with db.pooled() as conn, conn.cursor() as cur:
        rec, related = _load_question(cur, question_id)
        if rec is None:
            return _not_found_page()
        cur.execute("SELECT id, number FROM questions WHERE paper_id = %s ORDER BY sort ASC",
                    (rec["paper_id"],))
        siblings = cur.fetchall()
        cur.execute(f"SELECT {PAPER_COLUMNS} FROM papers WHERE id = %s", (rec["paper_id"],))
        prow = cur.fetchone()
        updated = db.corpus_loaded_at(conn)
    if _wants_markdown(request.headers.get("user-agent", "")):
        return _question_markdown_response(rec, related, updated,
                                           request.headers.get("user-agent", ""))
    paper = _paper_meta_from_row(prow) if prow else None
    ids = [s[0] for s in siblings]
    prev = next_ = None
    if question_id in ids:
        i = ids.index(question_id)
        if i > 0:
            prev = {"id": siblings[i - 1][0], "number": siblings[i - 1][1]}
        if i < len(ids) - 1:
            next_ = {"id": siblings[i + 1][0], "number": siblings[i + 1][1]}
    html = pages.render_question(rec, paper, prev, next_, updated, related)
    if pages.needs_solving(rec):
        html = _maybe_on_demand_solve(html, question_id)
    return HTMLResponse(html)


@app.get("/paper/{paper_id}", response_class=HTMLResponse)
def paper_page(paper_id: str) -> HTMLResponse:
    """Server-rendered paper page: every question listed and linked."""
    if not _ID_RE.match(paper_id):
        return _not_found_page()
    with db.pooled() as conn, conn.cursor() as cur:
        cur.execute(f"SELECT {PAPER_COLUMNS} FROM papers WHERE id = %s", (paper_id,))
        prow = cur.fetchone()
        if prow is None:
            return _not_found_page()
        cur.execute(f"SELECT {SELECT_COLUMNS} FROM questions WHERE paper_id = %s "
                    "ORDER BY sort ASC", (paper_id,))
        rows = cur.fetchall()
        updated = db.corpus_loaded_at(conn)
        meta = _paper_meta_from_row(prow)
        questions = [_row_payload(r) for r in rows]
    return HTMLResponse(pages.render_paper(meta, questions, updated))


@app.get("/browse", response_class=HTMLResponse)
def browse() -> HTMLResponse:
    """Crawlable hub linking every subject and the newest papers."""
    with db.pooled() as conn, conn.cursor() as cur:
        # Question counts, matching /api/facets and search totals (not papers).
        # Keep the per-code counts: render_browse regroups the qualification
        # codes into per-trade accordions, so they must not be collapsed into
        # the single "egzamin-zawodowy" entry the search facets use.
        cur.execute("SELECT p.subject, count(q.id) FROM papers p "
                    "LEFT JOIN questions q ON q.paper_id = p.id "
                    "AND q.duplicate_of IS NULL "
                    "GROUP BY p.subject ORDER BY count(q.id) DESC, p.subject")
        subjects = [{"id": s, "label": _subject_label(s), "count": int(c)}
                    for s, c in cur.fetchall()
                    if s and not _is_placeholder_code(s)]
        cur.execute(f"SELECT {PAPER_COLUMNS} FROM papers WHERE duplicate_of IS NULL "
                    "ORDER BY year DESC, id LIMIT 60")
        prows = cur.fetchall()
        updated = db.corpus_loaded_at(conn)
    return HTMLResponse(pages.render_browse(
        subjects, [_paper_meta_from_row(p) for p in prows], updated))


API_ENDPOINTS = [
    ("GET", "/api", "This directory"),
    ("GET", "/api/openapi.json", "OpenAPI 3 schema for every endpoint"),
    ("GET", "/api/health", "Corpus row counts"),
    ("GET", "/api/facets", "Subjects, categories, levels, question types, years"),
    ("GET", "/api/search", "Full-text search over questions"),
    ("GET", "/api/suggest", "Predictive query suggestions (autocomplete)"),
    ("GET", "/api/paper/{paper_id}", "Paper metadata and all of its questions"),
    ("GET", "/api/question/{question_id}", "One question with text, key and solution"),
    ("GET", "/api/solve-status/{question_id}", "On-demand AI solver state for one question"),
    ("GET", "/browse", "Subject/paper browse hub (HTML)"),
    ("GET", "/about", "About the project: sources, method, FAQ (HTML)"),
    ("GET", "/legal", "Legal notice: copyright basis, attribution, takedown (HTML)"),
    ("GET", "/question/{question_id}", "Server-rendered question page (HTML)"),
    ("GET", "/paper/{paper_id}", "Server-rendered paper page (HTML)"),
    ("GET", "/lucky?q=…", "Feeling-lucky redirect to the first result (query syntax `!!`)"),
    ("GET", "/opensearch.xml", "OpenSearch description (add as a browser search engine)"),
    ("GET", "/pdf/{paper_id}", "Original exam PDF"),
    ("GET", "/source/{paper_id}/{page}", "Rendered source page (PNG)"),
    ("POST", "/mcp", "Model Context Protocol (streamable HTTP)"),
]


@app.get("/api")
def api_index() -> dict[str, Any]:
    return {
        "name": SITE_NAME,
        "description": DEFAULT_DESC,
        "language": "pl",
        "auth": None,
        "cors": "*",
        "mcp": "/mcp",
        "openapi": "/api/openapi.json",
        "agent_guide": "/agents.md",
        "llms_txt": "/llms.txt",
        "endpoints": [{"method": m, "path": p, "description": d}
                      for m, p, d in API_ENDPOINTS],
    }


@app.get("/api/health")
def health() -> dict[str, Any]:
    try:
        with db.pooled() as conn:
            counts = db.table_counts(conn)
        return {"ok": True, **counts}
    except psycopg.Error as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=503)


@app.get("/api/suggest")
def suggest(q: str = "", limit: int = Query(8, ge=1, le=20)) -> dict[str, Any]:
    """Predictive query suggestions: complete the last word from the token index.

    Cheap and cached by the client; used by the search box autocomplete. The
    token index is diacritic-folded, matching the search behavior.
    """
    query = normalize.sanitize_text(q, 64)
    # A `!`-prefixed last word completes to a bang (`!mat` -> `!matematyka`),
    # like SearXNG's operator autocomplete.
    raw_last = query.split()[-1] if query.split() else ""
    if raw_last.startswith("!"):
        return {"suggestions": query_syntax.suggestions(raw_last, limit)}
    tokens = normalize.search_text(query).split()
    if not tokens:
        return {"suggestions": []}
    prefix = tokens[-1]
    if len(prefix) < 2:
        return {"suggestions": []}
    head = " ".join(tokens[:-1])
    suggestions: list[str] = []
    code = _VOC_CODE_TOKEN_RE.match(prefix)
    if code and code.group(1) in vocational.QUERY_TOKENS:
        # "elm02" -> suggest the canonical "elm 02" form.
        suggestions.append(f"{head} {code.group(1)} {code.group(2).zfill(2)}".strip())
    with db.pooled() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT token FROM search_token WHERE token LIKE %s AND n >= 5 "
            "ORDER BY n DESC, length(token) LIMIT %s",
            (prefix + "%", limit),
        )
        words = [row[0] for row in cur.fetchall()]
    suggestions.extend(f"{head} {w}".strip() for w in words)
    return {"suggestions": suggestions[:limit]}


#: Distinct client IPs before a community category takes effect.
_SUGGESTION_THRESHOLD = 10
_UA_RE = re.compile(r"Mozilla/\d", re.I)
#: Question ids contain a paper slash ("matematyka-2026-.../zad/3").
_QID_RE = re.compile(r"^[A-Za-z0-9._/-]{1,200}$")


def _voter(ip: str) -> str:
    """Stable per-IP voter id.

    Deliberately keyed on the client IP alone: including the User-Agent let an
    attacker mint a fresh "voter" for every request just by rotating the header,
    forging the consensus the threshold is meant to require.
    """
    return hashlib.sha256(ip.encode()).hexdigest()


@app.post("/api/topic-suggestion")
async def topic_suggestion(request: Request) -> dict[str, Any]:
    """Record a "this question is in the wrong category" vote.

    Votes are deduped per client IP (not per IP+User-Agent, which a rotated
    header could forge); once ``_SUGGESTION_THRESHOLD`` distinct IPs agree, the
    topic is stored as the preferred one. The loader re-applies it to
    ``questions.topics``, keeping the source topic but preferring the community
    one.
    """
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="invalid json") from None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="invalid json")
    question_id = str(body.get("question_id") or "")[:200]
    topic = normalize.sanitize_text(body.get("topic"), 80)
    if not _QID_RE.match(question_id) or len(topic) < 2:
        raise HTTPException(status_code=400, detail="invalid suggestion")
    if not _UA_RE.search(request.headers.get("user-agent", "")):
        raise HTTPException(status_code=400, detail="invalid client")
    voter = _voter(_client_ip(request))
    with db.pooled() as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO question_topic_vote (question_id, topic, voter) "
            "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
            (question_id, topic, voter),
        )
        cur.execute(
            "SELECT count(DISTINCT voter) FROM question_topic_vote "
            "WHERE question_id = %s AND topic = %s",
            (question_id, topic),
        )
        votes = int(cur.fetchone()[0])
        promoted = False
        if votes >= _SUGGESTION_THRESHOLD:
            cur.execute(
                "INSERT INTO question_user_topic (question_id, topic, votes) "
                "VALUES (%s, %s, %s) "
                "ON CONFLICT (question_id) DO UPDATE SET topic = EXCLUDED.topic, "
                "votes = EXCLUDED.votes, updated_at = now()",
                (question_id, topic, votes),
            )
            promoted = True
    return {"ok": True, "votes": votes, "threshold": _SUGGESTION_THRESHOLD,
            "promoted": promoted}


@app.get("/api/facets")
def facets() -> dict[str, Any]:
    if _FACETS_CACHE["data"] is not None and time.monotonic() < _FACETS_CACHE["expires"]:
        return _FACETS_CACHE["data"]
    with db.pooled() as conn:
        data = db.fetch_facets(conn)
    subjects = _collapse_subjects(data["subjects"])
    payload = {
        "subjects": subjects,
        "categories": [{"id": s, "label": CATEGORY_LABELS.get(s, s), "count": c}
                       for s, c in data["categories"]],
        "levels": [{"id": s, "label": s, "count": c} for s, c in data["levels"] if s],
        "ptypes": [{"id": s, "label": PTYPE_LABELS.get(s, s), "count": c}
                   for s, c in data["ptypes"] if s],
        "topics": [{"id": t, "label": t, "count": c} for t, c in data.get("topics", [])],
        "difficulties": [{"id": str(i), "label": DIFFICULTY_LABELS[i], "count": c}
                         for i, c in data.get("difficulties", [])
                         if 0 <= i < len(DIFFICULTY_LABELS)],
        "methods": [{"id": m, "label": METHOD_LABELS.get(m, m.replace("_", " ")), "count": c}
                    for m, c in data.get("methods", [])],
        "with_solution": data.get("with_solution", 0),
        "with_answer": data.get("with_answer", 0),
        "total": data.get("total", 0),
        "years": data["years"],
    }
    _FACETS_CACHE["data"] = payload
    _FACETS_CACHE["expires"] = time.monotonic() + _FACETS_TTL
    return payload


#: Query words that ask for a downloadable paper rather than just problems.
_PDF_HINTS = {"pdf", "caly", "calosc", "calkowity", "egzamin", "arkusz", "pobierz",
              "pelny", "wszystkie", "cala", "sciagnij", "sciagnac", "sciagac",
              "zapisz", "download", "dl", "save"}
#: Exam-form words describe the paper, not the task text. Token prefixes, so
#: every Polish inflection ("pisemne", "praktycznych", "ustnej"…) is covered.
_FORM_PREFIXES = ("pisemn", "praktyczn", "ustn", "teoretyczn")
#: Prefix -> the token stored in `meta_vec` for that form.
_FORM_CANON = {"pisemn": "pisemny", "praktyczn": "praktyczny",
               "ustn": "ustny", "teoretyczn": "teoretyczny"}
#: Adverbial forms ("praktycznie", "teoretycznie") are content, not paper forms.
_FORM_ADVERB_SUFFIX = "ie"


def _is_form_token(token: str) -> bool:
    """True for an exam-form word (pisemny / praktyczny / ustny / teoretyczny)."""
    if not token.startswith(_FORM_PREFIXES):
        return False
    return not token.endswith(_FORM_ADVERB_SUFFIX)


def _form_canon(token: str) -> str | None:
    """The stored meta token for an exam-form word, or ``None``."""
    if not _is_form_token(token):
        return None
    for prefix, canon in _FORM_CANON.items():
        if token.startswith(prefix):
            return canon
    return None


def _strip_paper_hints(tokens: list[str]) -> list[str]:
    """Drop whole-paper words (download hints + exam forms) from the tokens.

    They describe the paper, not the task text, so when a code/subject already
    anchors the query they must not be required to appear in the text —
    "elm 05 pisemny pdf" should still list the ELM.05 tasks (written ELM.05
    papers don't exist, only praktyczny) instead of matching nothing.
    """
    return [t for t in tokens if t not in _PDF_HINTS and not _is_form_token(t)]
#: Polish month spellings for human labels (the DB stores folded forms).
_MONTH_PL = {
    "styczen": "styczeń", "luty": "luty", "marzec": "marzec", "kwiecien": "kwiecień",
    "maj": "maj", "czerwiec": "czerwiec", "lipiec": "lipiec", "sierpien": "sierpień",
    "wrzesien": "wrzesień", "pazdziernik": "październik", "listopad": "listopad",
    "grudzien": "grudzień", "probna": "próbna", "diagnostyczna": "diagnostyczna",
}


#: Folded month name -> calendar position, for chronological (not alphabetical)
#: ordering. "probna"/"diagnostyczna" fall to 0 (last).
_MONTH_RANK_SQL = ("CASE month " + " ".join(
    f"WHEN '{_m}' THEN {_i}" for _i, _m in enumerate(MONTH_LABELS, start=1))
    + " ELSE 0 END")


def _related_pdfs(cur: psycopg.Cursor, tokens: list[str], subject: str | None,  # noqa: C901
                  year: str | None = None, form: str | None = None,
                  trade: vocational.Trade | None = None,
                  ) -> list[dict[str, Any]]:
    """Whole papers to download for a query like "elm 02 egzamin" / "2024 pdf"."""
    code = None
    year_hint = year
    for token in tokens:
        if not year_hint and re.fullmatch(r"(19|20)\d{2}", token):
            year_hint = token
    for i, tok in enumerate(tokens):
        glued = _glued_code(tok)  # "m11", "elm05", "ee08"
        if glued:
            code = glued
            break
        if tok not in vocational.QUERY_TOKENS:
            continue
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        # A 4-digit number is a year, not a code number; a bare symbol means
        # the whole family (elm01..elm05).
        code = f"{tok}{nxt.zfill(2)}" if re.fullmatch(r"\d{1,3}", nxt) else tok
        break
    rows: list[tuple[Any, ...]] = []
    params: list[Any] = []
    # "informator" is a category, not a subject: use the whole informator set.
    info_mode = (code is None and trade is None
                 and (subject == "informator" or "informator" in tokens))
    if code:
        if re.fullmatch(r"[a-z]{1,4}\d{2}", code):
            where = "id LIKE %s AND duplicate_of IS NULL"
            params.append(code + "%")
        else:
            where = "id ~ %s AND duplicate_of IS NULL"
            params.append(f"^{code}[0-9]")
    elif trade:
        placeholders = ", ".join(["%s"] * len(trade.codes))
        like_conds = " OR ".join(["id LIKE %s"] * len(trade.codes))
        where = (f"(subject IN ({placeholders}) OR {like_conds}) "
                 f"AND exam_pdf IS NOT NULL AND duplicate_of IS NULL")
        params.extend([*trade.codes, *[f"{c}%" for c in trade.codes]])
    elif info_mode:
        # Bound parameter, not a literal "%" (which would collide with psycopg's
        # placeholder formatting when other params are present).
        where = "category LIKE %s AND exam_pdf IS NOT NULL AND duplicate_of IS NULL"
        params.append("informator%")
    elif subject:
        where = "subject = %s AND exam_pdf IS NOT NULL AND duplicate_of IS NULL"
        params.append(subject)
    else:
        return []
    # The hinted year has to win in SQL, otherwise the newest 12 rows would not
    # even include it. A requested exam form sorts its matching cards first.
    order_parts: list[str] = []
    order_params: list[Any] = []
    if year_hint:
        order_parts.append("(year::text = %s) DESC")
        order_params.append(str(year_hint))
    if form:
        order_parts.append("(id LIKE %s) DESC")
        order_params.append(f"%-{form}%")
    # Months are stored as folded names; compare by calendar position so
    # "czerwiec" sorts after "styczen" within a year.
    order_parts += ["year DESC NULLS LAST", f"{_MONTH_RANK_SQL} DESC NULLS LAST"]
    order = "ORDER BY " + ", ".join(order_parts) + " LIMIT 12"
    cur.execute(f"SELECT id, subject, category, year, month, level, variant, exam_pdf "
                f"FROM papers WHERE {where} {order}", [*params, *order_params])
    rows = cur.fetchall()
    out = []
    for (paper_id, paper_subject, paper_category, paper_year, month, level, variant,
         exam_pdf) in rows:
        if code:
            label = (f"{code[:-2].upper()}.{code[-2:]}"
                     if re.fullmatch(r"[a-z]+\d{2}", code) else code.upper())
        elif re.fullmatch(r"[a-z]{1,4}\d{2}", paper_subject or ""):
            label = f"{paper_subject[:-2].upper()}.{paper_subject[-2:]}"
        elif info_mode:
            label = CATEGORY_LABELS.get(paper_category, paper_category)
        else:
            label = SUBJECT_LABELS.get(paper_subject, paper_subject)
        # Poziom is what tells a podstawowa arkusz apart from a rozszerzona one.
        level_label = {"podstawowa": "podstawowa",
                       "rozszerzona": "rozszerzona"}.get(level or "", "")
        if level_label:
            label = f"{label} ({level_label})"
        if variant == "stara":
            label = f"{label} (stara)"
        # Vocational ids end -pisemny/-praktyczny/-ustny (with optional seq).
        form_match = re.search(r"-(pisemny|praktyczny|ustny)(?:-\d+)?$", paper_id)
        if form_match:
            label = f"{label} ({form_match.group(1)})"
        if paper_year:
            when = f"{_MONTH_PL.get(month, month) + ' ' if month else ''}{paper_year}"
            label = f"{label} · {when}".strip()
        # The exact PDF filename, so the download card is unambiguous.
        file_name = (exam_pdf or "").rsplit("/", 1)[-1] or paper_id
        out.append({"id": paper_id, "label": label, "year": paper_year, "month": month,
                    "level": level, "level_label": level_label, "file": file_name,
                    "url": f"/pdf/{paper_id}"})
    return out


@app.get("/api/search")
def search(  # noqa: C901 - pipeline of query attempts, not nested logic
    q: str = "",
    subject: str | None = None,
    category: str | None = None,
    level: str | None = None,
    ptype: str | None = None,
    topic: str | None = None,
    difficulty: str | None = None,
    method: str | None = None,
    has: str | None = None,
    source: str | None = None,
    year: str | None = None,
    sort: str = "relevance",
    count: str | None = None,
    page: int = Query(1, ge=1, le=1000),
    limit: int = Query(20, ge=1, le=MAX_LIMIT),
    include_duplicates: bool = False,
    matching_strategy: str = "last",
    show_ranking_score: bool = False,
    show_ranking_score_details: bool = False,
    aggs: str | None = None,
    highlight: str | None = None,
    fields: str | None = None,
) -> dict[str, Any]:
    # Parameter sanitization
    page = int(page.default if hasattr(page, "default") else page)
    limit = int(limit.default if hasattr(limit, "default") else limit)
    query_text = normalize.sanitize_text(q, MAX_QUERY_LEN)
    # SearXNG-style operators in the query box: ``!bang`` filters, ``"phrase"``,
    # ``-exclude`` and ``!!`` (feeling lucky). An explicit API parameter always
    # wins over a bang; the free text is what remains after operators are taken.
    parsed = query_syntax.parse(query_text)
    display_query = query_text
    query_text = parsed.text
    subject = normalize.safe_token(subject) or parsed.subject
    category = normalize.safe_token(category) or parsed.category
    level = normalize.safe_token(level) or parsed.level
    topic = normalize.sanitize_text(topic, 60)
    difficulty = normalize.safe_token(difficulty, limit=1)
    method = normalize.sanitize_text(method, 30).lower()
    has = normalize.safe_token(has) or parsed.has
    source = normalize.safe_token(source) or parsed.source
    if source not in _SOURCES:
        source = None
    year = normalize.safe_token(year, limit=4)
    sort = sort if sort in ("relevance", "year") else "relevance"
    if sort == "relevance" and parsed.sort:
        sort = parsed.sort
    if ptype in (None, "", "all") and parsed.ptype:
        ptype = parsed.ptype
    matching_strategy = (matching_strategy if matching_strategy in matching.STRATEGIES
                         else "last")
    agg_spec = _parse_aggs(aggs)
    highlight_conf = _parse_highlight(highlight)
    project_fields = _parse_fields(fields)
    count = count if (count in _COUNT_FIELDS or count == "topic") else None
    norm_query = normalize.search_text(query_text)
    raw_tokens = _expand_code_tokens(list(normalize.search_tokens(norm_query)))
    tokens = [_EPONYM_ALIASES.get(t, t) for t in raw_tokens]
    # Whether the user asked for the whole paper ("…pdf/egzamin/arkusz").
    wants_pdf = any(t in _PDF_HINTS for t in tokens) or parsed.papers
    # "elm 02 pdf 2023" asks for that exam family: detect the code up front and
    # treat the "pdf/egzamin/arkusz" words as stopwords, otherwise they'd be
    # required to appear in the question text and match nothing.
    code_paper = None
    for _i, _tok in enumerate(tokens):
        glued = _glued_code(_tok)  # "m11", "elm05", "ee08"
        if glued:
            code_paper = glued
            break
        if _tok not in vocational.QUERY_TOKENS:
            continue
        _next = tokens[_i + 1] if _i + 1 < len(tokens) else ""
        # A 4-digit number is a year, not a code number; a bare symbol means
        # the whole family (elm01..elm05).
        code_paper = f"{_tok}{_next.zfill(2)}" if re.fullmatch(r"\d{1,3}", _next) else _tok
        break
    # Only real question types are accepted; anything else would silently empty
    # the result set.
    if ptype not in (None, "", "all") and ptype not in _PTYPES:
        ptype = None
    clauses, filter_values = _build_filters({
        "subject": subject, "category": category, "level": level, "ptype": ptype,
        "year": year, "difficulty": difficulty, "method": method, "source": source,
    })
    # Operators from the query box: a quoted phrase must appear (adjacent, with
    # inflection tolerance) and `-term` must not appear in the question text.
    for phrase in parsed.phrases:
        phrase_tsq = _phrase_tsquery(phrase)
        if phrase_tsq:
            clauses.append("text_vec @@ to_tsquery('simple', %s)")
            filter_values.append(phrase_tsq)
    # Exclusions go through the same normalizer as phrases: raw user text
    # (`-(`, `-a:b`, `-"two words"`) is not valid tsquery, and `-ciąg` must be
    # folded to match the diacritic-free index.
    for term in parsed.exclude:
        term_tsq = _phrase_tsquery(term)
        if term_tsq:
            clauses.append("NOT coalesce(text_vec @@ to_tsquery('simple', %s), false)")
            filter_values.append(term_tsq)
    if not include_duplicates:
        # Re-hosted/mislabelled duplicate papers are hidden from results by
        # default (they still resolve via direct /paper and /question URLs).
        clauses.insert(0, "duplicate_of IS NULL")
    topic = (topic or "").strip()[:60]
    if topic:
        # Match topic either through hierarchical ltree path (<@) or indexed array overlap (&&),
        # falling back to substring search for non-standard user labels
        topic_slug = taxonomy.slugify_label(topic)
        if topic_slug:
            # Check ltree subtree / wildcard: matches both direct topic and all subtopics
            clauses.append("(topic_paths ~ %s OR topics_arr && ARRAY[%s]::text[] "
                           "OR position(lower(%s) in lower(topics)) > 0)")
            filter_values.extend([f"*.{topic_slug}.*", topic, topic])
        else:
            clauses.append("position(lower(%s) in lower(topics)) > 0")
            filter_values.append(topic)
    # A qualification code in the query ("elm 02") anchors the whole search to
    # that exam family instead of matching unrelated papers that mention it.
    trade, trade_tokens = vocational.find_trade(tokens)
    if code_paper and not subject:
        if re.fullmatch(r"[a-z]{1,4}\d{2}", code_paper):
            clauses.append("(paper_id LIKE %s OR meta_vec @@ to_tsquery('simple', %s))")
            filter_values.extend([code_paper + "%", code_paper])
        else:
            clauses.append("(paper_id ~ %s OR meta_vec @@ to_tsquery('simple', %s))")
            filter_values.extend([f"^{code_paper}[0-9]", code_paper])
    elif trade and not subject:
        placeholders = ", ".join(["%s"] * len(trade.codes))
        clauses.append(f"(subject IN ({placeholders}) OR meta_vec @@ to_tsquery('simple', %s))")
        filter_values.extend([*trade.codes, trade.query_str])
    # "zadania zamknięte" / "otwarte" ask for a question type; a hard ptype
    # filter is far more accurate than matching the words in the task text.
    qtype = next((_QTYPE_TOKENS[t] for t in tokens if t in _QTYPE_TOKENS), None)
    if qtype and ptype in (None, "", "all"):
        # An explicit ptype filter wins; never emit two contradictory clauses.
        clauses.append("ptype = %s")
        filter_values.append(qtype)
    if qtype:
        tokens = [t for t in tokens if t not in _QTYPE_TOKENS]
    if "prawda" in tokens and "falsz" in tokens:
        if ptype in (None, "", "all"):
            clauses.append("ptype = %s")
            filter_values.append("true_false")
        tokens = [t for t in tokens if t not in ("prawda", "falsz")]
    has = (has or "").strip().lower()
    if has == "solution":
        clauses.append("solution IS NOT NULL AND solution <> ''")
    elif has in ("answer", "key"):
        clauses.append("((answer_text IS NOT NULL AND answer_text <> '') "
                       "OR (answer IS NOT NULL AND answer <> ''))")
    offset = (page - 1) * limit
    hints = _parse_hints(tokens)
    # Natural-language queries ("jak obliczyć pole trójkąta") have no explicit
    # subject, so infer it from domain keywords as a soft ranking boost.
    if hints["subject"] is None:
        hints["subject"] = nlq.subject_hint(tokens)
    years = list(dict.fromkeys(int(t) for t in tokens if _YEAR_TOKEN.match(t)))
    if years and not (year and year.isdigit()):
        placeholders = ", ".join(["%s"] * len(years))
        clauses.append(f"year IN ({placeholders})")
        filter_values.extend(years)

    # A query is "anchored" when it names a paper/metadata set. Then the
    # whole-paper words ("pdf", "egzamin", exam forms) and the year must not be
    # required in the task text — the anchor already narrows the search. Done
    # after the hints so a plain subject word still counts as an anchor.
    anchored = bool(code_paper or trade or subject or hints.get("subject")
                    or hints.get("category") or hints.get("year") or years)
    # Capture the requested exam form before it is stripped; a form-preferring
    # attempt runs first and falls through when no task has that form.
    form_token = next((t for t in tokens if _is_form_token(t)), None)
    form = _form_canon(form_token) if form_token else None
    if anchored:
        tokens = _strip_paper_hints(tokens)
    meta_tokens, text_tokens = _split_query_tokens(tokens, set(trade_tokens))

    # The download/form words must not be required to appear in the text
    # (elm02 papers don't contain "2023" in their text; a year is handled by the
    # `year IN (...)` clause above and `_split_query_tokens` already drops it).
    if anchored:
        text_tokens = _strip_paper_hints(text_tokens)
    text_tokens = _drop_common_tokens(text_tokens)
    # Meilisearch's `frequency` strategy drops the most common query words
    # first; fetch their corpus frequencies to order the relaxation attempts.
    token_freq = (_token_frequencies(text_tokens)
                  if matching_strategy == "frequency" and len(text_tokens) >= 2 else {})

    # A phrase like "zbiory zadań" is a navigation request, not a request for
    # questions about sets; only force the collection when two markers co-occur.
    _collection_markers = {"zadan", "zadania", "zbior", "zbiory"} & set(tokens)
    if (len(_collection_markers) >= 2 and _collection_markers & {"zbior", "zbiory"}
            and not (category and category != "all")):
        clauses.append("category = %s")
        filter_values.append("zbiory")

    # When an academic Matura subject is inferred from specific domain keywords (e.g. biology
    # genetics, photosynthesis, PCR; physics AC circuits, Lorentz force; chemistry reactions),
    # ensure unrelated vocational trade exams ('egzamin-zawodowy', 'informator-zawodowy')
    # do not hijack or clutter results unless the user explicitly requested vocational codes/trades.
    if (hints.get("subject") in _ACADEMIC_SUBJECTS
            and not (code_paper or trade or "zawodowy" in tokens)
            and not (category and category not in ("all", "matura", "probna"))):
        clauses.append("category NOT IN ('egzamin-zawodowy', 'informator-zawodowy')")

    rank_years = [int(year)] if (year and year.isdigit()) else years
    if code_paper:
        rank_subjects = [code_paper]
    elif trade:
        rank_subjects = list(trade.codes)
    else:
        rank_subjects = (_SUBJECT_ALIASES.get(hints["subject"], [hints["subject"]])
                         if hints["subject"] else [])

    # Query attempts, most precise first: metadata is matched against its own
    # indexed vector, content against the text vector. The bare-metadata
    # attempt is held back until after the trigram fallback so a typo next to a
    # metadata word still reaches fuzzy instead of returning the whole corpus.
    attempts = _build_attempts(meta_tokens, text_tokens)
    meta_and = _tsq_exact(meta_tokens) if meta_tokens else ""
    primary, meta_only = _partition_attempts(attempts)
    primary = _apply_matching_strategy(primary, text_tokens, matching_strategy, token_freq)
    # `all` never drops a term: skip every relaxation below (typo correction
    # still runs, since it preserves the token set).
    strict_match = matching_strategy == "all"

    # The exam form ("pisemny"/"praktyczny"…) is encoded in the paper id, not
    # in every task's metadata (a topic word can contain the form lexeme), so
    # match the id suffix. If no paper carries that form ("elm 05 pisemny" —
    # only praktyczny papers exist) they return 0 and the unconditional
    # attempts take over, so nothing collapses to zero.
    form_cond = "paper_id LIKE %s"
    form_like = f"%-{form}%" if form else None
    form_primary: list[Attempt] = []
    form_meta_only: Attempt | None = None
    if form and primary:
        form_primary = [([*conds, form_cond], coverage, [*vals, form_like], rank_tsq)
                        for conds, coverage, vals, rank_tsq in primary]
    if form and meta_only is not None:
        conds, coverage, vals, rank_tsq = meta_only
        form_meta_only = ([*conds, form_cond], coverage, [*vals, form_like], rank_tsq)

    # A "strong" anchor is a qualification code, an explicit subject filter, or
    # a year — precise and unambiguous. A lone level/category/subject word does
    # NOT qualify, so a typo beside it still returns nothing (the documented
    # contract) instead of dumping that whole set.
    # "informator" explicitly names a whole paper set; anchor on it too.
    informator_anchor = "informator" in tokens
    strong_anchor = bool(code_paper or trade or subject or years or informator_anchor)
    total = 0
    rows: list[Any] = []
    fuzzy = False
    relaxed = False
    # Rows before this index matched the query exactly; the rest topped the
    # first page up from looser attempts and must stay after them.
    exact_rows: int | None = None
    counts: list[dict[str, Any]] = []
    aggregations: dict[str, Any] = {}
    # Conditions of the attempt that actually matched, so `?count=` aggregates
    # over the same set as the results.
    matched_conds: list[str] = []
    matched_values: list[Any] = []
    corrected: dict[str, str] = {}
    with db.pooled() as conn, conn.cursor() as cur:
        if not attempts:
            total, rows = _list_filtered(cur, clauses, filter_values, limit, offset)
        else:
            ladder = [*form_primary, *primary]
            matched_at = -1
            for i, att in enumerate(ladder):
                total, rows = _run_attempt(cur, clauses, filter_values, sort, limit,
                                           offset, att, hints, rank_years, rank_subjects)
                if total:
                    matched_conds, matched_values = att[0], att[2]
                    matched_at = i
                    break
            if (0 < total < limit and offset == 0 and sort == "relevance"
                    and matching_strategy == "last"):
                # A long, specific query can match one task word for word while
                # the looser attempts behind it hold the other obvious answers
                # ("czerwiec 1976 radom ursus … kor" found only a textbook task).
                # Top the first page up from them, after the exact matches.
                rows = list(rows)
                exact_rows = len(rows)
                seen = {row[0] for row in rows}
                for att in ladder[matched_at + 1:]:
                    _, more = _run_attempt(cur, clauses, filter_values, sort, limit, 0,
                                           att, hints, rank_years, rank_subjects)
                    for row in more:
                        if row[0] not in seen and len(rows) < limit:
                            seen.add(row[0])
                            rows.append(row)
                    if len(rows) >= limit:
                        break
                if len(rows) > total:
                    total, relaxed = len(rows), True
                else:
                    exact_rows = None
            if not rows and not total and text_tokens:
                fixed_tokens, corrections = _correct_tokens(cur, text_tokens)
                if corrections:
                    # A correction can land on a very common word, which the
                    # original tokens were already protected against; drop the
                    # same common words here (reusing the cursor) so a corrected
                    # query can't match tens of thousands of rows.
                    fixed_tokens = _drop_common_tokens(fixed_tokens, cur)
                    fixed_primary, _ = _partition_attempts(
                        _build_attempts(meta_tokens, fixed_tokens))
                    fixed_primary = _apply_matching_strategy(
                        fixed_primary, fixed_tokens, matching_strategy, token_freq)
                    for att in fixed_primary:
                        total, rows = _run_attempt(cur, clauses, filter_values, sort,
                                                   limit, offset, att, hints, rank_years,
                                                   rank_subjects)
                        if total:
                            matched_conds, matched_values = att[0], att[2]
                            break
                    if total:
                        corrected = corrections
            # Search worked solutions before falling back to trigram typos.
            # Exact matches in solutions (e.g. character names or answers in worked
            # solutions) are far more precise than fuzzy trigram matches in text.
            if not rows and not total and text_tokens and not strict_match:
                sol_attempts: list[tuple[str, list[str]]] = []
                sol_and = _tsq_and(text_tokens)
                sol_attempts.append((sol_and, text_tokens))
                anchors = [t for t in text_tokens if nlq.is_domain_anchor(t)]
                others = [t for t in text_tokens if not nlq.is_domain_anchor(t)]
                if anchors and others:
                    sol_anchor_other = f"({_tsq_and(anchors)}) & ({_tsq_or(others)})"
                    sol_attempts.append((sol_anchor_other, text_tokens))
                if len(anchors) >= 2:
                    pairs = [f"({_tsq_term(a1)} & {_tsq_term(a2)})"
                             for i, a1 in enumerate(anchors) for a2 in anchors[i + 1:]]
                    sol_pairs = " | ".join(pairs)
                    sol_attempts.append((sol_pairs, anchors))
                elif anchors:
                    sol_anchor = _tsq_and(anchors)
                    sol_attempts.append((sol_anchor, anchors))
                if anchors and others:
                    sol_attempts.extend(
                        (f"({_tsq_term(a)}) & ({_tsq_and(others)})", [a, *others])
                        for a in anchors
                    )
                if anchors:
                    sol_attempts.extend((_tsq_term(a), [a]) for a in anchors)
                for sol_tsq, cov in sol_attempts:
                    total, rows = _run_attempt(
                        cur, clauses, filter_values, sort, limit, offset,
                        (["solution_vec @@ to_tsquery('simple', %s)"], cov,
                         [sol_tsq], sol_tsq),
                        hints, rank_years, rank_subjects)
                    if total:
                        matched_conds = ["solution_vec @@ to_tsquery('simple', %s)"]
                        matched_values = [sol_tsq]
                        break
            if not rows and not total and text_tokens and not strict_match:
                rows, total, fuzzy = _run_fuzzy(
                    cur, clauses, filter_values, meta_tokens, meta_and, text_tokens,
                    norm_query, sort, limit, offset)
            if not rows and not total and not text_tokens:
                for att in (form_meta_only, meta_only):
                    if att is None:
                        continue
                    total, rows = _run_attempt(cur, clauses, filter_values, sort, limit,
                                               offset, att, hints, rank_years,
                                               rank_subjects)
                    if total:
                        matched_conds, matched_values = att[0], att[2]
                        break
            # Last resort: a strongly anchored query must never collapse to
            # zero. A qualification code returns its exam family; otherwise the
            # metadata word returns its set (ranked by year), so
            # "elm 05 teoretyczny" shows the ELM.05 tasks instead of nothing.
            if not rows and not total and strong_anchor and not strict_match:
                if code_paper or trade:
                    total, rows = _list_filtered(cur, clauses, filter_values,
                                                 limit, offset)
                elif meta_tokens:
                    total, rows = _run_attempt(
                        cur, clauses, filter_values, sort, limit, offset,
                        (["meta_vec @@ to_tsquery('simple', %s)"], [], [meta_and], None),
                        hints, rank_years, rank_subjects)
                relaxed = bool(total)
        # Optional aggregate: value counts over the same matched set.
        if count:
            counts = _count_groups(cur, [*clauses, *matched_conds],
                                   [*filter_values, *matched_values], count)
        # Elasticsearch-style aggregations over the same matched set.
        if agg_spec:
            aggregations = _run_aggs(cur, [*clauses, *matched_conds],
                                     [*filter_values, *matched_values], agg_spec)

    # Second stage: re-score the wider lexical candidate set. Skipped for the
    # explicit year sort and for fuzzy rows (different column layout).
    want_score = show_ranking_score or show_ranking_score_details
    ranking: dict[str, tuple[float, dict[str, float]]] = {}
    if rows and not fuzzy and sort != "year":
        groups = [rows] if exact_rows is None else [rows[:exact_rows], rows[exact_rows:]]
        reranked: list[Any] = []
        for group in groups:
            group_rows, scored = rerank.rerank_scored(group, text_tokens, N_COLUMNS,
                                                      QUALITY_INDICES, limit)
            reranked.extend(group_rows)
            if want_score:
                ranking.update({row[0]: sc for row, sc in zip(group_rows, scored, strict=True)})
        rows = reranked[:limit]
    elif rows and want_score and text_tokens:
        # No rerank happened (fuzzy rows or the year sort); still expose a score
        # without reordering the page.
        if fuzzy:
            ranking = {row[0]: (float(row[N_COLUMNS] or 0.0), {}) for row in rows[:limit]}
        else:
            scored = rerank.score_rows(rows, text_tokens, N_COLUMNS, QUALITY_INDICES)
            ranking = {row[0]: s for row, s in zip(rows, scored, strict=True)}

    match_tokens = [corrected.get(t, t) for t in tokens] if corrected else tokens
    # Quoted phrase words are highlighted in the snippet too, even though they
    # were pulled out of the free-text token stream.
    if parsed.phrases:
        match_tokens = [*match_tokens,
                        *(w for phrase in parsed.phrases
                          for w in normalize.search_tokens(phrase))]
    results = []
    for row in rows:
        rec = _row_payload(row[:N_COLUMNS])
        # Fall back to the worked solution for the snippet when OCR text is thin.
        rec["snippet"] = _snippet(rec["text"] or rec.get("solution") or "", match_tokens)
        score = ranking.get(row[0])
        if score is not None:
            rec["ranking_score"] = round(float(score[0]), 4)
            if show_ranking_score_details:
                rec["ranking_score_details"] = {k: round(float(v), 4)
                                                for k, v in score[1].items()}
        if highlight_conf:
            found = _highlight_fields(rec, match_tokens, highlight_conf)
            if found:
                rec["highlight"] = found
        rec = _with_answer_html(rec, answer_text=True)
        if project_fields:
            rec = _project(rec, project_fields)
        results.append(rec)

    # "…pdf / …egzamin / …arkusz" offers the whole papers to download; a bare
    # qualification code does the same (it already names the exam family).
    related_pdfs: list[dict[str, Any]] = []
    if wants_pdf or code_paper or trade or informator_anchor:
        hint = subject or (hints.get("subject") if isinstance(hints, dict) else None)
        hint_year = year or (hints.get("year") if isinstance(hints, dict) else None)
        if not hint_year:
            found = re.search(r"\b(19|20)\d{2}\b", query_text)
            hint_year = found.group(0) if found else None
        try:
            with db.pooled() as conn, conn.cursor() as cur:
                related_pdfs = _related_pdfs(cur, tokens, hint, hint_year, form, trade)
        except Exception:
            related_pdfs = []

    # `!!` (feeling lucky): hand the client the first hit's URL so it can jump
    # straight there; the web app also exposes a `/lucky` redirect route.
    lucky: dict[str, Any] | None = None
    if parsed.lucky and results:
        first = results[0]
        lucky = {"id": first["id"], "url": pages.question_path(first["id"]),
                 "paper_id": first.get("paper_id")}

    payload: dict[str, Any] = {
        "query": display_query,
        "bangs": parsed.bangs,
        "phrases": parsed.phrases,
        "excluded": parsed.exclude,
        "lucky": lucky,
        "total": total,
        "page": page,
        "limit": limit,
        "pages": (total + limit - 1) // limit,
        "fuzzy": fuzzy,
        "relaxed": relaxed,
        "corrected": corrected,
        "matching_strategy": matching_strategy,
        "count_by": count,
        "counts": counts,
        "results": results,
        "related_pdfs": related_pdfs,
    }
    if agg_spec:
        payload["aggregations"] = aggregations
    return payload


@app.get("/api/paper/{paper_id}")
def paper(paper_id: str) -> dict[str, Any]:
    if not _ID_RE.match(paper_id):
        raise HTTPException(status_code=400, detail="invalid paper id")
    with db.pooled() as conn, conn.cursor() as cur:
        cur.execute(f"SELECT {PAPER_COLUMNS} FROM papers WHERE id = %s", (paper_id,))
        prow = cur.fetchone()
        if prow is None:
            raise HTTPException(status_code=404, detail="paper not found")
        cur.execute(f"SELECT {SELECT_COLUMNS} FROM questions WHERE paper_id = %s "
                    "ORDER BY sort ASC", (paper_id,))
        rows = cur.fetchall()
        meta = _paper_meta_from_row(prow)
        questions = [_with_answer_html(_row_payload(r)) for r in rows]
    payload: dict[str, Any] = {"paper": meta, "questions": questions}
    return payload


@app.get("/api/question/{question_id:path}")
def question(question_id: str) -> dict[str, Any]:
    if len(question_id) > 200 or ".." in question_id:
        raise HTTPException(status_code=400, detail="invalid id")
    with db.pooled() as conn, conn.cursor() as cur:
        cur.execute(f"SELECT {SELECT_COLUMNS}, solutions FROM questions WHERE id = %s",
                    (question_id,))
        row = cur.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="question not found")
        rec = _row_payload(row[:N_COLUMNS])
        rec["solutions_raw"] = row[N_COLUMNS]
        rec["related"] = _related_questions(cur, rec)
    if pages.needs_solving(rec):
        try:
            from search_matugen import mistral_solve

            mistral_solve.on_demand_visit(question_id)
        except Exception:
            pass
    if rec.get("text"):
        rec["text_html"] = markdown.render(rec["text"])
    _with_answer_html(rec, answer_text=True)
    rec["solutions"] = pages.solution_options(rec)
    rec.pop("solutions_raw", None)
    return rec


@app.get("/api/solve-status/{question_id:path}")
def solve_status(question_id: str) -> dict[str, Any]:
    """Poll while the on-demand solver works on this page's question."""
    if len(question_id) > 200 or ".." in question_id:
        raise HTTPException(status_code=400, detail="invalid id")
    with db.pooled() as conn, conn.cursor() as cur:
        return _solve_status_payload(cur, question_id)


@app.get("/pdf/{paper_id}")
def source_pdf(paper_id: str) -> FileResponse:
    """Serve the complete original exam PDF (all pages) for a paper."""
    if not _ID_RE.match(paper_id):
        raise HTTPException(status_code=400, detail="invalid request")
    with db.pooled() as conn, conn.cursor() as cur:
        cur.execute("SELECT exam_pdf FROM papers WHERE id = %s", (paper_id,))
        row = cur.fetchone()
    if row is None or not row[0]:
        raise HTTPException(status_code=404, detail="paper not found")
    root = config.ARKUSZE_ROOT.resolve()
    pdf_path = (root / row[0]).resolve()
    if root not in pdf_path.parents or not pdf_path.is_file():
        raise HTTPException(status_code=404, detail="source pdf missing")
    # The same PDF is mirrored all over the web; point search engines at our
    # paper page so it isn't reported as a duplicate without a canonical.
    canonical = f'<{_absolute(pages.paper_path(paper_id))}>; rel="canonical"'
    return FileResponse(pdf_path, media_type="application/pdf", filename=pdf_path.name,
                        headers={"Link": canonical})


@app.get("/source/{paper_id}/{page_no}")
def source_page(paper_id: str, page_no: int) -> FileResponse:
    """Render one page of the original PDF (cached), for traceability."""
    if not _ID_RE.match(paper_id) or not (1 <= page_no <= 500):
        raise HTTPException(status_code=400, detail="invalid request")
    cache = _PAGE_CACHE / paper_id / f"page-{page_no:03d}.png"
    if not cache.exists():
        with db.pooled() as conn, conn.cursor() as cur:
            cur.execute("SELECT exam_pdf FROM papers WHERE id = %s", (paper_id,))
            row = cur.fetchone()
        if row is None or not row[0]:
            raise HTTPException(status_code=404, detail="paper not found")
        root = config.ARKUSZE_ROOT.resolve()
        pdf_path = (root / row[0]).resolve()
        if root not in pdf_path.parents and pdf_path != root:
            raise HTTPException(status_code=400, detail="invalid source path")
        if not pdf_path.is_file():
            raise HTTPException(status_code=404, detail="source pdf missing")
        with pymupdf.open(pdf_path) as doc:
            if page_no > doc.page_count:
                raise HTTPException(status_code=404, detail="page out of range")
            page = doc[page_no - 1]
            zoom = PAGE_DPI / 72.0
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
            cache.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache.with_suffix(".tmp.png")
            pix.save(str(tmp))
            tmp.replace(cache)
    return FileResponse(cache, media_type="image/png")


@app.api_route("/api/{rest:path}", methods=["GET", "HEAD", "POST", "OPTIONS"],
               include_in_schema=False)
def api_not_found(rest: str) -> JSONResponse:
    """Keep unmatched ``/api/*`` requests JSON instead of the HTML 404 page."""
    return JSONResponse({"detail": "not found", "path": f"/api/{rest}"}, status_code=404)


# Raw ASGI route (not a Mount) so the documented bare ``/mcp`` works without
# the trailing-slash redirect a Mount would impose on POST.
app.router.routes.append(Route("/mcp", endpoint=mcp_server.mcp_asgi_app,
                               include_in_schema=False))
app.mount("/img", StaticFiles(directory=str(config.IMAGES_ROOT), check_dir=False), name="img")
app.mount("/", StaticFiles(directory=str(config.WEB_ROOT), html=True), name="web")
