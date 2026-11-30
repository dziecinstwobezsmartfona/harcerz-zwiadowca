"""Pipeline tests with a fake reader, triager and writer: no browser, no model, no tracing."""

import json
from datetime import date

import pytest
from langsmith import tracing_context

from harcerz_socjalny.analyze import NO_NEWS_HEADLINE
from harcerz_socjalny.memory import Memory
from harcerz_socjalny.models import AccountPage, Post
from harcerz_socjalny.pipeline import run_daily
from harcerz_socjalny.reader import ReadResult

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


def run(db, tmp_path, pages, writer=None, today=TODAY):
    return run_daily(
        memory_path=db,
        reader=fake_reader(pages),
        triager=fake_triager,
        writer=writer or FakeWriter(),
        digest_dir=tmp_path / "digests",
        today=today,
    )


def digests(tmp_path) -> list[dict]:
    return [json.loads(p.read_text()) for p in sorted((tmp_path / "digests").iterdir())]


def test_happy_path(db, tmp_path):
    stats = run(db, tmp_path, {A: [Post(url=f"{A}/posts/pfbid1", text=LONG_A)], B: [Post(url=f"{B}/posts/pfbid2", text=LONG_B)]})

    assert stats["accounts_ok"] == 2 and stats["new_items"] == 2 and stats["relevant_items"] == 2
    assert stats["published"]
    digest = json.loads((tmp_path / "digests" / f"2026-11-30_run{stats['run_id']}.json").read_text())
    assert {it["author"] for it in digest["items"]} == {"Page A", "Page B"}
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


def test_nothing_relevant_publishes_no_news(db, tmp_path):
    writer = FakeWriter()
    stats = run(db, tmp_path, {A: [Post(url=f"{A}/posts/pfbid1", text=DULL)], B: []}, writer)

    assert stats["published"] and stats["relevant_items"] == 0
    assert writer.calls == []
    (digest,) = digests(tmp_path)
    assert digest["headline"] == NO_NEWS_HEADLINE and digest["items"] == []
    assert "Sprawdzone konta: 2 z 2. Nowe posty: 1." in digest["summary"]


def test_recent_stories_reach_the_writer(db, tmp_path):
    run(db, tmp_path, {A: [Post(url=f"{A}/posts/pfbid1", text=LONG_A)], B: []}, today=date(2026, 11, 29))
    writer = FakeWriter()
    run(db, tmp_path, {A: [], B: [Post(url=f"{B}/posts/pfbid2", text=LONG_B)]}, writer)

    assert [s["title"] for s in writer.calls[0]["recent"]] == ["Historia 2026-11-29"]


def test_failing_accounts_dont_stop_the_run(db, tmp_path):
    pages = {A: AccountPage(blocked=True, blocked_reason="login wall"), B: RuntimeError("browser crashed")}
    stats = run(db, tmp_path, pages)

    assert stats["accounts_failed"] == 2 and len(stats["errors"]) == 2
    assert stats["published"]  # a no-news digest that says the accounts couldn't be read
    (digest,) = digests(tmp_path)
    assert digest["headline"] == NO_NEWS_HEADLINE and "Nie udało się odczytać" in digest["summary"]
    with Memory(db) as m:
        assert all(a["fail_count"] == 1 for a in m.list_accounts())
        assert m.recent_runs(1)[0]["status"] == "ok"


def test_one_failure_others_still_read(db, tmp_path):
    stats = run(db, tmp_path, {A: RuntimeError("boom"), B: [Post(url=f"{B}/posts/pfbid2", text=LONG_B)]})
    assert stats["accounts_ok"] == 1 and stats["new_items"] == 1 and stats["published"]


def test_second_run_publishes_no_news(db, tmp_path):
    pages = {A: [Post(url=f"{A}/posts/pfbid1", text=LONG_A)], B: []}
    run(db, tmp_path, pages)
    stats = run(db, tmp_path, pages)

    assert stats["new_items"] == 0 and stats["published"]
    first, second = digests(tmp_path)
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
