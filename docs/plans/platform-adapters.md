# Plan: platform adapters (roadmap step 1)

Gather everything Facebook-specific behind one platform registry, so that a new source is one adapter module plus tests.
**There is no change in behaviour:** same reads, same keys, same digests. Context and later steps:
[platforms-roadmap.md](platforms-roadmap.md).

Out of scope: new platforms, schema/SQL changes, new dependencies, new settings, prompt changes.

## 1. Constraints that shape the design

| Constraint | Consequence |
|---|---|
| `accounts.py` (used by the API) needs the list of platforms. The API must not import agent packages (`tests/test_stats.py` checks it). | The registry and the platform rules are **stdlib only**. Readers (Playwright, LLM) are looked up in `reader.py`, never from `platforms/`. |
| `dedupe.normalize_url` is applied to *every* link (item keys, external links). Facebook links turn up everywhere, e.g. in articles. | The Facebook query-parameter policy and the host aliases **stay in `dedupe.py`**: they are link hygiene, not reading. `dedupe` does not import `platforms` (this avoids an import cycle). Platform modules import `dedupe`. |
| `pipeline.Reader` is injected as `reader(url, memory=..., platform=...)`, and the tests fake it. | `reader.read_account` keeps its signature and dispatches by platform. Pipeline, review and their tests don't change. |
| `memory.remember_mentions` stores the item's platform for a mentioned account. | It becomes "find the platform that owns this link". The result is the same for Facebook, and it's correct once a Facebook post mentions an X account or a website. |

## 2. Module layout

```
src/harcerz_socjalny/
  platforms/__init__.py  NEW  Platform + BrowserSpec dataclasses; registry: get(name), names(), for_link(url)
  platforms/facebook.py  NEW  FACEBOOK = Platform(...): moved from dedupe, snapshot_filter, browser, discovery
  dedupe.py              ~    loses account_url_from_link + FACEBOOK_NOT_ACCOUNTS + FACEBOOK_USERNAME
  snapshot_filter.py     ~    generic outline flattening; takes a Platform for links, noise and redirects
  browser.py             ~    generic engine (profile, UA, scroll, aria snapshots, debug); takes platform.browser
  reader.py              ~    READERS = {"browser": read_browser_account}; read_account dispatches on platform.reader
  discovery.py           ~    search_accounts / clean_title use platform.search_filter / account_url / title_suffixes
  memory.py              ~    remember_mentions uses platforms.for_link()
  accounts.py            ~    ACCOUNT_PLATFORMS = platforms.names()
  pipeline.py            ~    SUPPORTED_PLATFORMS = platforms.names()
```

## 3. The interface (draft)

```python
@dataclass(frozen=True)
class BrowserSpec:                      # how the browser engine finds and cleans posts on this site
    mark_posts_js: str                  # marks top-level post blocks, returns [{idx, hrefs}]
    see_more: re.Pattern                # "See more" buttons to click inside a post
    noise_text: re.Pattern              # interface text lines to drop from a snapshot
    unwrap_redirect: Callable[[str], str] = lambda url: url   # l.facebook.com/l.php?u=... -> real link

@dataclass(frozen=True)
class Platform:
    name: str                           # "facebook": the value stored in accounts.platform
    hosts: tuple[str, ...]              # ("facebook.com", "fb.com", "fb.watch"): what for_link() matches
    reader: str                         # reader kind, a key of reader.READERS ("browser"; later "feed", "pubmed")
    account_url: Callable[..., str | None]   # link -> normalized account URL or None (from_posts kw, as today)
    post_link: re.Pattern | None = None      # a post's own permalink
    search_filter: str | None = None         # "site:facebook.com"; None = not discoverable by web search
    title_suffixes: tuple[str, ...] = ()     # " | Facebook", ... stripped from search result titles
    browser: BrowserSpec | None = None       # required when reader == "browser"

def get(name: str) -> Platform              # ValueError for an unknown platform
def names() -> tuple[str, ...]              # ("facebook",)
def for_link(url: str | None) -> Platform | None   # by host, after dedupe.normalize_url
```

`is_post_link` / `find_permalink` become small functions over `platform.post_link` (kept in `snapshot_filter.py`).

## 4. Steps (each ends green: `uv run pytest` + `uv run ruff check`)

1. **Registry + Facebook rules.** Create `platforms/` and move `account_url_from_link`, `FACEBOOK_NOT_ACCOUNTS`,
   `FACEBOOK_USERNAME`, `POST_LINK`, `SITE_HOSTS`, `SITE_FILTER` and `FACEBOOK_TITLE_SUFFIXES` into `facebook.py`.
   Update the callers (`snapshot_filter`, `discovery`, `memory`), plus `ACCOUNT_PLATFORMS` and `SUPPORTED_PLATFORMS`.
   Move the `account_url_from_link` tests from `test_dedupe.py` to `tests/test_platforms.py`.
