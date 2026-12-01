"""Research: saved searches on research APIs (PubMed, OpenAlex), read by research.py. One account = one search.

A person runs the search on the source's website and pastes the URL; only the query part is kept:
  https://pubmed.ncbi.nlm.nih.gov/?term=<term>           (PubMed: the UI's filters and sorting are dropped)
  https://openalex.org/works?filter=<f>&search=<s>       (OpenAlex, also api.openalex.org; a journal = an ISSN filter)
Links to single papers are not accounts.
"""

from urllib.parse import parse_qsl, urlencode, urlsplit

from ..dedupe import normalize_url
from .base import Platform

PUBMED_HOST = "pubmed.ncbi.nlm.nih.gov"
OPENALEX_HOSTS = ("openalex.org", "api.openalex.org")
OPENALEX_PARAMS = ("filter", "search")


def source_of(url: str | None) -> str | None:
    """'pubmed' or 'openalex' for a link on one of the research sources, else None."""
    host = (urlsplit(normalize_url(url) or "").hostname or "").lower()
    if host == PUBMED_HOST:
        return "pubmed"
    if host in OPENALEX_HOSTS:
        return "openalex"
    return None


def search_url(url: str | None, *, from_posts: bool = True) -> str | None:
    """The stored form of a saved search, or None if the link isn't one (e.g. a single paper).
    `from_posts` is part of the shared signature: a paper's link never gives its search."""
    norm = normalize_url(url)
    if not norm:
        return None
    parts = urlsplit(norm)
    params = dict(parse_qsl(parts.query))
    source = source_of(norm)
    if source == "pubmed" and parts.path == "/" and params.get("term", "").strip():
        return normalize_url(f"https://{PUBMED_HOST}/?{urlencode({'term': params['term'].strip()})}")
    if source == "openalex" and parts.path == "/works":
        kept = {k: params[k].strip() for k in OPENALEX_PARAMS if params.get(k, "").strip()}
        if kept:
            return normalize_url(f"https://openalex.org/works?{urlencode(kept)}")
    return None


RESEARCH = Platform(
    name="research",
    hosts=(PUBMED_HOST, "openalex.org"),  # api.openalex.org is a subdomain
    reader="research",
    example="https://pubmed.ncbi.nlm.nih.gov/?term=smartphone+adolescents",
    account_url=search_url,
    discoverable=False,  # new searches aren't proposed (yet)
)
