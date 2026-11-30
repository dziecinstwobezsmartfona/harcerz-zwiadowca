# harcerz-socjalny

Local AI agent for the NGO "Dzieciństwo Bez Smartfona": once a day it reads tracked social media
accounts (Facebook first), keeps only new posts, scores relevance, writes a daily digest (in Polish)
and publishes it to Supabase. Portfolio project: clean code, tests, full LangSmith tracing.

## Stack
- Python 3.12, uv, src layout (src/harcerz_socjalny), pytest
- Playwright with local Chromium and a persistent profile (data/browser-profile) holding the
  agent's own Facebook login. Open that profile only through Playwright, one browser at a time.
- LangChain (init_chat_model, with_structured_output). SMALL_MODEL for extraction, LARGE_MODEL for judgment.
- LangSmith tracing via env vars; browser steps wrapped in @traceable
- Local memory: SQLite (data/memory.db). Cloud output: Supabase Postgres (session pooler), tables in sql/schema.sql
- Settings in .env, read by config.py (HARCERZ_* variables)

## Done (steps 1-13)
- Login script, smoke scripts (browser, LLM, DB)
- read_account(): per-post snapshots -> skip seen posts -> clean (snapshot_filter.py) -> extract with SMALL_MODEL
- Memory (local SQLite): seen_items (normalized URL + text hash), stories, runs, mentions (accounts that relevant
  posts shared/mentioned), and a local copy of the accounts (synced from Supabase at the start of each run;
  without SUPABASE_DB_URL it is filled from config/accounts.yaml, which is only a seed list)
- pipeline.py: linear LangGraph daily run (`uv run harcerz-socjalny [--limit N]`):
  select_accounts -> read_accounts -> dedupe -> triage -> digest -> publish -> remember.
  Every finished run publishes a digest (also with 0 new posts or all accounts failed), so readers see it ran.
  Posts are remembered only after publish; published_on is set only for posts that made it into the digest.
- analyze.py: triage (LARGE_MODEL, 0-10 + category, reason in English) and digest (LARGE_MODEL, Polish, avoids
  stories from the last 21 days). Only posts >= HARCERZ_MIN_RELEVANCE (8) reach the digest; days without
  them publish a "no news" digest without a model call. Model cites posts by number, never by URL.
  Excerpts stay in the post's original language. Foundation focus: config/focus.md (Polish, editable)
- The digest dict matches sql/schema.sql: headline, summary, stories, ideas, and items with the
  digest_items columns (+ item_key, used only locally); publish adds stats and langsmith_trace_url.
- publish.py: SupabasePublisher (psycopg, SUPABASE_DB_URL, one transaction per digest). One digest per date:
  a later run replaces it, except a "no news" digest never replaces an existing one.
  On failure the digest goes to the outbox (HARCERZ_OUTBOX_DIR, data/outbox/<date>_run<id>.json); each run
  flushes the outbox first, oldest first, and queues today's digest behind anything still stuck.
  A queued digest counts as published (posts get published_on). scripts/try_publish.py checks the SQL on 2000-01-01.
- Step 11, accounts in Supabase (accounts.py: PostgresAccountStore; tables accounts, account_checks,
  account_proposals; digest_items.account_id/review_status/reviewed_at). Readers' verdicts (selected/rejected) are
  written by the front-end (via a future API layer). Each digest carries account_checks (one per account read);
  items link to accounts by (platform, normalized url). A replaced digest keeps items that already have a verdict.
- review.py: `uv run harcerz-socjalny --review-accounts [--no-cleanup] [--no-discovery] [--max-candidates N] [--dry-run]`,
  any schedule. Clean-up = rules (no model) over HARCERZ_REVIEW_WINDOW_DAYS: failing / inactive / no_relevant_posts /
  not_selected -> 'remove' proposals. Discovery (discovery.py) = snowball mentions + Serper web search
  (site:facebook.com, queries by LARGE_MODEL), ranked, top N read in the browser and triaged:
  relevant -> 'candidate' account + 'add' proposal, otherwise 'screened_out' (rechecked after 90 days).
  The agent never changes account status itself: scripts/accounts.py (and later the front-end) accepts/dismisses.
  scripts/try_accounts.py checks the store SQL on test accounts.
  New settings: SERPER_API_KEY (without it discovery uses snowball leads only), HARCERZ_REVIEW_WINDOW_DAYS (28),
  HARCERZ_REVIEW_MIN_CHECKS (7), HARCERZ_DISCOVERY_MAX_CANDIDATES (10). After pulling this step, re-run
  sql/schema.sql in Supabase (idempotent) and scripts/import_accounts.py to move accounts to Postgres.
- Step 12, scheduling (Linux): scripts/install_schedule.sh asks for digest frequency (daily / Mon-Fri / chosen days /
  weekly, never more than daily) and review frequency (weekly / monthly / daily / never) + times, then writes systemd
  user units harcerz-{digest,review}.{service,timer} (Persistent=true catches up missed runs; --dry-run prints them).
  Services set HARCERZ_HEADLESS=true and share a flock on data/agent.lock, so only one browser uses the profile.
  Headless works because browser.py sends the browser's own user-agent with "HeadlessChrome" -> "Chrome"
  (read once per run from a throwaway headless browser, so it follows Chromium updates). Logs: journalctl --user -u harcerz-digest.
  scripts/uninstall_schedule.sh removes the units (never data/ or .env).
- Step 13: README.md (English, Mermaid diagrams: system, daily run, account review), ruff (pyproject: line-length 140,
  rules E F I UP B), GitHub Actions .github/workflows/ci.yml (uv sync --locked, ruff check, pytest; no secrets).
  Keep `uv run ruff check` clean and the README diagrams in sync when the pipeline changes.

## Known issues
- Facebook sometimes shows the same post under a different pfbid permalink: the text-hash check catches it,
  but it costs an extraction call. Fix only if it becomes frequent.

## Next steps
All planned steps are done. Ideas: non-zero exit code when a run fails (so systemd shows it), more platforms.

## Working style
Go one step at a time, keep answers short, explain before writing large amounts of code.
Pipeline tests inject a fake reader, triager and writer into run_daily() (tests/test_pipeline.py), review tests a FakeStore (tests/test_review.py);
tests/conftest.py blanks SUPABASE_DB_URL and SERPER_API_KEY so no test reaches real services;
analyze tests use a FakeModel (tests/test_analyze.py): no browser, LLM or tracing.
To let the user test the LLM steps without touching real memory, suggest a throwaway DB:
`HARCERZ_MEMORY_DB=data/memory-test.db` (+ `SUPABASE_DB_URL= ... scripts/import_accounts.py`), and to keep test digests out of Supabase
`SUPABASE_DB_URL= HARCERZ_OUTBOX_DIR=data/outbox-test` (empty URL: every digest lands in the test outbox).
Never run the real agent (browser/Facebook/LLM) yourself: stop after tests pass and tell the user what to run.
