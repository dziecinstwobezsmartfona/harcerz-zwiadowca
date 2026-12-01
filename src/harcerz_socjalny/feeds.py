"""Feed reader (reader kind "feed"): read a website's new articles from its RSS/Atom feed. No browser, no model.

1. find the feed: the cached one (memory), else discover_feed() (<link rel="alternate"> on the site, then common paths)
2. keep entries that have a link, aren't seen, aren't older than HARCERZ_WEB_MAX_AGE_DAYS; newest first, at most
   HARCERZ_WEB_MAX_ARTICLES
3. text: the feed's full content when it has it; else the article page through trafilatura (if robots.txt allows);
   else the feed's summary. Title first, capped at HARCERZ_WEB_MAX_CHARS.

A site without a feed is reported as a blocked page (the pipeline counts a failed check).
HTTP goes through an injectable `fetch(url) -> httpx.Response`, so tests run offline.
"""

import logging
import re
import warnings
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser
from zoneinfo import ZoneInfo

import feedparser
import httpx
from langsmith import traceable

with warnings.catch_warnings():  # trafilatura tries an optional SOCKS import from urllib3 and warns without PySocks
    warnings.filterwarnings("ignore", message="SOCKS support in urllib3")
    import trafilatura

from . import config
from .memory import Memory
from .models import AccountPage, Post, ReadResult

log = logging.getLogger(__name__)

Fetch = Callable[[str], httpx.Response]

ROBOTS_AGENT = "harcerz-socjalny"
USER_AGENT = f"Mozilla/5.0 (compatible; {ROBOTS_AGENT}/1.0)"
TIMEOUT = 20
FEED_TYPES = ("application/rss+xml", "application/atom+xml", "application/rdf+xml", "application/feed+json")
COMMON_FEED_PATHS = ("/feed", "/feed/", "/rss", "/rss.xml", "/atom.xml", "/index.xml", "/feed.xml")
MIN_FULL_TEXT = 500  # feed content shorter than this is treated as a teaser: fetch the article
LOCAL_TZ = ZoneInfo("Europe/Warsaw")


def http_fetch(url: str) -> httpx.Response:
    return httpx.get(url, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT, follow_redirects=True)


# ---------------------------------------------------------------- HTML helpers


class _FeedLinks(HTMLParser):
    """Collects <link rel="alternate" type="application/rss+xml" href="..."> from a page's HTML."""

    def __init__(self):
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag != "link":
            return
        a = {k.lower(): (v or "") for k, v in attrs}
        if "alternate" in a.get("rel", "").lower().split() and a.get("type", "").lower() in FEED_TYPES and a.get("href"):
            self.hrefs.append(a["href"])


class _Text(HTMLParser):
    """Plain text of an HTML fragment (feed content and summaries): block tags become line breaks."""

    BLOCKS = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "tr", "section", "article"}
    SKIP = {"script", "style", "figcaption"}

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self.skipping = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skipping += 1
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skipping:
            self.skipping -= 1
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skipping:
            self.parts.append(data)


def html_to_text(html: str | None) -> str:
    if not html:
        return ""
    parser = _Text()
    parser.feed(html)
    lines = (re.sub(r"[ \t\xa0]+", " ", line).strip() for line in "".join(parser.parts).splitlines())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def feed_links(html: str, base_url: str) -> list[str]:
    parser = _FeedLinks()
    parser.feed(html)
    return list(dict.fromkeys(urljoin(base_url, h) for h in parser.hrefs))


# ---------------------------------------------------------------- feed discovery


def _parse_feed(response: httpx.Response) -> Any | None:
    """The parsed feed, or None if the response isn't one."""
    if response.status_code != 200:
        return None
    parsed = feedparser.parse(response.content)
    return parsed if parsed.get("version") else None


def _try_feed(url: str, fetch: Fetch) -> Any | None:
    try:
        return _parse_feed(fetch(url))
    except httpx.HTTPError as e:
        log.info("feed candidate %s failed: %s", url, e)
        return None


@traceable(run_type="tool", name="discover_feed", process_outputs=lambda out: {"feed_url": out[0] if out else None})
def discover_feed(site: str, fetch: Fetch) -> tuple[str, Any] | None:
    """(feed URL, parsed feed) for a site, or None. A site that can't be reached at all raises httpx.HTTPError."""
    page = fetch(site)
    candidates = []
    if page.status_code == 200 and "html" in page.headers.get("content-type", "html"):
        candidates += feed_links(page.text, str(page.url))
    root = f"{urlsplit(str(page.url)).scheme}://{urlsplit(str(page.url)).netloc}"
    candidates += [urljoin(site.rstrip("/") + "/", p.lstrip("/")) for p in COMMON_FEED_PATHS]
    candidates += [root + p for p in COMMON_FEED_PATHS]
    for url in dict.fromkeys(candidates):
        parsed = _try_feed(url, fetch)
        if parsed is not None:
            return url, parsed
    return None


# ---------------------------------------------------------------- articles


