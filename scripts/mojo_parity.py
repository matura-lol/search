#!/usr/bin/env python3
"""Parity test: the Mojo front proxy must answer exactly like the Python app.

Sends the same requests, as lighttpd forwards them, to a reference Python
server (normal mode: it rate-limits itself) and to the Mojo Gate front proxy (in
front of a Python started with MOJO_GATE_FRONT_PROXY=1), then compares status
lines, headers (except ``date`` and hop-by-hop ``connection``) and bodies.
Every request is sent twice so the second one exercises the Mojo cache.

Start both apps with scripts/mojo_test_app.py (its docstring has the exact
commands): ANALYTICS_LOG makes them log analytics to files instead of the
production tables, so what each side records can be compared too.

usage: mojo_parity.py --ref 8092 --mojo 8091 --ref-log A --front-log B [--paths N]
"""

from __future__ import annotations

import argparse
import gzip
import re
import socket
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

HOP = {"date", "connection"}
BASE_HEADERS = {
    "Host": "matura.lol",
    "X-Forwarded-Proto": "https",
    "X-Forwarded-Host": "matura.lol",
    "User-Agent": "matura-parity-test/1.0",
}
VARIANTS = {
    "plain": {},
    "gzip": {"Accept-Encoding": "gzip, deflate, br"},
    "cors": {"Origin": "https://example.org"},
    "ai": {"User-Agent": "Mozilla/5.0 (compatible; ClaudeBot/1.0; +claudebot@anthropic.com)"},
    "cookie": {"Cookie": "a=b", "Origin": "https://example.org"},
    "etag": {"If-None-Match": '"x"'},
}
STATIC_PATHS = [
    "/", "/?q=funkcja", "/?q=krzy%C5%BC%C3%B3wka",
    "/?problem=matematyka-2024-maj-matura-podstawowa/zad/1",
    "/index.html", "/browse", "/about", "/docs", "/privacy", "/terms", "/statystyka",
    "/robots.txt", "/llms.txt", "/agents.md", "/sitemap.xml", "/sitemap-papers.xml",
    "/style.css", "/style.css?v=1", "/app.js", "/favicon.svg", "/og.png", "/nope.css",
    "/does-not-exist",
    "/api", "/api/health", "/api/facets", "/api/openapi.json",
    "/api/suggest?q=funk", "/api/suggest?q=", "/api/suggest?q=%C5%BC%C3%B3%C5%82",
    "/api/search?q=funkcja&limit=10", "/api/search?q=krzy%C5%BC%C3%B3wka+bezrogi",
    "/api/search?q=elm+2026", "/api/search?q=ciag+arytmetyczny&subject=matematyka",
    "/api/search?q=", "/api/search?q=a&limit=1000", "/api/search?q=x&page=-1",
    "/api/search?q=%27%3B+drop+table+questions%3B--", "/api/search?q=" + "a" * 300,
    "/api/paper/matematyka-2024-maj-matura-podstawowa", "/api/paper/../../etc/passwd",
    "/api/paper/nope", "/api/question/matematyka-2024-maj-matura-podstawowa/zad/1",
    "/api/question/nope/zad/1", "/api/whatever", "/paper/matematyka-2024-maj-matura-podstawowa",
    "/question/matematyka-2024-maj-matura-podstawowa/zad/1", "/question/nope/zad/9",
    "/%61pi/health", "/api/health?x=%ZZ", "//api/health",
    "/img/matematyka-2024-maj-matura-podstawowa/zad-1.webp", "/img/nope/zad-1.webp",
    "/pdf/matematyka-2024-maj-matura-podstawowa", "/pdf/nope",
    "/source/matematyka-2024-maj-matura-podstawowa/1",
    "/source/matematyka-2024-maj-matura-podstawowa/999",
]


def read_response(sock: socket.socket, head_only: bool) -> bytes:
    """Read exactly one HTTP response (content-length, chunked or EOF framed)."""
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(65536)
        if not chunk:
            return data
        data += chunk
    head, rest = data.split(b"\r\n\r\n", 1)
    headers = head.decode("latin1").lower()
    status = int(head.split(b" ", 2)[1])
    if head_only or status in (204, 304) or 100 <= status < 200:
        return head + b"\r\n\r\n"
    m = re.search(r"\r\ncontent-length: *(\d+)", headers)
    if m:
        need = int(m.group(1))
        while len(rest) < need:
            chunk = sock.recv(65536)
            if not chunk:
                break
            rest += chunk
        return head + b"\r\n\r\n" + rest[:need]
    if "transfer-encoding: chunked" in headers:
        while not rest.endswith(b"0\r\n\r\n"):
            chunk = sock.recv(65536)
            if not chunk:
                break
            rest += chunk
        return head + b"\r\n\r\n" + rest
    while True:
        chunk = sock.recv(65536)
        if not chunk:
            break
        rest += chunk
    return head + b"\r\n\r\n" + rest


