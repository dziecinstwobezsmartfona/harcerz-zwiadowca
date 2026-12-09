# harcerz-zwiadowca

Harcerz Zwiadowca is a local AI agent for the Polish NGO "Dzieciństwo Bez Smartfona", and the foundation uses it in
production. On a schedule, it reads the accounts the foundation follows: Facebook pages in a real browser, websites
through their RSS/Atom feeds, and saved searches in PubMed and OpenAlex. It keeps only the new posts, scores how relevant
they are, writes a daily digest in Polish and publishes it to postgresql database hosted on Supabase. A separate account review proposes accounts to
add or remove. harcerz-api (FastAPI, Docker, Railway) gives the foundation's website (dbs-strona) access to this data.
The code should be clean and tested, and every run should be fully traced in LangSmith.
README.md has the user-facing overview and the architecture diagrams.

## Commands
```bash
uv sync                                         # install everything (Python 3.12, src layout; all dependency groups)
uv run pytest                                   # tests
uv run ruff check                               # lint (must stay clean; CI runs both)
uv run harcerz-zwiadowca [--limit N] [-v|-vv]    # daily run (-v: progress on stdout; -vv: + library logs, HTTP requests)
uv run harcerz-zwiadowca --review-accounts [--no-cleanup] [--no-discovery] [--max-candidates N] [--dry-run] [-v|-vv]
uv run python scripts/accounts.py ...           # accept/dismiss proposals, manage accounts (until the front-end does it)
uv run python scripts/try_feed.py <site> ...    # read websites with the real feed reader (no memory, model or Supabase)
uv run python scripts/try_research.py <url> ... # run PubMed/OpenAlex searches with the real research reader (same)
uv run harcerz-api                              # HTTP API for the DBS admin panel and downstream agents (PORT, default 8000)
scripts/check_api_image.sh                      # build the API Docker image (Railway) and smoke-test it without a database; CI runs it
scripts/check_api_db.sh                         # the API's SQL + the harcerz_api role on a throwaway Postgres in Docker; CI runs it
scripts/install_schedule.sh [--dry-run]         # systemd user timers; scripts/uninstall_schedule.sh removes them
```

## Architecture (src/harcerz_zwiadowca)
- `__init__.py` CLI. `config.py` all settings, read from `.env` (import it first).
- Daily run, `pipeline.py` (linear LangGraph): select_accounts -> read_accounts -> dedupe -> triage -> digest -> publish -> remember.
- Platforms: `platforms/` = registry (`get`, `names`, `for_link`, `account_url`) + one module per platform:
  `facebook.py` (hosts, account-URL rule, post links, search filter, `BrowserSpec`: post-marking JS, "See more",
  clutter, redirect unwrapping) and `web.py` (the catch-all: any other site; account = `https://<host>/`, or
  `host/@name` on medium/substack; `NOT_SITES` = never followed: national news portals, social networks, shorteners...)
  and `research.py` (a saved search: `pubmed.ncbi.nlm.nih.gov/?term=` or `openalex.org/works?filter=&search=`).
  Stdlib only (the API imports it via `accounts.py`). `Platform.reader` names a reader kind in `reader.READERS`;
  `search_targets` = what discovery's web search looks for (Facebook with `site:`, web without a filter);
  `discoverable=False` (research) = mentions are recorded as leads but discovery doesn't propose them.
- Reading: `reader.read_account` dispatches on the platform's reader kind. Kind "browser": `browser.py` (Playwright,
  persistent profile, per-post aria snapshots, stops at seen posts) -> `snapshot_filter.py` (strip clutter)
  -> `extract.py` (SMALL_MODEL -> `models.Post`). Kind "feed": `feeds.py` (RSS/Atom discovery, cached in the local
  `feeds` table; full text from the feed, else the article via trafilatura if robots.txt allows, else the summary;
  title + text capped at HARCERZ_WEB_MAX_CHARS; no model). No feed: `read_listing` (the page's links, numbered; other sites' too, e.g. press items, ->
  SMALL_MODEL `ListingPage`; one hop to the news section; cached in the local `listings` table; nothing found = blocked). Kind "research": `research.py`
  (PubMed esearch+efetch, OpenAlex /works with OPENALEX_API_KEY) -> `models.ResearchPost` (url = lowercase DOI URL,
  author = journal, which `filter_unseen` uses instead of the account name; text = title, meta line, abstract with
  conclusions/results first, capped at HARCERZ_RESEARCH_MAX_CHARS; no model).
