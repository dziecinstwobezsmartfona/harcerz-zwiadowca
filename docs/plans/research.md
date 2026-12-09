# Plan: research (roadmap step 3)

Follow new scientific papers on the foundation's topics as soon as they appear, through free research APIs instead of
scraping journal websites. One account = one **saved search** (a query, or a journal), not a journal website.
Context: [platforms-roadmap.md](platforms-roadmap.md).

Out of scope: discovery of new queries or journals (proposed later, like web discovery in step 4), linking a preprint
to its published version, and full texts (abstracts only).

## 1. What the code tells us

| Finding | Consequence |
|---|---|
| Reader dispatch (step 1) and the feed reader (step 2) already fit a "no browser, no model" source. | A new platform `research` with reader kind `"research"`. Pipeline, review, publish and the API don't change. |
| `platforms.for_link` gives every unknown host to `web`. A PubMed link shared on Facebook would become a web lead `pubmed.ncbi.nlm.nih.gov`. | The research platform owns the PubMed and OpenAlex hosts. An article link isn't a saved search, so `account_url` gives None and it's dropped as a lead. Also add `doi.org`, `ncbi.nlm.nih.gov`, `researchgate.net`, `academia.edu`, `semanticscholar.org` to web's `NOT_SITES`. |
| `analyze.format_items` cuts every item to 1500 chars for triage. Abstracts are ~1500–2500 chars, and the results and conclusions come **last**. | Research items need more room: see §5 and decision 1. |
| `Memory.filter_unseen` sets each item's `author` to the account name. | For a paper, the useful "author" in the digest and front-end is the journal (or "medRxiv (preprint)"), not the query name. A research post carries its own author (§4). |
| `Post` is also the LLM extraction schema. | Don't add fields to it. A `ResearchPost(Post)` subclass with `author` is used only by the research reader. |
| Item keys are normalized URLs. DOIs are case-insensitive, but `normalize_url` keeps path case. | The reader writes `https://doi.org/<doi in lowercase>`. The same paper found by PubMed, OpenAlex, or shared on Facebook as a DOI link gets the same key. |
| Triage and digest prompts are written for social media posts. | One added paragraph each (§6): judge papers by design and strength, and mark preprints. |

## 2. Sources (v1)

