"""Browser step: open an account with the agent's saved profile and return only the posts not seen before.

Token savers:
- each post is snapshotted separately, and posts whose link is already in memory are skipped,
- scrolling stops once already-seen posts appear,
- each remaining post is cleaned of interface clutter (see snapshot_filter.py).
"""

import random
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from langsmith import traceable
from playwright.sync_api import Locator, Page, Playwright, sync_playwright

from . import config
from .snapshot_filter import clean_post_snapshot, find_permalink

# "See more" buttons that cut long posts short (English and Polish interface)
SEE_MORE = re.compile(r"^\s*(See more|Zobacz więcej|Wyświetl więcej)\s*$", re.IGNORECASE)

# Stop scrolling once this many already-seen posts are visible. 2, not 1, because a pinned post
# at the top is usually old and already seen, while newer posts can still be below it.
SEEN_POSTS_TO_STOP = 2

# Marks each top-level post block with data-harcerz-post="<n>" and returns its own links
# (links inside comments, which are articles nested in the post, are left out).
MARK_POSTS_JS = """
(root) => {
  root.querySelectorAll('[data-harcerz-post]').forEach(e => e.removeAttribute('data-harcerz-post'));
  let blocks = [...root.querySelectorAll('[role="article"]')]
      .filter(a => !a.parentElement || !a.parentElement.closest('[role="article"]'));
  if (blocks.length === 0) {
    const feed = root.querySelector('[role="feed"]');
    blocks = feed ? [...feed.children] : [];
  }
  return blocks.map((el, i) => {
    el.setAttribute('data-harcerz-post', String(i));
    const isArticle = el.matches('[role="article"]');
    const own = a => { const art = a.closest('[role="article"]'); return isArticle ? art === el : !art; };
    return { idx: i, hrefs: [...el.querySelectorAll('a[href]')].filter(own).map(a => a.href) };
  });
}
"""


@dataclass
class PostChunk:
    permalink: str | None
    text: str  # cleaned snapshot of one post


@dataclass
class AccountSnapshot:
    url: str
    chunks: list[PostChunk] = field(default_factory=list)  # unseen posts, ready for the model
    fallback: str | None = None  # whole-page snapshot when posts couldn't be separated (e.g. a login wall)
    stats: dict = field(default_factory=dict)


def _pause(page: Page, low: float = 2.0, high: float = 5.0) -> None:
    """Wait a random, human-like amount of time"""
    page.wait_for_timeout(random.uniform(low, high) * 1000)


def _expand_see_more(scope: Locator, page: Page, max_clicks: int = 5) -> None:
    """Click 'See more' buttons inside one post so its text is complete."""
    buttons = scope.get_by_role("button", name=SEE_MORE)
    for _ in range(max_clicks):
        if buttons.count() == 0:
            break
        try:
            buttons.first.click(timeout=2000)
            page.wait_for_timeout(random.uniform(300, 900))
        except Exception:  # noqa: BLE001 - a button that vanished or can't be clicked is fine to skip
            break


def _root(page: Page) -> Locator:
    main = page.get_by_role("main")
    return main.first if main.count() > 0 else page.locator("body")


def _mark_posts(page: Page, platform: str) -> list[dict]:
    blocks = _root(page).evaluate(MARK_POSTS_JS)
    for b in blocks:
        b["permalink"] = find_permalink(b["hrefs"], platform)
    return blocks


def _save_debug(page: Page, url: str, raw: str, sent: str) -> None:
    """Save what was on the page and what the model will get, plus a screenshot."""
    config.HARCERZ_DEBUG_DIR.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", url.split("://", 1)[-1]).strip("-")[:80]
    stem = config.HARCERZ_DEBUG_DIR / f"{datetime.now():%Y%m%d-%H%M%S}-{slug}"
    Path(f"{stem}.raw.yaml").write_text(raw, encoding="utf-8")
    Path(f"{stem}.sent.txt").write_text(sent, encoding="utf-8")
    try:
        page.screenshot(path=f"{stem}.png", full_page=False)
    except Exception:  # noqa: BLE001 - the screenshot is only a debugging aid
        pass


def _summary(snap: AccountSnapshot) -> dict:
    """What LangSmith shows for this step: the numbers plus a short preview, not the whole text."""
    preview = snap.chunks[0].text[:800] if snap.chunks else (snap.fallback or "")[:800]
    return {**snap.stats, "preview": preview}


