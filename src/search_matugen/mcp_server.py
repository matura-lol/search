"""Model Context Protocol server exposing the matura.lol search corpus.

Agents (Claude, ChatGPT, custom MCP clients) call these tools instead of
crawling the website: every tool reuses the *same* query layer as the REST API
(``search_matugen.server``), so MCP and ``/api/*`` always agree.

Two transports, one implementation:

* Streamable HTTP at ``/mcp`` (mounted by ``server.py``) — for remote clients.
* stdio via ``search-matugen mcp`` — for Claude Desktop / local agents.

Deliberately stateless (``stateless_http=True``) and read-only, so it can sit
behind a CDN and never keeps per-session state.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from importlib.metadata import PackageNotFoundError, version
from typing import TYPE_CHECKING, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings

from search_matugen import config

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

try:
    _VERSION = version("matura.lol")
except PackageNotFoundError:  # pragma: no cover - source checkout without install
    _VERSION = "0.0.0"

_INSTRUCTIONS = (
    "Search engine over Polish exam papers (matura, egzamin ósmoklasisty, "
    "egzamin gimnazjalny, próbne, informatory) with OCR text, answer keys and "
    "worked solutions. Query in Polish; use the metadata arguments for "
    "subject/year/level instead of stuffing them into the query. Ask "
    "`search_questions` first, then `get_question` for the full text, key and "
    "solution of a hit. Prefer these tools over fetching matura.lol HTML pages. "
    "Never invent a question, answer, or id: if a tool returns no results or an "
    "error, say so. Always cite the returned question id and paper id. Answer "
    "provenance (\"source\"): \"ocr\" is the official CKE key; \"site\" and \"matugen\" "
    "are curated, and \"ai\" is model-generated — label anything other than "
    "\"ocr\" as not an official CKE key."
)

mcp = MCPServer(
    name="matura.lol",
    title="matura.lol — wyszukiwarka zadań",
    website_url=f"{config.SITE_URL}/agents.md",
    instructions=_INSTRUCTIONS,
    version=_VERSION,
)


def _dumps(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


@mcp.tool(
    title="Search exam questions",
    description=(
        "Full-text search over Polish exam questions. Returns matching questions "
        "with id, paper, metadata, OCR text, answer key and a snippet. Use the "
        "returned `id` with `get_question` and `paper_id` with `get_paper`."
    ),
)
def search_questions(
    query: str,
    subject: str | None = None,
    category: str | None = None,
    level: str | None = None,
    ptype: str | None = None,
    topic: str | None = None,
    has: str | None = None,
    source: str | None = None,
    year: int | None = None,
    sort: str = "relevance",
    limit: int = 10,
    page: int = 1,
    matching_strategy: str = "last",
    show_ranking_score: bool = False,
    aggs: str | None = None,
    highlight: str | None = None,
    fields: str | None = None,
) -> str:
    """Search the corpus.

    Args:
        query: Polish words from the question, e.g. "ciąg geometryczny" or "fotosynteza".
        subject: Optional subject id, e.g. "matematyka", "biologia", "jezyk-polski".
        category: Optional paper category, e.g. "matura", "probna", "egzamin-osmoklasisty".
        level: Optional level, "podstawowa" or "rozszerzona".
        ptype: Optional question type, e.g. "closed" (multiple choice) or "open".
        topic: Optional topic label, e.g. "funkcje", "planimetria" (see list_facets).
        has: Optional material filter: "solution" (worked solution) or "answer" (key).
        source: Optional provenance filter, e.g. "ocr" (official CKE key) or "site"
            (task-collection provenance).
        year: Optional exam year, e.g. 2024.
        sort: "relevance" (default) or "year" (newest first).
        limit: Results to return (1-50).
        page: Result page, starting at 1.
        matching_strategy: "last" (default, progressively relaxes), "all" (every
            query word must match), or "frequency" (drops the most common words first).
        show_ranking_score: Add a relative `ranking_score` to each result.
        aggs: Optional JSON aggregations, e.g. '{"y":{"histogram":{"field":"year"}}}'.
        highlight: Optional highlighting: "1", a field list ("text,solution"), or
            a JSON object ({fields, pre_tags, post_tags, fragment_size}).
        fields: Optional comma-separated result projection, e.g. "id,text,answer".
    """
    from fastapi import HTTPException

    from search_matugen import server as api

    try:
        return _dumps(api.search(
            q=query,
            subject=subject,
            category=category,
            level=level,
            ptype=ptype,
            topic=topic,
            has=has,
            source=source,
            year=str(year) if year is not None else None,
            sort=sort,
            limit=max(1, min(limit, 50)),
            page=max(1, page),
            matching_strategy=matching_strategy,
            show_ranking_score=show_ranking_score,
            aggs=aggs,
            highlight=highlight,
            fields=fields,
        ))
    except HTTPException as exc:
        raise ToolError(str(exc.detail)) from exc
    except Exception as exc:
        raise ToolError(f"search failed: {exc}") from exc


@mcp.tool(
    title="Get one question",
    description=(
        "Fetch a single question by id: full OCR text, official answer key or "
        "AI solution, source PDF pages, and image URLs."
    ),
)
def get_question(question_id: str) -> str:
    """Fetch one question by its `id` (as returned by `search_questions`)."""
    from fastapi import HTTPException

    from search_matugen import server as api

    try:
        return _dumps(api.question(question_id))
    except HTTPException as exc:
        raise ToolError(str(exc.detail)) from exc
    except Exception as exc:
        raise ToolError(f"lookup failed: {exc}") from exc


@mcp.tool(
    title="Get a whole paper",
    description=(
        "Fetch a paper's metadata and every one of its questions in order. "
        "Use this to read a full exam without paginating the search API."
    ),
)
def get_paper(paper_id: str) -> str:
    """Fetch metadata plus all questions for a `paper_id`."""
    from fastapi import HTTPException

    from search_matugen import server as api

    try:
        return _dumps(api.paper(paper_id))
    except HTTPException as exc:
        raise ToolError(str(exc.detail)) from exc
    except Exception as exc:
        raise ToolError(f"lookup failed: {exc}") from exc


@mcp.tool(
    title="List subjects, categories and years",
    description=(
        "List the available subjects, paper categories, levels, question types, "
        "and the year range, with result counts. Use this to build valid filters."
    ),
)
def list_facets() -> str:
    """Available filter values with counts."""
    from search_matugen import server as api

    try:
        return _dumps(api.facets())
    except Exception as exc:
        raise ToolError(f"facets failed: {exc}") from exc


def _init_http() -> None:
    """Configure the Streamable-HTTP transport: stateless, JSON responses.

    DNS-rebinding protection is off because this is a public read-only endpoint
    behind a real hostname, not a localhost-bound developer server.

    Calling ``streamable_http_app()`` builds the shared session manager; we
    discard its Starlette wrapper and mount the raw ASGI handler instead so both
    ``/mcp`` and ``/mcp/`` work without a redirect.
    """
    mcp.streamable_http_app(
        streamable_http_path="/",
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )


_init_http()


class _MCPApp:
    """Raw ASGI handler, path-agnostic. Mount this at ``/mcp``.

    ``GET`` would open the optional server-to-client SSE stream. In stateless
    mode nothing is ever pushed on it, so it just idles on keep-alive pings until
    a proxy cuts it (~34 s), and clients reconnect in a loop. The spec lets the
    server answer 405 instead, which tells clients to skip the stream.

    A class instance rather than a function so Starlette's ``Route`` treats it
    as an ASGI app instead of a request/response endpoint.
    """

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http" and scope["method"] == "GET":
            await send({"type": "http.response.start", "status": 405,
                        "headers": [(b"allow", b"POST"), (b"content-type", b"application/json")]})
            await send({"type": "http.response.body",
                        "body": b'{"detail":"method not allowed; POST JSON-RPC to /mcp"}'})
            return
        await mcp.session_manager.handle_request(scope, receive, send)


mcp_asgi_app = _MCPApp()


@asynccontextmanager
async def lifespan(_app: Any) -> AsyncIterator[None]:
    """Run the MCP session manager for the lifetime of the FastAPI app."""
    async with mcp.session_manager.run():
        yield


def run_stdio() -> None:
    """Serve MCP over stdin/stdout (Claude Desktop, local agents)."""
    mcp.run(transport="stdio")
