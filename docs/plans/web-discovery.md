# Plan: web discovery + listing-page fallback (roadmap step 4)

Two things that make websites full citizens:
- **A. Discovery** proposes new sites, the way it proposes Facebook pages: leads from links in relevant posts (recorded
  since step 2), plus web search, a site check, then read + triage.
- **B. A listing-page fallback** reads sites that have no RSS/Atom feed (today they count as failed checks).

Context: [platforms-roadmap.md](platforms-roadmap.md), [web-feeds.md](web-feeds.md).

## 1. What the code and data tell us

| Finding | Consequence |
|---|---|
| The local memory on the agent machine has **0 web leads** so far (9 Facebook mentions). The scheduled run hasn't run the step 2 code yet. | At first, discovery finds sites mostly through **search**; the snowball fills in over the following weeks. Tests use fixtures, not real leads. |
| `review.searchable_platforms()` = platforms with a `search_filter`. `QUERY_PROMPT` asks only for "Facebook pages". | Discovery gets a per-platform description of what to look for (`Platform.search_targets`). A platform is searchable when it has one. Web has no `site:` filter; hits go through `WEB.account_url`, which drops social networks, portals and other `NOT_SITES`. |
| `rank_candidates(..., limit)` has one budget (`HARCERZ_DISCOVERY_MAX_CANDIDATES`, 10) meant for browser visits. | Web checks are cheap (no browser), so each platform gets its own budget: `HARCERZ_DISCOVERY_MAX_WEB_CANDIDATES` (10). Facebook keeps its 10. |
| `check_candidate` reads with the platform's reader (`memory=None`) and triages, so it already works for web. | Web candidates only need the extra site check (§3). |
| Triage would screen out shops and spam (no relevant posts), but a big general news site can have one relevant article in 14 days. | The site check rejects general news outlets, aggregators and shops, which the user doesn't want (cf. the national portals decision). |
| `feeds.read_feed_account` returns a blocked page when there's no feed. `model` is passed to every reader but unused there. | The fallback lives in `feeds.py`: no feed → listing page → SMALL_MODEL picks the article links. The reader's `model` argument finally gets used. |
| `Memory` uses only `CREATE TABLE IF NOT EXISTS`. | A new table `listings` (account_url → listing page URL) caches the page the model found. No migration needed. |

## 2. A. Discovery for websites

1. **Leads:** web mentions (`platform="web"`, linked sites from relevant posts). The ranking is unchanged:
   selected mentions ×3, mentions ×2, search hits ×1.
2. **Search:**
   - `write_search_queries(..., platform)` puts `Platform.search_targets` into the prompt:
     - Facebook: "Facebook pages of organizations, researchers, experts, journalists, schools, parent initiatives
       and public institutions"
     - web: "blogs, newsletters (e.g. Substack), and websites of organizations, research centres, experts,
       specialised media and public institutions that publish regularly on these topics; not general news portals"
   - Known accounts of that platform are listed, so the queries look for new ones.
   - Serper with `site:` for Facebook (as now) and without a filter for web. Hits → `WEB.account_url` → a site
     (`NOT_SITES` drops social networks, portals, shorteners, ...).
   - 6 queries per platform per review (12 Serper calls instead of 6).
3. **Web becomes `discoverable`.** `rank_candidates` runs per platform with that platform's budget.
4. **Check** (§3), then proposals as now (`candidate` with an 'add' proposal, or `screened_out`). The front-end
   already shows proposals; web ones carry the site profile in their evidence.

## 3. The site check (web candidates only)

One SMALL_MODEL call per web candidate, before triage, so rejected sites cost no triage:

```
input:  the homepage's <title> and meta description, the feed's title/description if any,
        and the titles of the most recent articles (from the reader)
output: SiteProfile(kind, language, topics: str, regular: bool, reason: str)
        kind ∈ blog | newsletter | organisation | research | public_institution | specialised_media |
               general_news | aggregator | shop | other
```

- **Accepted kinds:** blog, newsletter, organisation, research, public_institution, specialised_media. The rest is
  `screened_out` with the profile as the reason.
- **Accepted sites** are then triaged as now: `candidate` if at least one recent post scores ≥ `min_relevance`.
- The profile goes into `discovery.check.site`, so the person deciding sees what kind of site it is.

## 4. B. The listing-page fallback (`feeds.py`)

