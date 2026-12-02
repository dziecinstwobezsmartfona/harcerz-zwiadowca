"""Research reader (reader kind "research"): new papers for a saved search on PubMed or OpenAlex. No browser, no model.

PubMed:   esearch (papers added in the last HARCERZ_RESEARCH_MAX_AGE_DAYS, newest first) -> efetch (one XML call)
OpenAlex: /works with the search's own search/filter + from_publication_date, newest first (needs OPENALEX_API_KEY)

Each paper becomes a ResearchPost: url = https://doi.org/<doi> (lowercase, so the same paper from any source or a
shared link is one item), author = the journal (or "<server> (preprint)"), text laid out for triage:

    <title>

    <journal> · <date> · <type> · <first authors>

    <abstract; labelled sections in the order conclusions, results, methods, the rest>

capped at HARCERZ_RESEARCH_MAX_CHARS. HTTP and API errors raise (the pipeline counts an account error).
"""

import re
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx
from langsmith import traceable

from . import config
from .memory import Memory
from .models import AccountPage, ReadResult, ResearchPost
from .platforms.research import source_of

Fetch = Callable[[str], httpx.Response]

TOOL = "harcerz-zwiadowca"
USER_AGENT = f"Mozilla/5.0 (compatible; {TOOL}/1.0)"
TIMEOUT = 30
EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
OPENALEX_API = "https://api.openalex.org/works"
OPENALEX_FIELDS = "id,doi,display_name,publication_date,type,primary_location,authorships,abstract_inverted_index"
MAX_AUTHORS = 3

# PubMed publication types worth showing, strongest first (the rest, like "Journal Article", say nothing)
PUBMED_TYPES = {
    "Meta-Analysis": "meta-analysis",
    "Systematic Review": "systematic review",
    "Randomized Controlled Trial": "RCT",
    "Clinical Trial": "clinical trial",
    "Observational Study": "observational study",
    "Review": "review",
    "Preprint": "preprint (not peer-reviewed)",
    "Editorial": "editorial",
    "Comment": "comment",
    "Letter": "letter",
}
SECTION_ORDER = ("CONCLUSIONS", "RESULTS", "METHODS")  # labelled abstract sections first; the rest keep their order

# ---------------------------------------------------------------- HTTP

_ncbi_lock = threading.Lock()
_ncbi_last = 0.0


def http_fetch(url: str) -> httpx.Response:
    """GET with the bot's user-agent. NCBI asks for at most 3 requests/s without a key (10 with one)."""
    global _ncbi_last
    if url.startswith(EUTILS):
        with _ncbi_lock:
            gap = (0.11 if config.NCBI_API_KEY else 0.34) - (time.monotonic() - _ncbi_last)
            if gap > 0:
                time.sleep(gap)
            _ncbi_last = time.monotonic()
    return httpx.get(url, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT, follow_redirects=True)


def _get(fetch: Fetch, url: str) -> httpx.Response:
    response = fetch(url)
    response.raise_for_status()
    return response


# ---------------------------------------------------------------- shared helpers


def doi_url(doi: str | None) -> str | None:
    doi = (doi or "").strip()
    doi = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:)", "", doi, flags=re.IGNORECASE)
    return f"https://doi.org/{doi.lower()}" if doi.startswith("10.") else None


def clean(text: str | None) -> str:
    """Drop inline markup (<i>, <sup>, ...) and squeeze whitespace."""
    return " ".join(re.sub(r"<[^>]+>", "", text or "").split())


def authors_line(names: list[str]) -> str:
    names = [n for n in names if n]
    return ", ".join(names[:MAX_AUTHORS]) + (" et al." if len(names) > MAX_AUTHORS else "")


def layout(title: str, meta: list[str], abstract: str, max_chars: int) -> str:
    parts = [p for p in (title, " · ".join(m for m in meta if m), abstract) if p]
    text = "\n\n".join(parts)
    return text if len(text) <= max_chars else text[:max_chars].rstrip() + " [...]"


