import pytest

from harcerz_zwiadowca import platforms, reader
from harcerz_zwiadowca.dedupe import normalize_url
from harcerz_zwiadowca.platforms.facebook import account_url_from_link as acc

# ---------------------------------------------------------------- registry


def test_registry_lists_and_finds_platforms():
    assert platforms.names() == ("facebook", "research", "web")
    assert platforms.get("facebook").name == "facebook"
    assert platforms.get(" Facebook ").name == "facebook"
    with pytest.raises(ValueError, match="unsupported platform"):
        platforms.get("myspace")


def test_for_link_finds_the_platform_by_host():
    for url in ("https://www.facebook.com/x", "https://m.facebook.com/x", "https://fb.watch/abc", "facebook.com/x"):
        assert platforms.for_link(url).name == "facebook", url
    for url in ("https://example.com/facebook.com", "https://notfacebook.com/x", "blog.example.org/post"):
        assert platforms.for_link(url).name == "web", url  # the catch-all
    for url in (None, "", "   "):
        assert platforms.for_link(url) is None, url


def test_account_url_uses_the_platform_rule():
    assert platforms.account_url("facebook", "https://www.facebook.com/FundacjaX/posts/pfbid1") == \
        "https://facebook.com/FundacjaX"
    with pytest.raises(ValueError, match="not a facebook account"):
        platforms.account_url("facebook", "https://www.facebook.com/groups/123")
    with pytest.raises(ValueError, match="unsupported platform"):
        platforms.account_url("myspace", "https://myspace.com/x")


def test_only_one_catch_all_and_research_is_not_discoverable():
    assert [n for n in platforms.names() if platforms.get(n).catch_all] == ["web"]
    assert [n for n in platforms.names() if platforms.get(n).discoverable] == ["facebook", "web"]


@pytest.mark.parametrize("name", platforms.names())
def test_every_platform_meets_the_contract(name):
    p = platforms.get(name)
    assert bool(p.hosts) != p.catch_all, "a platform owns hosts, or it is the catch-all"
    assert all(h == h.lower() and "/" not in h for h in p.hosts)
    assert p.reader in reader.READERS, "the reader kind has a reader"
    if p.reader == "browser":
        assert p.browser is not None, "browser platforms need browser settings"
        assert "data-harcerz-post" in p.browser.mark_posts_js
    url = p.account_url(p.example)
    assert url == p.example, "the example is in the stored form"
    assert url == normalize_url(url), "account URLs are normalized"
    assert p.account_url(url) == url, "the rule is idempotent on its own output"
    assert platforms.for_link(url) is p


def test_read_account_dispatches_on_the_reader_kind(monkeypatch):
    calls = []

    def fake(url, memory, platform, model=None):
        calls.append((url, memory, platform, model))
        return reader.ReadResult(page=reader.AccountPage(), stats={"posts_extracted": 0})

    monkeypatch.setitem(reader.READERS, "browser", fake)
    result = reader.read_account("https://facebook.com/FundacjaX", memory=None, platform="facebook")
    assert result.stats == {"posts_extracted": 0}
    assert calls == [("https://facebook.com/FundacjaX", None, "facebook", None)]


def test_read_account_rejects_unknown_platforms_and_reader_kinds(monkeypatch):
    with pytest.raises(ValueError, match="unsupported platform"):
        reader.read_account("https://myspace.com/x", platform="myspace")
    monkeypatch.delitem(reader.READERS, "browser")
    with pytest.raises(ValueError, match="no reader for kind 'browser'"):
        reader.read_account("https://facebook.com/FundacjaX", platform="facebook")


def test_review_searches_platforms_that_say_what_to_look_for():
    from harcerz_zwiadowca.review import searchable_platforms

    assert searchable_platforms() == ["facebook", "web"]
    assert platforms.get("web").search_filter is None  # web hits go through its account rule instead


# ---------------------------------------------------------------- facebook


def test_facebook_unwraps_its_link_redirect():
    unwrap = platforms.get("facebook").browser.unwrap_redirect
    assert unwrap("https://l.facebook.com/l.php?u=https%3A%2F%2Fexample.com%2Fa&h=x") == "https://example.com/a"
    assert unwrap("https://example.com/a") == "https://example.com/a"


def test_account_url_from_account_links():
    assert acc("https://www.facebook.com/FundacjaICO/?ref=page") == "https://facebook.com/FundacjaICO"
    assert acc("https://m.facebook.com/profile.php?id=61558575583568&sk=about") == \
        "https://facebook.com/profile.php?id=61558575583568"
    assert acc("https://www.facebook.com/people/Jan-Nowak/100012345/") == "https://facebook.com/profile.php?id=100012345"
    assert acc("https://www.facebook.com/61558575583568") == "https://facebook.com/profile.php?id=61558575583568"


