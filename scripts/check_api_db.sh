#!/usr/bin/env bash
# Check the API's SQL and the harcerz_api role on a throwaway Postgres in Docker (also run in CI).
# Never touches Supabase: both connection strings point at the container, and tracing is off.
#
#   scripts/check_api_db.sh
#
# Applies sql/schema.sql, then sql/api_role.sql twice (it must be idempotent), sets a password, and runs
# scripts/try_api.py with the store on the restricted role: every API query and write must work, and every
# write the API doesn't need must be refused.
set -euo pipefail

cd "$(dirname "$0")/.."
NAME="harcerz-api-db-check-$$"
PORT="${CHECK_DB_PORT:-55432}"

docker run -d --name "$NAME" -e POSTGRES_PASSWORD=owner -p "127.0.0.1:$PORT:5432" postgres:17 >/dev/null
trap 'status=$?; [ $status -ne 0 ] && docker logs "$NAME" 2>&1 | tail -20; docker rm -f "$NAME" >/dev/null; exit $status' EXIT

# the image runs a socket-only server while initialising, then restarts: wait until TCP answers
for _ in $(seq 60); do
  docker exec "$NAME" psql -h 127.0.0.1 -U postgres -tAc "select 1" >/dev/null 2>&1 && break
  sleep 1
done

psql_owner() { docker exec -i "$NAME" psql -U postgres -v ON_ERROR_STOP=1 -q "$@"; }
psql_owner < sql/schema.sql
psql_owner < sql/api_role.sql 2>/dev/null   # NOTICEs about policies that don't exist yet
psql_owner < sql/api_role.sql
psql_owner -c "alter role harcerz_api password 'check-role-password'"

export LANGSMITH_TRACING=false LANGCHAIN_TRACING_V2=false
export SUPABASE_DB_URL="postgresql://postgres:owner@127.0.0.1:$PORT/postgres"
export HARCERZ_API_DB_URL="postgresql://harcerz_api:check-role-password@127.0.0.1:$PORT/postgres"
uv run python scripts/try_api.py
