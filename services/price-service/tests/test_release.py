import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app as app_module
from pricebook import PriceBook
from release import BadRelease, fetch_seed_prices, publishing_allowed


def test_publishing_allowed_follows_active_color_file(tmp_path):
    f = tmp_path / "active-color"
    f.write_text("blue\n")
    assert publishing_allowed("blue", str(f)) is True
    assert publishing_allowed("green", str(f)) is False
    f.write_text("green")
    assert publishing_allowed("green", str(f)) is True


def test_publishing_without_blue_green_always_on():
    assert publishing_allowed("", "") is True


def test_missing_color_file_means_do_not_publish(tmp_path):
    assert publishing_allowed("blue", str(tmp_path / "nope")) is False


def test_bad_release_rejects_unknown_mode():
    with pytest.raises(ValueError):
        BadRelease("explode")


def test_good_release_never_breaks():
    bad = BadRelease("", fail_after=0, started_at=0)
    assert not bad.breaks_http() and not bad.breaks_publishing()


def test_health_mode_trips_only_after_delay():
    assert not BadRelease("health", fail_after=999).breaks_http()
    tripped = BadRelease("health", fail_after=10, started_at=time.time() - 11)
    assert tripped.breaks_http() and not tripped.breaks_publishing()


def test_stale_mode_breaks_publishing_not_http():
    tripped = BadRelease("stale", fail_after=0, started_at=0)
    assert tripped.breaks_publishing() and not tripped.breaks_http()


def test_health_bad_release_makes_api_fail():
    bad = BadRelease("health", fail_after=0, started_at=0)
    client = app_module.create_app(
        book=PriceBook(seed=1), start_ticker=False, bad_release=bad
    ).test_client()
    assert client.get("/health").status_code == 503
    assert client.get("/price/ALPHA").status_code == 500


def test_stale_bad_release_looks_healthy_over_http():
    # The whole point of this mode: HTTP checks can't see it.
    bad = BadRelease("stale", fail_after=0, started_at=0)
    client = app_module.create_app(
        book=PriceBook(seed=1), start_ticker=False, bad_release=bad
    ).test_client()
    assert client.get("/health").status_code == 200
    assert client.get("/price/ALPHA").status_code == 200


def test_seed_returns_none_when_unreachable():
    assert fetch_seed_prices("") is None
    assert fetch_seed_prices("http://127.0.0.1:9", timeout=1) is None
