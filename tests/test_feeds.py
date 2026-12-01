from datetime import UTC, datetime

import httpx
import pytest

from harcerz_socjalny import config, feeds
from harcerz_socjalny.memory import Memory

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
SITE = "https://example.org/"
LONG = "Długi akapit o badaniach nad smartfonami i snem nastolatków. " * 12  # over MIN_FULL_TEXT


class FakeWeb:
    """fetch() over a dict of url -> body (str) or (status, body, content type). Unknown URLs give 404."""

    def __init__(self, pages: dict):
        self.pages = pages
        self.requested: list[str] = []

    def __call__(self, url: str) -> httpx.Response:
        self.requested.append(url)
        page = self.pages.get(url)
        if isinstance(page, Exception):
            raise page
        if page is None:
            status, body, ctype = 404, "not found", "text/html"
        elif isinstance(page, tuple):
            status, body, ctype = page
        else:
            status, body = 200, page
            ctype = "application/rss+xml" if body.lstrip().startswith("<?xml") else "text/html"
        return httpx.Response(status, text=body, headers={"content-type": ctype}, request=httpx.Request("GET", url))


def rss(*items: str) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
<channel><title>Blog</title><link>https://example.org/</link>{''.join(items)}</channel></rss>"""


def item(n: int, date: str | None = "Mon, 30 Nov 2026 10:00:00 GMT", content: str | None = None, summary: str = "Zajawka.") -> str:
    pub = f"<pubDate>{date}</pubDate>" if date else ""
    full = f"<content:encoded><![CDATA[<p>{content}</p>]]></content:encoded>" if content else ""
    return (f"<item><title>Wpis {n}</title><link>https://example.org/wpis-{n}?utm_source=rss</link>{pub}"
            f"<description><![CDATA[<p>{summary}</p>]]></description>{full}</item>")


ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Atom blog</title>
<entry><title>Raport</title><link href="/raport"/><updated>2026-11-29T08:30:00Z</updated>
<content type="html">&lt;p&gt;""" + LONG + """&lt;/p&gt;</content></entry></feed>"""

HOME_WITH_LINK = '<html><head><link rel="alternate" type="application/atom+xml" href="/blog/atom.xml"></head></html>'

ARTICLE = "<html><body><nav>Menu</nav><article><h1>Wpis 1</h1>" + "".join(
    f"<p>Akapit {i}: nowe badanie pokazuje wpływ smartfonów na sen dzieci w wieku szkolnym.</p>" for i in range(12)
) + "</article><footer>Stopka</footer></body></html>"


def read(web: FakeWeb, memory=None, url: str = SITE):
    return feeds.read_feed_account(url, memory, "web", fetch=web, now=NOW)


@pytest.fixture
def mem(tmp_path):
    with Memory(tmp_path / "m.db") as m:
        yield m


# ---------------------------------------------------------------- discovery


def test_discovers_the_feed_from_link_rel_with_a_relative_href():
    web = FakeWeb({SITE: HOME_WITH_LINK, "https://example.org/blog/atom.xml": ATOM})
    result = read(web)
    assert result.stats["feed_url"] == "https://example.org/blog/atom.xml"
    [post] = result.page.posts
    assert post.url == "https://example.org/raport"  # relative entry link resolved
    assert post.posted_at == "2026-11-29T09:30"  # Europe/Warsaw
    assert post.text.startswith("Raport\n\nDługi akapit")
    assert result.stats["text_from"]["feed"] == 1 and result.stats["articles_fetched"] == 0


def test_falls_back_to_common_feed_paths():
    web = FakeWeb({SITE: "<html>no links</html>", "https://example.org/rss.xml": rss(item(1, content=LONG))})
    result = read(web)
    assert result.stats["feed_url"] == "https://example.org/rss.xml"
    assert len(result.page.posts) == 1


def test_html_at_a_feed_path_is_not_a_feed():
    web = FakeWeb({SITE: "<html>x</html>", "https://example.org/feed": "<html><body>Not a feed</body></html>"})
    result = read(web)
    assert result.page.blocked and "no RSS/Atom feed" in result.page.blocked_reason
    assert result.page.posts == [] and result.stats["model_called"] is False


def test_an_unreachable_site_raises():
    web = FakeWeb({SITE: httpx.ConnectError("down")})
    with pytest.raises(httpx.ConnectError):
        read(web)


# ---------------------------------------------------------------- entries


def test_skips_seen_old_and_linkless_entries_newest_first(mem):
    mem.remember_items([{"item_key": "https://example.org/wpis-2", "platform": "web"}])
    feed = rss(
        item(1, "Mon, 30 Nov 2026 10:00:00 GMT", LONG),
        item(2, "Sun, 29 Nov 2026 10:00:00 GMT", LONG),  # seen (the tracking parameter doesn't matter)
        item(3, "Sat, 01 Nov 2026 10:00:00 GMT", LONG),  # older than 14 days
        item(4, "Tue, 01 Dec 2026 08:00:00 GMT", LONG),
        item(5, None, LONG),  # undated: kept, after the dated ones
        "<item><title>No link</title></item>",
    )
    result = read(FakeWeb({SITE: "<html></html>", "https://example.org/feed": feed}), mem)
    assert [p.url for p in result.page.posts] == [
        "https://example.org/wpis-4?utm_source=rss", "https://example.org/wpis-1?utm_source=rss",
        "https://example.org/wpis-5?utm_source=rss",
    ]
    assert result.page.posts[2].posted_at is None
    assert result.stats["posts_skipped_seen"] == 1 and result.stats["posts_skipped_old"] == 1


def test_at_most_max_articles(monkeypatch):
    monkeypatch.setattr(config, "HARCERZ_WEB_MAX_ARTICLES", 2)
    feed = rss(*(item(n, content=LONG) for n in range(5)))
    result = read(FakeWeb({SITE: "<html></html>", "https://example.org/feed": feed}))
    assert len(result.page.posts) == 2 and result.stats["entries_in_feed"] == 5


def test_text_is_capped(monkeypatch):
    monkeypatch.setattr(config, "HARCERZ_WEB_MAX_CHARS", 100)
    result = read(FakeWeb({SITE: "<html></html>", "https://example.org/feed": rss(item(1, content=LONG))}))
    text = result.page.posts[0].text
    assert text.startswith("Wpis 1\n\n") and text.endswith(" [...]") and len(text) <= 100 + len(" [...]")


# ---------------------------------------------------------------- article text


def test_a_teaser_feed_fetches_the_article():
    web = FakeWeb({SITE: "<html></html>", "https://example.org/feed": rss(item(1)),
                   "https://example.org/wpis-1?utm_source=rss": ARTICLE})
    post = read(web).page.posts[0]
    assert "Akapit 3" in post.text and "Stopka" not in post.text and "Menu" not in post.text


def test_robots_disallow_keeps_the_summary():
    web = FakeWeb({SITE: "<html></html>", "https://example.org/feed": rss(item(1, summary="Krótka zajawka wpisu.")),
                   "https://example.org/robots.txt": (200, "User-agent: *\nDisallow: /", "text/plain"),
                   "https://example.org/wpis-1?utm_source=rss": ARTICLE})
    result = read(web)
    assert result.page.posts[0].text == "Wpis 1\n\nKrótka zajawka wpisu."
    assert result.stats["articles_fetched"] == 0 and result.stats["text_from"]["summary"] == 1
    assert "https://example.org/wpis-1?utm_source=rss" not in web.requested


def test_a_failed_article_falls_back_to_the_summary():
    web = FakeWeb({SITE: "<html></html>", "https://example.org/feed": rss(item(1, summary="Zajawka za paywallem.")),
                   "https://example.org/wpis-1?utm_source=rss": httpx.ReadTimeout("slow")})
    result = read(web)
    assert result.page.posts[0].text == "Wpis 1\n\nZajawka za paywallem."
    assert result.stats["articles_fetched"] == 1 and result.stats["text_from"]["summary"] == 1


# ---------------------------------------------------------------- feed cache


def test_the_feed_is_cached_and_rediscovered_when_it_breaks(mem):
    feed = rss(item(1, content=LONG))
    web = FakeWeb({SITE: HOME_WITH_LINK, "https://example.org/blog/atom.xml": feed})
    assert read(web, mem).stats["feed_discovered"] is True
    assert mem.feed_url(SITE) == "https://example.org/blog/atom.xml"

    web.requested.clear()
    assert read(web, mem).stats["feed_discovered"] is False
    assert web.requested == ["https://example.org/blog/atom.xml"]  # no discovery

    web.pages.pop("https://example.org/blog/atom.xml")  # the feed moved
    web.pages["https://example.org/feed/"] = feed
    web.pages[SITE] = "<html></html>"
    result = read(web, mem)
    assert result.stats["feed_discovered"] is True and result.stats["feed_url"] == "https://example.org/feed/"
    assert mem.feed_url(SITE) == "https://example.org/feed/"


def test_a_site_without_a_feed_caches_nothing(mem):
    assert read(FakeWeb({SITE: "<html></html>"}), mem).page.blocked
    assert mem.feed_url(SITE) is None


def test_html_to_text():
    html = "<p>Pierwszy&nbsp;akapit</p><script>x()</script><ul><li>a</li><li>b</li></ul>"
    assert feeds.html_to_text(html) == "Pierwszy akapit\n\na\n\nb"
    assert feeds.html_to_text(None) == ""
