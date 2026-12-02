"""Websites and blogs: one account = one site, read through its RSS/Atom feed (feeds.py).

Web is the catch-all platform: it owns every link no other platform owns (platforms.for_link).
"""

from urllib.parse import urlsplit

from ..dedupe import normalize_url
from .base import Platform

# One host, many authors: the account is host/@name
SHARED_HOSTS = {"medium.com", "substack.com"}

# Hosts (and their subdomains) that are never sites to follow: leads to them are dropped and add_account rejects them.
# Extend as noise shows up.
NOT_SITES = {
    # national news portals: clickbait, too broad to follow (decision of 2026-12-01)
    "onet.pl", "wp.pl", "interia.pl", "gazeta.pl", "o2.pl", "money.pl", "natemat.pl", "fakt.pl", "se.pl",
    "pudelek.pl", "plotek.pl",
    # social networks and video (Facebook has its own platform; the others aren't supported yet)
    "facebook.com", "fb.com", "fb.watch", "instagram.com", "x.com", "twitter.com", "linkedin.com", "tiktok.com",
    "youtube.com", "youtu.be", "threads.net", "bsky.app", "pinterest.com", "reddit.com", "t.me", "whatsapp.com",
    "vimeo.com", "spotify.com",
    # link shorteners
    "bit.ly", "tinyurl.com", "t.co", "goo.gl", "ow.ly", "buff.ly", "lnkd.in", "linktr.ee",
    # search, reference, stores, file hosting, petitions and fundraising
    "google.com", "google.pl", "bing.com", "wikipedia.org", "amazon.com", "amazon.pl", "allegro.pl", "empik.com",
    "apps.apple.com", "play.google.com", "drive.google.com", "docs.google.com", "forms.gle", "dropbox.com",
    "change.org", "zrzutka.pl", "pomagam.pl", "gofundme.com", "patronite.pl", "buycoffee.to",
    # research infrastructure: single papers, not sites to follow (searches are the research platform's accounts)
    "doi.org", "ncbi.nlm.nih.gov", "researchgate.net", "academia.edu", "semanticscholar.org", "scholar.archive.org",
}


def _not_a_site(host: str) -> bool:
    return any(host == h or host.endswith("." + h) for h in NOT_SITES)


def site_url(url: str | None, *, from_posts: bool = True) -> str | None:
    """The site a link belongs to: https://<host>/, or https://<host>/@name on shared hosts (medium.com, substack.com).

    With `from_posts`, links to pages on the site (articles) also give the site; without it, only the site's own root.
    None for non-http links, hosts in NOT_SITES and hosts without a dot.
    """
    raw = (url or "").strip()
    scheme = raw.split("/", 1)[0]
    if ":" in scheme and scheme.lower() not in ("http:", "https:"):
        return None  # mailto:, tel:, javascript:, ...
    norm = normalize_url(raw)
    if not norm:
        return None
    parts = urlsplit(norm)
    host = parts.hostname or ""
    if "." not in host or _not_a_site(host):
        return None
    segments = [s for s in parts.path.split("/") if s]
    if host in SHARED_HOSTS:
        if not segments or not segments[0].startswith("@") or len(segments[0]) < 2:
            return None
        base, rest = f"https://{host}/{segments[0]}", segments[1:]
    else:
        base, rest = f"https://{host}/", segments  # with the slash: normalize_url's form, so sync keeps it
    if rest and not from_posts:
        return None
    return base


WEB = Platform(
    name="web",
    hosts=(),
    reader="feed",
    example="https://example.org/",
    account_url=site_url,
    catch_all=True,
    search_targets="blogs, newsletters (for example on Substack) and websites of organizations, research centres, "
    "experts, specialised media and public institutions (not general news portals)",
    # discovery checks a web candidate's kind first (discovery.check_site), then triages it like any account
)