| Source | Use | Access |
|---|---|---|
| **PubMed** (NCBI E-utilities) | medicine, psychology, paediatrics; peer-reviewed; structured abstracts and publication types (RCT, systematic review, meta-analysis) | No key: 3 requests/s. Optional `NCBI_API_KEY`: 10/s. |
| **OpenAlex** | everything else: education, social science, preprints (medRxiv, PsyArXiv, ...), and **following a journal by ISSN** (so Crossref isn't needed) | **A free API key is required since Feb 2026** (`OPENALEX_API_KEY`; openalex.org/settings/api). It covers about $1 of usage a day; a daily run uses a few list queries per account. Without a key, OpenAlex accounts fail with a clear error. |

Both are free, return JSON or XML, and need no new dependencies (`httpx` plus stdlib `xml.etree` / `json`).

## 3. Accounts: saved searches as URLs

A person runs the search on the source's own website and pastes the URL. That fits `unique (platform, url)`, the
API's "take the platform from the URL", and `scripts/accounts.py add`.

| Pasted URL | Stored as (the account rule) |
|---|---|
| `https://pubmed.ncbi.nlm.nih.gov/?term=smartphone+adolescents+sleep&filter=...&sort=date` | `https://pubmed.ncbi.nlm.nih.gov/?term=<term>`: only `term`, because the UI filters and sorting aren't part of the query (filters can be written into the term with PubMed syntax, e.g. `AND randomized controlled trial[pt]`) |
| `https://openalex.org/works?search=...&filter=...` or `https://api.openalex.org/works?...` | `https://openalex.org/works?filter=<f>&search=<s>`: only `search` and `filter` |
| a journal: `https://openalex.org/works?filter=primary_location.source.issn:1234-5678` | as is (a filter-only query) |

- A link to a single paper (`pubmed.ncbi.nlm.nih.gov/12345678/`, `openalex.org/W123`) isn't an account, so it gives None.
- `name` is what people see in the account list ("PubMed: smartfony i sen"). Recommended, not required.

## 4. The research reader (`research.py`)

```
read_research_account(url, memory, platform, model=None, *, fetch=None, now=None) -> ReadResult
  source by host:
    PubMed:   esearch (term, datetype=edat, mindate = today - HARCERZ_RESEARCH_MAX_AGE_DAYS, sort=pub_date,
              retmax=HARCERZ_RESEARCH_MAX_ITEMS, retmode=json) -> PMIDs
              -> efetch (all PMIDs in one XML call) -> title, abstract sections, journal, date, authors,
              publication types, DOI
    OpenAlex: /works?search=..&filter=..,from_publication_date:<today - max age>&sort=publication_date:desc
              &per_page=HARCERZ_RESEARCH_MAX_ITEMS&select=... -> title, abstract_inverted_index (rebuilt),
              source, type, publication_date, authorships, doi
  per paper: skip if seen (memory.is_seen_url of its key); key/url = https://doi.org/<doi>, else the source's page
  -> ResearchPost(url, posted_at=date, author="<journal>" or "<server> (preprint)", text=...)
```

`text` is laid out for triage, with the strongest information first:

```
<title>

<journal or server> · <date> · <type: RCT / systematic review / preprint (not peer-reviewed) / ...> · <first 3 authors> et al.

<abstract: CONCLUSIONS, RESULTS, METHODS, then the rest, when the abstract has labelled sections>
```

- Capped at `HARCERZ_RESEARCH_MAX_CHARS`.
- **No results** = ok, 0 posts.
- **HTTP or API errors** raise, so the pipeline counts an account error. A missing OpenAlex key raises a clear error
  before any request.
- **Politeness:** the user-agent names the bot. PubMed requests carry `tool=harcerz-socjalny` and, if set,
  `api_key`. There's no contact email: NCBI only recommends one, and OpenAlex ignores it now.
- **Stats:**

  | Stat | Meaning |
  |---|---|
  | `source` | pubmed or openalex |
  | `results` | papers the query returned |
  | `posts_skipped_seen` | papers already in memory |
  | `posts_extracted` | posts returned |
  | `with_abstract` | papers that had an abstract |
  | `preprints` | papers that are preprints |
  | `model_called` | always false |

## 5. The longer research text in triage and digest

`format_items` gets a per-item limit from the platform: `Platform.triage_chars`, 1500 by default and
`HARCERZ_RESEARCH_MAX_CHARS` for research. `analyze` may import `platforms`, which is stdlib only. The digest already
allows 3000 chars per item. The excerpt published to the front-end stays the first 300 chars (title and the meta
line).

## 6. Prompt changes (English, as all prompts)

- **Triage:** "Items from research sources are scientific papers. Judge them on what they add: study design (a
  systematic review or meta-analysis > an RCT > longitudinal > cross-sectional; an opinion piece or protocol scores
  low), sample size and population (children and adolescents), and whether the result is new. A preprint is not peer
  reviewed: it can still score high, but never above an equivalent peer-reviewed paper."
- **Digest:** "When a story is based on a paper, name the journal, and say 'preprint (bez recenzji)' when it is one."

## 7. Settings (`config.py`, `.env.example`, README)

| Setting | Default | Meaning |
|---|---|---|
| `HARCERZ_RESEARCH_MAX_ITEMS` | 20 | papers per saved search per run, newest first |
| `HARCERZ_RESEARCH_MAX_AGE_DAYS` | 30 | how far back a search looks (PubMed indexing lags; seen papers are skipped anyway) |
| `HARCERZ_RESEARCH_MAX_CHARS` | 3000 | research text kept per paper, and what triage sees of it |
| `NCBI_API_KEY` | (empty) | optional, raises PubMed's rate limit |
| `OPENALEX_API_KEY` | (empty) | required for OpenAlex accounts |

## 8. Steps (each ends green: `uv run pytest` + `uv run ruff check`)

1. **Platform:**
   - `platforms/research.py`: hosts, the account rule for both sources, reader `"research"`, `discoverable=False`,
     `triage_chars`
   - `Platform.triage_chars`
   - the web `NOT_SITES` additions
   - tests, including for_link (a PubMed article link → research, but not an account)
2. **PubMed reader:**
   - `research.py` with an injectable fetch (move `FakeWeb` from tests/test_feeds.py to tests/conftest.py)
   - `ResearchPost`, and `filter_unseen` using a post's own author
   - fixture JSON/XML: a structured abstract, no abstract, no DOI, a seen paper, the cap
3. **OpenAlex reader:** inverted-index abstracts, preprints, the ISSN filter, the missing-key error, fixtures.
4. **Triage and digest:** the per-platform triage limit and the two prompt paragraphs, with tests (FakeModel) that
   research items reach the model whole and that the paragraphs are present.