def test_account_url_from_post_links():
    post = "https://www.facebook.com/jonathanhaidt/posts/pfbid02AbC?__cft__[0]=x"
    assert acc(post) == "https://facebook.com/jonathanhaidt"
    assert acc(post, from_posts=False) is None
    assert acc("https://www.facebook.com/61558575583568/videos/pcb.1/2") == \
        "https://facebook.com/profile.php?id=61558575583568"


def test_not_account_links():
    for url in ("https://www.facebook.com/groups/123/", "https://www.facebook.com/hashtag/dzieci",
                "https://www.facebook.com/photo/?fbid=1", "https://www.facebook.com/permalink.php?story_fbid=1&id=2",
                "https://www.facebook.com/events/5", "https://www.facebook.com/", "https://example.com/page",
                "https://www.facebook.com/profile.php", None, ""):
        assert acc(url) is None, url


# ---------------------------------------------------------------- web


def test_web_account_is_the_site():
    site = platforms.get("web").account_url
    assert site("https://www.Example.org/blog/2026/11/post?utm_source=fb") == "https://example.org/"
    assert site("http://blog.example.org") == "https://blog.example.org/"
    assert site("example.org/about") == "https://example.org/"
    assert site("https://autor.substack.com/p/tekst") == "https://autor.substack.com/"
    assert site("https://medium.com/@Autor/some-post-123") == "https://medium.com/@Autor"
    assert site("https://substack.com/@autor") == "https://substack.com/@autor"


def test_web_from_posts_false_accepts_only_the_root():
    site = platforms.get("web").account_url
    assert site("https://example.org/", from_posts=False) == "https://example.org/"
    assert site("https://example.org/post", from_posts=False) is None
    assert site("https://medium.com/@autor/post", from_posts=False) is None


def test_web_rejects_links_that_are_not_sites():
    site = platforms.get("web").account_url
    for url in ("https://wiadomosci.onet.pl/kraj/artykul", "https://www.wp.pl", "https://sport.interia.pl/x",
                "https://youtu.be/abc", "https://bit.ly/x", "https://pl.wikipedia.org/wiki/X", "https://medium.com/",
                "https://medium.com/some-publication", "https://www.facebook.com/FundacjaX", "mailto:a@b.pl",
                "javascript:void(0)", "https://localhost/x", None, ""):
        assert site(url) is None, url


def test_web_account_url_never_takes_another_platforms_link():
    with pytest.raises(ValueError, match="not a web account"):
        platforms.account_url("web", "https://www.facebook.com/FundacjaX")
    assert platforms.account_url("web", "https://example.org/x") == "https://example.org/"


# ---------------------------------------------------------------- research


def test_research_accounts_are_saved_searches():
    search = platforms.get("research").account_url
    assert search("https://pubmed.ncbi.nlm.nih.gov/?term=smartphone+adolescents&filter=simsearch2.ffrft&sort=date") == \
        "https://pubmed.ncbi.nlm.nih.gov/?term=smartphone+adolescents"
    assert search("https://pubmed.ncbi.nlm.nih.gov/?term=%28screen+time%29+AND+child*") == \
        "https://pubmed.ncbi.nlm.nih.gov/?term=%28screen+time%29+AND+child%2A"
    assert search("https://api.openalex.org/works?search=smartphone%20sleep&sort=cited_by_count:desc&page=2") == \
        "https://openalex.org/works?search=smartphone+sleep"
    assert search("https://openalex.org/works?filter=primary_location.source.issn:2168-6203") == \
        "https://openalex.org/works?filter=primary_location.source.issn%3A2168-6203"


def test_single_papers_are_not_research_accounts():
    search = platforms.get("research").account_url
    for url in ("https://pubmed.ncbi.nlm.nih.gov/12345678/", "https://pubmed.ncbi.nlm.nih.gov/?term=",
                "https://openalex.org/W4389", "https://openalex.org/works", "https://example.org/?term=x"):
        assert search(url) is None, url


def test_research_links_belong_to_research_and_are_never_web_leads():
    assert platforms.for_link("https://pubmed.ncbi.nlm.nih.gov/12345678/").name == "research"
    assert platforms.for_link("https://api.openalex.org/works?search=x").name == "research"
    site = platforms.get("web").account_url
    for url in ("https://doi.org/10.1001/jamapediatrics.2026.1", "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC1/",
                "https://www.researchgate.net/publication/1"):
        assert site(url) is None, url
