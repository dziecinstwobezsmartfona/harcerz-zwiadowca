import json
from datetime import UTC, datetime
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest

from harcerz_zwiadowca import config, research
from harcerz_zwiadowca.memory import Memory
from harcerz_zwiadowca.models import ResearchPost

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
PUBMED = "https://pubmed.ncbi.nlm.nih.gov/?term=smartphone+adolescents"
OPENALEX = "https://openalex.org/works?search=smartphone+sleep"


class FakeApi:
    """fetch() routed by path; remembers each request's query parameters."""

    def __init__(self, routes: dict):
        self.routes = routes
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, url: str) -> httpx.Response:
        parts = urlsplit(url)
        self.calls.append((parts.path, dict(parse_qsl(parts.query))))
        status, body = self.routes.get(parts.path, (404, "not found"))
        return httpx.Response(status, content=body if isinstance(body, bytes) else body.encode(),
                              request=httpx.Request("GET", url))


def esearch(*ids: str) -> str:
    return json.dumps({"esearchresult": {"count": str(len(ids)), "idlist": list(ids)}})


EFETCH = b"""<?xml version="1.0"?>
<PubmedArticleSet>
<PubmedArticle>
  <MedlineCitation><PMID>41000001</PMID>
    <Article>
      <Journal><Title>JAMA pediatrics</Title><JournalIssue><PubDate><Year>2026</Year><Month>Dec</Month></PubDate></JournalIssue></Journal>
      <ArticleTitle>Smartphone Bans in Schools and <i>Adolescent</i> Sleep</ArticleTitle>
      <Abstract>
        <AbstractText Label="IMPORTANCE">Phones may disrupt sleep.</AbstractText>
        <AbstractText Label="METHODS">Cluster RCT in 40 schools, n = 5210.</AbstractText>
        <AbstractText Label="RESULTS">Sleep rose by 21 minutes.</AbstractText>
        <AbstractText Label="CONCLUSIONS AND RELEVANCE">School bans improved sleep.</AbstractText>
      </Abstract>
      <AuthorList><Author><LastName>Nowak</LastName><ForeName>Anna</ForeName></Author>
        <Author><LastName>Smith</LastName><ForeName>J</ForeName></Author>
        <Author><CollectiveName>SLEEP Study Group</CollectiveName></Author>
        <Author><LastName>Lee</LastName><ForeName>K</ForeName></Author></AuthorList>
      <PublicationTypeList><PublicationType>Journal Article</PublicationType>
        <PublicationType>Randomized Controlled Trial</PublicationType></PublicationTypeList>
      <ArticleDate DateType="Electronic"><Year>2026</Year><Month>11</Month><Day>28</Day></ArticleDate>
    </Article>
  </MedlineCitation>
  <PubmedData><ArticleIdList><ArticleId IdType="pubmed">41000001</ArticleId>
    <ArticleId IdType="doi">10.1001/JAMAPediatrics.2026.4321</ArticleId></ArticleIdList></PubmedData>
</PubmedArticle>
<PubmedArticle>
  <MedlineCitation><PMID>41000002</PMID>
    <Article>
      <Journal><Title>Pediatrics</Title><JournalIssue><PubDate><Year>2026</Year><Month>Nov</Month></PubDate></JournalIssue></Journal>
      <ArticleTitle>Screens and toddlers: a commentary</ArticleTitle>
      <PublicationTypeList><PublicationType>Editorial</PublicationType></PublicationTypeList>
    </Article>
  </MedlineCitation>
  <PubmedData><History><PubMedPubDate PubStatus="entrez"><Year>2026</Year><Month>11</Month><Day>30</Day></PubMedPubDate></History>
    <ArticleIdList><ArticleId IdType="pubmed">41000002</ArticleId></ArticleIdList></PubmedData>
</PubmedArticle>
</PubmedArticleSet>"""


def pubmed_api(*ids: str) -> FakeApi:
    return FakeApi({"/entrez/eutils/esearch.fcgi": (200, esearch(*ids)), "/entrez/eutils/efetch.fcgi": (200, EFETCH)})


def read(url, api, memory=None):
    return research.read_research_account(url, memory, "research", fetch=api, now=NOW)


@pytest.fixture
def mem(tmp_path):
    with Memory(tmp_path / "m.db") as m:
        yield m


# ---------------------------------------------------------------- PubMed


def test_pubmed_queries_recent_papers_then_fetches_them_in_one_call():
    api = pubmed_api("41000001", "41000002")
    read(PUBMED, api)
    (search_path, search_q), (fetch_path, fetch_q) = api.calls
    assert search_path.endswith("esearch.fcgi") and search_q["term"] == "smartphone adolescents"
    assert search_q["datetype"] == "edat" and search_q["mindate"] == "2026/11/01" and search_q["maxdate"] == "2026/12/01"
    assert search_q["retmax"] == "20" and search_q["tool"] == "harcerz-zwiadowca" and "api_key" not in search_q
    assert fetch_path.endswith("efetch.fcgi") and fetch_q["id"] == "41000001,41000002"