def order_sections(sections: list[tuple[str | None, str]]) -> str:
    """'LABEL: text' paragraphs, with conclusions, results and methods first (unlabelled abstracts as they are)."""
    def rank(item: tuple[int, tuple[str | None, str]]) -> tuple[int, int]:
        i, (label, _) = item
        key = (label or "").upper()
        for n, wanted in enumerate(SECTION_ORDER):
            if key.startswith(wanted[:-1]):  # CONCLUSION(S), RESULT(S), METHOD(S)
                return n, i
        return len(SECTION_ORDER), i

    ordered = [s for _, s in sorted(enumerate(sections), key=rank)]
    return "\n".join(f"{label.capitalize()}: {text}" if label else text for label, text in ordered if text)


# ---------------------------------------------------------------- PubMed


def _pubmed_date(article: ET.Element) -> str | None:
    """The electronic publication date, else the date PubMed added it, else the issue's date (YYYY-MM-DD)."""
    for path in (".//Article/ArticleDate", ".//PubmedData/History/PubMedPubDate[@PubStatus='entrez']",
                 ".//Article/Journal/JournalIssue/PubDate"):
        node = article.find(path)
        if node is None or node.findtext("Year") is None:
            continue
        month = node.findtext("Month") or "1"
        try:
            month = int(month)
        except ValueError:
            month = datetime.strptime(month[:3], "%b").month  # 'Nov'
        try:
            return date(int(node.findtext("Year")), month, int(node.findtext("Day") or 1)).isoformat()
        except ValueError:
            continue
    return None


def parse_pubmed(xml: bytes, max_chars: int) -> list[ResearchPost]:
    posts = []
    for article in ET.fromstring(xml).iter("PubmedArticle"):
        pmid = article.findtext(".//MedlineCitation/PMID")
        title_node = article.find(".//Article/ArticleTitle")
        title = clean("".join(title_node.itertext())) if title_node is not None else ""
        sections = [(node.get("Label"), clean("".join(node.itertext()))) for node in article.findall(".//Abstract/AbstractText")]
        journal = clean(article.findtext(".//Article/Journal/Title"))
        types = {t.text for t in article.findall(".//PublicationTypeList/PublicationType")}
        kinds = [label for name, label in PUBMED_TYPES.items() if name in types][:2]
        names = []
        for a in article.findall(".//AuthorList/Author"):
            names.append(a.findtext("CollectiveName") or " ".join(x for x in (a.findtext("ForeName"), a.findtext("LastName")) if x))
        doi = next((i.text for i in article.findall(".//PubmedData/ArticleIdList/ArticleId") if i.get("IdType") == "doi"), None)
        posted_at = _pubmed_date(article)
        preprint = "Preprint" in types
        posts.append(ResearchPost(
            url=doi_url(doi) or f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            posted_at=posted_at,
            author=f"{journal} (preprint)" if preprint and journal else journal or None,
            text=layout(title, [journal, posted_at or "", ", ".join(kinds), authors_line(names)],
                        order_sections(sections), max_chars),
        ))
    return posts


def search_pubmed(term: str, fetch: Fetch, today: date) -> list[ResearchPost]:
    common = {"db": "pubmed", "tool": TOOL, **({"api_key": config.NCBI_API_KEY} if config.NCBI_API_KEY else {})}
    since = today - timedelta(days=config.HARCERZ_RESEARCH_MAX_AGE_DAYS)
    query = {**common, "term": term, "retmode": "json", "retmax": config.HARCERZ_RESEARCH_MAX_ITEMS, "sort": "pub_date",
             "datetype": "edat", "mindate": since.strftime("%Y/%m/%d"), "maxdate": today.strftime("%Y/%m/%d")}
    ids = _get(fetch, f"{EUTILS}/esearch.fcgi?{urlencode(query)}").json()["esearchresult"].get("idlist", [])
    if not ids:
        return []
    xml = _get(fetch, f"{EUTILS}/efetch.fcgi?{urlencode({**common, 'id': ','.join(ids), 'retmode': 'xml'})}").content
    return parse_pubmed(xml, config.HARCERZ_RESEARCH_MAX_CHARS)


