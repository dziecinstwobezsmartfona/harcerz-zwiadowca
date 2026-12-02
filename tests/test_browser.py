from harcerz_zwiadowca.browser import headed_user_agent

HEADLESS = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
            "HeadlessChrome/158.0.0.0 Safari/537.36")


def test_headed_user_agent_drops_headless_and_keeps_version():
    assert headed_user_agent(HEADLESS) == (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
    )


def test_headed_user_agent_leaves_normal_user_agent_alone():
    normal = HEADLESS.replace("HeadlessChrome/", "Chrome/")
    assert headed_user_agent(normal) == normal
