from datetime import UTC, datetime

import httpx
import pytest

from harcerz_zwiadowca import config, feeds
from harcerz_zwiadowca.memory import Memory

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


def test_html_at_a_feed_path_is_not_a_feed(monkeypatch):
    monkeypatch.setattr(config, "HARCERZ_WEB_LISTING_FALLBACK", False)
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


# ---------------------------------------------------------------- sites without a feed: the listing page

from test_analyze import FakeModel  # noqa: E402

from harcerz_zwiadowca.models import ListingArticle, ListingPage  # noqa: E402


def scripted(*responses):
    """A FakeModel answering each call with the next ListingPage."""
    queue = list(responses)
    return FakeModel(lambda _: queue.pop(0))


HOME = """<html><body><nav><a href="/">Start</a><a href="/o-nas">O nas</a><a href="/aktualnosci">Aktualności</a></nav>
<main><a href="/aktualnosci/szkola-bez-telefonow">Szkoła bez telefonów: pierwsze wyniki</a>
<a href="/aktualnosci/szkola-bez-telefonow#comments">3 komentarze</a>
<a href="/aktualnosci/raport-2026"><img src="/a.jpg" alt=""></a>
<a href="/files/raport.pdf">Raport (PDF)</a><a href="/logo.png">Logo</a>
<a href="https://facebook.com/fundacja">Facebook</a></main></body></html>"""


def page(title: str, body: str, date: str | None = None) -> str:
    meta = f'<meta property="article:published_time" content="{date}">' if date else ""
    paras = "".join(f"<p>{body} Zdanie {i} o tym, jak szkoły ograniczają telefony uczniów.</p>" for i in range(8))
    return f"<html><head><title>{title}</title>{meta}</head><body><article><h1>{title}</h1>{paras}</article></body></html>"


def listing_web(**extra) -> FakeWeb:
    return FakeWeb({SITE: HOME,
                    "https://example.org/aktualnosci/szkola-bez-telefonow": page("Szkoła bez telefonów", "Wyniki.", "2026-11-28"),
                    "https://example.org/aktualnosci/raport-2026": page("Raport 2026", "Raport."), **extra})


def test_page_links_keeps_the_sites_own_pages_once():
    links = feeds.page_links(HOME, SITE)
    assert links == [
        ("https://example.org/o-nas", "O nas"),
        ("https://example.org/aktualnosci", "Aktualności"),
        ("https://example.org/aktualnosci/szkola-bez-telefonow", "Szkoła bez telefonów: pierwsze wyniki"),
        ("https://example.org/aktualnosci/raport-2026", "raport 2026"),  # an image-only link: the address's last part
        ("https://example.org/files/raport.pdf", "Raport (PDF)"),
    ]
    assert feeds.format_links(links[:2]) == "1. O nas | /o-nas\n2. Aktualności | /aktualnosci"


def test_a_site_without_a_feed_is_read_from_its_listing_page(mem):
    model = scripted(ListingPage(articles=[ListingArticle(index=3, title="Szkoła bez telefonów"),
                                           ListingArticle(index=4, title="Raport 2026", date="2026-11-25"),
                                           ListingArticle(index=99, title="invented")]))
    result = feeds.read_feed_account(SITE, mem, "web", model, fetch=listing_web(), now=NOW)

    assert model.schema is ListingPage
    human = model.calls[0][1].content
    assert "3. Szkoła bez telefonów: pierwsze wyniki | /aktualnosci/szkola-bez-telefonow" in human
    first, second = result.page.posts  # the invented number is ignored
    assert first.url == "https://example.org/aktualnosci/szkola-bez-telefonow" and first.posted_at == "2026-11-28"
    assert first.text.startswith("Szkoła bez telefonów\n\nWyniki.")
    assert second.url == "https://example.org/aktualnosci/raport-2026" and second.posted_at == "2026-11-25"
    assert result.stats["method"] == "listing" and result.stats["model_called"] is True
    assert result.stats["articles_found"] == 2 and result.stats["articles_fetched"] == 2
    assert mem.listing_url(SITE) == SITE


