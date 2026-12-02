"""Publish tests: row mapping, outbox and fallback. No database (the SQL is checked by scripts/try_publish.py)."""

import json

import pytest
from langsmith import tracing_context

from harcerz_zwiadowca.publish import (
    Outbox,
    PublishError,
    SupabasePublisher,
    check_rows,
    digest_row,
    flush_outbox,
    item_rows,
    publish_with_fallback,
)


@pytest.fixture(autouse=True)
def no_tracing(monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    with tracing_context(enabled=False):
        yield


def publication(date="2026-11-30", items=None):
    return {
        "digest_date": date,
        "headline": "Nagłówek",
        "summary": "Podsumowanie",
        "stories": [{"title": "Historia", "urls": ["https://fb.com/p/1"]}],
        "ideas": [],
        "items": items if items is not None else [item("https://fb.com/p/1")],
        "stats": {"run_id": 1, "new_items": 1},
        "langsmith_trace_url": "https://smith.langchain.com/r/1",
    }


def item(url, **kw):
    return {"item_key": f"k-{url}", "platform": "facebook", "author": "Page A", "url": url,
            "posted_at": "2026-11-29T18:20:00", "excerpt": "Zdanie", "category": "research",
            "relevance": 9, "story_title": "Historia", **kw}


class Recorder:
    def __init__(self, fail_on=()):
        self.fail_on = set(fail_on)
        self.sent = []

    def __call__(self, pub):
        if pub["digest_date"] in self.fail_on:
            raise ConnectionError("down")
        self.sent.append(pub["digest_date"])
        return "inserted"


def test_digest_row_keeps_polish_and_jsonb_as_text():
    row = digest_row(publication())
    assert set(row) == {"digest_date", "headline", "summary", "stories", "ideas", "stats", "langsmith_trace_url"}
    assert json.loads(row["stories"])[0]["title"] == "Historia"
    assert json.loads(row["stats"]) == {"run_id": 1, "new_items": 1}
    assert "items" not in row


def test_item_rows_drop_item_key_and_clean_values():
    rows = item_rows(publication(items=[
        item("https://fb.com/p/1"),
        item("https://fb.com/p/1"),  # same URL twice in one digest
        item(None),  # no URL: can't be a digest_items row
        item("https://fb.com/p/2", posted_at="wczoraj", relevance=12, platform=None),
    ]))
    assert [r["url"] for r in rows] == ["https://fb.com/p/1", "https://fb.com/p/2"]
    assert "item_key" not in rows[0] and rows[0]["posted_at"] == "2026-11-29T18:20:00"
    assert rows[1]["posted_at"] is None and rows[1]["relevance"] == 10 and rows[1]["platform"] == "unknown"


def test_publisher_without_url_raises():
    with pytest.raises(PublishError):
        SupabasePublisher(None)(publication())


def test_outbox_files_sort_by_date_then_run(tmp_path):
    box = Outbox(tmp_path)
    box.put(publication("2026-11-30"), run_id=10)
    box.put(publication("2026-11-30"), run_id=9)
    box.put(publication("2026-11-29"), run_id=11)
    assert [p.name for p in box.pending()] == [
        "2026-11-29_run000011.json", "2026-11-30_run000009.json", "2026-11-30_run000010.json"]


def test_flush_sends_oldest_first_and_deletes_sent(tmp_path):
    box = Outbox(tmp_path)
    box.put(publication("2026-11-29"), 2)
    box.put(publication("2026-11-28"), 1)
    rec = Recorder()
    sent, errors = flush_outbox(box, rec)
    assert rec.sent == ["2026-11-28", "2026-11-29"] and len(sent) == 2 and errors == []
    assert box.pending() == []


def test_flush_stops_at_first_failure_and_keeps_the_file(tmp_path):
    box = Outbox(tmp_path)
    box.put(publication("2026-11-28"), 1)
    box.put(publication("2026-11-29"), 2)
    rec = Recorder(fail_on={"2026-11-28"})
    sent, errors = flush_outbox(box, rec)
    assert sent == [] and rec.sent == [] and "down" in errors[0]
    assert len(box.pending()) == 2


def test_fallback_queues_when_publish_fails(tmp_path):
    box = Outbox(tmp_path)
    result = publish_with_fallback(publication(), 7, Recorder(fail_on={"2026-11-30"}), box)
    assert result.published_to.startswith("outbox:") and result.outcome is None and result.errors
    (path,) = box.pending()
    assert json.loads(path.read_text())["headline"] == "Nagłówek"


def test_fallback_queues_behind_a_stuck_outbox(tmp_path):
    """If an older digest can't be sent, today's waits behind it, so the order is kept."""
    box = Outbox(tmp_path)
    box.put(publication("2026-11-29"), 1)
    rec = Recorder(fail_on={"2026-11-29"})
    result = publish_with_fallback(publication("2026-11-30"), 2, rec, box)
    assert rec.sent == [] and result.published_to.startswith("outbox:")
    assert len(box.pending()) == 2


def test_fallback_publishes_after_flushing(tmp_path):
    box = Outbox(tmp_path)
    box.put(publication("2026-11-29"), 1)
    rec = Recorder()
    result = publish_with_fallback(publication("2026-11-30"), 2, rec, box)
    assert rec.sent == ["2026-11-29", "2026-11-30"]
    assert result.published_to == "supabase" and result.outcome == "inserted" and result.flushed


def test_item_rows_carry_the_account_url():
    (row,) = item_rows(publication(items=[item("https://fb.com/p/1", account_url="https://facebook.com/page-a")]))
    assert row["account_url"] == "https://facebook.com/page-a"


def test_check_rows_clean_values_and_skip_incomplete():
    pub = publication()
    pub["account_checks"] = [
        {"platform": "facebook", "account_url": "https://facebook.com/a", "checked_at": "2026-11-30T08:00:00+00:00",
         "status": "ok", "new_posts": 3, "relevant_posts": 1, "digest_items": 1},
        {"account_url": "https://facebook.com/b", "checked_at": "2026-11-30T08:01:00+00:00", "status": "weird"},
        {"account_url": "https://facebook.com/c"},  # no time: can't be a row
    ]
    a, b = check_rows(pub)
    assert a["new_posts"] == 3 and a["status"] == "ok"
    assert b == {"platform": "facebook", "account_url": "https://facebook.com/b",
                 "checked_at": "2026-11-30T08:01:00+00:00", "status": "error",
                 "new_posts": 0, "relevant_posts": 0, "digest_items": 0}


def test_old_outbox_files_have_no_checks():
    assert check_rows(publication()) == []


def test_a_later_run_puts_its_stories_first_and_skips_titles_already_there():
    from harcerz_zwiadowca.publish import merge_by_title

    old = [{"title": "Rano", "summary": "1"}, {"title": "Wspólna", "summary": "stara"}]
    new = [{"title": "Wieczór"}, {"title": "Wspólna", "summary": "nowa"}, {"title": "Wieczór"}]
    assert merge_by_title(new, old) == [{"title": "Wieczór"}, {"title": "Rano", "summary": "1"},
                                        {"title": "Wspólna", "summary": "stara"}]
    assert merge_by_title(old, old) == old  # the same digest sent twice (outbox) adds nothing
    assert merge_by_title(new, []) == [{"title": "Wieczór"}, {"title": "Wspólna", "summary": "nowa"}]
