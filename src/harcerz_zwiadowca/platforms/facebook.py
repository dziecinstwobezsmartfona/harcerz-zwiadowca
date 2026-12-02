"""Facebook: pages and profiles read in the browser with the agent's logged-in profile."""

import re
from urllib.parse import parse_qs, parse_qsl, urlsplit

from ..dedupe import normalize_url
from .base import BrowserSpec, Platform

# First path segments of facebook.com links that are features, not accounts
NOT_ACCOUNTS = {
    "about", "ads", "bookmarks", "business", "careers", "dialog", "events", "friends", "fundraisers", "gaming",
    "groups", "hashtag", "help", "home.php", "jobs", "l.php", "legal", "live", "login", "login.php", "marketplace",
    "media", "memories", "messages", "notifications", "permalink.php", "photo", "photo.php", "photos", "places",
    "plugins", "policies", "privacy", "reel", "reels", "saved", "search", "settings", "share", "sharer",
    "sharer.php", "stories", "story.php", "terms", "video.php", "watch",
}
USERNAME = re.compile(r"^[A-Za-z0-9.\-]{3,}$")

POST_LINK = re.compile(
    r"facebook\.com/(?:[^?#]*/)?(?:posts|videos|reel|permalink\.php|story\.php)\b"
    r"|story_fbid=|facebook\.com/reel/|facebook\.com/watch/?\?v=|facebook\.com/photo/?\?fbid="
)


def account_url_from_link(url: str | None, *, from_posts: bool = True) -> str | None:
    """The normalized URL of the Facebook account a link belongs to, or None if it isn't an account's link.

    facebook.com/SomePage, profile.php?id=N, people/Name/N and pages/Name/N are account links.
    With `from_posts`, links to an account's content (facebook.com/SomePage/posts/...) also give the account.
    Groups, events, hashtags, photos and other features give None.
    """
    norm = normalize_url(url)
    if not norm:
        return None
    parts = urlsplit(norm)
    if parts.hostname != "facebook.com":
        return None
    segments = [s for s in parts.path.split("/") if s]
    if not segments:
        return None
    first = segments[0]
    if first == "profile.php":
        page_id = dict(parse_qsl(parts.query)).get("id")
        return f"https://facebook.com/profile.php?id={page_id}" if page_id and page_id.isdigit() else None
    if first in ("people", "pages"):
        page_id = segments[2] if len(segments) > 2 else None
        return f"https://facebook.com/profile.php?id={page_id}" if page_id and page_id.isdigit() else None
    if first.lower() in NOT_ACCOUNTS or not USERNAME.match(first):
        return None
    if len(segments) > 1 and not from_posts:
        return None
    if first.isdigit():
        return f"https://facebook.com/profile.php?id={first}"
    return f"https://facebook.com/{first}"


# ---------------------------------------------------------------- browser

# Marks each top-level post block with data-harcerz-post="<n>" and returns its own links
# (links inside comments, which are articles nested in the post, are left out).
MARK_POSTS_JS = """
(root) => {
  root.querySelectorAll('[data-harcerz-post]').forEach(e => e.removeAttribute('data-harcerz-post'));
  let blocks = [...root.querySelectorAll('[role="article"]')]
      .filter(a => !a.parentElement || !a.parentElement.closest('[role="article"]'));
  if (blocks.length === 0) {
    const feed = root.querySelector('[role="feed"]');
    blocks = feed ? [...feed.children] : [];
  }
  return blocks.map((el, i) => {
    el.setAttribute('data-harcerz-post', String(i));
    const isArticle = el.matches('[role="article"]');
    const own = a => { const art = a.closest('[role="article"]'); return isArticle ? art === el : !art; };
    return { idx: i, hrefs: [...el.querySelectorAll('a[href]')].filter(own).map(a => a.href) };
  });
}
"""

# "See more" buttons that cut long posts short (English and Polish interface)
SEE_MORE = re.compile(r"^\s*(See more|Zobacz więcej|Wyświetl więcej)\s*$", re.IGNORECASE)

# Facebook interface text that isn't part of a post (Polish and English)
NOISE_TEXT = re.compile(
    r"^- text: \"?("
    r"[·•|\s]*"
    r"|\d[\d\s.,]*\s*(tys\.|mln|K|M)?"
    r"|Wszystkie reakcje:?.*|All reactions:?.*"
    r"|(Komentarze|Komentarz|Comments?|Udostępnienia|Shares?)\s*:?\s*\d*"
    r"|Lubię to!?|Like|Odpowiedz|Reply|Udostępnij|Share|Najtrafniejsze|Most relevant"
    r"|Napisz komentarz.*|Write a comment.*|Zobacz więcej komentarzy|View more comments"
    r"|Obserwuj|Follow|Śledź"
    r")\"?$",
    re.IGNORECASE,
)


def unwrap_redirect(url: str) -> str:
    """Facebook wraps external links as l.facebook.com/l.php?u=<real link>."""
    parts = urlsplit(url)
    if parts.hostname and parts.hostname.startswith("l.") and parts.path.endswith("/l.php"):
        real = parse_qs(parts.query).get("u")
        if real:
            return real[0]
    return url


FACEBOOK = Platform(
    name="facebook",
    hosts=("facebook.com", "fb.com", "fb.watch"),
    reader="browser",
    example="https://facebook.com/FundacjaICO",
    account_url=account_url_from_link,
    post_link=POST_LINK,
    search_targets="Facebook pages of organizations, researchers, experts, journalists, schools, parent initiatives "
    "and public institutions",
    search_filter="site:facebook.com",
    title_suffixes=(" | Facebook", " - Facebook", " – Facebook", " · Facebook"),
    browser=BrowserSpec(mark_posts_js=MARK_POSTS_JS, see_more=SEE_MORE, noise_text=NOISE_TEXT, unwrap_redirect=unwrap_redirect),
)