- `dedupe.py` keys (normalized URL + text hash; link hygiene for any URL, incl. Facebook's parameters). `analyze.py` triage + digest (LARGE_MODEL).
- `publish.py` SupabasePublisher + local Outbox. `memory.py` local SQLite. `accounts.py` PostgresAccountStore
  (accounts, verdicts, proposal decisions; optional connection pool). `api_store.py` PostgresApiStore: the API's read queries.
- Account review, `review.py`: rule-based clean-up + `discovery.py` (mentions + Serper search per searchable platform,
  ranked per platform with its own budget; web candidates get a SMALL_MODEL `SiteProfile` first, and only the
  `ACCEPTED_SITE_KINDS` are triaged) -> proposals.
  The clean-up rules and per-account stats live in `stats.py` (no agent imports, shared with the upcoming API).
- `models.py` Pydantic schemas for all structured output.
- HTTP API (deployed on Railway, separate from the agent): `api.py` FastAPI app (bearer tokens per client, ro/rw)
  -> `api_store.py`; `api_schemas.py` is the /v1 contract. It must not import agent code.
- Storage: `data/` (gitignored) holds memory.db, browser-profile, outbox, debug. `sql/schema.sql` = Supabase tables.
  `sql/api_role.sql` = the API's least-privilege role `harcerz_api` (grants + RLS policies; it connects with HARCERZ_API_DB_URL).
  `config/focus.md` = the foundation's focus (Polish, edited by the user, fed to the models). `config/accounts.yaml` = seed list only.

## Invariants (don't break these without discussing)
- Supabase is the source of truth for accounts; the local copy is synced at the start of each run
  (without SUPABASE_DB_URL the local copy is used as it is: seed it once with scripts/import_accounts.py).
- Every finished run publishes a digest, also with 0 new posts or all accounts failed. A "no news" digest needs no
  model call and never touches an existing digest for that date; otherwise a later run extends the day's digest
  (one per date): its items are added (same URL skipped), its stories and ideas go first (same title skipped), headline,
  summary and stats become the latest run's; nothing is deleted, so item ids are stable and an outbox resend is a no-op.
- Posts are remembered only after publish (a crash loses nothing). A digest queued in the outbox counts as published;
  each run flushes the outbox first, oldest first. `published_on` is set only for posts that made it into the digest.
- Only posts with relevance >= HARCERZ_MIN_RELEVANCE (8) reach the digest; the digest avoids stories of the last 21 days.
- Models cite posts by number, never by URL. Excerpts stay in the post's original language. Prompts and triage
  reasons are in English; digest text is Polish.
- The agent never changes an account's status: it only writes proposals; a person (scripts/accounts.py, later the
  front-end) accepts or dismisses them. Reader verdicts on digest items are written by the front-end.
- One browser on the profile at a time (scheduled jobs share a flock on data/agent.lock).
- Headless runs send the browser's own user-agent with "HeadlessChrome" -> "Chrome" (`browser._user_agent`).

## Conventions
- Settings: add new ones to `config.py` as `HARCERZ_*` (paths relative to the project root via `_path`), and document
  them in `.env.example` and the README.
- LLM: `init_chat_model` + `with_structured_output` with a schema in `models.py`. SMALL_MODEL for extraction,
  LARGE_MODEL for judgment. Wrap non-LLM steps worth seeing (browser, publish) in `@traceable`.
- Dependencies are injected as plain callables (`Reader`, `Triager`, `Writer`, `Publisher`, `Search`, ...); keep new
  steps injectable so they can be faked in tests.
- When the API starts writing a new table or column, add the grant and policy to `sql/api_role.sql` (it revokes all,
  then grants exactly what it lists; idempotent) and tell the user to re-run it in Supabase. `scripts/check_api_db.sh` catches a missing one.
