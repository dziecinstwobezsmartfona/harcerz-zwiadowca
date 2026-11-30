from datetime import date

import pytest

from harcerz_socjalny.memory import Memory
from harcerz_socjalny.models import Post

LONG = "Nowe badanie pokazuje, że smartfony w sypialni skracają sen dzieci średnio o czterdzieści minut."


@pytest.fixture
def mem(tmp_path):
    m = Memory(tmp_path / "memory.db")
    yield m
    m.close()


def posts():
    return [
        Post(url="https://www.facebook.com/p/posts/pfbid1?__cft__[0]=a", text=LONG),
        Post(url="https://www.facebook.com/p/posts/pfbid2", text="Krótki post"),
    ]


def test_second_call_returns_nothing(mem):
    first = mem.filter_unseen(posts(), platform="facebook", author="p")
    assert len(first) == 2
    mem.remember_items(first)
    assert mem.filter_unseen(posts(), platform="facebook", author="p") == []


def test_same_text_under_new_url_is_a_duplicate(mem):
    mem.remember_items(mem.filter_unseen(posts(), platform="facebook"))
    repost = [Post(url="https://www.facebook.com/permalink.php?story_fbid=99&id=1", text=LONG + " #dzieci")]
    assert mem.filter_unseen(repost, platform="facebook") == []


def test_duplicates_within_one_batch(mem):
    batch = [Post(url="https://facebook.com/p/posts/pfbid1", text=LONG)] * 2
    assert len(mem.filter_unseen(batch, platform="facebook")) == 1


def test_post_without_url_uses_text_hash(mem):
    items = mem.filter_unseen([Post(url=None, text=LONG)], platform="facebook")
    assert items[0]["item_key"].startswith("hash:")
    mem.remember_items(items)
    assert mem.filter_unseen([Post(url=None, text=LONG)], platform="facebook") == []


def test_post_without_url_or_enough_text_is_skipped(mem):
    assert mem.filter_unseen([Post(url=None, text="Hej!")], platform="facebook") == []


def test_relevance_is_updated_on_remember(mem):
    items = mem.filter_unseen(posts(), platform="facebook")
    mem.remember_items(items)
    mem.remember_items([{**items[0], "relevance": 8, "published_on": "2026-11-30"}])
    row = mem.db.execute("SELECT relevance, published_on FROM seen_items WHERE item_key=?", (items[0]["item_key"],))
    assert tuple(row.fetchone()) == (8, "2026-11-30")


def test_accounts_import_is_idempotent(mem, tmp_path):
    f = tmp_path / "accounts.yaml"
    f.write_text("accounts:\n  - platform: facebook\n    url: https://www.facebook.com/somepage/\n", encoding="utf-8")
    assert mem.import_accounts(f) == 1
    assert mem.import_accounts(f) == 0
    assert mem.list_accounts()[0]["url"] == "https://facebook.com/somepage"


def test_paused_status_survives_reimport(mem, tmp_path):
    f = tmp_path / "accounts.yaml"
    f.write_text("accounts:\n  - platform: facebook\n    url: https://facebook.com/a\n", encoding="utf-8")
    mem.import_accounts(f)
    acc_id = mem.list_accounts()[0]["id"]
    mem.set_account_status(acc_id, "paused")
    mem.import_accounts(f)
    assert mem.list_accounts()[0]["status"] == "paused"


def test_accounts_due_puts_never_checked_first(mem):
    a, _ = mem.add_account("facebook", "https://facebook.com/a")
    b, _ = mem.add_account("facebook", "https://facebook.com/b")
    mem.mark_checked(a, ok=True)
    assert [acc["id"] for acc in mem.accounts_due()] == [b, a]


def test_stories_replace_per_day(mem):
    today = date.today().isoformat()
    mem.remember_stories(today, [{"title": "A"}, {"title": "B"}])
    mem.remember_stories(today, [{"title": "C"}])
    assert [s["title"] for s in mem.recent_stories()] == ["C"]


def test_runs_log(mem):
    run_id = mem.start_run(trace_url="https://smith.langchain.com/x")
    mem.finish_run(run_id, "ok", {"new_items": 3})
    run = mem.recent_runs()[0]
    assert run["status"] == "ok" and '"new_items": 3' in run["stats"]


def test_recent_stories_counts_back_from_before(mem):
    mem.remember_stories("2026-11-01", [{"title": "too old"}])
    mem.remember_stories("2026-11-20", [{"title": "recent"}])
    mem.remember_stories("2026-11-30", [{"title": "same day"}])
    assert [s["title"] for s in mem.recent_stories(days=21, before="2026-11-30")] == ["recent"]