def test_the_listing_follows_the_news_section_once():
    news = '<html><body><a href="/aktualnosci/szkola-bez-telefonow">Szkoła bez telefonów: pierwsze wyniki</a></body></html>'
    model = scripted(ListingPage(news_page=2), ListingPage(articles=[ListingArticle(index=1, title="Szkoła")]))
    result = feeds.read_feed_account(SITE, None, "web", model, fetch=listing_web(**{"https://example.org/aktualnosci": news}),
                                     now=NOW)
    assert len(model.calls) == 2 and result.stats["listing_url"] == "https://example.org/aktualnosci"
    assert [p.url for p in result.page.posts] == ["https://example.org/aktualnosci/szkola-bez-telefonow"]


def test_cached_listing_page_seen_and_old_articles(mem):
    mem.remember_listing(SITE, "https://example.org/aktualnosci")
    mem.remember_items([{"item_key": "https://example.org/aktualnosci/szkola-bez-telefonow", "platform": "web"}])
    news = HOME.replace("<nav>", "<div>").replace("</nav>", "</div>")
    web = listing_web(**{"https://example.org/aktualnosci": news})
    model = scripted(ListingPage(articles=[ListingArticle(index=3, title="Seen"),
                                           ListingArticle(index=4, title="Old", date="2026-10-01")]))
    result = feeds.read_feed_account(SITE, mem, "web", model, fetch=web, now=NOW)
    assert "https://example.org/aktualnosci" in web.requested
    assert result.page.posts == []
    assert result.stats["posts_skipped_seen"] == 1 and result.stats["posts_skipped_old"] == 1
    assert result.stats["blocked"] is False  # articles were found: the site is fine, just nothing new


def test_nothing_found_on_the_listing_page_is_blocked(mem):
    model = scripted(ListingPage())
    result = feeds.read_feed_account(SITE, mem, "web", model, fetch=listing_web(), now=NOW)
    assert result.page.blocked and result.page.blocked_reason == "no feed, and no articles found on the listing page"
    assert mem.listing_url(SITE) is None


def test_a_page_without_links_needs_no_model_call():
    model = scripted()
    result = feeds.read_feed_account(SITE, None, "web", model, fetch=FakeWeb({SITE: "<html><body>JS app</body></html>"}),
                                     now=NOW)
    assert result.page.blocked and result.stats["model_called"] is False and model.calls == []


PRESS = """<html><body><nav><a href="/about">About</a></nav>
<a href="https://www.techpolicy.press/why-parental-consent/"><span>Article</span><span>11/28/26 · Tech Policy Press</span>
<h3>Why Parental Consent Policies Do Not Help Families</h3><span>Read the article →</span></a>
<a href="https://partner-org.org/">Our partner</a>
<a href="https://www.instagram.com/p/abc/">Instagram post</a></body></html>"""


def test_a_press_page_lists_items_on_other_sites():
    links = feeds.page_links(PRESS, "https://example.org/news")
    assert links == [  # the partner's home page and the Instagram post are left out
        ("https://example.org/about", "About"),
        ("https://www.techpolicy.press/why-parental-consent/",
         "Article 11/28/26 · Tech Policy Press Why Parental Consent Policies Do Not Help Families Read the article →"),
    ]
    assert feeds.format_links(links, "https://example.org/news").splitlines() == [
        "1. About | /about",
        "2. Article 11/28/26 · Tech Policy Press Why Parental Consent Policies Do Not Help Families Read the article → "
        "| https://www.techpolicy.press/why-parental-consent/",
    ]
    web = FakeWeb({SITE: '<html><a href="/news">The latest</a></html>', "https://example.org/news": PRESS,
                   "https://www.techpolicy.press/why-parental-consent/": page("Why Parental Consent", "Policy.", "2026-11-28")})
    model = scripted(ListingPage(news_page=1), ListingPage(articles=[ListingArticle(index=2, title="Why Parental Consent",
                                                                                   date="2026-11-28")]))
    result = feeds.read_feed_account(SITE, None, "web", model, fetch=web, now=NOW)
    assert [p.url for p in result.page.posts] == ["https://www.techpolicy.press/why-parental-consent/"]
    assert result.page.posts[0].posted_at == "2026-11-28"