- Supabase schema changes go into `sql/schema.sql` and must stay idempotent (`if not exists`,
  `alter table ... add column if not exists`); the user re-runs it in Supabase. Mention it when a change needs that.
- The SQLite memory schema uses only `CREATE TABLE IF NOT EXISTS`: a new column on an existing table needs an
  explicit migration in `memory.py`, or existing data/memory.db files break.
- Dependencies of the API come from the `api` group via the root `Dockerfile` (only the API is containerised); CI builds it.
- If CLI flags or the entry point change, update `scripts/install_schedule.sh` (the systemd units call the CLI) and the README.
- Keep the README (incl. Mermaid diagrams) in sync when the pipeline or review flow changes.
- Dependencies: core (`[project] dependencies`) is only what config/accounts/stats need; agent-only packages go in the
  `agent` group, API packages in `api` (`uv add --group agent ...`). `default-groups` installs all locally. Modules the
  API uses (`config`, `accounts`, `stats`, `dedupe`) must not import agent packages (tests/test_stats.py checks it).
- Code, comments, docstrings and commit messages in English. Ruff: line length 140, rules E F I UP B.

## Testing
- Tests never touch a browser, an LLM, the network or real data: `run_daily()` / `run_review()` take fakes
  (tests/test_pipeline.py, tests/test_review.py with a FakeStore), analyze tests use a FakeModel (tests/test_analyze.py),
  memory tests use a tmp SQLite file, feed tests a FakeWeb `fetch` with fixture XML/HTML (tests/test_feeds.py),
  research tests a FakeApi with PubMed/OpenAlex fixtures (tests/test_research.py).
  tests/conftest.py blanks SUPABASE_DB_URL and SERPER_API_KEY and turns off tracing.
- New behaviour gets tests in the same style. Run `uv run pytest` and `uv run ruff check` before reporting done.
- SQL against the real Supabase is checked by scripts the user runs: scripts/try_publish.py (date 2000-01-01),
  scripts/try_accounts.py (test accounts), scripts/try_api.py (API store, as HARCERZ_API_DB_URL if set, then also the role's limits; `--seed-only` / `--cleanup`),
  scripts/try_api_http.py (a running API over HTTP, local or deployed);
  all clean up after themselves.

## Working with the user
- Never run the real agent yourself (browser/Facebook/LLM/Supabase writes): stop after tests pass and give the user
  the command to run.
- To let them test LLM steps safely, suggest a throwaway setup:
  `HARCERZ_MEMORY_DB=data/memory-test.db SUPABASE_DB_URL= HARCERZ_OUTBOX_DIR=data/outbox-test uv run harcerz-zwiadowca --limit 3 -v`
  (empty SUPABASE_DB_URL: the digest lands in the test outbox; seed accounts with
  `HARCERZ_MEMORY_DB=data/memory-test.db SUPABASE_DB_URL= uv run python scripts/import_accounts.py`).
- One step at a time, short answers, explain the approach before writing a lot of code.
- The installed systemd timers run the code checked out in this folder.

## Known issues / ideas
- Facebook sometimes shows the same post under a different pfbid link: the text hash catches it, at the cost of one
  extraction call. Fix only if it becomes frequent.
- `main()` always exits 0, so systemd never marks a failed run as failed.
- Facebook UI changes can break the browser step (extraction then reports a blocked/empty page).
- Other platforms: add a module in `platforms/` and register it (tests/test_platforms.py runs a contract test on
  every platform); a non-browser source also needs a reader kind in `reader.READERS`. Accounts are stored by the
  platform's account rule (`platforms.account_url`) in `normalize_url`'s form (a site's root keeps its `/`, or sync
  would change it). Roadmap (web, research, social): docs/plans/platforms-roadmap.md; steps 1 (adapters), 2 (web feeds)
  3 (research) and 4 (web discovery) are done: docs/plans/platform-adapters.md, web-feeds.md, research.md,
  web-discovery.md. Left: step 5 (X, Instagram, LinkedIn), only if needed.
