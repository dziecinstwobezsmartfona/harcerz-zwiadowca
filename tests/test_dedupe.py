from harcerz_socjalny.dedupe import content_hash, normalize_url


def test_facebook_tracking_params_removed():
    url = "https://www.facebook.com/somepage/posts/pfbid02AbCdEf?__cft__[0]=AZX123&__tn__=%2CO%2CP-R&mibextid=abc"
    assert normalize_url(url) == "https://facebook.com/somepage/posts/pfbid02AbCdEf"


def test_facebook_identifying_params_kept():
    url = "https://m.facebook.com/permalink.php?story_fbid=123&id=456&__tn__=K-R"
    assert normalize_url(url) == "https://facebook.com/permalink.php?id=456&story_fbid=123"


def test_same_post_different_forms_are_equal():
    a = "https://www.facebook.com/somepage/posts/pfbid02AbCdEf/"
    b = "http://m.facebook.com/somepage/posts/pfbid02AbCdEf#comments"
    c = "/somepage/posts/pfbid02AbCdEf"
    assert normalize_url(a) == normalize_url(b) == normalize_url(c)


def test_path_case_is_kept():
    assert normalize_url("https://facebook.com/p/pfbidABC") != normalize_url("https://facebook.com/p/pfbidabc")


def test_empty_url():
    assert normalize_url(None) is None
    assert normalize_url("  ") is None


def test_other_sites_drop_only_tracking():
    url = "https://example.com/article?id=7&utm_source=fb&fbclid=xyz"
    assert normalize_url(url) == "https://example.com/article?id=7"


def test_content_hash_ignores_links_hashtags_and_punctuation():
    text = "Nowe badanie: smartfony szkodzą snu dzieci! Szczegóły w artykule, przeczytajcie koniecznie."
    a = content_hash(text + " https://example.com/x #dzieci")
    b = content_hash(text.upper().replace("!", "."))
    assert a is not None and a == b


def test_content_hash_skips_short_texts():
    assert content_hash("Zapraszamy!") is None


def test_drop_cross_duplicates_by_key_and_hash():
    from harcerz_socjalny.dedupe import drop_cross_duplicates

    items = [
        {"item_key": "a", "content_hash": "h1"},
        {"item_key": "a", "content_hash": None},  # same key
        {"item_key": "b", "content_hash": "h1"},  # same text, other link
        {"item_key": "c", "content_hash": None},
    ]
    assert [it["item_key"] for it in drop_cross_duplicates(items)] == ["a", "c"]


def test_account_url_from_account_links():
    from harcerz_socjalny.dedupe import account_url_from_link as acc

    assert acc("https://www.facebook.com/FundacjaICO/?ref=page") == "https://facebook.com/FundacjaICO"
    assert acc("https://m.facebook.com/profile.php?id=61558575583568&sk=about") == \
        "https://facebook.com/profile.php?id=61558575583568"
    assert acc("https://www.facebook.com/people/Jan-Nowak/100012345/") == "https://facebook.com/profile.php?id=100012345"
    assert acc("https://www.facebook.com/61558575583568") == "https://facebook.com/profile.php?id=61558575583568"


def test_account_url_from_post_links():
    from harcerz_socjalny.dedupe import account_url_from_link as acc

    post = "https://www.facebook.com/jonathanhaidt/posts/pfbid02AbC?__cft__[0]=x"
    assert acc(post) == "https://facebook.com/jonathanhaidt"
    assert acc(post, from_posts=False) is None
    assert acc("https://www.facebook.com/61558575583568/videos/pcb.1/2") == \
        "https://facebook.com/profile.php?id=61558575583568"


def test_not_account_links():
    from harcerz_socjalny.dedupe import account_url_from_link as acc

    for url in ("https://www.facebook.com/groups/123/", "https://www.facebook.com/hashtag/dzieci",
                "https://www.facebook.com/photo/?fbid=1", "https://www.facebook.com/permalink.php?story_fbid=1&id=2",
                "https://www.facebook.com/events/5", "https://www.facebook.com/", "https://example.com/page",
                "https://www.facebook.com/profile.php", None, ""):
        assert acc(url) is None, url


def test_account_key_ignores_case():
    from harcerz_socjalny.dedupe import account_key

    assert account_key("https://facebook.com/FundacjaICO") == account_key("https://facebook.com/fundacjaico")
