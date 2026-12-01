"""Shrink page snapshots before they reach the model: find post links, drop clutter, flatten the outline."""

import re
from urllib.parse import urlsplit

from . import platforms
from .dedupe import account_key, normalize_url

MAX_POST_CHARS = 3000  # per post, after cleaning

# Container roles that carry no content of their own: drop the line, keep what's inside
CONTAINER_LINE = re.compile(r"^- (generic|group|list|listitem|region|separator|toolbar|none|presentation):?$")

IMG_WITH_TEXT = re.compile(r"tekst|text", re.IGNORECASE)


def is_post_link(url: str, platform: str = "facebook") -> bool:
    pattern = platforms.get(platform).post_link
    return bool(pattern and pattern.search(url) and "comment_id" not in url)


def find_permalink(hrefs: list[str], platform: str = "facebook") -> str | None:
    """The first link that looks like the post's own permalink."""
    return next((h for h in hrefs if is_post_link(h, platform)), None)


def _clean_url(url: str, platform: str, own_account: str | None = None) -> str | None:
    """Keep post links (shortened), links to other accounts (for discovery) and external links;
    drop links to the account itself, hashtags, menus..."""
    site = platforms.get(platform)
    url = site.browser.unwrap_redirect(url.strip().strip('"'))
    if url.startswith("/"):
        url = f"https://{site.hosts[0]}{url}"
    if site.owns_host(urlsplit(url).hostname) and not is_post_link(url, platform):
        account = site.account_url(url, from_posts=False)
        if not account or account_key(account) == account_key(own_account):
            return None
        return account
    if not url.startswith("http"):
        return None  # '#', 'javascript:' and similar
    return normalize_url(url)


def clean_post_snapshot(
    snapshot: str, platform: str = "facebook", max_chars: int = MAX_POST_CHARS, own_account: str | None = None
) -> str:
    """Turn one post's accessibility snapshot into a short, flat list of lines with only what matters.

    Removes: comments (articles nested in the post), buttons, plain images, interface text, counters,
    links to the account itself (`own_account`) and to hashtags, empty containers.
    Shortens post links and links to other accounts, and unwraps external links.
    """
    site = platforms.get(platform)
    noise_text = site.browser.noise_text
    own_account = site.account_url(own_account) if own_account else None
    out: list[str] = []
    skip_deeper_than: int | None = None  # while set, lines indented deeper than this are skipped
    root_indent: int | None = None

    for raw in snapshot.splitlines():
        if not raw.strip():
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        line = raw.strip()

        if skip_deeper_than is not None:
            if indent > skip_deeper_than:
                continue
            skip_deeper_than = None
        if root_indent is None:
            root_indent = indent

        # whole subtrees to drop
        if line.startswith("- article") and indent > root_indent:  # a comment inside the post
            skip_deeper_than = indent
            continue
        if line.startswith("- button"):
            skip_deeper_than = indent
            continue
        if line.startswith("- img"):
            if IMG_WITH_TEXT.search(line):  # keep auto-generated "image may contain text: ..." descriptions
                out.append(line[:300])
            skip_deeper_than = indent
            continue

        # single lines
        if line.startswith("- /url:"):
            url = _clean_url(line.removeprefix("- /url:"), platform, own_account)
            if url:
                out.append(f"- /url: {url}")
            continue
        if CONTAINER_LINE.match(line) or noise_text.match(line):
            continue
        out.append(line.removesuffix(":") if line.endswith(":") else line)

    text = "\n".join(out)
    return text if len(text) <= max_chars else text[:max_chars] + "\n[...]"
