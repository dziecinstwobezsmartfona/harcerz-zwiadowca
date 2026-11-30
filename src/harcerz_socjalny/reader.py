"""Read one account: browser snapshot of unseen posts, then model extraction, traced as one unit in LangSmith"""

from dataclasses import dataclass

from langsmith import get_current_run_tree, traceable

from .browser import snapshot_account
from .extract import extract_posts
from .memory import Memory
from .models import AccountPage


@dataclass
class ReadResult:
    page: AccountPage
    stats: dict


@traceable(name="read_account")
def read_account(url: str, memory: Memory | None = None, platform: str = "facebook", model=None) -> ReadResult:
    """Without `memory`, every visible post goes to the model; with it, already-seen posts are skipped."""
    snap = snapshot_account(url, platform=platform, is_seen=memory.is_seen_url if memory else None)

    model_called = bool(snap.chunks) or snap.fallback is not None
    page = extract_posts(snap, model=model) if model_called else AccountPage()  # nothing new: no model call

    stats = {**snap.stats, "model_called": model_called, "posts_extracted": len(page.posts), "blocked": page.blocked}
    run = get_current_run_tree()
    if run is not None:
        run.add_metadata({"account_url": url, "platform": platform, **stats})
    return ReadResult(page=page, stats=stats)
