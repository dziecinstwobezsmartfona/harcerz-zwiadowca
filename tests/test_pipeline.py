"""Pipeline tests with a fake reader, triager, writer and publisher: no browser, model, database or tracing."""

import json
import logging
from datetime import date

import pytest
from langsmith import tracing_context

from harcerz_zwiadowca.analyze import NO_NEWS_HEADLINE
from harcerz_zwiadowca.memory import Memory
from harcerz_zwiadowca.models import AccountPage, Post
from harcerz_zwiadowca.pipeline import run_daily
from harcerz_zwiadowca.reader import ReadResult

TODAY = date(2026, 11, 30)
LONG_A = "Nowe badanie pokazuje, że smartfony w sypialni skracają sen dzieci średnio o czterdzieści minut."
LONG_B = "Szkoły w kolejnym województwie wprowadzają zakaz używania telefonów komórkowych podczas przerw."
DULL = "Życzymy wszystkim obserwującym spokojnego i radosnego weekendu, do zobaczenia w poniedziałek!"

A = "https://www.facebook.com/page-a"
B = "https://www.facebook.com/page-b"


@pytest.fixture(autouse=True)
def no_tracing(monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
    with tracing_context(enabled=False):
        yield


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "memory.db"
    with Memory(path) as m:
        m.add_account("facebook", A, name="Page A")
        m.add_account("facebook", B, name="Page B")
    return path


def fake_reader(pages: dict):
    """pages: account URL -> list of posts, an AccountPage, or an exception to raise."""

    def read(url, memory=None, platform="facebook"):
        key = next(k for k in pages if k.removeprefix("https://www.") in url)
        value = pages[key]
        if isinstance(value, Exception):
            raise value
        page = value if isinstance(value, AccountPage) else AccountPage(posts=value)
        return ReadResult(page=page, stats={"posts_extracted": len(page.posts)})

    return read


def fake_triager(items):
    """Greetings score 2, everything else 9."""
    return [{**it, "relevance": 2 if "weekendu" in it["text"] else 9, "category": "research"} for it in items]


class FakeWriter:
    """One story with all relevant items; remembers what it was given."""

    def __init__(self):
        self.calls = []

    def __call__(self, items, recent_stories, digest_date):
        self.calls.append({"items": items, "recent": recent_stories})
        return {
            "digest_date": digest_date,
            "headline": "Nagłówek",
            "summary": "Podsumowanie",
            "stories": [{"title": f"Historia {digest_date}", "summary": "Opis", "urls": [it["url"] for it in items]}],
            "ideas": [],
            "items": [{"item_key": it["item_key"], "author": it["author"], "url": it["url"]} for it in items],
        }


class FakePublisher:
    """Records what it published; raises while `down` is set."""

    def __init__(self, down=False):
        self.down = down
        self.published = []

    def __call__(self, publication):
        if self.down:
            raise ConnectionError("supabase unreachable")
        self.published.append(publication)
        return "inserted"


@pytest.fixture
def pub():
    return FakePublisher()


def run(db, tmp_path, pages, writer=None, today=TODAY, publisher=None, accounts_loader=None):
    return run_daily(
        accounts_loader=accounts_loader,
        memory_path=db,
        reader=fake_reader(pages),
        triager=fake_triager,
        writer=writer or FakeWriter(),
        publisher=publisher or FakePublisher(),
        outbox_dir=tmp_path / "outbox",
        today=today,
    )


def outbox(tmp_path) -> list[dict]:
    d = tmp_path / "outbox"
    return [json.loads(p.read_text()) for p in sorted(d.glob("*.json"))] if d.exists() else []


def test_happy_path(db, tmp_path, pub):
    pages = {A: [Post(url=f"{A}/posts/pfbid1", text=LONG_A)], B: [Post(url=f"{B}/posts/pfbid2", text=LONG_B)]}
    stats = run(db, tmp_path, pages, publisher=pub)

    assert stats["accounts_ok"] == 2 and stats["new_items"] == 2 and stats["relevant_items"] == 2
    assert stats["published"] and stats["published_to"] == "supabase" and stats["publish_outcome"] == "inserted"
    (digest,) = pub.published
    assert {it["author"] for it in digest["items"]} == {"Page A", "Page B"}
    assert digest["stats"]["run_id"] == stats["run_id"] and digest["stats"]["new_items"] == 2
    assert "langsmith_trace_url" in digest and outbox(tmp_path) == []
    with Memory(db) as m:
        assert m.seen_count() == 2
        assert m.recent_runs(1)[0]["status"] == "ok"
        assert [s["title"] for s in m.recent_stories(before="2026-12-01")] == ["Historia 2026-11-30"]
        rows = m.db.execute("SELECT relevance, published_on FROM seen_items").fetchall()
        assert {tuple(r) for r in rows} == {(9, "2026-11-30")}


def test_only_relevant_items_reach_the_writer(db, tmp_path):
    writer = FakeWriter()
    stats = run(db, tmp_path, {A: [Post(url=f"{A}/posts/pfbid1", text=LONG_A)], B: [Post(url=f"{B}/posts/pfbid2", text=DULL)]}, writer)

    assert stats["new_items"] == 2 and stats["relevant_items"] == 1
    assert [it["author"] for it in writer.calls[0]["items"]] == ["Page A"]
    with Memory(db) as m:  # the dull post is remembered too, with its score, but not as published
        rows = m.db.execute("SELECT author, relevance, published_on FROM seen_items ORDER BY author").fetchall()
        assert [tuple(r) for r in rows] == [("Page A", 9, "2026-11-30"), ("Page B", 2, None)]


def test_nothing_relevant_publishes_no_news(db, tmp_path, pub):
    writer = FakeWriter()
    stats = run(db, tmp_path, {A: [Post(url=f"{A}/posts/pfbid1", text=DULL)], B: []}, writer, publisher=pub)

    assert stats["published"] and stats["relevant_items"] == 0
    assert writer.calls == []
    (digest,) = pub.published
    assert digest["headline"] == NO_NEWS_HEADLINE and digest["items"] == []
    assert "Sprawdzone konta: 2 z 2. Nowe posty: 1." in digest["summary"]


def test_recent_stories_reach_the_writer(db, tmp_path):
    run(db, tmp_path, {A: [Post(url=f"{A}/posts/pfbid1", text=LONG_A)], B: []}, today=date(2026, 11, 29))
    writer = FakeWriter()
    run(db, tmp_path, {A: [], B: [Post(url=f"{B}/posts/pfbid2", text=LONG_B)]}, writer)

    assert [s["title"] for s in writer.calls[0]["recent"]] == ["Historia 2026-11-29"]


def test_a_later_run_the_same_day_sees_the_days_stories(db, tmp_path):
    run(db, tmp_path, {A: [Post(url=f"{A}/posts/pfbid1", text=LONG_A)], B: []})
    writer = FakeWriter()
    run(db, tmp_path, {A: [], B: [Post(url=f"{B}/posts/pfbid2", text=LONG_B)]}, writer)  # same day, later
    assert [s["title"] for s in writer.calls[0]["recent"]] == [f"Historia {TODAY.isoformat()}"]
    assert [it["url"] for it in writer.calls[0]["items"]] == [f"{B}/posts/pfbid2"]  # only what's new since the first run


def test_failing_accounts_dont_stop_the_run(db, tmp_path, pub):
    pages = {A: AccountPage(blocked=True, blocked_reason="login wall"), B: RuntimeError("browser crashed")}
    stats = run(db, tmp_path, pages, publisher=pub)

    assert stats["accounts_failed"] == 2 and len(stats["errors"]) == 2
    assert stats["published"]  # a no-news digest that says the accounts couldn't be read
    (digest,) = pub.published
    assert digest["headline"] == NO_NEWS_HEADLINE and "Nie udało się odczytać" in digest["summary"]
    with Memory(db) as m:
        assert all(a["fail_count"] == 1 for a in m.list_accounts())
        assert m.recent_runs(1)[0]["status"] == "ok"


def test_one_failure_others_still_read(db, tmp_path):
    stats = run(db, tmp_path, {A: RuntimeError("boom"), B: [Post(url=f"{B}/posts/pfbid2", text=LONG_B)]})
    assert stats["accounts_ok"] == 1 and stats["new_items"] == 1 and stats["published"]


def test_second_run_publishes_no_news(db, tmp_path, pub):
    pages = {A: [Post(url=f"{A}/posts/pfbid1", text=LONG_A)], B: []}
    run(db, tmp_path, pages, publisher=pub)
    stats = run(db, tmp_path, pages, publisher=pub)

    # The publisher gets both; SupabasePublisher keeps the first (a no-news digest never replaces one)
    assert stats["new_items"] == 0 and stats["published"]
    first, second = pub.published
    assert len(first["items"]) == 1
    assert second["headline"] == NO_NEWS_HEADLINE and second["items"] == []
    with Memory(db) as m:
        assert [r["status"] for r in m.recent_runs(2)] == ["ok", "ok"]


def test_same_post_on_two_accounts_kept_once(db, tmp_path):
    stats = run(db, tmp_path, {A: [Post(url=f"{A}/posts/pfbid1", text=LONG_A)], B: [Post(url=f"{B}/posts/pfbid9", text=LONG_A)]})
    assert stats["new_items"] == 1


def test_crash_marks_run_failed(db, tmp_path, monkeypatch):
    monkeypatch.setattr(Memory, "filter_unseen", lambda *a, **k: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        run(db, tmp_path, {A: [Post(url=f"{A}/posts/pfbid1", text=LONG_A)], B: []})
    with Memory(db) as m:
        assert m.recent_runs(1)[0]["status"] == "failed"
        assert m.seen_count() == 0


def test_supabase_down_queues_the_digest(db, tmp_path):
    stats = run(db, tmp_path, {A: [Post(url=f"{A}/posts/pfbid1", text=LONG_A)], B: []}, publisher=FakePublisher(down=True))

    assert stats["published"] and stats["published_to"].startswith("outbox:")
    assert stats["publish_outcome"] is None and "supabase unreachable" in stats["publish_errors"][0]
    (queued,) = outbox(tmp_path)
    assert len(queued["items"]) == 1 and queued["stats"]["run_id"] == stats["run_id"]
    with Memory(db) as m:  # queued counts as published: the post is not analysed again
        rows = m.db.execute("SELECT published_on FROM seen_items").fetchall()
        assert [tuple(r) for r in rows] == [("2026-11-30",)]
        assert m.recent_runs(1)[0]["status"] == "ok"


def test_next_run_sends_the_queue_first(db, tmp_path, pub):
    run(db, tmp_path, {A: [Post(url=f"{A}/posts/pfbid1", text=LONG_A)], B: []}, today=date(2026, 11, 29),
        publisher=FakePublisher(down=True))
    stats = run(db, tmp_path, {A: [], B: [Post(url=f"{B}/posts/pfbid2", text=LONG_B)]}, publisher=pub)

    assert [d["digest_date"] for d in pub.published] == ["2026-11-29", "2026-11-30"]
    assert len(stats["outbox_flushed"]) == 1 and stats["published_to"] == "supabase"
    assert outbox(tmp_path) == []


def test_still_down_keeps_both_in_order(db, tmp_path):
    down = FakePublisher(down=True)
    run(db, tmp_path, {A: [Post(url=f"{A}/posts/pfbid1", text=LONG_A)], B: []}, today=date(2026, 11, 29), publisher=down)
    run(db, tmp_path, {A: [], B: [Post(url=f"{B}/posts/pfbid2", text=LONG_B)]}, publisher=down)

    assert [d["digest_date"] for d in outbox(tmp_path)] == ["2026-11-29", "2026-11-30"]


def test_account_checks_are_published(db, tmp_path, pub):
    pages = {
        A: [Post(url=f"{A}/posts/pfbid1", text=LONG_A), Post(url=f"{A}/posts/pfbid3", text=DULL)],
        B: RuntimeError("boom"),
    }
    run(db, tmp_path, pages, publisher=pub)

    (digest,) = pub.published
    checks = {c["account_url"]: c for c in digest["account_checks"]}
    assert checks["https://facebook.com/page-a"] | {"checked_at": None} == {
        "platform": "facebook", "account_url": "https://facebook.com/page-a", "checked_at": None,
        "status": "ok", "new_posts": 2, "relevant_posts": 1, "digest_items": 1,
    }
    assert checks["https://facebook.com/page-a"]["checked_at"].startswith("20")
    assert checks["https://facebook.com/page-b"]["status"] == "error"
    assert checks["https://facebook.com/page-b"]["new_posts"] == 0


def test_accounts_come_from_supabase(db, tmp_path, pub):
    remote = [
        {"platform": "facebook", "url": A, "name": "Page A", "status": "paused", "source": "seed", "note": None},
        {"platform": "facebook", "url": B, "name": "Page B", "status": "active", "source": "seed", "note": None},
    ]
    pages = {A: [Post(url=f"{A}/posts/pfbid1", text=LONG_A)], B: [Post(url=f"{B}/posts/pfbid2", text=LONG_B)]}
    stats = run(db, tmp_path, pages, publisher=pub, accounts_loader=lambda: remote)

    assert stats["accounts_source"] == "supabase"
    assert stats["accounts_selected"] == 1  # Page A is paused in Supabase


def test_supabase_down_uses_the_local_accounts(db, tmp_path, pub):
    def down():
        raise ConnectionError("supabase unreachable")

    stats = run(db, tmp_path, {A: [], B: []}, publisher=pub, accounts_loader=down)
    assert stats["accounts_source"] == "local (supabase unreachable)" and stats["accounts_selected"] == 2


def test_mentions_in_relevant_posts_are_remembered(db, tmp_path):
    fund = {"name": "Fundacja X", "url": "https://www.facebook.com/FundacjaX"}
    other = {"name": "Kawiarnia", "url": "https://www.facebook.com/kawiarnia"}
    pages = {
        A: [Post(url=f"{A}/posts/pfbid1", text=LONG_A, mentioned_accounts=[fund])],
        B: [Post(url=f"{B}/posts/pfbid2", text=DULL, mentioned_accounts=[other])],
    }
    run(db, tmp_path, pages)
    with Memory(db) as m:
        assert [r["account_url"] for r in m.recent_mentions("2026-11-01")] == ["https://facebook.com/FundacjaX"]


def test_progress_is_logged(db, tmp_path, caplog):
    pages = {A: [Post(url=f"{A}/posts/pfbid1", text=LONG_A)], B: AccountPage(blocked=True, blocked_reason="login wall")}
    with caplog.at_level(logging.INFO, logger="harcerz_zwiadowca"):
        run(db, tmp_path, pages)
    lines = [r.getMessage() for r in caplog.records]
    assert "selected 2 account(s) (limit 50): facebook 2" in lines
    assert "[1/2] reading Page A (facebook)" in lines and "[1/2] ok: 1 post(s), no model call" in lines
    assert "[2/2] blocked: login wall" in lines
    assert "dedupe: 1 post(s) read, 1 new (0 duplicate across accounts)" in lines
    assert "triage: 1 of 1 item(s) relevant (>= 8)" in lines
    assert any(line.startswith("publish: supabase (inserted)") for line in lines)
    assert "remember: 1 item(s) marked as seen, 0 lead(s) for discovery" in lines


def test_read_summary_covers_every_reader():
    from harcerz_zwiadowca.pipeline import read_summary

    assert read_summary({"posts_extracted": 3, "posts_skipped_seen": 2, "posts_on_page": 9, "scrolls": 1,
                         "model_called": True}) == "3 post(s), 2 seen skipped, 9 on page, 1 scroll(s), model called"
    assert read_summary({"posts_extracted": 1, "feed_url": "https://example.org/feed", "feed_discovered": False,
                         "articles_fetched": 1}) == \
        "1 post(s), feed https://example.org/feed (cached), 1 article(s) fetched, no model call"
    assert read_summary({"posts_extracted": 1, "method": "listing", "listing_url": "https://example.org/news",
                         "articles_found": 4, "articles_fetched": 1, "model_called": True}) == \
        "1 post(s), no feed: listing page https://example.org/news, 4 article link(s), 1 article(s) fetched, model called"
    assert read_summary({"posts_extracted": 2, "source": "pubmed", "results": 5, "preprints": 1}) == \
        "2 post(s), pubmed: 5 result(s), 1 preprint(s), no model call"
