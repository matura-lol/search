#!/usr/bin/env bash
# Stop (and optionally remove) the matura.lol PostgreSQL container.
set -euo pipefail

NAME="${SEARCH_MATUGEN_PG_NAME:-search-matugen-pg}"

if ! podman container exists "$NAME"; then
  echo "[db] container '$NAME' does not exist"
  exit 0
fi

echo "[db] stopping '$NAME'"
podman stop "$NAME" >/dev/null

if [ "${1:-}" = "--rm" ]; then
  echo "[db] removing '$NAME'"
  podman rm "$NAME" >/dev/null
fi
