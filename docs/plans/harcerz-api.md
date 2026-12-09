# Plan: harcerz-api (Part 1 of the Harcerz panel)

A thin HTTP API in this repo that lets dbs-strona and the downstream agents (articles, social posts) read digests,
items, accounts and proposals, and write the human decisions. The agent itself keeps running locally and doesn't change.

## 0. What the code tells us (changes to the initial design)

| Finding | Consequence |
|---|---|
| `config.py` only imports `dotenv`, and every setting has a default or `None`. | Nothing to fix there. Just add the API settings. |
| `accounts.py` imports only `dedupe.py` (stdlib), and `psycopg` lazily. | The API can import it as it is. |
| `review.py` imports LangGraph, discovery, reader and analyze at module level. `publish.py`, `reader.py` and `discovery.py` import `langsmith`. | Extract `stats.py`. The API never imports `review`, `publish` or `pipeline`. |
| `uv run` syncs the environment exactly, so it **removes** extras that weren't requested. With extras, every `uv run harcerz-socjalny` (systemd units, README, CLAUDE.md, CI) would need `--extra agent`. | Use **dependency groups with `default-groups`** instead of extras (see §2). Local commands stay exactly as they are. |
| `psycopg` is installed without `[binary]`, so it uses the system libpq. A slim container has no libpq. | The API group adds `psycopg[binary,pool]`. |
| RLS is enabled on all 5 tables with no policies. Only the owner (`postgres`) bypasses it. | A dedicated least-privilege role sees **zero rows** until we add policies for it (see §6). |
| ~~A digest replaced later the same day deletes its pending items and re-inserts them with new ids.~~ Since 2026-12-01 a later run **extends** the day's digest and nothing is deleted. | Item ids are stable. A 404 on `PATCH /v1/items/{id}` now only means a wrong id. |
| `scripts/accounts.py review` already sets `reviewed_at = NULL` when an item goes back to `pending`. | The API uses the same rule (not `now()` as the initial design said). The SQL moves into the store, and the script calls the store. |
| `PostgresAccountStore` opens a new connection for every call. | Fine for the CLI, but slow for an always-on API (~100–300 ms TLS + auth to the pooler per request). Add an optional connection pool. |

## 1. Module layout

```
src/harcerz_socjalny/
  stats.py         NEW  ReviewSettings, account_performance(), removal_reason()   (moved from review.py, stdlib + config only)
  accounts.py      +    optional pool; set_review_status(); move the review SQL here from scripts/accounts.py
  api_store.py     NEW  PostgresApiStore(PostgresAccountStore): read queries for digests / items / account detail / summary
  api_schemas.py   NEW  Pydantic request/response models = the /v1 contract
  api.py           NEW  create_app(store=None, tokens=None) -> FastAPI; module-level `app`; main() for `harcerz-api`
  review.py        ~    imports the three names from stats.py (re-exported so tests/test_review.py keeps working)
```

Rules:
- The API imports only `config`, `accounts`, `api_store`, `api_schemas`, `stats` and `dedupe`. A test enforces this (§7).
- Business rules stay in one place:
  - `DECISIONS` for proposals.
  - `ACCOUNT_STATUSES` for accounts.
  - The review-status rule (`reviewed_at` is set, or cleared on `pending`) in `accounts.py`.
- The API exposes the rules instead of re-encoding them. For example, every proposal carries `outcome: {accept, dismiss}` derived from `DECISIONS`, so the front-end never needs its own copy.

## 2. Dependencies (`pyproject.toml`)

```toml
[project]
dependencies = ["psycopg>=3.3.9", "pydantic>=2", "python-dotenv>=1.2.4"]   # core: what accounts/config/stats need

[dependency-groups]
agent = ["httpx", "langchain", "langchain-openai", "langgraph", "langsmith", "playwright", "pyyaml"]
api   = ["fastapi", "uvicorn[standard]", "psycopg[binary,pool]"]
dev   = ["pytest", "ruff", "httpx"]          # httpx: FastAPI TestClient

[tool.uv]
default-groups = ["dev", "agent", "api"]     # local `uv sync` / `uv run` install everything, so nothing local changes

[project.scripts]
harcerz-socjalny = "harcerz_socjalny:main"
harcerz-api      = "harcerz_socjalny.api:main"
```

