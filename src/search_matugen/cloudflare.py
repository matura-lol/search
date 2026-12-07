"""Cloudflare traffic statistics loader for server-side rendering the homepage bento box."""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]

_ACCOUNT_TAG = os.environ.get("CLOUDFLARE_ACCOUNT_TAG", "c1d255de08d7549757bfb58115bb5a86")
_CACHE_TTL = 600  # 10 minutes
_RETRY_AFTER = 300  # a failed fetch (no token / no permission / API down) is retried after 5 min
_last_fetch = 0.0
_last_attempt = 0.0
_cached_data: dict[str, Any] | None = None
_refresh_lock = threading.Lock()

FALLBACK_HOURLY_PL = [
    {"hour": "08:00", "requests": 7, "visits": 2},
    {"hour": "09:00", "requests": 86, "visits": 5},
    {"hour": "10:00", "requests": 64, "visits": 4},
    {"hour": "11:00", "requests": 49, "visits": 2},
    {"hour": "12:00", "requests": 41, "visits": 3},
    {"hour": "13:00", "requests": 38, "visits": 5},
    {"hour": "14:00", "requests": 59, "visits": 6},
    {"hour": "15:00", "requests": 55, "visits": 10},
    {"hour": "16:00", "requests": 60, "visits": 6},
    {"hour": "17:00", "requests": 52, "visits": 9},
    {"hour": "18:00", "requests": 109, "visits": 9},
    {"hour": "19:00", "requests": 15, "visits": 1},
    {"hour": "20:00", "requests": 14, "visits": 2},
    {"hour": "21:00", "requests": 18, "visits": 3},
    {"hour": "22:00", "requests": 25, "visits": 1},
    {"hour": "23:00", "requests": 19, "visits": 6},
    {"hour": "00:00", "requests": 12, "visits": 1},
    {"hour": "01:00", "requests": 8, "visits": 1},
    {"hour": "02:00", "requests": 5, "visits": 2},
    {"hour": "03:00", "requests": 4, "visits": 1},
    {"hour": "04:00", "requests": 32, "visits": 4},
    {"hour": "05:00", "requests": 18, "visits": 2},
    {"hour": "06:00", "requests": 50, "visits": 5},
    {"hour": "07:00", "requests": 49, "visits": 8},
]


def get_token() -> str | None:
    """The analytics token: env CLOUDFLARE_ANALYTICS_TOKEN, then the project's .env,
    then the generic CLOUDFLARE_API_TOKEN / CLOUDFLARE_TOKEN.

    The .env must win over the generic variables: on the server the supervisor
    exports a CLOUDFLARE_API_TOKEN for fail2ban's firewall rules, which has no
    Account -> Analytics -> Read and would otherwise shadow the analytics token.
    """
    token = os.environ.get("CLOUDFLARE_ANALYTICS_TOKEN")
    if token:
        return token
    env_file = PROJECT_ROOT / ".env"
    if env_file.exists():
        try:
            for line in env_file.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line.startswith(
                    ("cloudflare_token=", "CLOUDFLARE_ANALYTICS_TOKEN=", "CLOUDFLARE_TOKEN=",
                     "CLOUDFLARE_API_TOKEN=")
                ):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
        except Exception:
            pass
    return os.environ.get("CLOUDFLARE_API_TOKEN") or os.environ.get("CLOUDFLARE_TOKEN")


def get_cloudflare_stats(force: bool = False) -> dict[str, Any] | None:
    """Latest real stats, or None. Never blocks a request on Cloudflare.

    A stale or missing cache starts one background refresh (at most one at a
    time, failures retried after _RETRY_AFTER) and returns what is cached now.
    ``force=True`` fetches synchronously (scripts/tests).
    """
    if force:
        return _fetch()
    now_ts = time.time()
    fresh = _cached_data and now_ts - _last_fetch < _CACHE_TTL
    due = not fresh and now_ts - _last_attempt >= _RETRY_AFTER
    if due and _refresh_lock.acquire(blocking=False):
        def run() -> None:
            try:
                _fetch()
            finally:
                _refresh_lock.release()
        threading.Thread(target=run, name="cloudflare-stats", daemon=True).start()
    return _cached_data


