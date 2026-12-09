# Plan: web feeds (roadmap step 2)

Follow blogs and websites through their RSS/Atom feeds: one account = one site. No browser and no LLM in reading.
Substack comes for free (every publication has `/feed`). Also start remembering the **sites** linked from relevant
posts, so the leads for web discovery (step 4) build up early. Context: [platforms-roadmap.md](platforms-roadmap.md).

Out of scope (step 4): web search for sites, the "is this a real blog?" check, sitemaps, and the listing-page fallback
for sites without a feed.

## 1. What the code tells us

| Finding | Consequence |
|---|---|
| The pipeline calls `reader(url, memory=..., platform=...)`, which dispatches on `Platform.reader` (step 1). | A new reader kind `"feed"` in `reader.READERS`. Pipeline, review and publish don't change. |
| `analyze.format_items` already cuts each item to `MAX_ITEM_CHARS = 1500` for triage. | The reader keeps 1500 chars per article (decision 2), the same as triage sees. |
| `models.Post` has no title. It's also the LLM extraction schema. | Put the title as the first line of `text` (`"{title}\n\n{body}"`). No schema change, and the content hash still works. |
| `normalize_url` already drops `utm_*` and other tracking parameters on non-Facebook links. | Article URLs work as item keys as they are. |
| `platforms.for_link` matches by host. A website can be any host. | Web is a **catch-all** platform: `for_link` tries the platforms with hosts first, then web. |
| `Memory` uses only `CREATE TABLE IF NOT EXISTS`. | A new local table `feeds` (feed URL cache) needs no migration. |
| `accounts.ACCOUNT_PLATFORMS` and the API's `Platform` literal come from `platforms.names()`. | Once web is registered, the API accepts `"web"` accounts. This is a /v1 contract change: the API needs a redeploy and the front-end should know. No SQL change. |
| `Post.external_link` is extracted from every Facebook post, but `remember_mentions` ignores it. | Remember it as a web mention (the linked site), skipping hosts that aren't sites to follow. |
| `discovery.rank_candidates` / `check_candidate` work on any platform, through the dispatch. | Web mentions would become candidates right away. Keep web out of discovery until step 4, which brings the site-type check (see §6). |

## 2. Module layout

```
src/harcerz_socjalny/
  platforms/base.py    ~    Platform gets catch_all: bool = False, discoverable: bool = True
  platforms/web.py     NEW  WEB = Platform(name="web", hosts=(), catch_all=True, reader="feed", discoverable=False, ...)
                            site_url(): link -> site URL; NOT_SITES: hosts that aren't sites to follow
  platforms/__init__   ~    registers WEB; for_link(): specific platforms first, then the catch-all
  feeds.py             NEW  read_feed_account(): discover feed -> parse -> skip seen -> article text -> Posts
                            (an injectable HTTP fetcher, so the tests run offline)
  reader.py            ~    READERS["feed"] = read_feed_account
  memory.py            ~    feeds table (account_url -> feed_url); remember_mentions also takes external_link
  review.py            ~    discovery ranks only mentions of discoverable platforms
  config.py            ~    HARCERZ_WEB_* settings
```

New `agent` dependencies: `feedparser` (RSS/Atom/RDF, dates, tolerant of broken XML) and `trafilatura` (main-text
extraction from article HTML). `httpx` is already there. The API must not import `feeds.py`; it imports only
`platforms/`, which stays stdlib only.

## 3. Account identity (the platform's account rule)

`WEB.account_url(link)` gives the **site**: `https://<host>`, after `normalize_url`, so without `www.` and with a
lowercase host.

- **Shared hosts**, where one host holds many authors: keep the first path segment when it starts with `@`, e.g.
  `medium.com/@name` and `substack.com/@name`. Subdomain blogs (`x.substack.com`, `x.blogspot.com`,
  `x.wordpress.com`) are already distinct hosts.
