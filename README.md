# Harcerz Zwiadowca (harcerz-zwiadowca)

[![CI](https://github.com/dziecinstwobezsmartfona/harcerz-zwiadowca/actions/workflows/ci.yml/badge.svg)](https://github.com/dziecinstwobezsmartfona/harcerz-zwiadowca/actions/workflows/ci.yml)

A local AI agent for the Polish NGO **Dzieciństwo Bez Smartfona** ("Smartphone-Free Childhood").
Once a day it reads the accounts the foundation follows (Facebook pages, blogs and websites through their
RSS/Atom feeds, and saved searches for new scientific papers on PubMed and OpenAlex), keeps only posts it has not
seen before, scores how relevant they are to the foundation's mission, and writes a short daily digest
**in Polish**: the main stories, why they matter, and ideas for articles or posts. The digest is published to
Supabase, which serves as a backend Postgres database for the foundation's front-end. Readers' verdicts on the posts flow back and help the agent
decide which accounts are worth following, and it proposes new ones it finds.

The name means "scout pathfinder" (*harcerz* is a scout, *zwiadowca* the one who goes ahead to scout).

The repository holds two deployables: the **agent**, which runs on a local machine on a schedule, and **harcerz-api**,
a small FastAPI service in a Docker container on Railway that the foundation's website
([dbs-strona](https://github.com/dziecinstwobezsmartfona/dbs-strona)) uses to review digests and manage accounts.

**Built and maintained by [Maciej Piskorski](https://github.com/strixaestas)**, as a volunteer, in spare time. An overview
of the foundation's whole technology stack is on [my GitHub profile](https://github.com/strixaestas).

## How it works

### System overview

```mermaid
flowchart LR

    subgraph local["Local machine"]
        timer["systemd user timers"] --> agent
        agent["harcerz-zwiadowca<br/>LangGraph pipeline"]
        browser["Playwright + Chromium<br/>agent's own logged-in profile"]
        memory[("SQLite memory<br/>seen posts, stories, runs")]
        outbox[["outbox<br/>digests waiting to publish"]]
        agent --> browser
        agent <--> memory
        agent <--> outbox
    end

    browser --> fb["Facebook pages"]
    agent --> sites["Blogs and websites<br/>RSS/Atom feeds over HTTP"]
    agent --> papers["PubMed and OpenAlex<br/>saved searches for new papers"]
    agent --> llm["OpenAI via LangChain<br/>small model: extraction<br/>large model: judgment"]
    agent --> serper["Serper web search<br/>account discovery"]
    agent -. traces .-> langsmith["LangSmith"]
    agent --> supabase[("Supabase Postgres<br/>digests, items, accounts, proposals")]
    subgraph railway["Railway"]
        api["harcerz-api<br/>FastAPI, Docker<br/>least-privilege DB role"]
        frontend["dbs-strona<br/>foundation website + admin panel<br/>readers select / reject posts"]
    end
    api <--> supabase
    frontend -- "bearer token<br/>private network" --> api
```

### The daily run

`uv run harcerz-zwiadowca` runs a linear LangGraph graph ([pipeline.py](src/harcerz_zwiadowca/pipeline.py)):

```mermaid
flowchart LR
    A["select_accounts<br/>sync accounts from Supabase"] --> B["read_accounts<br/>Facebook: browser snapshot of unseen posts,<br/>small model extracts them<br/>websites: new feed entries; research: new papers<br/>(no model for either)"]
    B --> C["dedupe<br/>normalized URL + text hash"]
    C --> D["triage<br/>large model scores 0-10<br/>and assigns a category"]
    D --> E["digest<br/>large model writes the<br/>Polish digest from posts >= min_relevance"]
    E --> F["publish<br/>Supabase, or the outbox<br/>if it is unreachable"]
    F --> G["remember<br/>mark posts as seen,<br/>save stories and mentions"]
```

### The account review

`uv run harcerz-zwiadowca --review-accounts` (weekly, for example) suggests changes to the list of accounts.
It only writes proposals; a person accepts or dismisses them.

```mermaid
flowchart LR
    subgraph cleanup["Clean-up, rules only"]
        R1["account checks and readers' verdicts<br/>over the last 28 days"] --> R2["failing / inactive /<br/>no relevant posts / not selected"]
    end
    subgraph discovery["Discovery"]
        D1["accounts and sites mentioned or linked in relevant posts<br/>+ web search per platform, queries by the large model"] --> D2["rank per platform; websites: small model<br/>checks the kind of site; read, triage"]
    end
    R2 --> P[("'remove' proposals")]
    D2 --> Q[("'add' proposals<br/>for relevant candidates")]
```

## Design decisions

- **Minimizing number of tokens per post** - each post is snapshotted separately from the page's accessibility tree, scrolling stops
  once already-seen posts appear, interface clutter is stripped
  ([snapshot_filter.py](src/harcerz_zwiadowca/snapshot_filter.py)), and only unseen posts are processed by the LLM model.
- **No need to call LLM for a website** - a site is read through its RSS/Atom feed ([feeds.py](src/harcerz_zwiadowca/feeds.py)):
  the feed's full text when it has it, otherwise the article's main text (trafilatura, if allowed by robots.txt),
  capped at 1500 characters. A site without a feed is read from its listing page, LLM picks the article
  links (by number, so it can't invent any). Links shared in relevant posts are leads for discovering new sites. Before a site is proposed, the model checks what kind of site it is (blog, newsletter, organization, research, public institutions are ok, but general news, aggregators and shops are rejected)
- **Research through APIs** - an account is a saved search in PubMed or OpenAlex (a journal is an OpenAlex ISSN filter) ([research.py](src/harcerz_zwiadowca/research.py)). Each paper becomes one post keyed by its DOI, so the same paper found twice, or shared on Facebook, is processed only once
- **Each post is processed once** - keyed by its normalized URL and a hash of its text (Facebook sometimes shows the
  same post under different links)
- **Structured output** - (`with_structured_output` and Pydantic models). The digest model cites posts by
  number, not URL, so it cannot make up links
- **The digest avoids repeats** - it sees the stories of the last 21 days, and the result of a run without relevant posts is a "no news" digest without calling a model, so readers can see the agent ran
- **Human In The Loop** - the agent doesn't change an account's status, only proposes additions and removals
- **Fully traceable** - every run, model call and browser step shows up in LangSmith, and the digest links to its trace.

## Tech stack

Python 3.12, uv, LangChain + LangGraph, LangSmith, Playwright (local Chromium), SQLite, Supabase Postgres (psycopg),
Serper, systemd timers, pytest, ruff, GitHub Actions.

## Project layout

```
src/harcerz_zwiadowca/
  pipeline.py         daily run (LangGraph graph)
  platforms/          one module per platform (hosts, account URLs, post links, browser settings) + registry
  browser.py          Playwright: open an account, snapshot unseen posts (the site's settings come from platforms/)
  snapshot_filter.py  shrink snapshots before they reach a model
  extract.py          small model: snapshots -> structured posts
  reader.py           reads one account with its platform's reader (browser + extraction for Facebook)
  feeds.py            the feed reader for websites: RSS/Atom, article text, no model
  research.py         the research reader: saved PubMed / OpenAlex searches -> papers, no model
  dedupe.py           stable keys for posts
  analyze.py          large model: triage and the Polish digest
  publish.py          Supabase publisher + local outbox
  memory.py           local SQLite memory
  accounts.py         accounts, account checks and proposals in Supabase
  review.py           account review: clean-up + discovery
  stats.py            per-account stats and clean-up rules (no agent dependencies)
  discovery.py        candidate accounts from mentions and web search
  models.py           Pydantic schemas for structured output
  config.py           settings from .env
config/
  focus.md            the foundation's focus, in Polish (editable; read by the models)
  accounts.yaml       seed list of accounts
sql/schema.sql        Supabase tables (idempotent)
scripts/              login, account management, smoke and end-to-end checks, scheduling
tests/                pytest suite (no browser, LLM or network)
```

## Setup

1. Install [uv](https://docs.astral.sh/uv/) and Chromium, then `uv sync`.
2. `cp .env.example .env` and fill it in: `BROWSER_PATH`, the OpenAI key and models, LangSmith, `SUPABASE_DB_URL`
   (session pooler) and, optionally, `SERPER_API_KEY` (without it, discovery uses mentions only).
3. Run [sql/schema.sql](sql/schema.sql) in the Supabase SQL editor.
4. Log the agent's own Facebook account in once: `uv run python scripts/login.py` (the session stays in
   `data/browser-profile`).
5. Load the seed accounts: `uv run python scripts/import_accounts.py`.
6. Optional checks: `scripts/smoke_browser.py`, `scripts/smoke_llm.py`, `scripts/smoke_db.py`.

## Usage

```bash
uv run harcerz-zwiadowca                       # daily run
uv run harcerz-zwiadowca --limit 3             # read at most 3 accounts
uv run harcerz-zwiadowca -v                    # log progress to stdout (-vv: also HTTP requests and other library logs)
uv run harcerz-zwiadowca --review-accounts     # clean-up + discovery proposals
uv run harcerz-zwiadowca --review-accounts --no-discovery --dry-run

uv run python scripts/accounts.py proposals   # list open proposals
uv run python scripts/accounts.py accept <id> # or: dismiss <id>
uv run python scripts/accounts.py list --status active
uv run python scripts/accounts.py add https://example.org --name "Blog X"   # platform taken from the URL
uv run python scripts/try_feed.py https://example.org                       # read a site's feed, nothing saved
uv run python scripts/accounts.py add "https://pubmed.ncbi.nlm.nih.gov/?term=smartphone+adolescents" --name "PubMed: smartfony"
uv run python scripts/try_research.py "https://pubmed.ncbi.nlm.nih.gov/?term=smartphone+adolescents"   # nothing saved
```

Websites have three settings in `.env` (see [.env.example](.env.example)): `HARCERZ_WEB_MAX_ARTICLES` (10 new
articles per site per run), `HARCERZ_WEB_MAX_AGE_DAYS` (14: older feed entries are skipped) and
`HARCERZ_WEB_MAX_CHARS` (1500 characters of article text per post), plus `HARCERZ_WEB_LISTING_FALLBACK` (true: read
sites without a feed from their listing page) and `HARCERZ_DISCOVERY_MAX_WEB_CANDIDATES` (10 sites checked per review). Research searches have
`HARCERZ_RESEARCH_MAX_ITEMS` (20 papers per search per run), `HARCERZ_RESEARCH_MAX_AGE_DAYS` (30) and
`HARCERZ_RESEARCH_MAX_CHARS` (1500). OpenAlex searches need a free `OPENALEX_API_KEY`; `NCBI_API_KEY` is optional.

To try it without touching the real memory or Supabase, point it at a throwaway database and outbox:

```bash
HARCERZ_MEMORY_DB=data/memory-test.db SUPABASE_DB_URL= HARCERZ_OUTBOX_DIR=data/outbox-test uv run harcerz-zwiadowca --limit 3 -v
```

## Scheduling (Linux)

The digest and the account review can run by themselves as systemd user timers (no root needed).
Log in to Facebook first (`uv run python scripts/login.py`) and fill in `.env`, then:

```bash
scripts/install_schedule.sh            # asks how often and when; re-run to change the schedule
scripts/install_schedule.sh --dry-run  # only show the unit files it would write
scripts/uninstall_schedule.sh          # remove the schedule (data/ and .env stay)
```

Scheduled runs are headless, never overlap (shared lock) and catch up on a run missed while the computer was off.

```bash
systemctl --user list-timers 'harcerz-*'                  # next runs
systemctl --user start --no-block harcerz-digest.service  # run the digest now
journalctl --user -u harcerz-digest -f                    # follow the log
```

## Development

```bash
uv run pytest       # tests
uv run ruff check   # lint
```

The tests never reach a browser, a model or the network: the pipeline tests inject a fake reader, triager and
writer into `run_daily()`, the review tests use a fake account store, the analysis tests a fake model, and
[tests/conftest.py](tests/conftest.py) turns off tracing, Supabase and web search. CI runs the same two commands on
every push.

## Limitations

- Facebook, websites (RSS/Atom feed, or their listing page), and PubMed / OpenAlex searches so far (abstracts only; a preprint and
  its later published version count as two papers). A site whose listing page needs JavaScript (no links in the HTML) is reported as a failed check. A new
  platform is a module in `src/harcerz_zwiadowca/platforms/` plus, if it isn't read in the browser, a reader in
  `reader.py`. Research searches are not proposed by discovery.
- It reads Facebook's page through the accessibility tree, so a big change to Facebook's interface can break the
  browser step (the extraction step reports a blocked or empty page rather than inventing posts).
- Facebook sometimes shows the same post under a different link; the text hash catches it, at the cost of one
  extraction call.