# Headless Chromium says "HeadlessChrome/<version>" in its user-agent, an easy bot signal for Facebook.
# Filled once per process by _user_agent(), so the version always matches the installed browser.
_headless_user_agent: str | None = None


def headed_user_agent(user_agent: str) -> str:
    """The user-agent the same browser sends when it runs with a window."""
    return user_agent.replace("HeadlessChrome/", "Chrome/")


def _user_agent(p: Playwright) -> str | None:
    """None (browser default) for a headed run; for a headless run, the browser's real user-agent minus "Headless".

    Read from a short-lived headless browser without the profile, so the persistent context can start with it.
    """
    global _headless_user_agent
    if not config.HARCERZ_HEADLESS:
        return None
    if _headless_user_agent is None:
        browser = p.chromium.launch(executable_path=config.BROWSER_PATH, headless=True)
        try:
            _headless_user_agent = headed_user_agent(browser.new_page().evaluate("navigator.userAgent"))
        finally:
            browser.close()
    return _headless_user_agent


@traceable(run_type="tool", name="snapshot_account", process_outputs=_summary)
def snapshot_account(
    url: str,
    platform: str = "facebook",
    is_seen: Callable[[str], bool] | None = None,
    max_scrolls: int = 4,
) -> AccountSnapshot:
    """Open `url`, scroll until already-seen posts appear, and return cleaned snapshots of the unseen posts."""
    is_seen = is_seen or (lambda _url: False)
    snap = AccountSnapshot(url=url)

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(config.HARCERZ_PROFILE_DIR),
            executable_path=config.BROWSER_PATH,
            headless=config.HARCERZ_HEADLESS,
            user_agent=_user_agent(p),
            viewport={"width": 1280, "height": 900},
            locale="pl-PL",
        )
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=45_000)
            _pause(page, 3, 6)
            page.keyboard.press("Escape")  # close a pop-up if one appeared
            page.mouse.move(640, 450)

            # 1. scroll only until posts we already know show up
            blocks = _mark_posts(page, platform)
            scrolls, stopped_early = 0, False
            while scrolls < max_scrolls:
                seen_visible = sum(1 for b in blocks if b["permalink"] and is_seen(b["permalink"]))
                if seen_visible >= SEEN_POSTS_TO_STOP:
                    stopped_early = True
                    break
                page.mouse.wheel(0, random.randint(1200, 1800))
                _pause(page)
                scrolls += 1
                blocks = _mark_posts(page, platform)

            # 2. snapshot only the posts not seen before
            raw_parts: list[str] = []
            skipped_seen = 0
            raw_chars = 0
            for b in blocks:
                if b["permalink"] and is_seen(b["permalink"]):
                    skipped_seen += 1
                    continue
                post = page.locator(f'[data-harcerz-post="{b["idx"]}"]')
                _expand_see_more(post, page)
                raw = post.aria_snapshot(timeout=10_000)
                raw_chars += len(raw)
                cleaned = clean_post_snapshot(raw, platform, own_account=url)
                if len(cleaned) < 40:  # empty spacer blocks in the feed
                    continue
                raw_parts.append(raw)
                snap.chunks.append(PostChunk(permalink=b["permalink"], text=cleaned))

            # 3. no separate posts found (login wall, error page, changed layout): send the whole page
            if not blocks:
                raw = _root(page).aria_snapshot(timeout=20_000)
                raw_chars = len(raw)
                raw_parts = [raw]
                snap.fallback = clean_post_snapshot(raw, platform, max_chars=config.MAX_SNAPSHOT_CHARS, own_account=url)

            sent = snap.fallback or "\n\n".join(c.text for c in snap.chunks)
            _save_debug(page, url, "\n\n".join(raw_parts), sent)
            snap.stats = {
                "posts_on_page": len(blocks),
                "posts_skipped_seen": skipped_seen,
                "posts_to_model": len(snap.chunks),
                "scrolls": scrolls,
                "stopped_early": stopped_early,
                "fallback_whole_page": snap.fallback is not None,
                "chars_raw": raw_chars,
                "chars_sent": len(sent),
            }
            return snap
        finally:
            context.close()  # closing properly writes cookies back to the profile
