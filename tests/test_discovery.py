"""Discovery tests: search result parsing, ranking and candidate checks. No network, browser or LLM."""

from test_analyze import FakeModel

from harcerz_zwiadowca.discovery import (
    check_candidate,
    clean_title,
    parse_serper,
    rank_candidates,
    search_accounts,
    selected_keys,
    write_search_queries,
)
from harcerz_zwiadowca.models import AccountPage, Post
from harcerz_zwiadowca.reader import ReadResult


def test_parse_serper_keeps_organic_results_with_links():
    data = {"organic": [{"title": "Fundacja X | Facebook", "link": "https://www.facebook.com/FundacjaX", "snippet": "s"},
                        {"title": "no link"}],
            "knowledgeGraph": {"title": "ignored"}}
    assert parse_serper(data) == [{"title": "Fundacja X | Facebook", "link": "https://www.facebook.com/FundacjaX",
                                   "snippet": "s"}]
    assert parse_serper({}) == []


def test_clean_title():
    assert clean_title("Fundacja X | Facebook") == "Fundacja X"
    assert clean_title("Jan Nowak - Facebook") == "Jan Nowak"
    assert clean_title("Facebook") is None and clean_title(None) is None


def test_search_accounts_maps_links_to_accounts_and_survives_errors():
    def search(q):
        if "broken" in q:
            raise TimeoutError("slow")
        assert q.endswith(" site:facebook.com")
        return [
            {"title": "Fundacja X | Facebook", "link": "https://www.facebook.com/FundacjaX/posts/pfbid1"},
            {"title": "Grupa rodziców", "link": "https://www.facebook.com/groups/123"},  # groups aren't accounts
        ]

    hits, errors = search_accounts(["higiena cyfrowa", "broken query"], search)
    assert hits == [{"query": "higiena cyfrowa", "platform": "facebook", "url": "https://facebook.com/FundacjaX",
                     "name": "Fundacja X"}]
    assert len(errors) == 1 and "slow" in errors[0]


def mention(url, item_key, name="Name"):
    return {"platform": "facebook", "account_url": url, "item_key": item_key, "name": name}


def hit(url, query, name=None):
    return {"platform": "facebook", "url": url, "query": query, "name": name}


def test_rank_candidates_weighs_selected_mentions_and_drops_known():
    x, y, z = "https://facebook.com/x-fund", "https://facebook.com/y-fund", "https://facebook.com/Known"
    mentions = [mention(x, "post1", "X"), mention(y, "post2", "Y"), mention(y, "post3"), mention(z, "post1")]
    hits = [hit(x, "q1"), hit(x, "q1"), hit(x, "q2"), hit("https://facebook.com/search-only", "q1", "S")]
    ranked = rank_candidates(mentions, {"post1"}, hits, known={"https://facebook.com/known"}, limit=10)

    assert [c["url"] for c in ranked] == [x, y, "https://facebook.com/search-only"]
    top = ranked[0]
    assert (top["mentions"], top["selected_mentions"], top["search_queries"], top["score"]) == (1, 1, ["q1", "q2"], 7)
    assert ranked[1]["score"] == 4 and ranked[1]["name"] == "Y"
    assert len(rank_candidates(mentions, set(), hits, set(), limit=1)) == 1


def test_selected_keys_normalize_urls():
    reviewed = [{"url": "https://www.facebook.com/a/posts/1?__cft__=x", "review_status": "selected"},
                {"url": "https://facebook.com/a/posts/2", "review_status": "rejected"}]
    assert selected_keys(reviewed) == {"https://facebook.com/a/posts/1"}


def reader_returning(page):
    def read(url, memory=None, platform="facebook"):
        assert memory is None  # candidates are read without touching the seen-posts memory
        return ReadResult(page=page, stats={})

    return read


def triage_by_word(items):
    return [{**it, "relevance": 9 if "smartfon" in it["text"] else 1, "relevance_reason": "r"} for it in items]


CANDIDATE = {"platform": "facebook", "url": "https://facebook.com/x-fund", "name": "X"}


def test_check_candidate_with_relevant_posts():
    page = AccountPage(posts=[Post(url="https://facebook.com/x-fund/posts/1", posted_at="2026-11-20", text="smartfony w szkołach"),
                              Post(url=None, posted_at="2026-11-28", text="dzień otwarty")])
    check = check_candidate(CANDIDATE, reader=reader_returning(page), triager=triage_by_word, min_relevance=8)
    assert check["verdict"] == "candidate"
    assert (check["posts"], check["relevant_posts"], check["max_relevance"], check["latest_post"]) == (2, 1, 9, "2026-11-28")
    assert check["examples"][0]["url"] == "https://facebook.com/x-fund/posts/1"