def test_pubmed_paper_layout_doi_author_and_section_order():
    result = read(PUBMED, pubmed_api("41000001", "41000002"))
    first, second = result.page.posts
    assert isinstance(first, ResearchPost)
    assert first.url == "https://doi.org/10.1001/jamapediatrics.2026.4321"  # lowercase DOI
    assert first.author == "JAMA pediatrics" and first.posted_at == "2026-11-28"
    title, meta, abstract = first.text.split("\n\n")
    assert title == "Smartphone Bans in Schools and Adolescent Sleep"
    assert meta == "JAMA pediatrics · 2026-11-28 · RCT · Anna Nowak, J Smith, SLEEP Study Group et al."
    assert abstract.splitlines() == [
        "Conclusions and relevance: School bans improved sleep.", "Results: Sleep rose by 21 minutes.",
        "Methods: Cluster RCT in 40 schools, n = 5210.", "Importance: Phones may disrupt sleep.",
    ]
    # no DOI: the PubMed page; no abstract: title and meta only; the entrez date when there's no electronic date
    assert second.url == "https://pubmed.ncbi.nlm.nih.gov/41000002/" and second.posted_at == "2026-11-30"
    assert second.text == "Screens and toddlers: a commentary\n\nPediatrics · 2026-11-30 · editorial"
    assert result.stats == {"source": "pubmed", "results": 2, "posts_skipped_seen": 0, "posts_extracted": 2,
                            "with_abstract": 1, "preprints": 0, "model_called": False, "blocked": False}


def test_pubmed_without_results_makes_one_call():
    api = pubmed_api()
    assert read(PUBMED, api).page.posts == [] and len(api.calls) == 1


def test_seen_papers_are_skipped(mem):
    mem.remember_items([{"item_key": "https://doi.org/10.1001/jamapediatrics.2026.4321", "platform": "facebook"}])
    result = read(PUBMED, pubmed_api("41000001", "41000002"), mem)  # e.g. shared on Facebook before
    assert [p.url for p in result.page.posts] == ["https://pubmed.ncbi.nlm.nih.gov/41000002/"]
    assert result.stats["posts_skipped_seen"] == 1


def test_text_is_capped(monkeypatch):
    monkeypatch.setattr(config, "HARCERZ_RESEARCH_MAX_CHARS", 80)
    text = read(PUBMED, pubmed_api("41000001")).page.posts[0].text
    assert len(text) <= 80 + len(" [...]") and text.endswith(" [...]")


def test_api_errors_raise():
    api = FakeApi({"/entrez/eutils/esearch.fcgi": (500, "busy")})
    with pytest.raises(httpx.HTTPStatusError):
        read(PUBMED, api)


def test_ncbi_key_is_sent_when_set(monkeypatch):
    monkeypatch.setattr(config, "NCBI_API_KEY", "k123")
    api = pubmed_api()
    read(PUBMED, api)
    assert api.calls[0][1]["api_key"] == "k123"


# ---------------------------------------------------------------- OpenAlex


def work(**kw):
    base = {
        "id": "https://openalex.org/W1", "doi": "https://doi.org/10.31234/OSF.IO/ABCDE",
        "display_name": "Social media and <i>self-harm</i>", "publication_date": "2026-11-27", "type": "preprint",
        "primary_location": {"source": {"display_name": "PsyArXiv", "type": "repository"}},
        "authorships": [{"author": {"display_name": "Ewa Kowalska"}}],
        "abstract_inverted_index": {"We": [0], "found": [1], "links.": [3], "weak": [2]},
    }
    return {**base, **kw}


def openalex_api(*works) -> FakeApi:
    return FakeApi({"/works": (200, json.dumps({"results": list(works)}))})


def test_openalex_needs_a_key():
    with pytest.raises(RuntimeError, match="OPENALEX_API_KEY"):
        read(OPENALEX, openalex_api())


def test_openalex_query_keeps_the_search_and_adds_a_date_filter(monkeypatch):
    monkeypatch.setattr(config, "OPENALEX_API_KEY", "oa-key")
    api = openalex_api()
    read("https://openalex.org/works?filter=primary_location.source.issn:2168-6203", api)
    read(OPENALEX, api)
    (_, journal), (_, searched) = api.calls
    assert journal["filter"] == "primary_location.source.issn:2168-6203,from_publication_date:2026-11-01"
    assert searched["search"] == "smartphone sleep" and searched["filter"] == "from_publication_date:2026-11-01"
    assert searched["sort"] == "publication_date:desc" and searched["per_page"] == "20" and searched["api_key"] == "oa-key"


def test_openalex_papers_preprints_and_journals(monkeypatch):
    monkeypatch.setattr(config, "OPENALEX_API_KEY", "oa-key")
    journal = work(id="https://openalex.org/W2", doi=None, type="article", abstract_inverted_index=None,
                   primary_location={"source": {"display_name": "Computers in Human Behavior", "type": "journal"}})
    result = read(OPENALEX, openalex_api(work(), journal))
    pre, art = result.page.posts
    assert pre.url == "https://doi.org/10.31234/osf.io/abcde" and pre.author == "PsyArXiv (preprint)"
    assert pre.text == ("Social media and self-harm\n\nPsyArXiv · 2026-11-27 · preprint (not peer-reviewed) · Ewa Kowalska"
                        "\n\nWe found weak links.")
    assert art.url == "https://openalex.org/W2" and art.author == "Computers in Human Behavior"
    assert art.text == "Social media and self-harm\n\nComputers in Human Behavior · 2026-11-27 · article · Ewa Kowalska"
    assert result.stats["preprints"] == 1 and result.stats["with_abstract"] == 1 and result.stats["source"] == "openalex"


# ---------------------------------------------------------------- the pipeline's view


def test_the_journal_becomes_the_items_author(mem):
    posts = read(PUBMED, pubmed_api("41000001")).page.posts
    first, second = mem.filter_unseen(posts, platform="research", author="PubMed: smartfony")  # the fake returns both
    assert first["author"] == "JAMA pediatrics" and first["item_key"] == "https://doi.org/10.1001/jamapediatrics.2026.4321"
    assert second["author"] == "Pediatrics"


def test_unknown_search_url_raises():
    with pytest.raises(ValueError, match="not a research search"):
        read("https://example.org/?term=x", FakeApi({}))
