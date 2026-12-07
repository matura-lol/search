"""Privacy-respecting usage analytics for matura.lol.

Records how many people use the site and which parts they use — daily page
views per section, search counts and unique daily visitors — so the operator
can show advertisers real-world usage. No cookies, no raw IPs and no query
text are ever stored:

  * every request is bucketed into a coarse ``section`` (home, search,
    browse, paper, question, api, …);
  * daily aggregate counts are upserted into ``analytics_daily``;
  * a daily unique visitor is approximated by a per-day salted hash of the
    client IP stored in ``analytics_unique`` — the salt rotates every day, so
    the hashes cannot link a person across days (and are not IPs).

The tables live outside the corpus tables that ``load`` truncates, so the
counters survive corpus rebuilds. A background task flushes the in-memory
buffer every minute; ``run_report`` prints a summary for the operator.
"""

from __future__ import annotations

import argparse
import hashlib
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from search_matugen import db

#: Salt key stored in ``corpus_meta`` (survives corpus reloads) so per-day
#: unique hashes stay comparable across server restarts within a day.
_SALT_KEY = "analytics_salt"

_SECTION_RE = [
    # Order matters: most specific first.
    (("/api/search",), "search-api"),
    (("/api/", "/mcp"), "api"),
    (("/question/",), "question"),
    (("/paper/",), "paper"),
    (("/browse",), "browse"),
    (("/statystyka",), "statystyka"),
    (("/source/",), "source"),
    (("/img/", "/fonts/"), "assets"),
    (("/pdf/",), "pdf"),
    (("/sitemap", "/robots.txt", "/llms.txt", "/agents.md", "/about",
      "/docs", "/privacy", "/terms", "/api/openapi.json", "/openapi.json"), "meta"),
]
_ASSET_EXTS = (".css", ".js", ".svg", ".png", ".ico", ".woff", ".woff2",
               ".webmanifest")

#: User-agent substrings (lowercased) that mark automated traffic: search and
#: SEO crawlers, AI crawlers/assistants, link previewers, uptime monitors and
#: HTTP libraries/CLIs. Real browsers all send ``Mozilla/5.0 …``; anything that
#: doesn't (or sends no UA at all) is treated as a bot too.
_BOT_MARKERS = (
    "bot", "crawl", "spider", "slurp", "scrape", "fetch", "archiver",
    "headless", "phantomjs", "lighthouse", "pagespeed", "preview", "monitor",
    "uptime", "pingdom", "validator", "feed", "rss",
    "facebookexternalhit", "meta-externalagent", "embedly",
    "skypeuripreview", "google-inspectiontool",
    "googleother", "mediapartners", "adsbot", "ia_archiver", "anthropic",
    "claude", "openai", "chatgpt", "perplexity", "mistral", "cohere",
    "bytespider", "ccbot", "diffbot", "petalbot", "semrush", "ahrefs",
    "mj12", "dataforseo", "serpstat", "yandex", "baidu", "sogou",
    "curl", "wget", "python", "httpx", "aiohttp", "requests", "go-http",
    "java/", "okhttp", "libwww", "node-fetch", "axios", "undici", "postman",
    "insomnia", "httpie", "scrapy", "playwright", "puppeteer", "selenium",
)


def is_bot(user_agent: str | None) -> bool:
    """Best-effort bot detection from the User-Agent header alone."""
    ua = (user_agent or "").strip().lower()
    if not ua.startswith(("mozilla/", "opera/")):
        return True
    return any(marker in ua for marker in _BOT_MARKERS)


#: In-memory buffer, flushed by the background task.
#: (day, section) -> {views, searches, bot_views}; views/searches are humans only.
_buffers: dict[tuple[str, str], dict[str, int]] = {}
_unique: set[tuple[str, str]] = set()                  # (day, ip_hash) seen this buffer
_last_flush = 0.0
_salt: str | None = None


