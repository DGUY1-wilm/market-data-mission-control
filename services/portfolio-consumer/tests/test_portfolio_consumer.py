import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import service
from portfolio import Portfolio, parse_event


@pytest.fixture
def portfolio():
    return Portfolio(positions={"ALPHA": 10, "BRAVO": 2})


@pytest.fixture
def client(portfolio):
    # No Kafka thread: tests feed prices by hand.
    return service.create_app(portfolio=portfolio, start_consumer=False).test_client()


def test_parse_valid_event():
    raw = json.dumps({"symbol": "alpha", "price": 12.5, "seq": 1}).encode()
    assert parse_event(raw) == {"symbol": "ALPHA", "price": 12.5}


@pytest.mark.parametrize(
    "raw",
    [b"not json", b"{}", b'{"symbol": "ALPHA"}', b'{"symbol": "ALPHA", "price": "abc"}',
     b'{"symbol": "ALPHA", "price": -1}', b'{"symbol": "", "price": 5}'],
)
def test_parse_rejects_bad_events(raw):
    with pytest.raises(ValueError):
        parse_event(raw)


def test_nav_sums_shares_times_price(portfolio):
    portfolio.apply({"symbol": "ALPHA", "price": 100.0})
    portfolio.apply({"symbol": "BRAVO", "price": 50.0})
    assert portfolio.nav() == 10 * 100.0 + 2 * 50.0
    assert portfolio.is_complete()


def test_nav_uses_latest_price(portfolio):
    portfolio.apply({"symbol": "ALPHA", "price": 100.0})
    portfolio.apply({"symbol": "ALPHA", "price": 101.0})
    assert portfolio.nav() == 1010.0
    assert not portfolio.is_complete()  # BRAVO has no price yet


def test_unheld_symbol_is_ignored(portfolio):
    assert portfolio.apply({"symbol": "ZULU", "price": 1.0}) is False
    assert portfolio.price_age_seconds() is None


def test_parse_keeps_producer_timestamp():
    raw = json.dumps({"symbol": "ALPHA", "price": 1.0, "ts": 123.5}).encode()
    assert parse_event(raw)["ts"] == 123.5


def test_event_age_uses_producer_time(portfolio):
    # Arrives NOW but was produced 30 s ago (consumer working through a backlog).
    portfolio.apply({"symbol": "ALPHA", "price": 1.0, "ts": time.time() - 30})
    assert portfolio.price_age_seconds() < 1
    assert portfolio.event_age_seconds() >= 30


def test_health_is_liveness_not_data_freshness(client, portfolio):
    # Stale data from upstream: service still healthy, but reports it.
    portfolio.apply({"symbol": "ALPHA", "price": 100.0}, now=time.time() - 60)
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.get_json()["data"]["fresh"] is False


def test_health_ok_with_fresh_data(client, portfolio):
    portfolio.apply({"symbol": "ALPHA", "price": 100.0, "ts": time.time()})
    body = client.get("/health").get_json()
    assert body["status"] == "ok" and body["data"]["fresh"] is True


def test_health_503_when_consumer_loop_stalls(portfolio):
    app = service.create_app(portfolio=portfolio, start_consumer=False)
    app.config["STATS"].last_loop_at = time.time() - 60
    resp = app.test_client().get("/health")
    assert resp.status_code == 503
    assert "stalled" in resp.get_json()["reason"]


def test_portfolio_endpoint(client, portfolio):
    portfolio.apply({"symbol": "ALPHA", "price": 100.0})
    body = client.get("/portfolio").get_json()
    assert body["nav"] == 1000.0
    assert body["positions"]["ALPHA"]["value"] == 1000.0
    assert body["positions"]["BRAVO"]["price"] is None


def test_metrics(client, portfolio):
    portfolio.apply({"symbol": "ALPHA", "price": 100.0})
    text = client.get("/metrics").get_data(as_text=True)
    assert "portfolio_nav 1000.0" in text
    assert "last_price_age_seconds" in text
    assert "price_event_age_seconds" in text
    assert "consumer_lag" in text
    assert "messages_invalid_total" in text
