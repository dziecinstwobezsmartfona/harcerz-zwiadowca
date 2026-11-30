#!/usr/bin/env bash
# Build the API image and smoke-test it without a database (also run in CI).
#
#   scripts/check_api_image.sh [image tag, default harcerz-api]
#
# Checks: no agent packages in the image; it starts with an unreachable SUPABASE_DB_URL (/healthz 200);
# /v1/summary without a token 401, with a token 503 (database unavailable) instead of a 500 or a hang.
set -euo pipefail

cd "$(dirname "$0")/.."
IMAGE="${1:-harcerz-api}"
NAME="harcerz-api-check-$$"
PORT="${CHECK_PORT:-18000}"
TOKEN="check-token-0123456789abcdef"

docker build -t "$IMAGE" .
echo "image size: $(docker image inspect "$IMAGE" --format '{{.Size}}' | awk '{printf "%.0f MB", $1 / 1e6}')"

echo "--- no agent packages in the image"
docker run --rm "$IMAGE" python -c "
import importlib.util, sys
found = [m for m in ('langchain', 'langgraph', 'langsmith', 'playwright') if importlib.util.find_spec(m)]
sys.exit(f'agent packages in the API image: {found}' if found else 0)"

echo "--- start with an unreachable database"
docker run -d --name "$NAME" -p "127.0.0.1:$PORT:8000" \
  -e HARCERZ_API_TOKENS="check:ro:$TOKEN" \
  -e SUPABASE_DB_URL="postgresql://nobody:nothing@127.0.0.1:9/none?connect_timeout=2" \
  "$IMAGE" >/dev/null
trap 'status=$?; [ $status -ne 0 ] && docker logs "$NAME"; docker rm -f "$NAME" >/dev/null; exit $status' EXIT

expect() {  # expect <status> <curl args...>
  local want="$1"; shift
  local got
  got=$(curl -s -o /dev/null -w '%{http_code}' --max-time 30 "$@")
  if [ "$got" != "$want" ]; then
    echo "FAIL: expected $want, got $got for $*" >&2
    return 1
  fi
  echo "ok: $want $*"
}

for _ in $(seq 30); do
  curl -sf "http://127.0.0.1:$PORT/healthz" >/dev/null && break
  sleep 1
done
expect 200 "http://127.0.0.1:$PORT/healthz"
expect 401 "http://127.0.0.1:$PORT/v1/summary"
expect 503 -H "Authorization: Bearer $TOKEN" "http://127.0.0.1:$PORT/v1/summary"
echo "OK"