def request(port: int, method: str, target: str, headers: dict[str, str],
            version: str = "HTTP/1.1", body: bytes = b"", close: bool = True) -> bytes:
    lines = [f"{method} {target} {version}"]
    for k, v in headers.items():
        lines.append(f"{k}: {v}")
    if body:
        lines.append(f"Content-Length: {len(body)}")
    if close and version == "HTTP/1.1":
        lines.append("Connection: close")
    raw = ("\r\n".join(lines) + "\r\n\r\n").encode("latin1") + body
    with socket.create_connection(("127.0.0.1", port), timeout=120) as sock:
        sock.sendall(raw)
        return read_response(sock, method == "HEAD")


def unchunk(body: bytes) -> bytes:
    out, i = b"", 0
    while True:
        j = body.index(b"\r\n", i)
        size = int(body[i:j].split(b";")[0], 16)
        if size == 0:
            return out
        out += body[j + 2:j + 2 + size]
        i = j + 2 + size + 2


def normalize(resp: bytes, target: str) -> tuple[str, list[tuple[str, str]], bytes]:
    head, _, body = resp.partition(b"\r\n\r\n")
    lines = head.decode("latin1").split("\r\n")
    hdrs = []
    for line in lines[1:]:
        name, _, value = line.partition(":")
        if name.lower() not in HOP:
            hdrs.append((name.lower(), value.strip()))
    h = dict(hdrs)
    if h.get("transfer-encoding") == "chunked" and body:
        body = unchunk(body)
    if target.startswith(("/question/", "/?problem=")):
        # related-tile colours are shuffled per render (pages.py) - compare the rest
        if h.get("content-encoding") == "gzip" and body:
            body = gzip.decompress(body)
            hdrs = [(k, v) for k, v in hdrs if k not in ("content-length", "content-encoding",
                                                         "transfer-encoding")]
        body = re.sub(rb'style="[^"]*"', b'style=""', body)
        hdrs = [(k, v) for k, v in hdrs if k != "content-length"]
    return lines[0], hdrs, body


def diff(a, b) -> str:
    if a[0] != b[0]:
        return f"status {a[0]!r} != {b[0]!r}"
    if a[1] != b[1]:
        sa, sb = set(a[1]), set(b[1])
        return (f"headers ref-only={sorted(sa - sb)} mojo-only={sorted(sb - sa)} "
                f"order-same={sa == sb}")
    if a[2] != b[2]:
        return f"body differs ({len(a[2])} vs {len(b[2])} bytes)"
    return ""