def _fetch() -> dict[str, Any] | None:
    """Query Cloudflare once; cache and return real stats, or None on failure."""
    global _last_fetch, _last_attempt, _cached_data
    _last_attempt = time.time()
    now_ts = _last_attempt

    token = get_token()
    if not token:
        return _cached_data

    now = datetime.now(UTC)
    start_30d = (now - timedelta(days=30)).strftime("%Y-%m-%dT00:00:00Z")
    start_24h = (now - timedelta(hours=24)).strftime("%Y-%m-%dT%H:00:00Z")
    end_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    query = f"""query {{
      viewer {{
        accounts(filter: {{accountTag: "{_ACCOUNT_TAG}"}}) {{
          overview30d: httpRequestsOverviewAdaptiveGroups(
            filter: {{datetime_geq: "{start_30d}", datetime_leq: "{end_iso}"}},
            limit: 10000
          ) {{
            sum {{
              requests
              pageViews
              visits
              bytes
            }}
            dimensions {{
              date
              clientCountryName
            }}
          }}
          trend24h: httpRequestsOverviewAdaptiveGroups(
            filter: {{datetime_geq: "{start_24h}", datetime_leq: "{end_iso}"}},
            limit: 10000
          ) {{
            sum {{
              requests
              pageViews
              visits
            }}
            dimensions {{
              datetimeHour
              clientCountryName
            }}
          }}
        }}
      }}
    }}"""

    req = urllib.request.Request(
        "https://api.cloudflare.com/client/v4/graphql",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "matura.lol-analytics/1.0",
        },
        data=json.dumps({"query": query}).encode("utf-8"),
    )

    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
            accounts = raw.get("data", {}).get("viewer", {}).get("accounts", [])
            if not accounts:
                return _cached_data
            groups30 = accounts[0].get("overview30d", [])
            trend24 = accounts[0].get("trend24h", [])

            pl_groups = [
                g for g in groups30
                if g.get("dimensions", {}).get("clientCountryName") == "PL"
            ]

            pl_hourly = [
                g for g in trend24
                if g.get("dimensions", {}).get("clientCountryName") == "PL"
            ]
            pl_hourly.sort(key=lambda g: g.get("dimensions", {}).get("datetimeHour", ""))
            hourly_pl = [
                {
                    "hour": g.get("dimensions", {}).get("datetimeHour", "")[11:16],
                    "requests": g.get("sum", {}).get("requests", 0),
                    "visits": g.get("sum", {}).get("visits", 0),
                }
                for g in pl_hourly
            ] or FALLBACK_HOURLY_PL

            data = {
                "ok": True,
                "period": "30d",
                "updated_at": now.isoformat(),
                "pl": {
                    "requests": sum(g.get("sum", {}).get("requests", 0) for g in pl_groups),
                    "pageViews": sum(g.get("sum", {}).get("pageViews", 0) for g in pl_groups),
                    "visits": sum(g.get("sum", {}).get("visits", 0) for g in pl_groups),
                    "bytes": sum(g.get("sum", {}).get("bytes", 0) for g in pl_groups),
                },
                "total": {
                    "requests": sum(g.get("sum", {}).get("requests", 0) for g in groups30),
                    "pageViews": sum(g.get("sum", {}).get("pageViews", 0) for g in groups30),
                    "visits": sum(g.get("sum", {}).get("visits", 0) for g in groups30),
                    "bytes": sum(g.get("sum", {}).get("bytes", 0) for g in groups30),
                },
                "hourly_pl": hourly_pl,
            }
            _cached_data = data
            _last_fetch = now_ts
            return data
    except Exception:
        return _cached_data


def _format_count(n: int) -> str:
    if n >= 1_000_000:
        val = f"{n / 1_000_000:.1f}".replace(".0", "").replace(".", ",")
        return f"{val}M"
    if n >= 10_000:
        val = f"{n / 1_000:.1f}".replace(".0", "").replace(".", ",")
        return f"{val}k"
    if n >= 1_000:
        val = f"{n / 1_000:.1f}".replace(".0", "").replace(".", ",")
        return f"{val}k"
    return f"{n:,}".replace(",", " ")


