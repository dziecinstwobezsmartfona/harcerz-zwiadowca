"""Read one account with the reader its platform declares, traced as one unit in LangSmith.

A reader kind is a function (url, memory, platform, model) -> ReadResult. Browser platforms use
read_browser_account: a browser snapshot of unseen posts, then model extraction. Websites use
feeds.read_feed_account: their RSS/Atom feed, no browser and no model. Research searches use
research.read_research_account: PubMed / OpenAlex APIs, no browser and no model.
"""

import logging
from collections.abc import Callable

from langsmith import get_current_run_tree, traceable

from . import platforms
from .browser import snapshot_account
from .extract import extract_posts
from .feeds import read_feed_account
from .memory import Memory
from .models import AccountPage, ReadResult
from .research import read_research_account

__all__ = ["READERS", "AccountPage", "ReadResult", "read_account", "read_browser_account"]

log = logging.getLogger(__name__)


def read_browser_account(url: str, memory: Memory | None, platform: str, model=None) -> ReadResult:
    """Without `memory`, every visible post goes to the model; with it, already-seen posts are skipped."""
    snap = snapshot_account(url, platform=platform, is_seen=memory.is_seen_url if memory else None)

    model_called = bool(snap.chunks) or snap.fallback is not None
    if model_called:
        log.info("extracting %s with the small model...",
                 "the whole page (posts couldn't be separated)" if snap.fallback is not None else f"{len(snap.chunks)} post(s)")
    page = extract_posts(snap, model=model) if model_called else AccountPage()  # nothing new: no model call

    stats = {**snap.stats, "model_called": model_called, "posts_extracted": len(page.posts), "blocked": page.blocked}
    return ReadResult(page=page, stats=stats)


# Reader kinds (Platform.reader) -> reader. tests/test_platforms.py checks every platform's kind is here.
READERS: dict[str, Callable[..., ReadResult]] = {
    "browser": read_browser_account,
    "feed": read_feed_account,
    "research": read_research_account,
}


@traceable(name="read_account")
def read_account(url: str, memory: Memory | None = None, platform: str = "facebook", model=None) -> ReadResult:
    """Read `url` with its platform's reader. ValueError for an unknown platform or reader kind."""
    kind = platforms.get(platform).reader
    reader = READERS.get(kind)
    if reader is None:
        raise ValueError(f"no reader for kind {kind!r} (platform {platform!r})")
    result = reader(url, memory, platform, model=model)
    run = get_current_run_tree()
    if run is not None:
        run.add_metadata({"account_url": url, "platform": platform, "reader": kind, **result.stats})
    return result