def sample_paths(n: int, ref: int, mojo: int) -> list[str]:
    paths: list[str] = []
    try:
        index = request(ref, "GET", "/sitemap.xml", BASE_HEADERS)
        request(mojo, "GET", "/sitemap.xml", BASE_HEADERS)
        root = ET.fromstring(index.partition(b"\r\n\r\n")[2])
        locs = [e.text for e in root.iter() if e.tag.endswith("loc")]
        for loc in locs[:3]:
            sm = request(ref, "GET", loc.replace("https://matura.lol", ""), BASE_HEADERS)
            # same request to the proxy so both sides record the same analytics
            request(mojo, "GET", loc.replace("https://matura.lol", ""), BASE_HEADERS)
            body = sm.partition(b"\r\n\r\n")[2]
            if body[:2] == b"\x1f\x8b":
                body = gzip.decompress(body)
            urls = [e.text for e in ET.fromstring(body).iter() if e.tag.endswith("loc")]
            step = max(1, len(urls) // max(1, n // 3))
            paths += [u.replace("https://matura.lol", "") for u in urls[::step]][: n // 3]
    except Exception as exc:
        print(f"  (sitemap sampling failed: {exc})")
    for p in list(paths):
        if p.startswith("/paper/"):
            paths.append("/api/paper/" + p[len("/paper/"):])
        elif p.startswith("/question/"):
            paths.append("/api/question/" + p[len("/question/"):])
    return paths


def main() -> int:  # noqa: C901 - a flat sequence of independent test sections
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref", type=int, default=8092)
    ap.add_argument("--mojo", type=int, default=8091)
    ap.add_argument("--ref-log", required=True)
    ap.add_argument("--front-log", required=True)
    ap.add_argument("--paths", type=int, default=60)
    args = ap.parse_args()
    for log in (args.ref_log, args.front_log):
        Path(log).write_text("")

    failures: list[str] = []
    checks = 0
    ip_counter = [0]

    def xff() -> str:
        ip_counter[0] += 1
        return f"203.0.113.{ip_counter[0] % 250 + 1}"

    def compare(label: str, method: str, target: str, extra: dict[str, str],
                version: str = "HTTP/1.1", body: bytes = b"", repeat: int = 2) -> None:
        nonlocal checks
        ip = xff()
        hdrs = {**BASE_HEADERS, **extra, "X-Forwarded-For": ip}
        for attempt in range(repeat):
            a = normalize(request(args.ref, method, target, hdrs, version, body), target)
            b = normalize(request(args.mojo, method, target, hdrs, version, body), target)
            checks += 1
            d = diff(a, b)
            if d:
                failures.append(f"[{label} #{attempt + 1}] {method} {target}: {d}")

    paths = STATIC_PATHS + sample_paths(args.paths, args.ref, args.mojo)
    print(f"parity: {len(paths)} paths x {len(VARIANTS)} header variants x 2 (cold + cached)")
    for target in paths:
        for name, extra in VARIANTS.items():
            compare(name, "GET", target, extra)
        compare("head", "HEAD", target, {})
        compare("http1.0", "GET", target, {}, version="HTTP/1.0", repeat=1)
    # non-GET requests go straight through
    compare("post-json", "POST", "/api/topic-suggestion",
            {"Content-Type": "application/json"}, body=b'{"bad": true}', repeat=1)
    compare("post-mcp", "POST", "/mcp",
            {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
            body=b'{"jsonrpc":"2.0","id":1,"method":"ping"}', repeat=1)
    compare("options", "OPTIONS", "/api/search",
            {"Origin": "https://example.org", "Access-Control-Request-Method": "GET"}, repeat=1)
    # NOTE: the proxy's own analytics endpoint (/_mojo_gate/analytics) is
    # loopback+token only and is never forwarded, so it is not compared here;
    # its effect is checked through the ANALYTICS_LOG comparison below.

    # keep-alive: several requests on one connection must match one-by-one requests
    with socket.create_connection(("127.0.0.1", args.mojo), timeout=60) as sock:
        for target in ["/api/health", "/api/facets", "/style.css", "/api/search?q=funkcja",
                       "/question/matematyka-2024-maj-matura-podstawowa/zad/1", "/api/health"]:
            hdrs = {**BASE_HEADERS, "X-Forwarded-For": "198.51.100.7", "Accept-Encoding": "gzip"}
            head = "".join(f"{k}: {v}\r\n" for k, v in hdrs.items())
            sock.sendall((f"GET {target} HTTP/1.1\r\n" + head
                          + "\r\n").encode())
            got = normalize(read_response(sock, False), target)
            ref = normalize(request(args.ref, "GET", target, hdrs, close=False), target)
            checks += 1
            # the reference reply was to a `Connection: close` request: its
            # `connection` header is ignored by normalize(), the rest must match
            d = diff(ref, got)
            if d:
                failures.append(f"[keep-alive] GET {target}: {d}")

    # rate limiting: 95 requests on the /api/search prefix from one IP
    seq_ref, seq_mojo = [], []
    for port, seq in ((args.ref, seq_ref), (args.mojo, seq_mojo)):
        hdrs = {**BASE_HEADERS, "X-Forwarded-For": "192.0.2.99"}
        for _ in range(95):
            resp = request(port, "GET", "/api/searchx", hdrs)
            seq.append(int(resp.split(b" ", 2)[1]))
        last = normalize(resp, "/api/searchx")
        seq.append(last)
    checks += 1
    if seq_ref[:-1] != seq_mojo[:-1]:
        failures.append(f"[rate-limit] status sequence differs: ref {seq_ref[:-1]} "
                        f"mojo {seq_mojo[:-1]}")
    else:
        a, b = seq_ref[-1], seq_mojo[-1]
        strip = lambda r: (r[0], [(k, v) for k, v in r[1] if k != "retry-after"],  # noqa: E731
                           re.sub(rb'"retry_after":\d+', b"", r[2]))
        d = diff(strip(a), strip(b))
        if d:
            failures.append(f"[rate-limit 429] {d}")

    # analytics: same record() calls (order-insensitive), after the batch flush
    time.sleep(2.5)
    ref_rec = sorted(Path(args.ref_log).read_text().splitlines())
    front_rec = sorted(Path(args.front_log).read_text().splitlines())
    checks += 1
    if not ref_rec:
        failures.append("[analytics] nothing recorded: "
                        "were both servers started with ANALYTICS_LOG?")
    elif ref_rec != front_rec:
        ra, fa = set(ref_rec), set(front_rec)
        failures.append(f"[analytics] {len(ref_rec)} ref vs {len(front_rec)} front records; "
                        f"ref-only {sorted(ra - fa)[:3]} front-only {sorted(fa - ra)[:3]}")

    print(f"parity: {checks} comparisons, {len(failures)} failures")
    for f in failures[:40]:
        print("  FAIL", f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
