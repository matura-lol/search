#!/usr/bin/env python3
"""Benchmark: Python app alone vs the Mojo front proxy in front of it.

Runs each scenario against two ports over keep-alive connections, like a
browser behind lighttpd would. Rate limiting must be off on both sides:
`scripts/mojo_test_app.py PORT off` for the app alone, and for the proxy an
app on another port behind `build/mojo/gate_mojo --no-rate-limit`.

* hot   - the same popular URLs over and over (what the cache is for)
* cold  - a distinct URL per request, so every request misses the cache and
          the result shows the cost of the extra hop
* pages - /question/* pages, which are never cached

usage: mojo_bench.py --python 8092 --mojo 8091 [--seconds 8] [--conc 10]
"""

from __future__ import annotations

import argparse
import asyncio
import itertools
import time
import urllib.request

HOT = [
    "/api", "/api/health", "/api/facets", "/api/suggest?q=funk",
    "/api/paper/matematyka-2024-maj-matura-podstawowa",
    "/api/question/matematyka-2024-maj-matura-podstawowa/zad/1",
    "/api/search?q=funkcja&limit=10", "/api/search?q=krzy%C5%BC%C3%B3wka+bezrogi",
    "/", "/browse", "/paper/matematyka-2024-maj-matura-podstawowa", "/style.css?v=1",
]
WORDS = ["funkcja", "ciag", "trojkat", "prawdopodobienstwo", "logarytm", "pochodna",
         "okrag", "geometria", "rownanie", "fotosynteza", "mitoza", "enzym", "dna",
         "atom", "reakcja", "energia", "sila", "pole", "wektor", "procent"]


async def worker(port: int, urls, deadline: float, stats: list) -> None:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    lat = []
    errors = 0
    try:
        while time.perf_counter() < deadline:
            url = next(urls, None)
            if url is None:
                break  # finite URL list exhausted
            req = (f"GET {url} HTTP/1.1\r\nHost: matura.lol\r\nAccept-Encoding: gzip\r\n"
                   "X-Forwarded-Proto: https\r\nUser-Agent: matura-bench/1.0\r\n\r\n")
            t0 = time.perf_counter()
            writer.write(req.encode())
            head = await reader.readuntil(b"\r\n\r\n")
            text = head.decode("latin1").lower()
            if not text.startswith("http/1.1 200"):
                errors += 1
            if "content-length:" in text:
                n = int(text.split("content-length:")[1].split("\r\n")[0])
                await reader.readexactly(n)
            elif "transfer-encoding: chunked" in text:
                while True:
                    size = int((await reader.readuntil(b"\r\n")).split(b";")[0], 16)
                    await reader.readexactly(size + 2)
                    if size == 0:
                        break
            lat.append(time.perf_counter() - t0)
    finally:
        writer.close()
    stats.append((lat, errors))


async def run(port: int, urls, seconds: float, conc: int) -> tuple[float, float, float, int]:
    stats: list = []
    deadline = time.perf_counter() + seconds
    t0 = time.perf_counter()
    await asyncio.gather(*(worker(port, urls, deadline, stats) for _ in range(conc)))
    elapsed = time.perf_counter() - t0
    lats = sorted(x for s in stats for x in s[0])
    errs = sum(s[1] for s in stats)
    if not lats:
        return 0.0, 0.0, 0.0, errs
    p50, p95 = lats[len(lats) // 2] * 1000, lats[int(len(lats) * 0.95)] * 1000
    return len(lats) / elapsed, p50, p95, errs


def paper_ids(port: int, n: int) -> list[str]:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/sitemap-papers.xml", timeout=60) as r:
        body = r.read().decode()
    ids = [loc.split("/paper/")[1].split("<")[0] for loc in body.split("<loc>")[1:]
           if "/paper/" in loc]
    return ids[:: max(1, len(ids) // n)][:n]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--python", type=int, default=8092)
    ap.add_argument("--mojo", type=int, default=8091)
    ap.add_argument("--seconds", type=float, default=8.0)
    ap.add_argument("--conc", type=int, default=10)
    args = ap.parse_args()

    ids = paper_ids(args.python, 4000)
    # Steady state: every hot URL fetched once first (fills the Mojo cache; the
    # Python app gets the same warm-up for its own DB/OS caches).
    for port in (args.python, args.mojo):
        asyncio.run(run(port, iter(HOT), 600, 1))
    print(f"{'hot endpoint (warm)':<58}{'':>4}{'req/s':>9}{'p50 ms':>9}{'p95 ms':>9}")
    for url in HOT:
        rows = {}
        for label, port in (("py", args.python), ("mojo", args.mojo)):
            rows[label] = asyncio.run(run(port, itertools.repeat(url), args.seconds / 2, args.conc))
            rps, p50, p95, _ = rows[label]
            print(f"{url if label == 'py' else '':<58}{label:>4}{rps:>9.0f}{p50:>9.1f}{p95:>9.1f}")
        if rows["py"][0]:
            print(f"{'':<58}{'':>4}{rows['mojo'][0] / rows['py'][0]:>8.0f}x")
    print()
    scenarios = {
        "hot mix (all of the above)": lambda: itertools.cycle(HOT),
        "cold API (distinct papers)": lambda: iter([f"/api/paper/{i}" for i in ids]),
        "cold search (distinct queries)": lambda: iter(
            [f"/api/search?q={a}+{b}&page={p}" for p in range(1, 30)
             for a, b in itertools.permutations(WORDS, 2)]),
        "question pages (never cached)": lambda: itertools.cycle(
            [f"/question/{i}/zad/1" for i in ids[:200]]),
    }
    print(f"{'scenario':<32}{'':>4}{'req/s':>9}{'p50 ms':>9}{'p95 ms':>9}{'non-200':>9}")
    for name, make in scenarios.items():
        rows = {}
        # mojo first for cold scenarios would warm the shared DB cache in its favour:
        # run python first, then mojo, each on a fresh iterator of the same URLs
        for label, port in (("py", args.python), ("mojo", args.mojo)):
            rows[label] = asyncio.run(run(port, make(), args.seconds, args.conc))
            rps, p50, p95, errs = rows[label]
            title = name if label == "py" else ""
            print(f"{title:<32}{label:>4}{rps:>9.0f}{p50:>9.1f}{p95:>9.1f}{errs:>9}")
        if rows["py"][0]:
            print(f"{'':<32}{'':>4}{rows['mojo'][0] / rows['py'][0]:>8.1f}x")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
