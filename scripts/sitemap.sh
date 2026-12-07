#!/usr/bin/env bash
# Regenerate the static sitemap files served by the app (data/sitemap/).
# Schedule periodically, e.g. via cron:
#   17 4 * * *  /path/to/scripts/sitemap.sh >> /var/log/matura-sitemap.log 2>&1
set -euo pipefail
cd "$(dirname "$0")/.."
export UV_CACHE_DIR="${UV_CACHE_DIR:-$PWD/.uv-cache}"
exec uv run search-matugen sitemap "$@"
