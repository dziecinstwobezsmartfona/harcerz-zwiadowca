from datetime import date

import pytest

from harcerz_zwiadowca.memory import Memory
from harcerz_zwiadowca.models import Post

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
    f.write_text("accounts:\n  - platform: facebook\n    url: https://facebook.com/page-a\n", encoding="utf-8")
    mem.import_accounts(f)
    acc_id = mem.list_accounts()[0]["id"]
    mem.set_account_status(acc_id, "paused")
    mem.import_accounts(f)
    assert mem.list_accounts()[0]["status"] == "paused"


def test_accounts_due_puts_never_checked_first(mem):
    a, _ = mem.add_account("facebook", "https://facebook.com/page-a")
    b, _ = mem.add_account("facebook", "https://facebook.com/page-b")
    mem.mark_checked(a, ok=True)
    assert [acc["id"] for acc in mem.accounts_due()] == [b, a]


def test_a_later_run_adds_to_the_days_stories(mem):
    today = date.today().isoformat()
    mem.remember_stories(today, [{"title": "A"}, {"title": "B"}])
    mem.remember_stories(today, [{"title": "C"}, {"title": "A"}])  # A is already stored for today
    assert sorted(s["title"] for s in mem.recent_stories()) == ["A", "B", "C"]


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


def test_sync_accounts_mirrors_supabase(mem):
    mem.add_account("facebook", "https://facebook.com/old")
    kept, _ = mem.add_account("facebook", "https://facebook.com/kept")
    mem.mark_checked(kept, ok=False)
    synced = mem.sync_accounts([
        {"platform": "facebook", "url": "https://www.facebook.com/kept/", "name": "Kept", "status": "paused",
         "source": "seed", "note": None},
        {"platform": "facebook", "url": "https://facebook.com/new", "name": "New", "status": "active",
         "source": "discovered", "note": None, "added_at": "2026-11-30T10:00:00+00:00"},
    ])
    accounts = {a["url"]: a for a in mem.list_accounts()}
    assert synced == 2
    assert accounts["https://facebook.com/old"]["status"] == "removed"
    assert accounts["https://facebook.com/kept"]["status"] == "paused"
    assert accounts["https://facebook.com/kept"]["fail_count"] == 1  # local check data survives
    assert accounts["https://facebook.com/kept"]["id"] == kept
    assert accounts["https://facebook.com/new"]["source"] == "discovered"


def test_sync_with_no_remote_accounts_changes_nothing(mem):
    mem.add_account("facebook", "https://facebook.com/page-a")
    assert mem.sync_accounts([]) == 0
    assert mem.list_accounts()[0]["status"] == "active"


def test_mentions_keep_account_links_only(mem):
    item = {
        "item_key": "https://facebook.com/a/posts/1", "platform": "facebook", "relevance": 9,
        "account_url": "https://facebook.com/a",
        "mentioned_accounts": [
            {"name": "Fundacja B", "url": "https://www.facebook.com/FundacjaB"},
            {"name": "No link", "url": None},
            {"name": "Myself", "url": "https://facebook.com/A"},
        ],
        "shared_from": {"name": "C", "url": "https://www.facebook.com/cfund/posts/pfbid9"},
    }
    assert mem.remember_mentions("2026-11-30", [item]) == 2
    assert mem.remember_mentions("2026-11-30", [item]) == 2  # stored once (ON CONFLICT DO NOTHING)
    rows = mem.recent_mentions("2026-11-01")
    assert sorted(r["account_url"] for r in rows) == ["https://facebook.com/FundacjaB", "https://facebook.com/cfund"]
    assert mem.recent_mentions("2026-12-01") == []


def test_add_account_stores_the_account_url(mem):
    acc_id, added = mem.add_account("facebook", "https://www.facebook.com/FundacjaX/posts/pfbid1?ref=x")
    assert added and mem.list_accounts()[0]["url"] == "https://facebook.com/FundacjaX"
    assert mem.add_account("facebook", "https://facebook.com/FundacjaX/") == (acc_id, False)
    with pytest.raises(ValueError, match="not a facebook account"):
        mem.add_account("facebook", "https://www.facebook.com/groups/123")


def test_mentions_are_stored_with_the_mentioned_accounts_platform(mem):
    item = {
        "item_key": "https://example.com/article", "platform": "web", "relevance": 9,
        "account_url": "https://example.com",
        "mentioned_accounts": [
            {"name": "Fundacja B", "url": "https://www.facebook.com/FundacjaB"},
            {"name": "Elsewhere", "url": "https://example.org/team"},  # a site: web
        ],
    }
    assert mem.remember_mentions("2026-11-30", [item]) == 2
    assert sorted((r["account_url"], r["platform"]) for r in mem.recent_mentions("2026-11-01")) == \
        [("https://example.org/", "web"), ("https://facebook.com/FundacjaB", "facebook")]


def test_linked_sites_become_web_leads(mem):
    item = {
        "item_key": "https://facebook.com/fundacjaa/posts/1", "platform": "facebook", "relevance": 9,
        "account_url": "https://facebook.com/fundacjaa", "mentioned_accounts": [],
        "external_link": "https://www.badania.example.edu/raport-2026?utm_source=fb",
    }
    portal = {**item, "item_key": "https://facebook.com/fundacjaa/posts/2",
              "external_link": "https://wiadomosci.onet.pl/kraj/x"}  # national portals are never leads
    own = {"item_key": "https://example.org/a", "platform": "web", "relevance": 9,
           "account_url": "https://example.org/", "external_link": "https://example.org/b"}  # its own site
    assert mem.remember_mentions("2026-11-30", [item, portal, own]) == 1
    assert [(r["account_url"], r["platform"]) for r in mem.recent_mentions("2026-11-01")] == \
        [("https://badania.example.edu/", "web")]


def test_feed_cache(mem):
    assert mem.feed_url("https://example.org/") is None
    mem.remember_feed("https://example.org/", "https://example.org/feed")
    mem.remember_feed("https://example.org/", "https://example.org/rss.xml")
    assert mem.feed_url("https://example.org/") == "https://example.org/rss.xml"
    mem.forget_feed("https://example.org/")
    assert mem.feed_url("https://example.org/") is None


def test_add_web_account_stores_the_site(mem):
    mem.add_account("web", "https://www.example.org/blog/post-1")
    assert [(a["platform"], a["url"]) for a in mem.list_accounts()] == [("web", "https://example.org/")]
    with pytest.raises(ValueError, match="not a web account"):
        mem.add_account("web", "https://www.onet.pl")
