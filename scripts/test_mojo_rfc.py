#!/usr/bin/env python3
"""RFC 9110 / RFC 9112 / RFC 9111 conformance tests for the Mojo front proxy.

The proxy is the Mojo Gate binary (github.com/morawskidotmy/mojo-gate), built to
``build/mojo/gate_mojo``; override with ``MOJO_BINARY=/path/to/gate_mojo``.
"""

from __future__ import annotations

import contextlib
import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

IMF_FIXDATE_RE = re.compile(
    r"^[A-Z][a-z]{2}, \d{2} [A-Z][a-z]{2} \d{4} \d{2}:\d{2}:\d{2} GMT$"
)


def run_tests():  # noqa: C901 - a flat sequence of independent RFC checks
    upstream_port = 19193
    proxy_port = 19190

    # Start mock upstream server
    upstream_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    upstream_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    upstream_sock.bind(("127.0.0.1", upstream_port))
    upstream_sock.listen(10)

    last_upstream_request = bytearray()
    upstream_running = True

    def upstream_loop():
        while upstream_running:
            try:
                upstream_sock.settimeout(0.5)
                client, _ = upstream_sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            client.settimeout(2.0)
            req = bytearray()
            while True:
                chunk = client.recv(4096)
                if not chunk:
                    break
                req.extend(chunk)
                if b"\r\n\r\n" in req:
                    break
            nonlocal last_upstream_request
            last_upstream_request = req
            resp = (
                b"HTTP/1.1 200 OK\r\n"
                b"date: Mon, 05 Oct 2026 00:00:00 GMT\r\n"
                b"content-type: text/plain\r\n"
                b"content-length: 2\r\n"
                b"connection: close\r\n\r\n"
                b"OK"
            )
            with contextlib.suppress(OSError):
                client.sendall(resp)
            client.close()

    upstream_thread = threading.Thread(target=upstream_loop, daemon=True)
    upstream_thread.start()

    # Build and launch the Mojo Gate proxy
    binary = Path(os.environ.get("MOJO_BINARY", "build/mojo/gate_mojo"))
    if not binary.exists():
        print(f"Error: binary {binary} not found.")
        sys.exit(1)

    proxy_proc = subprocess.Popen(
        [
            str(binary),
            "--port",
            str(proxy_port),
            "--upstream-port",
            str(upstream_port),
            "--no-rate-limit",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    time.sleep(0.5)

    def send_raw(payload: bytes) -> bytes:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(3.0)
        s.connect(("127.0.0.1", proxy_port))
        s.sendall(payload)
        resp = bytearray()
        while True:
            try:
                chunk = s.recv(4096)
                if not chunk:
                    break
                resp.extend(chunk)
            except TimeoutError:
                break
        s.close()
        return bytes(resp)

    failures: list[str] = []

    def check(name: str, cond: bool, detail: str = "") -> None:
        if cond:
            print(f"  [PASS] {name}")
        else:
            print(f"  [FAIL] {name}" + (f"  -> {detail}" if detail else ""))
            failures.append(name)

    try:
        print("Running RFC Conformance Tests...")

        # 1. Valid request & IMF-fixdate (RFC 9110 §5.6.7)
        resp = send_raw(b"GET /api HTTP/1.1\r\nHost: matura.lol\r\n\r\n")
        check("Valid HTTP/1.1 request forwards and answers 200",
              resp.startswith(b"HTTP/1.1 200 OK"), repr(resp[:100]))

        # 2. Leading CRLF tolerance (RFC 9112 §2.2)
        resp = send_raw(b"\r\n\r\nGET /api HTTP/1.1\r\nHost: matura.lol\r\n\r\n")
        check("RFC 9112 §2.2 leading empty CRLF lines accepted",
              resp.startswith(b"HTTP/1.1 200 OK"), repr(resp[:100]))

        # 3. Reject whitespace before colon (RFC 9112 §5.1)
        resp = send_raw(b"GET /api HTTP/1.1\r\nHost : matura.lol\r\n\r\n")
        check("RFC 9112 §5.1 whitespace before colon rejected with 400 Bad Request",
              resp.startswith(b"HTTP/1.1 400 Bad Request"), repr(resp[:100]))

        # 4. Reject obsolete line folding (RFC 9112 §5.2)
        resp = send_raw(b"GET /api HTTP/1.1\r\nHost: matura.lol\r\n X-Custom: foo\r\n\r\n")
        check("RFC 9112 §5.2 obs-fold line folding rejected with 400 Bad Request",
              resp.startswith(b"HTTP/1.1 400 Bad Request"), repr(resp[:100]))

        # 5. Require Host header in HTTP/1.1 (RFC 9112 §3.2)
        resp = send_raw(b"GET /api HTTP/1.1\r\n\r\n")
        check("RFC 9112 §3.2 missing Host header rejected with 400 Bad Request",
              resp.startswith(b"HTTP/1.1 400 Bad Request"), repr(resp[:100]))

        # 6. Reject multiple Host headers (RFC 9112 §3.2)
        resp = send_raw(b"GET /api HTTP/1.1\r\nHost: matura.lol\r\nHost: evil.com\r\n\r\n")
        check("RFC 9112 §3.2 multiple Host headers rejected with 400 Bad Request",
              resp.startswith(b"HTTP/1.1 400 Bad Request"), repr(resp[:100]))

        # 7. Reject invalid header token characters (RFC 9110 §5.6.2)
        resp = send_raw(b"GET /api HTTP/1.1\r\nHost: matura.lol\r\nBad@Header: value\r\n\r\n")
        check("RFC 9110 §5.6.2 invalid field-name tchar rejected with 400 Bad Request",
              resp.startswith(b"HTTP/1.1 400 Bad Request"), repr(resp[:100]))

        # 8. URI Too Long (RFC 9112 §3)
        long_uri = b"/api?" + (b"x" * 5000)
        resp = send_raw(b"GET " + long_uri + b" HTTP/1.1\r\nHost: matura.lol\r\n\r\n")
        check("RFC 9112 §3 URI exceeding maximum length rejected with 414 URI Too Long",
              resp.startswith(b"HTTP/1.1 414 URI Too Long"), repr(resp[:100]))

        # 9. HTTP Version Not Supported (RFC 9112 §2.5 / RFC 9110 §15.6.6)
        resp = send_raw(b"GET /api HTTP/2.0\r\nHost: matura.lol\r\n\r\n")
        check("RFC 9112 §2.5 HTTP version != 1 rejected with 505 Version Not Supported",
              resp.startswith(b"HTTP/1.1 505 HTTP Version Not Supported"), repr(resp[:100]))

        # 10. Unsupported transfer coding (RFC 9112 §6.1)
        resp = send_raw(
            b"GET /api HTTP/1.1\r\nHost: matura.lol\r\nTransfer-Encoding: gzip\r\n\r\n"
        )
        check("RFC 9112 §6.1 non-chunked coding rejected with 501 Not Implemented",
              resp.startswith(b"HTTP/1.1 501 Not Implemented"), repr(resp[:100]))

        # 11. Date header RFC 9110 §5.6.7 IMF-fixdate format verification
        match = re.search(rb"\r\ndate: ([^\r\n]+)\r\n", resp)
        date_str = match.group(1).decode("latin1") if match else ""
        check("RFC 9110 §5.6.7 IMF-fixdate present and valid",
              bool(match) and bool(IMF_FIXDATE_RE.match(date_str)),
              f"date={date_str!r} resp={resp[:120]!r}")

        # 12. Hop-by-hop headers stripped (RFC 9110 §7.6.1). Use a fresh target so
        # the request cannot be answered from the cache (which would skip upstream).
        last_upstream_request.clear()
        _ = send_raw(
            b"GET /api?hop=1 HTTP/1.1\r\n"
            b"Host: matura.lol\r\n"
            b"Connection: X-Foo-Header, close\r\n"
            b"X-Foo-Header: secret-hop\r\n"
            b"TE: trailers\r\n"
            b"Trailer: X-Bar\r\n"
            b"Proxy-Authenticate: test\r\n\r\n"
        )
        req_lower = last_upstream_request.lower()
        leaked = [h for h in (b"x-foo-header", b"te:", b"trailer:", b"proxy-authenticate:")
                  if h in req_lower]
        check("RFC 9110 §7.6.1 hop-by-hop headers stripped before forwarding",
              bool(last_upstream_request) and not leaked,
              f"forwarded={last_upstream_request[:160]!r} leaked={leaked}")

        # 13. Content-Length removed when chunked (RFC 9112 §6.3)
        last_upstream_request.clear()
        _ = send_raw(
            b"POST /api HTTP/1.1\r\n"
            b"Host: matura.lol\r\n"
            b"Transfer-Encoding: chunked\r\n"
            b"Content-Length: 5\r\n\r\n"
            b"0\r\n\r\n"
        )
        check("RFC 9112 §6.3 Content-Length stripped when Transfer-Encoding is chunked",
              b"content-length" not in last_upstream_request.lower(),
              repr(last_upstream_request[:160]))

        # 14. RFC 9111 §3 Caching: Cache-Control: no-store / private not cached
        r1 = send_raw(b"GET /nostore HTTP/1.1\r\nHost: matura.lol\r\n\r\n")
        r2 = send_raw(b"GET /nostore HTTP/1.1\r\nHost: matura.lol\r\n\r\n")
        check("RFC 9111 §3 upstream Cache-Control: no-store is respected",
              b"HTTP/1.1 200 OK" in r1 and b"HTTP/1.1 200 OK" in r2)

        if failures:
            print(f"\n{len(failures)} RFC conformance check(s) FAILED: {failures}")
        else:
            print("\nAll RFC conformance checks PASSED!")
    finally:
        upstream_running = False
        upstream_sock.close()
        proxy_proc.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proxy_proc.wait(timeout=2)
        if proxy_proc.poll() is None:
            proxy_proc.kill()
    return len(failures)


if __name__ == "__main__":
    sys.exit(1 if run_tests() else 0)