- Why groups and not extras: with `default-groups`, `uv sync`, `uv run harcerz-socjalny`, the systemd units, CI and every command in the README keep working unchanged. Only the container opts out: `uv sync --locked --no-default-groups --group api`.
  - The cost: groups aren't part of the published package metadata (`pip install harcerz-socjalny[api]` won't work). That doesn't matter for a package that is never published.
- `scripts/install_schedule.sh` needs no change. Its `uv sync` still installs everything.
- Run `uv lock` and commit `uv.lock`.

## 3. Settings (`config.py`, `.env.example`, README)

| Setting | Meaning |
|---|---|
| `SUPABASE_DB_URL` | Already exists. On Railway: the session-pooler URL of the `harcerz_api` role (§6). |
| `HARCERZ_API_DB_URL` | Added in step 7: the API's own connection string (the `harcerz_api` role); falls back to `SUPABASE_DB_URL`. On Railway set only this one. |
| `HARCERZ_API_TOKENS` | Comma-separated `client:scope:token` entries, e.g. `dbs-strona:rw:…,articles-agent:ro:…`. `rw` may call write endpoints, `ro` only GET. Revoke a client by removing its entry and redeploying. |
| `HARCERZ_API_POOL_MAX` | Max pooled DB connections, default 4. The Supabase session pooler has a small per-project limit, and the agent needs connections too. |
| `PORT` | Set by Railway. `main()` defaults to 8000. |

Parse tokens in `config.py` into `{token: (client, scope)}`. Fail at startup if it's empty, so an API is never deployed open.

## 4. Store changes

### `accounts.py`
- `PostgresAccountStore.__init__(db_url, connect_timeout=15, pool=None)`: if `pool` (a `psycopg_pool.ConnectionPool`) is given, `_cursor()` uses `pool.connection()`, otherwise it connects as it does today. The CLI and agent behave exactly as before.
- `set_review_status(ids: list[int], status: str) -> list[int]`:
  - Runs `UPDATE digest_items SET review_status = %s, reviewed_at = CASE WHEN %s = 'pending' THEN NULL ELSE now() END WHERE id = ANY(%s) RETURNING id`.
  - Returns the ids that existed. Validates `status` against a new `REVIEW_STATUSES` constant.
  - `scripts/accounts.py review` switches to it.
- `set_status` is unchanged.
- `MANUAL_STATUSES = ("active", "paused", "removed")` is the set a person may set directly. Add a guard in a new `update_account(account_id, *, status=None, name=None, note=None)`:
  - It refuses a status change while the account has a **pending proposal**, because that decision goes through the proposal. It returns a reason, and the API maps it to 409. This keeps the invariant that an `add` proposal can't be bypassed by a PATCH.
  - Otherwise any account can be set to a manual status. That includes restoring a `removed`, `rejected` or `screened_out` account to `active`.
  - `name` and `note` can be edited.
- Manual add reuses `add_account(platform, url, name=, note=, status="active", source="manual")`. It already normalizes the URL, and it returns `(id, inserted)`.
  - `inserted=False` means the account already exists. The API returns 409 with the existing account, and the front-end offers "przywróć" through the PATCH above when it is removed or rejected.
  - Add `ACCOUNT_PLATFORMS = ("facebook",)` and validate against it. A new platform needs reader support first.
  - "Remove" is `PATCH status=removed`, never a DELETE. The account's checks and items stay for the stats.

### `api_store.py`: `PostgresApiStore(PostgresAccountStore)`
All queries are parameterised and keyset-paginated (§5.1).

| Method | SQL outline |
|---|---|
| `list_digests(limit, before_date)` | `digests` + `LEFT JOIN LATERAL (SELECT count(*) FILTER (WHERE review_status=…) …)` for pending/selected/rejected counts. Order `digest_date DESC`. |
| `get_digest(id)` | The digest row plus its items. Ordered by story position, then relevance DESC. |
| `list_items(filters, limit, cursor)` | `digest_items JOIN digests LEFT JOIN accounts`. Filters below. Order `id DESC`, or `(reviewed_at, id)` when `reviewed_since` is given. |
| `account_detail(id)` | Account, checks in the window, its items (latest 50), all its proposals. |
| `summary()` | Pending items (in digests from the review window), pending proposals by kind, latest digest id/date/trace URL. |