- **Returns None for:**
  - non-http links
  - hosts owned by another platform (`facebook.com` stays Facebook)
  - `NOT_SITES`: link shorteners, video, search, other social networks not supported yet, Wikipedia, petition and
    fundraising sites, app stores. It's a short list; extend it as noise shows up.
- **`from_posts=False`** (the snapshot-filter meaning, "is this link the account itself?"): only a root URL counts.
- **Decision 1 applies:** `add_account("web", "https://example.org/blog/post-1")` stores `https://example.org`.

`account_key` lowercases the whole URL. That's right for hosts and `@names`, so no change is needed.

## 4. The feed reader (`feeds.py`)

```
read_feed_account(url, memory, platform, model=None, *, fetch=None) -> ReadResult
  1. feed URL:  memory.feed_url(url) if cached, else discover(url)
       discover: GET the site -> <link rel="alternate" type="application/(rss|atom)+xml"> (relative hrefs resolved)
                 -> else try /feed, /feed/, /rss, /rss.xml, /atom.xml, /index.xml (first that parses as a feed)
  2. parse with feedparser; entries newest first; keep those
       - with a link, not seen (memory.is_seen_url),
       - published within HARCERZ_WEB_MAX_AGE_DAYS (entries without a date are kept),
       - at most HARCERZ_WEB_MAX_ARTICLES per run
  3. text per entry: full content from the feed when it's long enough (Substack, many WordPress feeds);
     else fetch the article and run trafilatura; fall back to the feed summary (paywalls, extraction failures).
     Text = title + body, capped at HARCERZ_WEB_MAX_CHARS.
  4. Post(url=entry link, posted_at=ISO date, text=...). external_link and mentions are empty: the article
     *is* the content (links inside articles are a step 4 idea).
```

- **No feed found** → `AccountPage(blocked=True, blocked_reason="no RSS/Atom feed found")`. The pipeline counts that
  as a failed check, so the clean-up rule ("failing") eventually proposes removing the account, unless step 4 adds the
  listing fallback. A parsed feed with no new entries is a normal "ok, 0 posts".
- **Cached feed fails** (HTTP error or no longer parses): drop the cache entry, run discovery once more in the same
  read, and store the new feed URL only after a successful read.
- **HTTP:**
  - a timeout (20 s)
  - redirects followed
  - a plain user-agent naming the bot (`harcerz-socjalny`), with no personal data
  - articles disallowed by `robots.txt` are not fetched; the feed summary is used instead
  - at most `HARCERZ_WEB_MAX_ARTICLES` article requests per site per run
- **Tracing:** `read_account` is already `@traceable`. Discovery and article fetches get `@traceable(run_type="tool")`
  with short outputs. Stats:

  | Stat | Meaning |
  |---|---|
  | `feed_url` | the feed that was read |
  | `feed_discovered` | true if it was discovered this run, false if cached |
  | `entries_in_feed` | entries in the feed |
  | `posts_skipped_seen` | entries already in memory |
  | `posts_skipped_old` | entries older than the age limit |
  | `articles_fetched` | article pages downloaded |
  | `text_from` | where each text came from: `{feed, article, summary}` counts |
  | `posts_extracted` | posts returned |
  | `model_called` | always false |
  | `blocked` | true if no feed was found |

- **Candidate checks** (`memory=None`) discover every time and cache nothing.

## 5. Settings (`config.py`, `.env.example`, README)

| Setting | Default | Meaning |
|---|---|---|
| `HARCERZ_WEB_MAX_ARTICLES` | 10 | new articles per site per run, newest first |
| `HARCERZ_WEB_MAX_AGE_DAYS` | 14 | older feed entries are skipped (stops a new site from dumping its archive) |
| `HARCERZ_WEB_MAX_CHARS` | 1500 | article text kept per post (= what triage sees) |

## 6. Linked sites as leads (memory + review)

- `remember_mentions` also takes each relevant item's `external_link`. `for_link` → web, then `WEB.account_url` →
  the site; it's stored with `platform="web"`. Same table, no migration. The item's own account is skipped as now.
