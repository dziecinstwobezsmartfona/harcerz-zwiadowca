"""Registry of the platforms the agent can read. A new platform = a module here (+ a reader kind in reader.py).

Stdlib only (the API imports it through accounts.py); readers are looked up in reader.py, never from here.
"""

from urllib.parse import urlsplit

from ..dedupe import normalize_url
from .base import BrowserSpec, Platform
from .facebook import FACEBOOK
from .research import RESEARCH
from .web import WEB

__all__ = ["BrowserSpec", "Platform", "account_url", "for_link", "get", "names"]

_REGISTRY: dict[str, Platform] = {p.name: p for p in (FACEBOOK, RESEARCH, WEB)}


def names() -> tuple[str, ...]:
    return tuple(_REGISTRY)


def get(name: str) -> Platform:
    platform = _REGISTRY.get((name or "").strip().lower())
    if platform is None:
        raise ValueError(f"unsupported platform {name!r}, expected one of {names()}")
    return platform


def for_link(url: str | None) -> Platform | None:
    """The platform a link belongs to: the one owning its host, else the catch-all (web). None without a host."""
    norm = normalize_url(url)
    host = urlsplit(norm).hostname if norm else None
    if not host:
        return None
    specific = next((p for p in _REGISTRY.values() if not p.catch_all and p.owns_host(host)), None)
    return specific or next((p for p in _REGISTRY.values() if p.catch_all), None)


def account_url(platform: str, url: str | None) -> str:
    """The URL an account is stored under: the platform's own account rule (facebook.com/X/posts/1 -> facebook.com/X).
    Raises ValueError for an unknown platform or a link that isn't an account."""
    p = get(platform)
    key = p.account_url(url)
    if key and p.catch_all and for_link(key) is not p:
        key = None  # e.g. a facebook.com link is never a web account
    if not key:
        raise ValueError(f"not a {platform} account URL: {url!r}")
    return key
