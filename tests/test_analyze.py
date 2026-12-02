"""Tests for triage and digest writing with a fake model: no LLM calls."""

from harcerz_zwiadowca.analyze import (
    EXCERPT_CHARS,
    MAX_ITEM_CHARS,
    excerpt,
    format_items,
    load_focus,
    no_news_digest,
    triage_items,
    write_digest,
)
from harcerz_zwiadowca.models import DigestDraft, DigestIdea, DigestStory, ItemAssessment, TriageResult


class FakeModel:
    """Stands in for a chat model: `respond(messages)` builds each structured response."""

    def __init__(self, respond):
        self.respond = respond
        self.calls: list[list] = []
        self.schema = None

    def with_structured_output(self, schema):
        self.schema = schema
        return self

    def with_config(self, **_):
        return self

    def invoke(self, messages):
        self.calls.append(messages)
        return self.respond(messages)


def item(n: int, **extra) -> dict:
    return {"item_key": f"k{n}", "author": f"Page {n}", "text": f"Post number {n}", **extra}


def count_items(messages) -> int:
    return messages[-1].content.count("### Item ")


def score_all(relevance: int):
    def respond(messages):
        n = count_items(messages)
        return TriageResult(
            assessments=[ItemAssessment(index=i, relevance=relevance, category="research", reason="r") for i in range(1, n + 1)]
        )

    return respond


def test_triage_scores_every_item_in_batches():
    model = FakeModel(score_all(9))
    items = [item(n) for n in range(5)]

    scored = triage_items(items, model, focus="F", batch_size=2)

    assert model.schema is TriageResult
    assert [count_items(c) for c in model.calls] == [2, 2, 1]
    assert [s["item_key"] for s in scored] == [it["item_key"] for it in items]
    assert all(s["relevance"] == 9 and s["category"] == "research" for s in scored)


def test_triage_ignores_unknown_and_duplicate_indices_and_skipped_items():
    def respond(_):
        return TriageResult(
            assessments=[
                ItemAssessment(index=2, relevance=8, category="schools", reason="first"),
                ItemAssessment(index=2, relevance=1, category="other", reason="duplicate"),
                ItemAssessment(index=7, relevance=10, category="research", reason="no such item"),
                ItemAssessment(index=0, relevance=10, category="research", reason="no such item"),
            ]
        )

    scored = triage_items([item(1), item(2), item(3)], FakeModel(respond), focus="F")

    assert [s["relevance"] for s in scored] == [None, 8, None]
    assert scored[1]["category"] == "schools" and scored[1]["relevance_reason"] == "first"


def test_triage_without_items_makes_no_call():
    model = FakeModel(score_all(5))
    assert triage_items([], model, focus="F") == []
    assert model.calls == []


def test_prompt_contains_focus_and_numbered_items():
    model = FakeModel(score_all(5))
    triage_items([item(1, external_link="https://example.org/study")], model, focus="SMARTPHONE FREE")
    system, human = model.calls[0]
    assert "SMARTPHONE FREE" in system.content
    assert "### Item 1" in human.content and "https://example.org/study" in human.content
    assert "scientific papers" in system.content and "preprint is not peer" in system.content


def test_long_text_is_truncated():
    text = format_items([item(1, text="x" * (MAX_ITEM_CHARS + 500))])
    assert "x" * MAX_ITEM_CHARS + " [...]" in text and "x" * (MAX_ITEM_CHARS + 1) not in text


def test_focus_file_loads():
    assert "Dzieciństwo Bez Smartfona" in load_focus()


# ---------------------------------------------------------------- digest


def relevant(n: int, **extra) -> dict:
    return item(n, platform="facebook", url=f"https://www.facebook.com/p/{n}", relevance=9, category="research", **extra)


def story(title: str, indices: list[int], **extra) -> DigestStory:
    return DigestStory(title=title, summary="Opis", category="research", item_indices=indices, **extra)


def draft(*stories: DigestStory) -> DigestDraft:
    return DigestDraft(
        headline="Nagłówek",
        summary="Podsumowanie",
        stories=list(stories),
        ideas=[DigestIdea(title="Pomysł", format="facebook_post", angle="Kąt")],
    )


def test_digest_maps_indices_to_items():
    items = [relevant(1), relevant(2), relevant(3)]
    model = FakeModel(lambda _: draft(story("Badanie", [2, 1]), story("Szkoły", [3])))

    digest = write_digest(items, [], "2026-11-30", model, focus="F")

    assert model.schema is DigestDraft
    assert digest["headline"] == "Nagłówek" and digest["ideas"][0]["format"] == "facebook_post"
    assert digest["stories"][0]["urls"] == [items[1]["url"], items[0]["url"]]
    assert [(it["url"], it["story_title"]) for it in digest["items"]] == [
        (items[1]["url"], "Badanie"),
        (items[0]["url"], "Badanie"),
        (items[2]["url"], "Szkoły"),
    ]
    assert digest["items"][0]["item_key"] == "k2" and digest["items"][0]["relevance"] == 9


def test_digest_ignores_bad_indices_and_publishes_each_item_once():
    items = [relevant(1), relevant(2)]
    model = FakeModel(lambda _: draft(story("A", [1, 1, 9]), story("Invented", [0, 5]), story("B", [1, 2])))

    digest = write_digest(items, [], "2026-11-30", model, focus="F")

    assert [s["title"] for s in digest["stories"]] == ["A", "B"]  # a story without real posts is dropped
    assert digest["stories"][0]["urls"] == [items[0]["url"]]
    assert [(it["item_key"], it["story_title"]) for it in digest["items"]] == [("k1", "A"), ("k2", "B")]


def test_digest_prompt_has_recent_stories_and_asks_for_polish():
    model = FakeModel(lambda _: draft())
    recent = [{"digest_date": "2026-11-28", "title": "Zakaz telefonów w Holandii", "summary": "Szczegóły"}]

    write_digest([relevant(1)], recent, "2026-11-30", model, focus="F")

    system, human = model.calls[0]
    assert "2026-11-28: Zakaz telefonów w Holandii | Szczegóły" in system.content
    assert "2026-11-30" in system.content and "in Polish" in system.content
    assert "preprint, bez recenzji" in system.content
    assert "### Item 1" in human.content and "Category: research" in human.content


def test_excerpt_keeps_original_text_and_cuts_at_word():
    assert excerpt("Short   English\npost") == "Short English post"
    long = "word " * 200
    cut = excerpt(long)
    assert cut.endswith("…") and len(cut) <= EXCERPT_CHARS + 1 and not cut[:-1].endswith(" ")


def test_no_news_digest():
    d = no_news_digest("2026-11-30", accounts_selected=3, accounts_ok=3, new_items=4, min_relevance=8)
    assert d["stories"] == [] and d["items"] == [] and "Nowe posty: 4" in d["summary"]
    quiet = no_news_digest("2026-11-30", accounts_selected=3, accounts_ok=3, new_items=0, min_relevance=8)
    assert "Brak nowych postów" in quiet["summary"]
    failed = no_news_digest("2026-11-30", accounts_selected=3, accounts_ok=0, new_items=0, min_relevance=8)
    assert "Nie udało się odczytać" in failed["summary"]