def test_check_candidate_without_relevant_posts_or_blocked():
    page = AccountPage(posts=[Post(text="dzień otwarty")])
    assert check_candidate(CANDIDATE, reader=reader_returning(page), triager=triage_by_word,
                           min_relevance=8)["verdict"] == "screened_out"
    blocked = AccountPage(blocked=True, blocked_reason="login wall")
    assert check_candidate(CANDIDATE, reader=reader_returning(blocked), triager=triage_by_word,
                           min_relevance=8) == {"verdict": "unreachable", "reason": "login wall"}


def test_write_search_queries_dedupes_and_limits():
    from harcerz_zwiadowca.discovery import SearchQueries

    model = FakeModel(lambda _: SearchQueries(queries=["a b", " a b ", "c d", "", "e f"]))
    queries = write_search_queries(["Jonathan Haidt"], ["Zakaz telefonów"], focus="FOCUS", model=model, n=2)
    assert queries == ["a b", "c d"]
    system = model.calls[0][0].content
    assert "FOCUS" in system and "- Jonathan Haidt" in system and "- Zakaz telefonów" in system


def test_queries_ask_for_the_platforms_kind_of_source():
    from harcerz_zwiadowca.discovery import SearchQueries

    model = FakeModel(lambda _: SearchQueries(queries=["q"]))
    write_search_queries([], [], focus="F", model=model, platform="facebook")
    write_search_queries([], [], focus="F", model=model, platform="web")
    fb, web = (call[0].content for call in model.calls)
    assert "Facebook pages of organizations" in fb and "blogs, newsletters" not in fb
    assert "blogs, newsletters" in web and "not general news portals" in web


def test_web_search_maps_results_to_sites_without_a_filter():
    seen = []

    def search(q):
        seen.append(q)
        return [{"title": "Jak ograniczyć ekrany – Blog X", "link": "https://www.blog-x.pl/2026/11/ekrany?utm_source=g"},
                {"title": "Onet", "link": "https://wiadomosci.onet.pl/kraj/x"},
                {"title": "Wikipedia", "link": "https://pl.wikipedia.org/wiki/Smartfon"}]

    hits, errors = search_accounts(["ekrany dzieci"], search, "web")
    assert seen == ["ekrany dzieci"] and errors == []
    assert hits == [{"query": "ekrany dzieci", "platform": "web", "url": "https://blog-x.pl/", "name": None}]


# ---------------------------------------------------------------- site check


def test_home_meta():
    from harcerz_zwiadowca.discovery import home_meta

    html = ('<html><head><title> Blog  X | o dzieciach </title><meta property="og:description" content="Og">'
            '<meta name="description" content="Piszemy o dzieciach i ekranach."></head></html>')
    assert home_meta(html) == ("Blog X | o dzieciach", "Og")
    assert home_meta("<html></html>") == ("", "")


def test_small_model_site_checker_sends_home_page_and_recent_titles():
    import httpx

    from harcerz_zwiadowca.discovery import SmallModelSiteChecker
    from harcerz_zwiadowca.models import SiteProfile

    profile = SiteProfile(name="Blog X", kind="blog", language="pl", topics="screens", regular=True, reason="r")
    model = FakeModel(lambda _: profile)

    def fetch(url):
        html = '<title>Blog X</title><meta name="description" content="O dzieciach i ekranach">'
        return httpx.Response(200, text=html, request=httpx.Request("GET", url))

    posts = [Post(url="https://blog-x.pl/a", text="Szkoła bez telefonów\n\nTreść..."), Post(text="Drugi wpis")]
    assert SmallModelSiteChecker(model=model, fetch=fetch)("https://blog-x.pl/", posts) == profile
    assert model.schema is SiteProfile
    human = model.calls[0][1].content
    assert "Address: https://blog-x.pl/" in human and "Home page title: Blog X" in human
    assert "Home page description: O dzieciach i ekranach" in human
    assert "- Szkoła bez telefonów" in human and "- Drugi wpis" in human and "Treść" not in human

    def down(url):
        raise httpx.ConnectError("down")

    SmallModelSiteChecker(model=model, fetch=down)("https://blog-x.pl/", [])  # still asks, from what it has
    assert "Home page title: (none)" in model.calls[1][1].content and "(none found)" in model.calls[1][1].content


def test_check_candidate_with_a_site_checker():
    from harcerz_zwiadowca.models import SiteProfile

    def checker(kind):
        return lambda url, posts: SiteProfile(name="S", kind=kind, language="pl", topics="t", regular=True, reason="why")

    site = {"platform": "web", "url": "https://blog-x.pl/", "name": None}
    page = AccountPage(posts=[Post(url="https://blog-x.pl/a", text="smartfony w szkołach")])
    ok = check_candidate(site, reader=reader_returning(page), triager=triage_by_word, min_relevance=8,
                         site_checker=checker("blog"))
    assert ok["verdict"] == "candidate" and ok["site"]["kind"] == "blog"
    shop = check_candidate(site, reader=reader_returning(page), triager=lambda items: 1 / 0, min_relevance=8,
                           site_checker=checker("shop"))  # no triage for the wrong kind
    assert shop["verdict"] == "screened_out" and shop["reason"] == "site kind: shop (why)" and shop["posts"] == 1
