"""Read one account: browser snapshot, then model extraction, traced as one unit in LangSmith"""

from langsmith import get_current_run_tree, traceable

from .browser import snapshot_account
from .extract import extract_posts
from .models import AccountPage


@traceable(name="read_account")
def read_account(url: str) -> AccountPage:
    snapshot = snapshot_account(url)
    page = extract_posts(snapshot, url)

    run = get_current_run_tree()
    if run is not None:
        run.add_metadata({"account_url": url, "posts_found": len(page.posts), "blocked": page.blocked})
    return page
