"""Browser step: open an account with the agent's saved profile and return a text snapshot of its posts"""

import random
import re
from datetime import datetime
from pathlib import Path

from langsmith import traceable
from playwright.sync_api import Page, sync_playwright

from . import config

# "See more" buttons that cut long posts short (English and Polish interface)
SEE_MORE = re.compile(r"^\s*(See more|Zobacz więcej|Wyświetl więcej)\s*$", re.IGNORECASE)


def _pause(page: Page, low: float = 2.0, high: float = 5.0) -> None:
    """Wait a random, human-like amount of time"""
    page.wait_for_timeout(random.uniform(low, high) * 1000)


def _expand_see_more(page: Page, max_clicks: int = 15) -> int:
    """Click 'See more' buttons so long posts are complete. Returns how many were clicked."""
    clicked = 0
    buttons = page.get_by_role("button", name=SEE_MORE)
    while clicked < max_clicks and buttons.count() > 0:
        try:
            buttons.first.click(timeout=2000)
            clicked += 1
            page.wait_for_timeout(random.uniform(300, 900))
        except Exception:  # noqa: BLE001 - a button that vanished or can't be clicked is fine to skip
            break
    return clicked


def _save_debug(page: Page, url: str, snapshot: str) -> Path:
    """Save the snapshot and a screenshot for debugging purposes"""
    config.HARCERZ_DEBUG_DIR.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", url.split("://", 1)[-1]).strip("-")[:80]
    stem = config.HARCERZ_DEBUG_DIR / f"{datetime.now():%Y%m%d-%H%M%S}-{slug}"
    stem.with_suffix(".yaml").write_text(snapshot, encoding="utf-8")
    try:
        page.screenshot(path=str(stem.with_suffix(".png")), full_page=False)
    except Exception:  # noqa: BLE001 - the screenshot is only a debugging aid
        pass
    return stem


def _snapshot_summary(snapshot: str) -> dict:
    """Log a short preview to LangSmith instead of the whole (large) snapshot"""
    return {"chars": len(snapshot), "preview": snapshot[:1500]}


@traceable(run_type="tool", name="snapshot_account", process_outputs=_snapshot_summary)
def snapshot_account(url: str, scrolls: int = 4) -> str:
    """Open `url` in the agent's browser profile, scroll, and return an accessibility snapshot of the posts"""
    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(config.HARCERZ_PROFILE_DIR),
            executable_path=config.BROWSER_PATH,
            headless=config.HARCERZ_HEADLESS,
            viewport={"width": 1280, "height": 900},
            locale="pl-PL",
        )
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=45_000)
            _pause(page, 3, 6)
            page.keyboard.press("Escape")  # close a pop-up if one appeared

            page.mouse.move(640, 450)
            for _ in range(scrolls):
                page.mouse.wheel(0, random.randint(1200, 1800))
                _pause(page)

            _expand_see_more(page)

            main = page.get_by_role("main")
            target = main.first if main.count() > 0 else page.locator("body")
            snapshot = target.aria_snapshot(timeout=20_000)

            _save_debug(page, url, snapshot)
            return snapshot[: config.MAX_SNAPSHOT_CHARS]
        finally:
            context.close()  # closing properly writes cookies back to the profile
