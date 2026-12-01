import pytest

from harcerz_socjalny import platforms, reader
from harcerz_socjalny.dedupe import normalize_url
from harcerz_socjalny.platforms.facebook import account_url_from_link as acc

# ---------------------------------------------------------------- registry


def test_registry_lists_and_finds_platforms():
    assert platforms.names() == ("facebook",)
    assert platforms.get("facebook").name == "facebook"
    assert platforms.get(" Facebook ").name == "facebook"
    with pytest.raises(ValueError, match="unsupported platform"):
        platforms.get("myspace")


def test_for_link_finds_the_platform_by_host():
    for url in ("https://www.facebook.com/x", "https://m.facebook.com/x", "https://fb.watch/abc", "facebook.com/x"):
        assert platforms.for_link(url).name == "facebook", url
    for url in ("https://example.com/facebook.com", "https://notfacebook.com/x", None, ""):
        assert platforms.for_link(url) is None, url


def test_account_url_uses_the_platform_rule():
    assert platforms.account_url("facebook", "https://www.facebook.com/FundacjaX/posts/pfbid1") == \
        "https://facebook.com/FundacjaX"
    with pytest.raises(ValueError, match="not a facebook account"):
        platforms.account_url("facebook", "https://www.facebook.com/groups/123")
    with pytest.raises(ValueError, match="unsupported platform"):
        platforms.account_url("myspace", "https://myspace.com/x")


@pytest.mark.parametrize("name", platforms.names())
def test_every_platform_meets_the_contract(name):
    p = platforms.get(name)
    assert p.hosts and all(h == h.lower() and "/" not in h for h in p.hosts)
    assert p.reader in reader.READERS, "the reader kind has a reader"
    if p.reader == "browser":
        assert p.browser is not None, "browser platforms need browser settings"
        assert "data-harcerz-post" in p.browser.mark_posts_js
    sample = f"https://{p.hosts[0]}/someaccount"
    url = p.account_url(sample)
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


def test_review_searches_platforms_with_a_search_filter():
    from harcerz_socjalny.review import searchable_platforms

    assert searchable_platforms() == ["facebook"]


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