```
read_feed_account: feed (cached or discovered) ─ found ──> as now
                                               └ none ──> listing page:
  1. page = the cached listing page, else the site's homepage
  2. links = the page's internal links with their text (stdlib HTMLParser; nav/footer/short texts dropped,
     deduplicated, at most ~150, compact "text | url" lines)
  3. SMALL_MODEL → ListingPage(articles: [{url, title, date?}], news_page_url?)
       - articles: links that are articles/news/posts (not categories, tags, pages like "O nas")
       - news_page_url: when the homepage has few articles but links to a news/blog section ("Aktualności",
         "Blog", "News"): follow it once and ask again
  4. unseen articles (newest first when dated, max HARCERZ_WEB_MAX_ARTICLES) → fetch + trafilatura (as for
     feed teasers), which also gives the article's date and title from the page's metadata;
     dated articles older than HARCERZ_WEB_MAX_AGE_DAYS are skipped
  5. cache the listing page that produced articles (listings table)
```

- **Model output is checked:** URLs must be among the links given to the model, so it can't invent links. This is the
  listing-page version of "models cite posts by number": the links are numbered and the model returns numbers.
- **Nothing found** (a JS-only page, no article links) → blocked: "no feed, and no articles found on the listing page".
  The site then counts as failing as before.
- **Stats:** `method` (feed / listing), `listing_url`, `links_seen`, `model_called` (true for listing). The other
  stats are as now.
- **`scripts/try_feed.py`** also tries the fallback, so for a site without a feed it calls the small model (it says so).
- **Out of scope:** sitemaps (no titles, unreliable `lastmod`; the model approach covers the same sites), and pages
  that need JavaScript (Playwright would be possible later).

## 5. Settings

| Setting | Default | Meaning |
|---|---|---|
| `HARCERZ_DISCOVERY_MAX_WEB_CANDIDATES` | 10 | web candidates checked per review (no browser: cheap) |
| `HARCERZ_WEB_LISTING_FALLBACK` | true | read sites without a feed through their listing page (one small-model call per site per run) |

## 6. Steps (each ends green: `uv run pytest` + `uv run ruff check`)

1. **Discovery per platform:**
   - `Platform.search_targets` (Facebook and web texts)
   - `searchable_platforms` uses it
   - `write_search_queries(platform)` and `search_accounts` without a filter
   - `rank_candidates` per platform with budgets
   - web `discoverable=True`
   - tests (FakeModel queries, fake search hits incl. `NOT_SITES`, per-platform budgets)
2. **Site check:**
   - `SiteProfile` in `models.py`
   - `discovery.check_site()`, called by `check_candidate` for web, with the homepage title/description (fetched
     through the reader's fetch)
   - tests with a FakeModel: rejected kinds are screened out without triage; accepted ones are triaged
3. **Listing fallback:**
   - link extraction
   - `ListingPage` schema with numbered links
   - one hop to `news_page_url`
   - the `listings` table in memory
   - article dates via trafilatura metadata
   - tests with FakeWeb + FakeModel: no feed → articles; invented numbers ignored; follow the news page;
     nothing found → blocked; cache
4. **Docs and settings:**
   - `config.py`, `.env.example`, README (the review diagram gets websites; limitations), CLAUDE.md
   - roadmap progress
   - `try_feed.py` output for the fallback

## 7. Done when

- Tests and ruff are clean, with no change for Facebook, feeds that work, or research.
- `uv run harcerz-socjalny --review-accounts --dry-run -v` shows web search queries, web candidates with their site
  profiles and verdicts, and Facebook as before. It writes nothing; the user runs it, since it uses Serper and the
  models.
- `uv run python scripts/try_feed.py <an NGO site without a feed>` lists its recent articles via the listing page.

## 8. Decisions (2026-12-01)

1. **Site check with the small model** (`SiteProfile`).
2. **Accepted kinds:** blog, newsletter, organisation, research, public institution, specialised media. Rejected:
   general news, aggregator, shop, other.
3. **Fallback:** a listing page with the small model; no sitemaps.
4. **Budget:** 10 web candidates per review, separate from Facebook's 10.

## 9. Progress

- [x] Sub-steps 1–4 done (2026-12-01).
- **Query writer:** `QueryWriter` now takes the platform (`(names, titles, platform)`). Review stats show queries as
  `"<platform>: <query>"`, and candidates carry `platform` and, for web, `site` (the kind).
- **Names:** web search hits get no name (a result's title is an article's). The site check's `name` fills it in.
- **Listing reads:** article order is the model's (newest first, as listing pages are), not re-sorted by dates.
- **trafilatura** runs without its extensive date search, which guessed `2026-01-01` from "Raport 2026". The
  headline it repeats as the text's first line is dropped.
- **Press pages (found testing thetagmovement.org/news):** a site's "news" can be a list of press items on *other*
  sites. `page_links` keeps links to other sites when they point below a home page and the host isn't in web's
  `NOT_SITES`. `format_links` shows them with their full address, and the prompt allows them as articles. The parts
  of a link's text are joined with spaces, and link texts go up to 200 chars.
- Pending the user's checks (§7): `--review-accounts --dry-run -v` and `try_feed.py` on a site without a feed.
