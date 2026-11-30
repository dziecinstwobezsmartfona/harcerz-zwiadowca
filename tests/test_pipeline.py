"""Pipeline tests with a fake reader: no browser, no model, no tracing."""

import json
from datetime import date

import pytest
from langsmith import tracing_context

from harcerz_socjalny.memory import Memory
from harcerz_socjalny.models import AccountPage, Post
from harcerz_socjalny.pipeline import run_daily
from harcerz_socjalny.reader import ReadResult

TODAY = date(2026, 11, 30)
LONG_A = "Nowe badanie pokazuje, że smartfony w sypialni skracają sen dzieci średnio o czterdzieści minut."
LONG_B = "Szkoły w kolejnym województwie wprowadzają zakaz używania telefonów komórkowych podczas przerw."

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


def run(db, tmp_path, pages):
    return run_daily(memory_path=db, reader=fake_reader(pages), digest_dir=tmp_path / "digests", today=TODAY)


def test_happy_path(db, tmp_path):
    stats = run(db, tmp_path, {A: [Post(url=f"{A}/posts/pfbid1", text=LONG_A)], B: [Post(url=f"{B}/posts/pfbid2", text=LONG_B)]})

    assert stats["accounts_ok"] == 2 and stats["new_items"] == 2 and stats["published"]
    digest = json.loads((tmp_path / "digests" / f"2026-11-30_run{stats['run_id']}.json").read_text())
    assert {it["author"] for it in digest["items"]} == {"Page A", "Page B"}
    with Memory(db) as m:
        assert m.seen_count() == 2
        assert m.recent_runs(1)[0]["status"] == "ok"


def test_failing_accounts_dont_stop_the_run(db, tmp_path):
    pages = {A: AccountPage(blocked=True, blocked_reason="login wall"), B: RuntimeError("browser crashed")}
    stats = run(db, tmp_path, pages)

    assert stats["accounts_failed"] == 2 and len(stats["errors"]) == 2
    assert not stats["published"]
    with Memory(db) as m:
        assert all(a["fail_count"] == 1 for a in m.list_accounts())
        assert m.recent_runs(1)[0]["status"] == "ok"


def test_one_failure_others_still_read(db, tmp_path):
    stats = run(db, tmp_path, {A: RuntimeError("boom"), B: [Post(url=f"{B}/posts/pfbid2", text=LONG_B)]})
    assert stats["accounts_ok"] == 1 and stats["new_items"] == 1 and stats["published"]


def test_second_run_publishes_nothing(db, tmp_path):
    pages = {A: [Post(url=f"{A}/posts/pfbid1", text=LONG_A)], B: []}
    run(db, tmp_path, pages)
    stats = run(db, tmp_path, pages)

    assert stats["new_items"] == 0 and not stats["published"]
    assert len(list((tmp_path / "digests").iterdir())) == 1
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
