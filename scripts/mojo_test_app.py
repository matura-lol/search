#!/usr/bin/env python3
"""The app for scripts/mojo_parity.py and scripts/mojo_bench.py (never production).

usage: mojo_test_app.py PORT [prod|off]
  prod  keep the app's own rate limits (a parity reference, like --no-mojo)
  off   no rate limits (benchmarks: the proxy then runs with --no-rate-limit)
env:   ANALYTICS_LOG=<file>  log every analytics.record() call to <file> instead of
                             the database, so parity runs can compare them
       MOJO_GATE_FRONT_PROXY=1  the app behind the proxy (as `serve` runs it)
       PYTHONHASHSEED=0      FastAPI's operation ids depend on set order; pin it on
                             both sides or /api/openapi.json differs run to run

Parity (reference vs proxy, both on the same database):
  ANALYTICS_LOG=/tmp/ref.log PYTHONHASHSEED=0 scripts/mojo_test_app.py 8092 prod &
  MOJO_GATE_FRONT_PROXY=1 ANALYTICS_LOG=/tmp/front.log PYTHONHASHSEED=0 \\
      scripts/mojo_test_app.py 8093 prod &
  build/mojo/gate_mojo --port 8091 --upstream-port 8093 \\
      --rate-rules /api/search:90:60,/source:240:60,/api:400:60 \\
      --rate-limit-msg '{"detail":"zbyt wiele żądań","retry_after":{retry}}' \\
      --server-header uvicorn \\
      --no-cache-prefixes /_mojo_gate,/question/,/mcp,/source,/pdf,/api/topic-suggestion \\
      --analytics-endpoint /_mojo_gate/analytics &
  scripts/mojo_parity.py --ref 8092 --mojo 8091 --ref-log /tmp/ref.log --front-log /tmp/front.log
"""

import json
import os
import sys
from pathlib import Path

# The homepage embeds live Cloudflare traffic stats, which change between the
# reference and the proxy fetch and make byte-parity flaky. Neutralize them here
# (this script is never production); the ticker itself is covered by unit tests.
for _var in ("CLOUDFLARE_API_TOKEN", "CLOUDFLARE_TOKEN", "CLOUDFLARE_ANALYTICS_TOKEN"):
    os.environ.pop(_var, None)

from search_matugen import analytics, server  # noqa: E402

if len(sys.argv) > 2 and sys.argv[2] == "off":
    server._RATE_RULES.clear()

if os.environ.get("ANALYTICS_LOG"):
    def _record(path, ip, is_search=False, user_agent=None):
        with Path(os.environ["ANALYTICS_LOG"]).open("a") as fh:
            fh.write(json.dumps([path, ip, bool(is_search), user_agent]) + "\n")

    analytics.record = _record
    analytics.flush = lambda: None

import uvicorn  # noqa: E402 - imported after the analytics monkeypatch above

uvicorn.run(server.app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")
