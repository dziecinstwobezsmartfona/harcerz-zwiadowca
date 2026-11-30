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

## Done (steps 1-8)
- Login script, smoke scripts (browser, LLM, DB)
- read_account(): per-post snapshots -> skip seen posts -> clean (snapshot_filter.py) -> extract with SMALL_MODEL
- Memory: accounts, seen_items (normalized URL + text hash), stories, runs; accounts imported from config/accounts.yaml
- pipeline.py: LangGraph daily run (`uv run harcerz-socjalny [--limit N]`); triage/digest/publish are stubs
  (publish writes data/digests/<date>_run<id>.json) to be replaced in steps 9-10

## Next steps
9. Relevance triage + digest writing (LARGE_MODEL, structured output, avoid repeating recent stories)
10. Publish to Supabase with a local fallback queue
11. Weekly discovery of new accounts (human approval)
12. Daily scheduling
13. README, architecture diagram, CI

## Working style
Go one step at a time, keep answers short, explain before writing large amounts of code.
Pipeline tests inject a fake reader into run_daily() (tests/test_pipeline.py): no browser, LLM or tracing.
Never run the real agent (browser/Facebook/LLM) yourself: stop after tests pass and tell the user what to run.
