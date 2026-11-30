"""Stable keys for posts, so the same content is only processed once"""

import hashlib
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# Hosts that are the same site
HOST_ALIASES = {
    "m.facebook.com": "facebook.com",
    "web.facebook.com": "facebook.com",
    "mbasic.facebook.com": "facebook.com",
    "touch.facebook.com": "facebook.com",
    "fb.com": "facebook.com",
    "twitter.com": "x.com",
    "mobile.twitter.com": "x.com",
    "m.youtube.com": "youtube.com",
}

# Facebook adds many changing tracking parameters, so for Facebook we keep ONLY the ones that identify content
FACEBOOK_KEEP_PARAMS = {"story_fbid", "id", "v", "fbid", "set", "multi_permalinks"}

# For other sites, drop known tracking parameters and keep the rest
TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "fbclid", "gclid", "igsh", "igshid", "si", "s", "t", "ref", "ref_src", "feature",
}

MIN_TEXT_FOR_HASH = 60  # shorter texts ("Zapraszamy!") would match unrelated posts


def normalize_url(url: str | None) -> str | None:
    """One standard form per post URL: https, no www/m., no tracking parameters, no fragment, no trailing slash.

    The path is case-sensitive, because Facebook post ids like 'pfbid02Ab...' are case-sensitive.
    """
    if not url or not url.strip():
        return None
    url = url.strip()
    if url.startswith("/"):
        url = "https://www.facebook.com" + url
    if "://" not in url:
        url = "https://" + url

    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    host = HOST_ALIASES.get(host, host)

    params = parse_qsl(parts.query, keep_blank_values=False)
    if host == "facebook.com":
        params = [(k, v) for k, v in params if k in FACEBOOK_KEEP_PARAMS]
    else:
        params = [(k, v) for k, v in params if k.lower() not in TRACKING_PARAMS]

    path = re.sub(r"/+$", "", parts.path) or "/"
    return urlunsplit(("https", host, path, urlencode(sorted(params)), ""))


# First path segments of facebook.com links that are features, not accounts
FACEBOOK_NOT_ACCOUNTS = {
    "about", "ads", "bookmarks", "business", "careers", "dialog", "events", "friends", "fundraisers", "gaming",
    "groups", "hashtag", "help", "home.php", "jobs", "l.php", "legal", "live", "login", "login.php", "marketplace",
    "media", "memories", "messages", "notifications", "permalink.php", "photo", "photo.php", "photos", "places",
    "plugins", "policies", "privacy", "reel", "reels", "saved", "search", "settings", "share", "sharer",
    "sharer.php", "stories", "story.php", "terms", "video.php", "watch",
}
FACEBOOK_USERNAME = re.compile(r"^[A-Za-z0-9.\-]{3,}$")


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
    if first.lower() in FACEBOOK_NOT_ACCOUNTS or not FACEBOOK_USERNAME.match(first):
        return None
    if len(segments) > 1 and not from_posts:
        return None
    if first.isdigit():
        return f"https://facebook.com/profile.php?id={first}"
    return f"https://facebook.com/{first}"


def account_key(url: str | None) -> str:
    """Compare account URLs with this: Facebook usernames are case-insensitive."""
    return (url or "").lower()


def content_hash(text: str | None) -> str | None:
    """Fingerprint of the post text, to catch the same post under a different URL. None if the text is too short."""
    t = (text or "").lower()
    t = re.sub(r"https?://\S+", " ", t)  # links
    t = re.sub(r"[#@][\w.]+", " ", t)  # hashtags and mentions
    t = re.sub(r"[^\w]+", " ", t).strip()  # punctuation, emoji, extra spaces
    if len(t) < MIN_TEXT_FOR_HASH:
        return None
    return hashlib.sha1(t[:600].encode("utf-8")).hexdigest()


def drop_cross_duplicates(items: list[dict]) -> list[dict]:
    """Keep the first of items sharing an item_key or content_hash (e.g. the same post shared by two accounts)."""
    keys: set[str] = set()
    hashes: set[str] = set()
    unique = []
    for it in items:
        h = it.get("content_hash")
        if it["item_key"] in keys or (h and h in hashes):
            continue
        keys.add(it["item_key"])
        if h:
            hashes.add(h)
        unique.append(it)
    return unique
