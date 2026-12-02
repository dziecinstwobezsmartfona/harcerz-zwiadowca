from harcerz_zwiadowca.snapshot_filter import clean_post_snapshot, find_permalink

POST = """\
- article "Strona Testowa":
  - generic:
    - link "Strona Testowa":
      - /url: https://www.facebook.com/strona.testowa?__cft__[0]=AZabc&__tn__=-UC%2CP-R
    - link "3 godz.":
      - /url: https://www.facebook.com/strona.testowa/posts/pfbid02AbC?__cft__[0]=AZabc&__tn__=%2CO%2CP-R
    - text: ·
  - text: Nowe badanie o śnie dzieci i smartfonach.
  - link "#dzieci":
    - /url: https://www.facebook.com/hashtag/dzieci?__eep__=6
  - link "Artykuł":
    - /url: https://l.facebook.com/l.php?u=https%3A%2F%2Fexample.com%2Fbadanie%3Ffbclid%3Dxyz&h=AT0
  - img "Może być obrazem przedstawiającym tekst „Sen to zdrowie”"
  - img "Brak dostępnego opisu zdjęcia."
  - text: "Wszystkie reakcje:"
  - text: "128"
  - button "Lubię to!":
    - img
  - button "Komentarz"
  - article "Komentarz użytkownika Jan Kowalski":
    - text: Świetny post, podaję dalej!
    - link "1 godz.":
      - /url: https://www.facebook.com/strona.testowa/posts/pfbid02AbC?comment_id=123
  - text: Udostępnienia:12
"""


def test_keeps_post_content_and_links():
    out = clean_post_snapshot(POST)
    assert "Nowe badanie o śnie dzieci i smartfonach." in out
    assert "- /url: https://facebook.com/strona.testowa/posts/pfbid02AbC" in out  # shortened permalink
    assert "- /url: https://example.com/badanie" in out  # unwrapped external link, no fbclid
    assert "Sen to zdrowie" in out  # image description with text is kept


def test_drops_clutter_and_comments():
    out = clean_post_snapshot(POST)
    for gone in ("hashtag/dzieci", "Lubię to", "Wszystkie reakcje", "128", "Komentarz", "Jan Kowalski",
                 "Świetny post", "comment_id", "Brak dostępnego opisu", "__cft__", "Udostępnienia"):
        assert gone not in out, gone


def test_own_account_link_is_dropped():
    out = clean_post_snapshot(POST, own_account="https://www.facebook.com/strona.testowa/")
    assert "\n- link \"Strona Testowa\"\n- link" in out  # profile link text kept, its URL dropped
    assert "/url: https://facebook.com/strona.testowa\n" not in out


def test_links_to_other_accounts_are_kept_short():
    shared = POST.replace("    - text: ·", """    - link "Fundacja Inna":
      - /url: https://www.facebook.com/FundacjaInna?__cft__[0]=AZx&__tn__=-]K-R
    - link "Ktoś":
      - /url: https://www.facebook.com/profile.php?id=1234567&__cft__[0]=AZx""")
    out = clean_post_snapshot(shared, own_account="https://www.facebook.com/strona.testowa")
    assert "- /url: https://facebook.com/FundacjaInna" in out
    assert "- /url: https://facebook.com/profile.php?id=1234567" in out


def test_output_is_much_smaller():
    assert len(clean_post_snapshot(POST)) < len(POST) / 2


def test_long_posts_are_cut():
    long = "- article:\n" + "\n".join(f"  - text: zdanie numer {i} w bardzo długim poście" for i in range(500))
    out = clean_post_snapshot(long, max_chars=1000)
    assert len(out) <= 1000 + len("\n[...]") and out.endswith("[...]")


def test_find_permalink_ignores_profile_and_comment_links():
    hrefs = [
        "https://www.facebook.com/strona.testowa",
        "https://www.facebook.com/strona.testowa/posts/pfbid02AbC?comment_id=1",
        "https://www.facebook.com/strona.testowa/posts/pfbid02AbC?__cft__[0]=x",
    ]
    assert find_permalink(hrefs) == hrefs[2]
    assert find_permalink(["https://www.facebook.com/permalink.php?story_fbid=1&id=2"]) is not None
    assert find_permalink(["https://www.facebook.com/strona.testowa/photos"]) is None
