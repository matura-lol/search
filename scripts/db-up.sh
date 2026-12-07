#!/usr/bin/env bash
# Launch the dedicated PostgreSQL container for matura.lol.
#
# Runs from inside firejail: the rootless podman socket is exported as
# $CONTAINER_HOST, so plain `podman` reaches the host daemon and the
# container runs on the host. Published on 127.0.0.1:5433 to avoid the
# unrelated `postgres` container that already claims 5432.
set -euo pipefail

NAME="${SEARCH_MATUGEN_PG_NAME:-search-matugen-pg}"
PORT="${SEARCH_MATUGEN_PG_PORT:-5433}"
USER="${SEARCH_MATUGEN_PG_USER:-matugen}"
PASSWORD="${SEARCH_MATUGEN_PG_PASSWORD:-matugen_dev_pw}"
DB="${SEARCH_MATUGEN_PG_DB:-search_matugen}"
VOLUME="${SEARCH_MATUGEN_PG_VOLUME:-search_matugen_pgdata}"
IMAGE="${SEARCH_MATUGEN_PG_IMAGE:-docker.io/library/postgres:latest}"

if podman container exists "$NAME"; then
  if [ "$(podman inspect -f '{{.State.Running}}' "$NAME")" = "true" ]; then
    echo "[db] container '$NAME' already running"
  else
    echo "[db] starting existing container '$NAME'"
    podman start "$NAME" >/dev/null
  fi
else
  echo "[db] creating container '$NAME'"
  podman run -d --name "$NAME" \
    --restart=unless-stopped \
    --security-opt=no-new-privileges \
    -e "POSTGRES_USER=$USER" \
    -e "POSTGRES_PASSWORD=$PASSWORD" \
    -e "POSTGRES_DB=$DB" \
    -p "127.0.0.1:$PORT:5432" \
    -v "$VOLUME:/var/lib/postgresql" \
    --health-cmd="pg_isready -U $USER -d $DB" \
    --health-interval=5s --health-retries=20 \
    "$IMAGE" >/dev/null
fi

echo "[db] waiting for PostgreSQL to accept connections ..."
for _ in $(seq 1 60); do
  if podman exec "$NAME" pg_isready -U "$USER" -d "$DB" >/dev/null 2>&1; then
    echo "[db] ready"
    echo "[db] DSN: postgresql://$USER:$PASSWORD@127.0.0.1:$PORT/$DB"
    exit 0
  fi
  sleep 1
done

echo "[db] ERROR: PostgreSQL did not become ready in time" >&2
podman logs --tail 40 "$NAME" >&2 || true
exit 1