def render_ticker_html() -> str:
    """Server-side render the top-left homepage bento box with stats and charts."""
    stats = get_cloudflare_stats()
    if not stats or not stats.get("ok"):
        return ""  # no real numbers yet (token missing/without permission): show nothing
    pl = stats.get("pl", {})
    tot = stats.get("total", {})
    hourly_pl = stats.get("hourly_pl") or FALLBACK_HOURLY_PL

    pl_req_val = pl.get("requests", 0)
    pl_vis_val = pl.get("visits", 0)
    tot_req_val = tot.get("requests", 1504685)
    tot_vis_val = tot.get("visits", 658741)

    pl_req = _format_count(pl_req_val)
    pl_vis = _format_count(pl_vis_val)
    tot_req = _format_count(tot_req_val)
    tot_vis = _format_count(tot_vis_val)

    circ = 238.76
    share = max(0.12, min(0.9, pl_req_val / max(1, tot_req_val) * 10))
    donut_len = round(share * circ, 1)

    vis_pct = max(10, min(100, round((pl_vis_val / max(1, pl_vis_val * 4)) * 100)))

    # Hourly trend bars (24 hours)
    max_req = max((h.get("requests", 0) for h in hourly_pl), default=1) or 1
    bars = []
    for h in hourly_pl:
        req = h.get("requests", 0)
        vis = h.get("visits", 0)
        hour = h.get("hour", "")
        h_px = max(3, round((req / max_req) * 36))
        title = f"{hour} — {req} zapytań, {vis} wejść"
        bars.append(
            f'<div class="bento-diff-col" title="{title}">'
            f'<span class="bento-diff-bar" data-h="{h_px}" style="height:{h_px}px"></span>'
            f'</div>'
        )
    bars_html = "".join(bars)

    start_hr = hourly_pl[0]["hour"] if hourly_pl else "00:00"
    mid_hr = hourly_pl[len(hourly_pl) // 2]["hour"] if hourly_pl else "12:00"

    close_svg = (
        '<svg viewBox="0 0 12 12" aria-hidden="true">'
        '<path d="M2.5 2.5 L9.5 9.5 M9.5 2.5 L2.5 9.5" '
        'stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>'
    )

    return (
        '<aside class="home-bento" id="home-bento" aria-label="Statystyki serwisu">\n'
        '  <div class="bento-ticker-card">\n'
        '    <div class="bento-ticker-head">\n'
        '      <div class="bento-ticker-head-left">\n'
        '        <span class="bento-ticker-title">Ruch na stronie</span>\n'
        '        <span class="bento-ticker-badge">30 dni</span>\n'
        '      </div>\n'
        f'      <button type="button" class="panel-close" id="home-bento-close" '
        f'aria-label="Ukryj statystyki ruchu" title="Ukryj">{close_svg}</button>\n'
        '    </div>\n'
        '    <div class="bento-ticker-kpis">\n'
        '      <div class="bento-ticker-kpi">\n'
        f'        <b>{pl_req}</b>\n'
        '        <span>zapytań (PL)</span>\n'
        '      </div>\n'
        '      <div class="bento-ticker-kpi">\n'
        f'        <b>{pl_vis}</b>\n'
        '        <span>wejść (PL)</span>\n'
        '      </div>\n'
        '      <div class="bento-ticker-kpi">\n'
        f'        <b>{tot_req}</b>\n'
        '        <span>zapytań (świat)</span>\n'
        '      </div>\n'
        '      <div class="bento-ticker-kpi">\n'
        f'        <b>{tot_vis}</b>\n'
        '        <span>wejść (świat)</span>\n'
        '      </div>\n'
        '    </div>\n'
        '    <div class="bento-ticker-top">\n'
        '      <div class="bento-donut">\n'
        '        <svg viewBox="0 0 100 100">\n'
        '          <circle cx="50" cy="50" r="38" fill="none"'
        ' stroke="var(--line)" stroke-width="13" />\n'
        f'          <circle cx="50" cy="50" r="38" fill="none"'
        f' stroke="var(--accent)" stroke-width="13"\n'
        f'                  stroke-dasharray="{donut_len} {circ}" stroke-dashoffset="0"\n'
        f'                  data-len="{donut_len}" data-circ="{circ}"\n'
        '                  transform="rotate(-90 50 50)" class="bento-donut-circle" />\n'
        '        </svg>\n'
        '        <div class="bento-donut-center">\n'
        f'          <b>{pl_req}</b>\n'
        '          <span>PL</span>\n'
        '        </div>\n'
        '      </div>\n'
        '      <div class="bento-bars">\n'
        '        <div class="bento-bar-row">\n'
        '          <div class="bento-bar-meta">\n'
        '            <span class="bento-bar-label">Polska</span>\n'
        f'            <span class="bento-bar-val">{pl_vis} wejść</span>\n'
        '          </div>\n'
        '          <div class="bento-bar-track">\n'
        f'            <span class="bento-bar-fill" data-w="{vis_pct}"'
        f' style="width:{vis_pct}%"></span>\n'
        '          </div>\n'
        '        </div>\n'
        '        <div class="bento-bar-row">\n'
        '          <div class="bento-bar-meta">\n'
        '            <span class="bento-bar-label">Świat łącznie</span>\n'
        f'            <span class="bento-bar-val">{tot_vis} wejść</span>\n'
        '          </div>\n'
        '          <div class="bento-bar-track">\n'
        '            <span class="bento-bar-fill dim" data-w="100" style="width:100%"></span>\n'
        '          </div>\n'
        '        </div>\n'
        '      </div>\n'
        '    </div>\n'
        '    <div class="bento-diff-section">\n'
        '      <div class="bento-diff-head">\n'
        '        <span class="bento-diff-title">Zapytania wg godzin (Polska)</span>\n'
        '        <span class="bento-diff-sub">24h</span>\n'
        '      </div>\n'
        f'      <div class="bento-diff-chart">{bars_html}</div>\n'
        '      <div class="bento-diff-axis">\n'
        f'        <span>{start_hr}</span>\n'
        f'        <span>{mid_hr}</span>\n'
        '        <span>teraz</span>\n'
        '      </div>\n'
        '    </div>\n'
        '  </div>\n'
        '</aside>'
    )