5. **Register and document:**
   - `READERS["research"]`, settings, `.env.example`
   - README: platforms, design notes, limitations
   - CLAUDE.md
   - `scripts/try_research.py <query URL> ...` (reads with the real reader; no memory, model or Supabase)
   - roadmap progress

## 9. Done when

- Tests and ruff are clean, with no change in Facebook or web behaviour.
- The user runs `scripts/try_research.py` on a PubMed search and an OpenAlex search (and a journal ISSN filter), and
  sees sensible papers, journals and dates.
- A throwaway daily run with one research account triages and digests papers, with preprints marked.
- The user redeploys the API, and the front-end knows `"research"` (the author is the journal; the URL is the DOI).

## 10. Decisions (2026-12-01)

1. **Triage keeps 1500 chars for every item.** There's no per-platform limit (§5 dropped). The conclusions-first
   layout puts the strongest information in those 1500 chars. `HARCERZ_RESEARCH_MAX_CHARS` defaults to 1500.
2. **PubMed and OpenAlex together.** The user creates the free OpenAlex key.
3. **The item author is the journal** (or "<server> (preprint)").
4. **Defaults:** 20 papers per search per run, 30 days back.
5. **Starting searches:** a PubMed query and an OpenAlex search on the focus topics, plus OpenAlex ISSN filters for
   JAMA Pediatrics, Lancet Child & Adolescent Health, Pediatrics and Computers in Human Behavior. They go into the test
   database first (§9).

## 11. Progress

- [x] Sub-steps 1–5 done (2026-12-01). Following decision 1, §5 (a per-platform triage limit) was dropped:
  `HARCERZ_RESEARCH_MAX_CHARS=1500`.
- **Author override:** `Memory.filter_unseen` uses a post's own `author` when it has one (`ResearchPost`). Facebook
  and web posts have none, so nothing changes for them.
- **Web leads:** `doi.org`, `ncbi.nlm.nih.gov`, `researchgate.net`, `academia.edu`, `semanticscholar.org` and
  `scholar.archive.org` were added to web's `NOT_SITES`.
- **PubMed throttle:** the real fetch keeps PubMed to 3 requests/s (10/s with `NCBI_API_KEY`).
- **`POST /v1/accounts`** recognises PubMed/OpenAlex search URLs as `research` (tested).
- Pending the user's checks (§9): `scripts/try_research.py` on real searches (the OpenAlex key is needed), a
  throwaway run, the API redeploy, and telling the front-end about `"research"`.

## 12. Starting searches (measured 2026-12-01, last 30 days)

The broad searches gave ~1300 papers a month (PubMed 336, OpenAlex 778, the 4 journals 208). These three give ~70:

| Name | URL | /30 days |
|---|---|---|
| PubMed: smartfony i dzieci (silne badania) | `https://pubmed.ncbi.nlm.nih.gov/?term=(smartphone*[ti] OR "social media"[ti] OR "screen time"[ti] OR "screen use"[ti] OR "mobile phone*"[ti] OR "digital media"[ti]) AND (child*[tiab] OR adolescen*[tiab] OR teen*[tiab] OR youth[tiab]) AND (systematic review[pt] OR meta-analysis[pt] OR randomized controlled trial[pt] OR longitudinal[tiab] OR cohort[tiab] OR "natural experiment"[tiab]) NOT (editorial[pt] OR comment[pt] OR letter[pt] OR "case reports"[pt] OR protocol[ti])` | 29 |
| OpenAlex: preprinty | `https://openalex.org/works?filter=title.search:smartphone\|"social media"\|"screen time"\|"screen use",title_and_abstract.search:child\|children\|adolescent\|adolescents\|youth\|teenager,type:preprint,title.search:!protocol` | 31 |
| Czasopisma: JAMA Ped., Lancet CAH, Pediatrics, CHB | `https://openalex.org/works?filter=primary_location.source.issn:2168-6203\|2352-4642\|0031-4005\|0747-5632,title.search:smartphone\|smartphones\|phone\|phones\|"social media"\|"screen time"\|"screen use"\|screens\|"digital media"\|tiktok\|instagram,type:article\|review` | 9 |

Lessons:
- `humans[mh]` hides new papers (MeSH indexing lags weeks).
- In OpenAlex, `title.search` is much more precise than `title_and_abstract.search` for the topic.
- Requiring a child term in the journal search cut relevant policy papers.
- `!` negates a filter value (`title.search:!protocol`).
- A broader PubMed alternative (outcome terms instead of designs) gives 68 a month.