class Robots:
    """robots.txt per host, fetched once per read. Unreachable or missing robots.txt allows everything."""

    def __init__(self, fetch: Fetch):
        self.fetch = fetch
        self.parsers: dict[str, RobotFileParser | None] = {}

    def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        host = f"{parts.scheme}://{parts.netloc}"
        if host not in self.parsers:
            parser = None
            try:
                r = self.fetch(host + "/robots.txt")
                if r.status_code == 200:
                    parser = RobotFileParser()
                    parser.parse(r.text.splitlines())
            except httpx.HTTPError:
                pass
            self.parsers[host] = parser
        parser = self.parsers[host]
        return parser is None or parser.can_fetch(ROBOTS_AGENT, url)


@traceable(run_type="tool", name="fetch_article", process_outputs=lambda out: {"chars": len(out or "")})
def article_text(url: str, fetch: Fetch) -> str:
    """The main text of an article page ("" if it can't be fetched or extracted)."""
    try:
        r = fetch(url)
    except httpx.HTTPError as e:
        log.info("article %s failed: %s", url, e)
        return ""
    if r.status_code != 200:
        return ""
    return trafilatura.extract(r.text, url=str(r.url), include_comments=False, include_tables=False) or ""


def entry_date(entry: Any) -> datetime | None:
    t = entry.get("published_parsed") or entry.get("updated_parsed")
    if not t:
        return None
    try:
        return datetime(*t[:6], tzinfo=UTC)
    except (TypeError, ValueError):
        return None


def entry_texts(entry: Any) -> tuple[str, str]:
    """(full content, summary) of a feed entry, as plain text."""
    content = max((html_to_text(c.get("value")) for c in entry.get("content") or []), key=len, default="")
    return content, html_to_text(entry.get("summary"))


def cap(text: str, max_chars: int) -> str:
    return text if len(text) <= max_chars else text[:max_chars].rstrip() + " [...]"


# ---------------------------------------------------------------- the reader


def read_feed_account(
    url: str,
    memory: Memory | None,
    platform: str,
    model=None,
    *,
    fetch: Fetch | None = None,
    now: datetime | None = None,
) -> ReadResult:
    """Read the new articles of the site at `url`. `model` is unused (the reader signature is shared)."""
    fetch = fetch or http_fetch
    now = now or datetime.now(UTC)
    stats: dict[str, Any] = {"model_called": False}

    # 1. the feed: cached, else discovered (a cached feed that stopped working is discovered again)
    feed_url = memory.feed_url(url) if memory else None
    parsed = _try_feed(feed_url, fetch) if feed_url else None
    if feed_url and parsed is None and memory:
        memory.forget_feed(url)
    discovered = parsed is None
    if discovered:
        found = discover_feed(url, fetch)
        if found is None:
            stats.update({"feed_url": None, "posts_extracted": 0, "blocked": True})
            return ReadResult(page=AccountPage(blocked=True, blocked_reason="no RSS/Atom feed found"), stats=stats)
        feed_url, parsed = found

    # 2. new, recent entries, newest first
    entries = sorted(parsed.entries, key=lambda e: entry_date(e) or datetime.min.replace(tzinfo=UTC), reverse=True)
    oldest = now - timedelta(days=config.HARCERZ_WEB_MAX_AGE_DAYS)
    robots = Robots(fetch)
    posts: list[Post] = []
    skipped_seen = skipped_old = fetched = 0
    text_from = {"feed": 0, "article": 0, "summary": 0, "title": 0}
    for entry in entries:
        if len(posts) >= config.HARCERZ_WEB_MAX_ARTICLES:
            break
        link = entry.get("link")
        if not link:
            continue
        link = urljoin(feed_url, link)
        date = entry_date(entry)
        if date and date < oldest:
            skipped_old += 1
            continue
        if memory and memory.is_seen_url(link):
            skipped_seen += 1
            continue

        # 3. the text
        content, summary = entry_texts(entry)
        if len(content) >= MIN_FULL_TEXT:
            body, source = content, "feed"
        else:  # a teaser at most: the article page, unless the feed's own text is longer
            article = ""
            if robots.allowed(link):
                fetched += 1
                article = article_text(link, fetch)
            body, source = max([(article, "article"), (content, "feed"), (summary, "summary")], key=lambda o: len(o[0]))
            if not body:
                source = "title"
        text_from[source] += 1
        title = html_to_text(entry.get("title"))
        text = cap("\n\n".join(t for t in (title, body) if t), config.HARCERZ_WEB_MAX_CHARS)
        posted_at = date.astimezone(LOCAL_TZ).strftime("%Y-%m-%dT%H:%M") if date else None
        posts.append(Post(url=link, posted_at=posted_at, text=text or link))

    if discovered and memory:
        memory.remember_feed(url, feed_url)
    stats.update({
        "feed_url": feed_url,
        "feed_discovered": discovered,
        "entries_in_feed": len(parsed.entries),
        "posts_skipped_seen": skipped_seen,
        "posts_skipped_old": skipped_old,
        "articles_fetched": fetched,
        "text_from": text_from,
        "posts_extracted": len(posts),
        "blocked": False,
    })
    return ReadResult(page=AccountPage(posts=posts), stats=stats)
