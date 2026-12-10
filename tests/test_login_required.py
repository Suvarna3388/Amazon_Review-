"""Login is mandatory for every scrape and is retried once if Amazon drops the session mid-run."""
import az_collect as C
import az_common
import Amazon_Reviews as AR
import pytest


def test_config_cannot_disable_login(tmp_path, monkeypatch):
    cfg = tmp_path / "az_config.json"
    cfg.write_text('{"settings": {"login_required": false}}', encoding="utf-8")
    monkeypatch.setattr(az_common, "BASE_DIR", tmp_path)
    settings, _ = az_common.load_config()
    assert settings["login_required"] is True


def test_no_login_flag_is_gone():
    with pytest.raises(SystemExit):
        AR.main(["--product-url", "https://www.amazon.in/x/dp/B0ABCDEFGH", "--no-login"])


def _stub_star(monkeypatch, outcomes):
    calls = []

    def fake(page, star, *a, **k):
        calls.append(star)
        stop = outcomes[star].pop(0)
        return {"star": star, "stop": stop, "pages": 1, "scanned": 0, "kept": 0, "detected": 0, "invalid": 0,
                "before": 0, "after": 0, "undated": 0, "uncertain": 0, "sorted": None, "detail": ""}
    monkeypatch.setattr(C, "collect_star", fake)
    return calls


def test_relogin_once_then_retry(monkeypatch):
    calls = _stub_star(monkeypatch, {5: ["login_required", "end_of_list"]})
    relogged = []
    _, info = C.collect_all_stars(None, {}, {"stars": [5]}, "www.amazon.in", "B0ABCDEFGH", (None, None), False,
                                  relogin=lambda: relogged.append(1) or True)
    assert calls == [5, 5] and relogged == [1]
    assert info["stars"][0]["stop"] == "end_of_list"


def test_failed_relogin_stops_and_reports(monkeypatch):
    calls = _stub_star(monkeypatch, {5: ["login_required"], 4: ["end_of_list"]})
    _, info = C.collect_all_stars(None, {}, {"stars": [5, 4]}, "www.amazon.in", "B0ABCDEFGH", (None, None), False,
                                  relogin=lambda: False)
    assert calls == [5]                                  # no hammering after a failed re-login
    assert info["coverage"] == "incomplete"
