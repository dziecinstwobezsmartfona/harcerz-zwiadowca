# Roadmap: more sources than Facebook

Conclusions from the planning session of 2026-12-01. This is the basis for the follow-up work; each step gets its own
plan in `docs/plans/` before coding (step 1: [platform-adapters.md](platform-adapters.md)).

## Where the code stands

- **Already platform-neutral:** everything from dedupe onwards: triage, digest, publish, outbox, memory, the API
  and the Supabase schema. `platform` is a column on accounts, posts and digest items; `unique (platform, url)`;
  the API's `Platform` literal is built from `accounts.ACCOUNT_PLATFORMS`. **No schema change is needed** to add a platform.
- **Facebook-only, spread over about 6 files:**
  - `browser.py`: `MARK_POSTS_JS` (`role="article"` / `role="feed"`), the "See more" regex
  - `snapshot_filter.py`: post-link regexes, `SITE_HOSTS`, the clutter regex, `l.facebook.com` unwrapping
  - `dedupe.py`: `account_url_from_link`, `FACEBOOK_NOT_ACCOUNTS`, the Facebook query-parameter policy
  - `discovery.py`: `SITE_FILTER`, `FACEBOOK_TITLE_SUFFIXES`, the "Facebook pages" wording in `QUERY_PROMPT`
  - `memory.remember_mentions`: keeps only Facebook account links, and stores the *item's* platform, not the
    mentioned account's
  - `accounts.ACCOUNT_PLATFORMS`, `pipeline.SUPPORTED_PLATFORMS`: allowlists
- **Reading assumes a browser:** reading is always browser → aria snapshot → SMALL_MODEL extraction. Feeds and research APIs
  don't need that: they return title, date, link and text already structured.

## Key decision: the adapter boundary is the whole reader

A platform adapter = pure-data rules (hosts, account URLs, permalinks, search filter) + a **reader kind**.
A reader is `account → ReadResult(page: AccountPage, stats)`, the shape `pipeline.Reader` already injects. Two families:

- **Browser readers:** Facebook now; X, Instagram, LinkedIn later; also the fallback for websites without a feed.
- **Fetch readers:** feeds and APIs over `httpx`, usually without an LLM call (cheap, fast, stable). They cover
  Substack (just a website with a feed), the web adapter and research sources.

## Suggested order

| # | Step | Effort | Notes |
|---|---|---|---|
| 1 | Adapter refactor (no change in behaviour) | done 2026-12-01 | [platform-adapters.md](platform-adapters.md) |
| 2 | Web feeds + remember linked domains | done 2026-12-01 | [web-feeds.md](web-feeds.md); Substack comes for free |
| 3 | Research (PubMed + OpenAlex) | done 2026-12-01 | [research.md](research.md) |
| 4 | Web discovery + listing-page fallback | done 2026-12-01 | [web-discovery.md](web-discovery.md) |
| 5 | X; Instagram/LinkedIn only if needed | medium / hard | separate throwaway logins |

New agent dependencies go in the `agent` group (`feedparser`, `trafilatura`). The API must not import them.

## 2. Web adapter (one account = one blog or website)

Reading, cheapest method first:
1. **Feed:** autodiscovery via `<link rel="alternate" type="application/rss+xml|atom+xml">`, then common paths
   (`/feed`, `/feed/`, `/rss.xml`, `/atom.xml`, `/index.xml`). Remember the found feed URL; storing it is still open:
   local memory.db, or a new Supabase column (an idempotent `alter table`, re-run by the user).
2. **Sitemap:** a news sitemap or `lastmod` dates give new URLs without a model call.
3. **Listing-page fallback:** `httpx` (Playwright only for JS-heavy sites) → SMALL_MODEL extracts article links,
   titles and dates. This step belongs in step 4.

Then fetch each unseen article and extract the main text with `trafilatura`. "Stop at seen" = `memory.is_seen_url` per item.

Points decided or to decide:
- Triage sees the title plus the first ~1500 characters, not the whole article (token cost).
- Big news portals publish hundreds of mostly irrelevant articles a day: track a section or tag feed as the account
  (the URL is the feed), or leave portals to search.
- Account identity = domain; domain + path for blogs on shared hosts (Medium, Blogspot, ...).
- `account_key` lowercases the whole URL (fine for Facebook). Check whether web paths need to be case-sensitive.
- Paywalled Substack posts: the feed gives only a teaser. Accept that.
- Respect robots.txt and send a plain user-agent. The ban risk is much lower than on social media.

## 4. Web discovery

- **Snowball:** `Post.external_link` is already extracted from every Facebook post, but `remember_mentions` stores only
  `mentioned_accounts`/`shared_from`. Also remembering the **domains** linked from relevant posts gives leads from day one
  (do this in step 2 so that data builds up early).
- **Search:** Serper without a `site:` filter, excluding social media hosts. The query prompt needs a "websites/blogs"
  variant.
- **New check:** is this domain a blog, organization or news site, or a shop, aggregator or SEO spam? LLM on the homepage
  plus a few articles. Then read and triage like current candidates (`discovery.check_candidate`).

## 3. Research (scientific journals)

- **No scraping of journal websites.** Use APIs:
  - PubMed E-utilities: keyword queries with date filters; best for medicine and psychology
  - OpenAlex: free, topics and abstracts; good for discovery
  - Crossref: new articles per ISSN; faster than PubMed indexing
  - preprint servers (medRxiv, PsyArXiv, arXiv): fastest, but not peer-reviewed
- **An account is usually a saved search**, e.g. `smartphone AND adolescents AND (mental health OR sleep)`, encoded as a
  URL (`pubmed.ncbi.nlm.nih.gov/?term=...`), so it fits `unique (platform, url)`. Following specific journals by ISSN
  can work alongside it. Relevant studies are spread across dozens of journals, which is why the search is the main
  unit.
- **No extraction model:** title, authors, journal, DOI and abstract come back structured.
- **Dedupe by DOI**, normalized to `https://doi.org/<doi>`. A preprint and its published version have different DOIs;
  link them via OpenAlex/Crossref relations, or at least flag the follow-up.
- **Triage:** study type (RCT, longitudinal, cross-sectional), sample size, preprint vs peer-reviewed. This means a
  research line in the triage prompt, and the digest marks preprints. The `research` category exists. English abstracts
  stay English (the "original language" invariant).
- **Speed:** a daily run is enough. The delay comes from the sources (preprints: hours; Crossref: days; PubMed: up to weeks).
- **Discovery:** propose new queries or journals, e.g. the journals OpenAlex shows publishing most on the focus topics.
  The `stats.py` clean-up rules should work as they are.

## 5. Social platforms

| Platform | Effort | Main issues |
|---|---|---|
| X | medium-hard | Login needed. `article[data-testid="tweet"]` fits the browser approach. Filter pinned posts, reposts and replies. Aggressive bot detection. The API is paid. |
| Instagram | hard | Login only. A grid of images: each post must be opened to read its caption. The meaning is often in the image (vision step?). |
| LinkedIn | hard | The strictest anti-scraping. Permalinks are in `data-urn` or behind "copy link", not in `href`s. |

Cross-cutting:
- Use **separate throwaway accounts** for each risky platform, so a ban never takes down the Facebook login (all
  platforms share one browser profile).
- Runs go one at a time under the flock, so more accounts means longer runs.
- Each platform needs its own `site:` filter and its own link → account rules for discovery.
