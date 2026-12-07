"""Run the app behind the Mojo Gate front proxy (github.com/morawskidotmy/mojo-gate).

``matura-lol serve`` uses this by default: Mojo Gate listens on the requested
port and the app on an internal one with ``MOJO_GATE_FRONT_PROXY=1``. The proxy
enforces the rate limits, serves cached safe GET/HEAD responses, and reports
cache-hit analytics to ``/_mojo_gate/analytics``. Responses are the app's own,
so this changes speed, not behaviour.

Whenever the proxy can't be used (no Mojo toolchain to build it, no compiled
binary, a non-loopback host, ``--reload``) ``serve`` falls back to the app alone,
as before.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from search_matugen import config

#: Build the native binary into the repo (like the other Mojo modules) instead
#: of the user cache, so it is easy to find and reuse.
BUILD_DIR = config.PROJECT_ROOT / "build" / "mojo"
BINARY = BUILD_DIR / "gate_mojo"

#: Per-IP token buckets, mirroring ``server._RATE_RULES``. Order matters: Mojo
#: Gate picks the first matching prefix, so the most specific rule comes first.
#: The write endpoint's rule also bounds how often a public POST can flush the
#: proxy cache (Mojo Gate flushes on every non-GET/HEAD).
RATE_RULES: list[tuple[str, int, int]] = [
    ("/api/topic-suggestion", 20, 60),
    ("/api/search", 90, 60),
    ("/mcp", 60, 60),
    ("/source", 240, 60),
    ("/api", 400, 60),
]

#: Paths the proxy must not cache: UA-dependent pages (``/question/``), the MCP
#: transport, streamed/large media, and the proxy's own endpoints. ``/?problem=``
#: is handled by the app sending ``Cache-Control: no-store`` (it is UA-dependent).
#: The community write is listed too so its response is never cached (it is still
#: a non-GET/HEAD request, so the proxy flushes its cache for it — the rate rule
#: above bounds how often).
NO_CACHE_PREFIXES: list[str] = [
    "/_mojo_gate", "/question/", "/mcp", "/source", "/pdf", "/api/topic-suggestion",
]

ANALYTICS_ENDPOINT = "/_mojo_gate/analytics"
PURGE_ENDPOINT = "/_mojo_gate/purge"
HEALTH_PATH = "/api/health"

#: The app's own 429 body, so a proxy-generated rate-limit reply is identical.
RATE_LIMIT_MSG = '{"detail":"zbyt wiele żądań","retry_after":{retry}}'
#: Synthesized proxy responses (429/4xx/5xx/purge) carry the same `server`
#: header as the app (uvicorn), keeping responses byte-identical to the app's.
SERVER_HEADER = "uvicorn"


def _log(msg: str) -> None:
    print(f"[mojo-front] {msg}", flush=True)


def _mojo_compiler() -> str | None:
    import shutil

    for candidate in (os.environ.get("MOJO"), shutil.which("mojo"),
                      str(Path.home() / ".mojo-venv" / "bin" / "mojo")):
        if candidate and os.access(candidate, os.X_OK):
            return candidate
    return None


def ensure_binary() -> Path | None:
    """The Mojo Gate proxy binary, (re)built when the source is newer; None if impossible."""
    import mojo_gate

    os.environ.setdefault("MOJO_GATE_BUILD_DIR", str(BUILD_DIR))
    return mojo_gate.ensure_binary(target_path=BINARY)


def _purge_corpus_reloads(port: int) -> None:
    """Flush the proxy cache when the corpus is reloaded (``corpus_meta.loaded_at``).

    The old bespoke proxy polled this over libpq itself; Mojo Gate has no DB
    access, so the Python supervisor watches it and POSTs the purge endpoint.
    """
    import mojo_gate

    from search_matugen import db

    last: str | None = None
    while True:
        try:
            with db.pooled() as conn, conn.cursor() as cur:
                cur.execute("SELECT value FROM corpus_meta WHERE key = 'loaded_at'")
                row = cur.fetchone()
            value = str(row[0]) if row else None
            if value and last is not None and value != last:
                ok = mojo_gate.purge_cache(f"http://127.0.0.1:{port}", PURGE_ENDPOINT)
                _log(f"corpus reloaded ({value}): cache purge {'ok' if ok else 'FAILED'}")
            last = value
        except Exception:
            pass
        time.sleep(5)


def serve(port: int, upstream_port: int) -> bool:
    """Run the app on `upstream_port` behind Mojo Gate on `port`.

    Returns False (before starting anything) when the proxy can't be used, so the
    caller serves the app alone instead.
    """
    binary = ensure_binary()
    if binary is None:
        _log("front proxy unavailable (no compiled binary): serving the Python app alone")
        return False

    import mojo_gate

    os.environ["MATURA_FRONT_PROXY"] = "1"  # read when search_matugen.server is imported
    watcher = threading.Thread(target=_purge_corpus_reloads, args=(port,),
                               name="mojo-corpus-watch", daemon=True)
    watcher.start()
    _log(f"proxy on 127.0.0.1:{port} -> app 127.0.0.1:{upstream_port} ({binary})")
    mojo_gate.serve(
        "search_matugen.server:app",
        host="127.0.0.1",
        port=port,
        upstream_port=upstream_port,
        rate_rules=RATE_RULES,
        rate_limit_msg=RATE_LIMIT_MSG,
        no_cache_prefixes=NO_CACHE_PREFIXES,
        analytics_endpoint=ANALYTICS_ENDPOINT,
        purge_endpoint=PURGE_ENDPOINT,
        server_header=SERVER_HEADER,
        health_path=HEALTH_PATH,
        log_level="info",
    )
    return True