def _load_salt() -> str:
    """Per-process salt used to hash client IPs; stored in ``corpus_meta``."""
    global _salt
    if _salt:
        return _salt
    try:
        with db.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT value FROM corpus_meta WHERE key = %s", (_SALT_KEY,))
            row = cur.fetchone()
            if row and row[0]:
                _salt = row[0]
            else:
                _salt = hashlib.sha256(
                    f"matura.lol-analytics-{time.time_ns()}".encode()).hexdigest()
                cur.execute(
                    "INSERT INTO corpus_meta (key, value) VALUES (%s, %s) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                    (_SALT_KEY, _salt))
    except Exception:
        _salt = _salt or "dev-salt"
    return _salt


def _ip_hash(day: str, ip: str) -> str:
    return hashlib.sha256(f"{_load_salt()}|{day}|{ip}".encode()).hexdigest()[:24]


def _section(path: str) -> str:
    for prefixes, section in _SECTION_RE:
        if path.startswith(prefixes):
            return section
    if path.endswith(_ASSET_EXTS):
        return "assets"
    if path in ("/", ""):
        return "home"
    return "other"


def record(path: str, ip: str, is_search: bool = False,
           user_agent: str | None = None) -> None:
    """Record one page view (or API call) into the in-memory buffer.

    Bot traffic (see :func:`is_bot`) only increments ``bot_views``: it never
    counts as a human view, search or unique visitor.
    """
    global _last_flush
    day = datetime.now(UTC).date().isoformat()
    section = _section(path)
    if path in ("/", "") and is_search:
        section = "search"
    if section == "assets":
        return  # asset hits are noise for advertisers
    bucket = _buffers.setdefault((day, section),
                                 {"views": 0, "searches": 0, "bot_views": 0})
    if is_bot(user_agent):
        bucket["bot_views"] += 1
    else:
        bucket["views"] += 1
        if is_search:
            bucket["searches"] += 1
        if ip:
            _unique.add((day, _ip_hash(day, ip)))
    # Cheap amortized flush: every ~60s of wall time.
    now = time.monotonic()
    if _last_flush and now - _last_flush < 60.0:
        return
    _last_flush = now
    flush()


def flush() -> None:
    """Upsert buffered counts + unique hashes into PostgreSQL."""
    if not (_buffers or _unique):
        return
    try:
        conn = db.connect()
    except Exception:
        return  # DB down: keep buffering, flush later
    try:
        with conn.cursor() as cur:
            for (day, section), counts in _buffers.items():
                cur.execute(
                    "INSERT INTO analytics_daily (day, section, views, searches, bot_views) "
                    "VALUES (%s, %s, %s, %s, %s) "
                    "ON CONFLICT (day, section) DO UPDATE SET "
                    "views = analytics_daily.views + EXCLUDED.views, "
                    "searches = analytics_daily.searches + EXCLUDED.searches, "
                    "bot_views = analytics_daily.bot_views + EXCLUDED.bot_views",
                    (day, section, counts["views"], counts["searches"],
                     counts.get("bot_views", 0)))
            for (day, ip_hash) in _unique:
                cur.execute(
                    "INSERT INTO analytics_unique (day, ip_hash) VALUES (%s, %s) "
                    "ON CONFLICT DO NOTHING", (day, ip_hash))
        conn.commit()
        _buffers.clear()
        _unique.clear()
    except Exception:
        conn.rollback()  # keep the buffer for the next flush
    finally:
        conn.close()


def summary(days: int = 30) -> dict[str, Any]:
    """Aggregate usage over the last ``days`` days (0 = all time)."""
    rows: list[tuple] = []
    with db.connect() as conn, conn.cursor() as cur:
        if days and days > 0:
            cur.execute(
                "SELECT day, section, views, searches, bot_views FROM analytics_daily "
                "WHERE day >= %s ORDER BY day",
                (datetime.now(UTC).date() - timedelta(days=days),))
        else:
            cur.execute("SELECT day, section, views, searches, bot_views "
                        "FROM analytics_daily ORDER BY day")
        rows = cur.fetchall()
        cur.execute("SELECT day, count(DISTINCT ip_hash) FROM analytics_unique "
                    "GROUP BY day ORDER BY day")
        uniques = dict(cur.fetchall())

    by_day: dict[str, dict[str, Any]] = {}
    total_views = total_searches = total_bot_views = 0
    sections: dict[str, int] = {}
    bot_sections: dict[str, int] = {}
    for day, section, views, searches, bot_views in rows:
        total_views += views
        total_searches += searches
        total_bot_views += bot_views
        if views:
            sections[section] = sections.get(section, 0) + views
        if bot_views:
            bot_sections[section] = bot_sections.get(section, 0) + bot_views
        day_row = by_day.setdefault(
            day, {"views": 0, "searches": 0, "uniques": 0, "bot_views": 0})
        day_row["views"] += views
        day_row["searches"] += searches
        day_row["bot_views"] += bot_views
        day_row["uniques"] = uniques.get(day, 0)

    ordered_days = sorted(by_day.items())
    return {
        "total_views": total_views,
        "total_searches": total_searches,
        "total_uniques": sum(u for _, d in ordered_days for u in [d["uniques"]]),
        "total_bot_views": total_bot_views,
        "days": ordered_days,
        "sections": sorted(sections.items(), key=lambda kv: -kv[1]),
        "bot_sections": sorted(bot_sections.items(), key=lambda kv: -kv[1]),
    }


def run_report(days: int = 30) -> int:
    data = summary(days)
    print(f"Usage over the last {days} days "
          f"(all time if days=0):\n")
    print("  Real users (bots excluded):")
    print(f"  page views : {data['total_views']:,}")
    print(f"  searches   : {data['total_searches']:,}")
    print(f"  unique/day : {data['total_uniques']:,}")
    print(f"  bot hits   : {data['total_bot_views']:,} (crawlers, AI agents, scripts)\n")
    print("  by section (human views):")
    for section, count in data["sections"]:
        print(f"    {section:<14} {count:>10,}")
    if data["bot_sections"]:
        print("\n  by section (bot hits):")
        for section, count in data["bot_sections"]:
            print(f"    {section:<14} {count:>10,}")
    print("\n  daily:")
    print(f"    {'day':<12}{'views':>10}{'searches':>10}{'uniques':>10}{'bots':>10}")
    for day, row in data["days"]:
        print(f"    {day:<12}{row['views']:>10,}{row['searches']:>10,}"
              f"{row['uniques']:>10,}{row['bot_views']:>10,}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Print usage analytics")
    parser.add_argument("--days", type=int, default=30,
                        help="how many days back to aggregate (0 = all time)")
    args = parser.parse_args()
    return run_report(days=args.days)


if __name__ == "__main__":
    raise SystemExit(main())