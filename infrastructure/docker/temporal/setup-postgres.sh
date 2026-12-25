#!/bin/sh
# Creates and migrates Temporal's two PostgreSQL databases. Runs once per start as a one-shot container
# (temporalio/admin-tools); every step is idempotent, so re-running it against an existing database is safe.
# Adapted from Temporal's published compose example (temporalio/samples-server, compose/scripts/setup-postgres.sh).
# The password is read by temporal-sql-tool from SQL_PASSWORD; it is never placed on a command line.
set -eu

: "${POSTGRES_SEEDS:?POSTGRES_SEEDS is required}"
: "${POSTGRES_USER:?POSTGRES_USER is required}"
: "${SQL_PASSWORD:?SQL_PASSWORD is required}"
PORT="${DB_PORT:-5432}"

echo "waiting for PostgreSQL at ${POSTGRES_SEEDS}:${PORT}"
attempt=1
until nc -z -w 5 "${POSTGRES_SEEDS}" "${PORT}"; do
  if [ "${attempt}" -ge 60 ]; then
    echo "PostgreSQL did not become reachable" >&2
    exit 1
  fi
  attempt=$((attempt + 1))
  sleep 2
done

tool() {
  temporal-sql-tool --plugin postgres12 --ep "${POSTGRES_SEEDS}" -u "${POSTGRES_USER}" -p "${PORT}" "$@"
}

tool --db temporal create
tool --db temporal setup-schema -v 0.0
tool --db temporal update-schema -d /etc/temporal/schema/postgresql/v12/temporal/versioned

tool --db temporal_visibility create
tool --db temporal_visibility setup-schema -v 0.0
tool --db temporal_visibility update-schema -d /etc/temporal/schema/postgresql/v12/visibility/versioned

echo "Temporal schema is up to date"
