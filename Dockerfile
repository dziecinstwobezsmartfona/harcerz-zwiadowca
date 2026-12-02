# The harcerz-api image (src/harcerz_zwiadowca/api.py), deployed on Railway. Only the API runs in a container:
# the agent needs a logged-in browser profile and runs locally (systemd timers).
#
#   docker build -t harcerz-api .
#   docker run --rm --env-file .env -p 8000:8000 harcerz-api     # needs SUPABASE_DB_URL and HARCERZ_API_TOKENS
#
# scripts/check_api_image.sh builds and smoke-tests it (also in CI). .dockerignore is an allowlist: only
# pyproject.toml, uv.lock, README.md and src/ reach the build, never data/ or .env.

# ---- build: resolve the `api` dependency group only (no agent packages) from the lock file
FROM ghcr.io/astral-sh/uv:0.13.7-python3.12-trixie-slim AS build
ENV UV_NO_DEFAULT_GROUPS=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=0
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --group api --no-install-project
COPY src ./src
RUN uv sync --locked --group api

# ---- runtime: the same Python, the venv and the source; no uv, no build tools
FROM python:3.12-slim-trixie
ENV PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH"
WORKDIR /app
COPY --from=build /app /app
RUN useradd --system --no-create-home app
USER app
EXPOSE 8000
CMD ["harcerz-api"]
