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

## Done (steps 1-10)
- Login script, smoke scripts (browser, LLM, DB)
- read_account(): per-post snapshots -> skip seen posts -> clean (snapshot_filter.py) -> extract with SMALL_MODEL
- Memory: accounts, seen_items (normalized URL + text hash), stories, runs; accounts imported from config/accounts.yaml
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

## Known issues
- Facebook sometimes shows the same post under a different pfbid permalink: the text-hash check catches it,
  but it costs an extraction call. Fix only if it becomes frequent.

## Next steps
11. Weekly discovery of new accounts (human approval)
12. Daily scheduling
13. README, architecture diagram, CI

## Working style
Go one step at a time, keep answers short, explain before writing large amounts of code.
Pipeline tests inject a fake reader, triager and writer into run_daily() (tests/test_pipeline.py);
analyze tests use a FakeModel (tests/test_analyze.py): no browser, LLM or tracing.
To let the user test the LLM steps without touching real memory, suggest a throwaway DB:
`HARCERZ_MEMORY_DB=data/memory-test.db` (+ scripts/import_accounts.py), and to keep test digests out of Supabase
`SUPABASE_DB_URL= HARCERZ_OUTBOX_DIR=data/outbox-test` (empty URL: every digest lands in the test outbox).
Never run the real agent (browser/Facebook/LLM) yourself: stop after tests pass and tell the user what to run.