Account stats: `GET /v1/accounts` loads `list_accounts()`, `checks_since(since)` and `reviewed_items_since(since)`, then calls `stats.account_performance()`. These are the same three queries `review.py` runs. With fewer than ~1000 accounts, aggregating in Python is fine, and it guarantees the panel shows exactly what the review judges by. Also add `removal_reason()` as `at_risk_reason` (nullable). It tells editors which accounts the next review will flag. It's cheap and comes from the same rule.

## 5. The `/v1` contract

### 5.1 Conventions
- JSON only. Timestamps are ISO-8601 with an offset, dates `YYYY-MM-DD`. Ids are integers.
- Lists return `{"data": [...], "next_cursor": "…" | null}`. `limit` defaults to 50, max 200. `cursor` is opaque (urlsafe base64 of the last row's sort key). Clients pass it back unchanged.
- Errors use FastAPI's `{"detail": …}`:
  - 401: missing or unknown token.
  - 403: `ro` token on a write.
  - 404: unknown id.
  - 409: state conflict.
  - 422: validation.
  - 503: database unreachable. A handler maps `psycopg.OperationalError` to 503, so the website can show "API niedostępne" instead of a 500.
- `X-Actor` (optional, ≤200 chars) is logged with the client name, method, path and status. It isn't stored.
- Additive changes (new fields, new endpoints) stay in `/v1`. Clients must ignore unknown fields: zod `.passthrough()`, or not `.strict()`. Renaming or removing a field means `/v2`.

### 5.2 Endpoints

| Method & path | Scope | Notes |
|---|---|---|
| `GET /healthz` | none | `{"status":"ok","version": RAILWAY_GIT_COMMIT_SHA}`. No DB call, so a Supabase hiccup doesn't make Railway restart the API. Used as the Railway health check. |
| `GET /v1/summary` | ro | `{pending_items, pending_proposals: {add, remove}, latest_digest: {id, digest_date, headline, langsmith_trace_url}}`. One call for the overview counter and the nav badge. |
| `GET /v1/digests` | ro | `limit`, `cursor`. Each digest: `id, digest_date, headline, counts: {pending, selected, rejected}, stats` (the summary subset: accounts checked, posts found, items). |
| `GET /v1/digests/{id}` | ro | `digest` (all fields incl. `summary, stories, ideas, stats, langsmith_trace_url`), then `stories: [{title, summary, is_follow_up, items: [...]}]`, grouped by `story_title` in the order of `digest.stories`. Items whose `story_title` matches no story go into a final group with `title: null`. Also `GET /v1/digests/by-date/{date}`, which is convenient for scripts and the 2000-01-01 test digest. |
| `GET /v1/items` | ro | Filters: `review_status`, `digest_id`, `account_id`, `category`, `min_relevance`, `since` / `until` (digest date), `reviewed_since` (timestamp, for agents polling for new selections). Item: `id, digest_id, digest_date, account_id, account_name, platform, author, url, posted_at, excerpt, category, relevance, story_title, review_status, reviewed_at`. |
| `PATCH /v1/items/{id}` | rw | `{review_status}`. Returns the updated item. 404 if it doesn't exist. |
| `POST /v1/items/review` | rw | `{ids: [1..200], review_status}`. Returns `{updated: [ids], missing: [ids]}`, all in one transaction. A partial result isn't an error: the client shows "n items changed, reload". |
| `GET /v1/accounts` | ro | Filters `status`, `platform`, `source`, plus `limit`/`cursor`. Account fields + `performance` (28-day aggregates from `account_performance`, plus `ok_rate`) + `at_risk_reason` + `pending_proposal: {id, kind} \| null`. |
| `GET /v1/accounts/{id}` | ro | Account + `performance` + `checks` (window) + `items` (latest 50) + `proposals` (all, newest first). |
| `POST /v1/accounts` | rw | `{platform?, url, name?, note?}`. `platform` is `"facebook"` or `"web"`; left out, it's taken from the URL (facebook.com → facebook, any other site → web; since 2026-12-01). The URL is stored as the account's own URL (a post link gives its page, an article its site). Creates an `active` account with source `manual`. Returns 201 + the account. 409 + `{"detail", "account"}` if it already exists. 422 for an invalid URL, a link that isn't an account (e.g. a group, a national news portal) or an unknown platform. |
| `PATCH /v1/accounts/{id}` | rw | `{status?: "active"\|"paused"\|"removed", name?, note?}`. Removing an account means setting `removed` (no DELETE). 409 when the account has a pending proposal. |
| `GET /v1/proposals` | ro | `status` (default `pending`), `kind`, plus pagination. Each proposal: `id, kind, reason, evidence, status, created_at, decided_at, account: {id, platform, url, name, status}, outcome: {accept: "active", dismiss: "rejected"}`. A `null` outcome means "unchanged". |
| `POST /v1/proposals/{id}/decision` | rw | `{accept: bool}`. Calls `store.decide()`. Returns the decided proposal + `account_status`. 404 if the id doesn't exist, 409 if it's no longer pending (one extra lookup tells the two apart). |

Writes are idempotent where it matters: setting the same `review_status` twice is a no-op success, and a second decision on a proposal returns 409.

### 5.3 App structure (`api.py`)
- `create_app(store=None, tokens=None)`:
  - If `store` is None, the app's **lifespan** opens a `ConnectionPool(SUPABASE_DB_URL, min_size=1, max_size=HARCERZ_API_POOL_MAX, open=True)` and builds `PostgresApiStore(pool=…)`. It closes the pool on shutdown.
  - Importing the module never touches the DB, so `app = create_app()` at module level is safe in tests.
- Dependencies `get_store()` and `require(scope)` read `app.state`. Tokens are compared with `hmac.compare_digest`.
- Endpoints are plain `def`, not `async`: psycopg is sync and FastAPI runs them in its threadpool.
- `response_model=` on every route. The contract lives in `api_schemas.py`.
- `main()` runs `uvicorn.run("harcerz_socjalny.api:app", host="0.0.0.0", port=int(os.getenv("PORT", 8000)), proxy_headers=True)`.
- No CORS: only servers call it. `/docs` (Swagger UI) and `/openapi.json` are always on and need no token. The data behind them still does. The contract is `api_schemas.py`, and dbs-strona writes its zod schemas from it.

## 6. Database role (least privilege)
New file `sql/api_role.sql`. It's idempotent and run once by the user in the Supabase SQL editor. The password is a placeholder: it stays out of git and is set in the editor.

```sql
do $$ begin
  if not exists (select from pg_roles where rolname = 'harcerz_api') then
    create role harcerz_api login password '<set in the SQL editor>';
  end if;
end $$;
grant usage on schema public to harcerz_api;
grant select on digests, digest_items, accounts, account_checks, account_proposals to harcerz_api;
grant update (review_status, reviewed_at)   on digest_items      to harcerz_api;
grant insert (platform, url, name, note, status, source, added_at) on accounts to harcerz_api;  -- manual add
grant update (status, status_changed_at, name, note) on accounts to harcerz_api;
grant update (status, decided_at)           on account_proposals to harcerz_api;
-- RLS is on with no policies: give this role its own (drop + create keeps it idempotent)
drop policy if exists harcerz_api_all on digests;  create policy harcerz_api_all on digests to harcerz_api using (true) with check (true);
-- ... same for the other four tables
```

- The API can't delete anything, can insert only accounts, and can't touch digest content.
- Connect through the **session pooler** (IPv4, which Railway needs). The username format is `harcerz_api.<project-ref>`.
- Optional: start with the owner URL to get going, then switch. Switching is just a change to `SUPABASE_DB_URL` on Railway.
- Add a note to the README. `schema.sql` itself doesn't change: no new columns are needed.

## 7. Tests (no network, no DB, same style as today)
- `tests/test_api.py`: a `FakeApiStore` with in-memory lists, in the style of the `FakeStore` in `tests/test_review.py`, injected through `create_app(store=fake, tokens={...})`, and a `TestClient`. Cases:
  - Auth: no token gives 401, a bad token 401, `ro` on a write 403, `/healthz` is open.
  - Digests: grouping by story order, orphan items go into the `null` group, counts.
  - Items: filters, pagination round-trip with `next_cursor`, PATCH sets and reverts (`reviewed_at` cleared), 404, bulk `updated`/`missing`.
  - Proposals: `outcome` matches `DECISIONS`, decision 200, decision on a decided proposal 409, unknown id 404.
  - Accounts: performance fields come from `account_performance`. PATCH: 409 with a pending proposal, 200 for `active→paused` and for `removed→active`, name/note edits. POST: 201, duplicate 409 with the existing account, bad URL or platform 422, `ro` token 403.
  - DB down: the fake raises `OperationalError`, the API returns 503.
- `tests/test_stats.py`: move the `account_performance` and `removal_reason` tests from `test_review.py`, which still imports from `review` to check the re-export.
- `tests/test_api_isolation.py`:
  - Runs `python -c "import harcerz_socjalny.api, sys; …"` in a subprocess and asserts that `langgraph`, `langchain`, `langsmith` and `playwright` are **not** in `sys.modules`.
  - (Dropped: no `railway.toml`, no watch patterns, see §8.)
- Unit test for `config` token parsing (bad entries, empty).
- `scripts/try_api.py` (the user runs it, against the real Supabase):
  - Uses `PostgresApiStore` on the 2000-01-01 digest from `scripts/try_publish.py` and the test accounts from `scripts/try_accounts.py`.
  - Exercises every store query and write, then resets `review_status` and cleans up.
  - It adds and removes a test account (a `try-api-` URL, deleted at the end with the owner URL).
  - With the `harcerz_api` role it also proves the grants and policies (e.g. inserting a digest item or deleting an account must fail).

## 8. Deployment on Railway

### Files in the repo (done in step 6)
Railway deprecated Config as Code (`railway.toml`): new services can't opt in, and existing ones stop working on
2027-01-01. Its replacement (`.railway/railway.ts`, or `railway.py` in beta) is applied from the CLI. So **no Railway
file in the repo**: the few service settings are set once in step 8 and documented in the README.

- **`Dockerfile`** (repo root, so Railway picks it up with no setting): multi-stage.
  - Build stage `ghcr.io/astral-sh/uv:0.13.7-python3.12-trixie-slim`: `uv sync --locked --group api` with
    `UV_NO_DEFAULT_GROUPS=1`, deps layer first.
  - Runtime stage `python:3.12-slim-trixie`: copies `/app` (venv + src), runs as non-root `app`, `CMD ["harcerz-api"]`.
  - No BuildKit cache mounts (Railway needs the service id in them). About 250 MB uncompressed.
- **`.dockerignore`**: an allowlist (`pyproject.toml`, `uv.lock`, `README.md`, `src/`), so `data/` and `.env` can never
  reach a build context.
- **`scripts/check_api_image.sh`**: builds the image, checks it has no agent packages, starts it with an unreachable
  database and checks `/healthz` 200, `/v1/summary` 401 without a token and 503 with one.
- No watch patterns: every push to `main` redeploys (cheap with the layer cache, and the health check keeps the old
  instance until the new one is healthy). A hand-kept path list could silently miss a new module the API imports.
- The pool needs no change: `PoolTimeout` is an `OperationalError` (-> 503), `open=True` doesn't wait for the DB, and
  after an outage longer than `reconnect_timeout` the next request grows the pool again.

Service settings for step 8: builder Dockerfile (auto-detected), health check `/healthz` with a 60 s timeout,
restart policy on failure, 1 replica, "wait for CI" on.

### One-time setup (the user does it, or I do it with the Railway tools after you confirm)
1. Run `sql/api_role.sql` in Supabase and copy the role's session-pooler URL.
2. Create a Railway service `harcerz-api` **in the dbs-strona project**, from the GitHub repo, branch `main`.
3. Variables: `SUPABASE_DB_URL`, `HARCERZ_API_TOKENS` (generate tokens with `python -c "import secrets; print(secrets.token_urlsafe(32))"`), optional `HARCERZ_API_POOL_MAX`.
4. Generate a Railway domain. Optionally add a custom domain such as `harcerz-api.<domain>`.
5. Put the `dbs-strona` token and `HARCERZ_API_URL` into the dbs-strona service.
   - Point the URL at the private network: `http://${{harcerz-api.RAILWAY_PRIVATE_DOMAIN}}:${{harcerz-api.PORT}}`, using Railway reference variables, and set an explicit `PORT=8000` on harcerz-api so the reference resolves.
   - The token is still required on the private network.
   - The public domain is only for the downstream agents and for curl. It can be left out until an agent needs it.
6. Smoke test: `curl -H "Authorization: Bearer …" https://…/v1/summary`.

### CI (`.github/workflows/ci.yml`)
- The existing job is unchanged: `uv sync --locked` installs all default groups.
- New job `api-image`: runs `scripts/check_api_image.sh`. This catches a missing API dependency before Railway does.
- Enable Railway's "wait for CI" (step 8) so a red build never deploys.

### Version skew (unchanged from the initial design, made concrete)
- Schema changes stay additive and go to Supabase first. Then push. Railway deploys the API, and `git pull` updates the agent.
- `/healthz` shows the deployed commit, so you can check which version is live.

## 9. Docs to update
- **README**:
  - A new "API" section: what it is, endpoints table, the two runtimes, the Railway setup, `sql/api_role.sql`.
  - The architecture diagram gets the API node between Supabase and the website / downstream agents.
  - Document the new settings.
- **CLAUDE.md**:
  - Commands: `uv run harcerz-api`.
  - Architecture: `stats.py`, `api*.py`.
  - Invariants: reader verdicts and proposal decisions are written through the API (or `scripts/accounts.py`). The API never imports agent code. `/v1` changes are additive only.
  - Testing: `test_api.py` and `try_api.py`.
- **`.env.example`**: `HARCERZ_API_TOKENS`, `HARCERZ_API_POOL_MAX`.

## 10. Order of work (each step ends with `uv run pytest` and `uv run ruff check` green)
1. **Prep, no behaviour change**:
   - `stats.py` extraction with the re-export.
   - Dependency groups and `uv lock`.
   - `tests/test_stats.py`.
   - Check that `uv run harcerz-socjalny --help` and the systemd unit command still work.
2. **Store**: pool option, `set_review_status`, `set_manual_status`, `PostgresApiStore`. Switch `scripts/accounts.py` to the store, and write `scripts/try_api.py`. *The user runs `try_api.py` against Supabase.*
3. **Read API**: `api_schemas.py`, `api.py` with auth, health, summary, digests, items, accounts, proposals. Write `test_api.py` read cases and the isolation test.
4. **Write API**: item PATCH and bulk review, proposal decision, account POST and PATCH. Tests.
5. **Local run**: `uv run harcerz-api` against Supabase. The user curls the 2000-01-01 test digest.
6. **Deployment files**: `Dockerfile`, `.dockerignore`, `scripts/check_api_image.sh`, the CI job (no `railway.toml`, see §8).
7. **DB role** (done): `sql/api_role.sql`, `HARCERZ_API_DB_URL`, `scripts/check_api_db.sh` + CI job `api-db`. The user runs it and re-runs `try_api.py` with the role's URL.
8. **Railway service** (§8 setup), smoke test, hand the URL and token to dbs-strona.
9. **Docs**: README, CLAUDE.md, `.env.example`.

## 11. Decisions (2026-11-30)
1. **Dependency groups** with `default-groups` instead of extras (§2).
2. **Railway**: the API is a service in the dbs-strona project, and dbs-strona reaches it over the private network (§8).
3. **Downstream agents** each keep their own `reviewed_since` watermark. A shared "processed" state (e.g. a `consumed_by` table) is a later schema change if it's ever needed.
4. **Manual add and remove** of accounts are in v1: `POST /v1/accounts` and `PATCH status=removed` (§4, §5.2). Part 2 needs an "Dodaj konto" form and a "Usuń" / "Przywróć" control on the Konta screen.
