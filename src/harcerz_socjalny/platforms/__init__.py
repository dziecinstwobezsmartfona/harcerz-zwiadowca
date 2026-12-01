"""Registry of the platforms the agent can read. A new platform = a module here + a reader kind in reader.py.

Stdlib only (the API imports it through accounts.py); readers are looked up in reader.py, never from here.
"""

from urllib.parse import urlsplit

from ..dedupe import normalize_url
from .base import BrowserSpec, Platform
from .facebook import FACEBOOK

__all__ = ["BrowserSpec", "Platform", "account_url", "for_link", "get", "names"]

_REGISTRY: dict[str, Platform] = {p.name: p for p in (FACEBOOK,)}


def names() -> tuple[str, ...]:
    return tuple(_REGISTRY)


def get(name: str) -> Platform:
    platform = _REGISTRY.get((name or "").strip().lower())
    if platform is None:
        raise ValueError(f"unsupported platform {name!r}, expected one of {names()}")
    return platform


def for_link(url: str | None) -> Platform | None:
    """The platform a link belongs to, or None (e.g. an external website)."""
    norm = normalize_url(url)
    if not norm:
        return None
    host = urlsplit(norm).hostname
    return next((p for p in _REGISTRY.values() if p.owns_host(host)), None)


def account_url(platform: str, url: str | None) -> str:
    """The URL an account is stored under: the platform's own account rule (facebook.com/X/posts/1 -> facebook.com/X).
    Raises ValueError for an unknown platform or a link that isn't an account."""
    key = get(platform).account_url(url)
    if not key:
        raise ValueError(f"not a {platform} account URL: {url!r}")
    return key
