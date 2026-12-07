"""Static sitemap generation.

The server serves pre-generated files from `config.SITEMAP_ROOT` when present
and falls back to live generation otherwise, so a periodic job can keep crawler
traffic off the database. Build/refresh with `search-matugen sitemap`.
"""

from __future__ import annotations

import html
from pathlib import Path
from urllib.parse import quote

import psycopg

from search_matugen import config, db

SITEMAP_PAGE = 40000
MAX_QUESTION_PAGES = 100

# Hand-written pages that live alongside the paper/question listings.
STATIC_PAGES = ("/", "/browse", "/about", "/privacy", "/terms", "/legal", "/docs")


def _absolute(path: str) -> str:
    return f"{config.SITE_URL}{path if path.startswith('/') else '/' + path}"


def urlset(urls: list[tuple[str, str | None]]) -> str:
    """Serialize URLs; ``lastmod`` is omitted when unknown.

    A daily cron that stamps every URL with today's date tells crawlers
    everything changed when nothing did, so callers pass ``None`` unless a real
    content date is known.
    """
    body = ['<?xml version="1.0" encoding="UTF-8"?>',
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for loc, lastmod in urls:
        entry = f"<url><loc>{html.escape(_absolute(loc))}</loc>"
        if lastmod:
            entry += f"<lastmod>{lastmod}</lastmod>"
        body.append(entry + "<changefreq>weekly</changefreq></url>")
    body.append("</urlset>")
    return "\n".join(body)


def question_pages(conn: psycopg.Connection) -> int:
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM questions WHERE duplicate_of IS NULL")
        count = int(cur.fetchone()[0])
    return max(1, (count + SITEMAP_PAGE - 1) // SITEMAP_PAGE)


def index_xml(conn: psycopg.Connection) -> str:
    pages = question_pages(conn)
    entries = [f"{config.SITE_URL}/sitemap-papers.xml"]
    entries += [f"{config.SITE_URL}/sitemap-questions-{i}.xml" for i in range(1, pages + 1)]
    body = ['<?xml version="1.0" encoding="UTF-8"?>',
            '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    body += [f"<sitemap><loc>{html.escape(e)}</loc></sitemap>" for e in entries]
    body.append("</sitemapindex>")
    return "\n".join(body)


def papers_xml(conn: psycopg.Connection) -> str:
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM papers WHERE duplicate_of IS NULL "
                    "ORDER BY year DESC, id")
        ids = [r[0] for r in cur.fetchall()]
    loaded = db.corpus_loaded_at(conn)
    urls: list[tuple[str, str | None]] = [(path, loaded) for path in STATIC_PAGES]
    urls += [(f"/paper/{quote(pid, safe='/')}", loaded) for pid in ids]
    return urlset(urls)


def questions_xml(conn: psycopg.Connection, page: int) -> str:
    offset = (page - 1) * SITEMAP_PAGE
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM questions WHERE duplicate_of IS NULL "
                    "ORDER BY year DESC, id LIMIT %s OFFSET %s",
                    (SITEMAP_PAGE, offset))
        ids = [r[0] for r in cur.fetchall()]
    loaded = db.corpus_loaded_at(conn)
    return urlset([(f"/question/{quote(qid, safe='/')}", loaded) for qid in ids])


def write(out_dir: Path | None = None) -> tuple[int, Path]:
    out = out_dir or config.SITEMAP_ROOT
    out.mkdir(parents=True, exist_ok=True)
    with db.connect() as conn:
        pages = question_pages(conn)
        (out / "sitemap.xml").write_text(index_xml(conn), encoding="utf-8")
        (out / "sitemap-papers.xml").write_text(papers_xml(conn), encoding="utf-8")
        for page in range(1, pages + 1):
            (out / f"sitemap-questions-{page}.xml").write_text(
                questions_xml(conn, page), encoding="utf-8")
    return pages, out


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Generate static sitemap files")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()
    pages, out = write(Path(args.out) if args.out else None)
    print(f"[sitemap] {pages} question page(s) -> {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
