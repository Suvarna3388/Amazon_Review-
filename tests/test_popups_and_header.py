"""Passkey popups are prevented, in-page popups are cancelled, and the header 'Reviews' entry is used."""
import az_browser as B
import az_login as L


class FakeDriver:
    def __init__(self):
        self.cmds = []

    def execute_cdp_cmd(self, name, args):
        self.cmds.append((name, args))


def test_passkey_block_is_installed_before_page_scripts():
    d = FakeDriver()
    assert B.install_passkey_block(d) is True
    name, args = d.cmds[0]
    assert name == "Page.addScriptToEvaluateOnNewDocument"
    assert "NotAllowedError" in args["source"] and "isUserVerifyingPlatformAuthenticatorAvailable" in args["source"]


def test_passkey_block_never_raises():
    class Broken:
        def execute_cdp_cmd(self, *a):
            raise RuntimeError("no cdp")
    assert B.install_passkey_block(Broken()) is False


def test_dismiss_popups_returns_clicked_label():
    class D:
        def execute_script(self, js, words):
            assert "cancel" in words
            return "cancel"
    ll = L.LiveLogin(D())
    assert ll.dismiss_popups() == "cancel"


def test_dismiss_popups_swallows_errors():
    class D:
        def execute_script(self, *a):
            raise RuntimeError("boom")
    assert L.LiveLogin(D()).dismiss_popups() == ""


def test_header_click_scrolls_until_tab_appears():
    class Tab:
        clicked = False

        def click(self):
            Tab.clicked = True

    seen = {"n": 0}

    class D:
        def find_elements(self, *a):
            return []

        def execute_script(self, js, *args):
            if "getBoundingClientRect" in js:             # the find-the-tab script
                seen["n"] += 1
                return Tab() if seen["n"] >= 3 else None
            return None
    page = B.LivePage.__new__(B.LivePage)
    page.driver, page.settings = D(), {"scroll_pause_seconds": 0}
    assert page._click_reviews_tab({}) is True and Tab.clicked and seen["n"] == 3


def test_header_click_gives_up_quietly():
    class D:
        def find_elements(self, *a):
            return []

        def execute_script(self, js, *args):
            return None
    page = B.LivePage.__new__(B.LivePage)
    page.driver, page.settings = D(), {"scroll_pause_seconds": 0, "max_header_scroll_steps": 3}
    assert page._click_reviews_tab({}) is False


def test_visible_browser_always_allows_images_even_if_the_profile_remembers_blocking(monkeypatch=None):
    seen = {}

    class Opts:
        def add_argument(self, a): pass
        def add_experimental_option(self, k, v): seen[k] = v

    class Drv:
        def __getattr__(self, name):                     # any driver call (timeouts, cdp ...) is accepted
            return lambda *a, **k: None

    import types
    fake_wd = types.SimpleNamespace(ChromeOptions=Opts, Chrome=lambda options=None: Drv())
    old = B.webdriver
    B.webdriver = fake_wd
    try:
        B.make_driver(headless=False, profile_dir=None, block_images=False)
        assert seen["prefs"]["profile.managed_default_content_settings.images"] == 1
        B.make_driver(headless=True, profile_dir=None, block_images=True)
        assert seen["prefs"]["profile.managed_default_content_settings.images"] == 2
    finally:
        B.webdriver = old