2. **Browser spec.** Move `MARK_POSTS_JS`, `SEE_MORE`, `NOISE_TEXT` and `_unwrap_redirect` into `facebook.py`.
   `browser.snapshot_account` and `snapshot_filter.clean_post_snapshot` take the platform (by name, as today, resolved via
   `platforms.get`). This keeps the existing `platform: str = "facebook"` parameters, so the call sites stay the same.
3. **Reader dispatch.** Rename the body of `read_account` to `read_browser_account`. `read_account` looks up
   `READERS[platforms.get(platform).reader]`. An unknown platform or reader kind raises a clear error, which the pipeline
   already counts as an account error.
4. **Discovery.** `search_accounts(queries, search, platform="facebook")` uses `platform.search_filter`,
   `platform.account_url` and `platform.title_suffixes`. `clean_title(title, platform)` loses its hard-coded Facebook
   suffixes. `review.py` still searches Facebook only, now through an explicit list:
   `[p for p in names() if get(p).search_filter]`.
5. **Docs.** Update CLAUDE.md (architecture: `platforms/`; "Known issues / ideas → Other platforms" now says
   "add a module in `platforms/` + a reader kind"), and add a line to the README architecture section. No diagram
   change: the pipeline steps stay the same.

## 5. Tests

- Existing tests pass with at most import changes (`test_dedupe`, `test_snapshot_filter`, `test_discovery`).
  `test_pipeline` and `test_review` don't change: that confirms the refactor is behaviour-neutral.
- New `tests/test_platforms.py`:
  - registry: `names()`, `get()` of an unknown platform raises, `for_link()` for facebook.com / m.facebook.com /
    fb.watch / an external site (→ None)
  - **contract test over every registered platform**: has hosts; `reader` is a key of `reader.READERS`; `browser` is set
    when the reader kind is "browser"; `account_url` returns normalized URLs and is idempotent on its own output.
    A new platform gets these checks for free.
  - `read_account` dispatch with a fake reader registered under a test kind (monkeypatched `READERS`).
  - `remember_mentions` records the mentioned account's platform (from `for_link`).
- `tests/test_stats.py`: the import check also covers `harcerz_socjalny.platforms` (it must load no agent packages).

## 6. Done when

- `uv run pytest` and `uv run ruff check` are clean.
- `grep -rn -i facebook src/harcerz_socjalny` hits only:
  - `platforms/facebook.py`
  - the link hygiene in `dedupe.py`
  - prompts (`extract.py`, `discovery.QUERY_PROMPT`, `models.DigestIdea.format`), whose wording changes in later steps
  - comments that explain Facebook behaviour
- The user runs the throwaway setup and sees the same behaviour as before:
  `HARCERZ_MEMORY_DB=data/memory-test.db SUPABASE_DB_URL= HARCERZ_OUTBOX_DIR=data/outbox-test uv run harcerz-socjalny --limit 3`

## 7. Decisions (2026-12-01)

1. **Accounts are stored by the platform's account rule** (the one deliberate behaviour change of step 1, done in
   sub-step 1). `PostgresAccountStore.add_account` and `Memory.add_account` use `platforms.account_url(platform, url)`:
   `facebook.com/X/posts/123` → `facebook.com/X`, and a link that isn't an account (a group, a hashtag) raises
   ValueError (API: 422). `Memory.sync_accounts` keeps `normalize_url`: it mirrors Supabase, so the local URL always
   equals the Supabase URL that publish looks up. Websites will need their own rule in step 2 (domain vs domain + path).
2. **The extraction prompt stays as it is.** Add a per-platform hint (`BrowserSpec.extract_hints`) only when X arrives.

## 8. Progress

- [x] Sub-step 1: registry + Facebook rules (+ decision 1). `platforms/base.py` holds `Platform`, so that
  `platforms/__init__.py` can import the adapters without a cycle.
- [x] Sub-step 2: browser spec. The moved JS and patterns were checked to be identical to the originals.
- [x] Sub-step 3: reader dispatch. Only `read_account` is `@traceable`, so the trace shape is unchanged (plus a
  `reader` metadata key).
- [x] Sub-step 4: discovery. `review.searchable_platforms()` lists the platforms with a search filter.
- [x] Sub-step 5: docs (CLAUDE.md, README).

Step 1 is done, pending the user's throwaway run (§6). Next: roadmap step 2 (web feeds); write its plan first.