- `review.gather_candidates` passes only mentions of platforms with `discoverable=True` to `rank_candidates`, so
  web leads accumulate but aren't checked or proposed until step 4.
- Facebook keeps `discoverable=True`, so nothing changes for it.

## 7. Steps (each ends green: `uv run pytest` + `uv run ruff check`)

1. **Web rules, not registered yet:**
   - `platforms/web.py` with `site_url`/`account_url` and `NOT_SITES`
   - `Platform.catch_all` / `discoverable`
   - `for_link` ordering
   - tests for the rule and for the catch-all ordering
2. **Feed reader:**
   - `uv add --group agent feedparser trafilatura`
   - `feeds.py` with an injectable `fetch`
   - offline tests with fixture XML/HTML strings: RSS 2.0 with `content:encoded`, Atom, relative `<link rel>`,
     the common-path fallback, no feed, seen, old and undated entries, robots disallow, paywall → summary, text cap
   - a check that `feeds.py` isn't imported by API modules (the `test_stats` import check already covers
     `accounts` + `platforms`)
3. **Register web:**
   - `READERS["feed"]`
   - the `feeds` table and `Memory.feed_url` / `remember_feed` / `forget_feed`
   - the contract test passes for web (catch-all: no hosts, so it needs a sample link instead of `hosts[0]`)
4. **Linked sites:**
   - `remember_mentions` takes `external_link`
   - discovery filters by `discoverable`
   - tests
5. **Settings and docs:**
   - `config.py`, `.env.example`
   - README: platforms, limitations, settings
   - CLAUDE.md: architecture line for `feeds.py`, known issues
   - the roadmap progress
   - a manual check script `scripts/try_feed.py <url>`: reads one site with the real reader and prints the posts and
     stats, with no memory, LLM or Supabase. The user runs it.

## 8. Done when

- Tests and ruff are clean. The existing Facebook tests don't change.
- The user runs `uv run python scripts/try_feed.py <site>` on 3–4 real sites (a Substack, a WordPress blog, an NGO
  site, one without a feed) and sees sensible posts and a clear "no feed" result.
- A throwaway daily run with one Facebook and two web accounts reads all three (seed them with
  `scripts/accounts.py add` against the test DB, or add them to the seed list).
- The user redeploys the API (Railway) so it accepts `"web"` accounts, and tells the front-end about the new platform
  value.

## 9. Decisions (2026-12-01)

1. **No per-account feed override in this step.** Accounts are stored as the site; if section or tag feeds are needed
   later, add a nullable Supabase `accounts.feed_url` that a person sets and that overrides discovery.
2. **Defaults:** `MAX_ARTICLES=10`, `MAX_AGE_DAYS=14`, and **`MAX_CHARS=1500`** (not 6000).
3. **National news portals are excluded** (onet, wp, interia, gazeta, ...: clickbait). They are in `NOT_SITES`, so
   they're neither leads nor web accounts (`add_account` rejects them).

## 10. Progress

- [x] Sub-steps 1–5 done (2026-12-01).
- **Deviation from §3:** a site's account URL keeps the root slash (`https://example.org/`). That's `normalize_url`'s
  form, and `Memory.sync_accounts` re-normalizes Supabase URLs, so a slashless form would make the local URL differ
  from Supabase's and publish would lose the account link.
- **`ReadResult` moved to `models.py`** (still re-exported by `reader.py`), so `feeds.py` can return it without an
  import cycle.
- **trafilatura** warns at import about an optional SOCKS dependency; `feeds.py` silences only that warning.
- **`scripts/accounts.py add`** now takes the platform from the URL (`--platform` to override).
- **`POST /v1/accounts`**: `platform` is optional and taken from the URL the same way, so the front-end can keep
  sending only a URL. The front-end still sees `"web"` in the `platform` field of accounts, items and proposals.
- Pending the user's checks (§8): `scripts/try_feed.py` on real sites, a throwaway run with web accounts, and the API
  redeploy plus a note to the front-end.
