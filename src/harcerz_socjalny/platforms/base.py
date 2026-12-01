"""What a platform adapter declares. Pure data and stdlib functions: the API imports this, so no agent packages."""

import re
from collections.abc import Callable
from dataclasses import dataclass


def _no_redirect(url: str) -> str:
    return url


@dataclass(frozen=True)
class BrowserSpec:
    """How the browser engine (browser.py, snapshot_filter.py) finds and cleans posts on this site."""

    # JS run on the page's main element: marks each top-level post block with data-harcerz-post="<n>" and
    # returns [{"idx": n, "hrefs": [the post's own links]}]
    mark_posts_js: str
    see_more: re.Pattern  # names of "See more" buttons that cut long posts short
    noise_text: re.Pattern  # snapshot lines with interface text that isn't part of a post
    unwrap_redirect: Callable[[str], str] = _no_redirect  # the site's link wrapper -> the real link


@dataclass(frozen=True)
class Platform:
    name: str  # the value stored in accounts.platform
    hosts: tuple[str, ...]  # sites that belong to the platform (subdomains included); used by for_link()
    reader: str  # reader kind, a key of reader.READERS ("browser", "feed")
    example: str  # an account URL in the stored form (docs and the contract test in tests/test_platforms.py)
    # link -> the normalized URL of the account it belongs to, or None. With from_posts=False, links to an
    # account's content (posts, videos) give None.
    account_url: Callable[..., str | None]
    post_link: re.Pattern | None = None  # what a post's own permalink looks like
    # discovery's web search: what to look for (put into the query-writing prompt; None: not searched) and the
    # filter added to each query (None: no filter, hits go through account_url)
    search_targets: str | None = None
    search_filter: str | None = None
    title_suffixes: tuple[str, ...] = ()  # stripped from search result titles ("Fundacja X | Facebook")
    browser: BrowserSpec | None = None  # required when reader == "browser"
    catch_all: bool = False  # owns every link no other platform owns (websites); hosts stays empty
    discoverable: bool = True  # discovery may propose accounts found in mentions (False: leads are only recorded)

    def owns_host(self, host: str | None) -> bool:
        host = (host or "").lower()
        return any(host == h or host.endswith("." + h) for h in self.hosts)