# ---------------------------------------------------------------- OpenAlex


def inverted_abstract(index: dict[str, list[int]] | None) -> str:
    """OpenAlex stores abstracts as {word: [positions]}."""
    if not index:
        return ""
    words = sorted((pos, word) for word, positions in index.items() for pos in positions)
    return " ".join(word for _, word in words)


def parse_openalex_work(work: dict[str, Any], max_chars: int) -> ResearchPost:
    location = work.get("primary_location") or {}
    source = location.get("source") or {}
    venue = clean(source.get("display_name"))
    preprint = work.get("type") == "preprint" or source.get("type") == "repository"
    names = [(a.get("author") or {}).get("display_name") for a in work.get("authorships") or []]
    kind = "preprint (not peer-reviewed)" if preprint else (work.get("type") or "").replace("-", " ")
    posted_at = work.get("publication_date")
    return ResearchPost(
        url=doi_url(work.get("doi")) or work.get("id"),
        posted_at=posted_at,
        author=(f"{venue} (preprint)" if preprint else venue) or None,
        text=layout(clean(work.get("display_name")), [venue, posted_at or "", kind, authors_line(names)],
                    clean(inverted_abstract(work.get("abstract_inverted_index"))), max_chars),
    )


def search_openalex(search_url: str, fetch: Fetch, today: date) -> list[ResearchPost]:
    if not config.OPENALEX_API_KEY:
        raise RuntimeError("OPENALEX_API_KEY is not set (a free key: openalex.org/settings/api)")
    params = dict(parse_qsl(urlsplit(search_url).query))
    since = (today - timedelta(days=config.HARCERZ_RESEARCH_MAX_AGE_DAYS)).isoformat()
    if "from_publication_date" not in params.get("filter", ""):
        params["filter"] = ",".join(f for f in (params.get("filter"), f"from_publication_date:{since}") if f)
    query = {**params, "sort": "publication_date:desc", "per_page": config.HARCERZ_RESEARCH_MAX_ITEMS,
             "select": OPENALEX_FIELDS, "api_key": config.OPENALEX_API_KEY}
    results = _get(fetch, f"{OPENALEX_API}?{urlencode(query)}").json().get("results") or []
    return [parse_openalex_work(w, config.HARCERZ_RESEARCH_MAX_CHARS) for w in results]


# ---------------------------------------------------------------- the reader


@traceable(run_type="tool", name="search_research", process_outputs=lambda posts: {"papers": len(posts)})
def search(url: str, fetch: Fetch, today: date) -> list[ResearchPost]:
    source = source_of(url)
    if source == "pubmed":
        return search_pubmed(dict(parse_qsl(urlsplit(url).query))["term"], fetch, today)
    if source == "openalex":
        return search_openalex(url, fetch, today)
    raise ValueError(f"not a research search URL: {url!r}")


def read_research_account(
    url: str,
    memory: Memory | None,
    platform: str,
    model=None,
    *,
    fetch: Fetch | None = None,
    now: datetime | None = None,
) -> ReadResult:
    """New papers for the saved search at `url`. `model` is unused (the reader signature is shared)."""
    papers = search(url, fetch or http_fetch, (now or datetime.now(UTC)).date())
    fresh = [p for p in papers if not (memory and memory.is_seen_url(p.url))]
    stats = {
        "source": source_of(url),
        "results": len(papers),
        "posts_skipped_seen": len(papers) - len(fresh),
        "posts_extracted": len(fresh),
        "with_abstract": sum(p.text.count("\n\n") >= 2 for p in fresh),  # title, meta line, abstract
        "preprints": sum("(preprint)" in (p.author or "") for p in fresh),
        "model_called": False,
        "blocked": False,
    }
    return ReadResult(page=AccountPage(posts=fresh), stats=stats)
