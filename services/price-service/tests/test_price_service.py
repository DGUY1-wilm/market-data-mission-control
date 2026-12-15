import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app as app_module
from pricebook import PriceBook


@pytest.fixture
def book():
    return PriceBook(seed=42)


@pytest.fixture
def client(book):
    # No background ticker: tests drive ticks by hand.
    return app_module.create_app(book=book, start_ticker=False).test_client()


def test_tick_moves_prices_and_counts(book):
    before = book.snapshot()
    book.tick()
    assert book.tick_count == 1
    assert book.snapshot() != before


def test_prices_never_go_below_floor():
    book = PriceBook(tickers={"X": 0.01}, seed=1, volatility=0.5)
    for _ in range(200):
        book.tick()
    assert book.get("X") >= 0.01


def test_get_is_case_insensitive(book):
    assert book.get("alpha") == book.get("ALPHA")


def test_price_endpoint(client):
    resp = client.get("/price/ALPHA")
    assert resp.status_code == 200
    assert resp.get_json()["symbol"] == "ALPHA"


def test_unknown_symbol_is_404(client):
    assert client.get("/price/NOPE").status_code == 404


def test_injected_errors_return_500(book):
    client = app_module.create_app(book=book, start_ticker=False, error_rate=1.0).test_client()
    assert client.get("/price/ALPHA").status_code == 500
    # Health is not affected by injected errors.
    assert client.get("/health").status_code == 200


def test_health_ok_when_fresh(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.get_json()["checks"]["prices_fresh"]["ok"] is True


def test_health_503_when_stale(client, book):
    book.last_tick_at = time.time() - 60  # pretend no update for a minute
    resp = client.get("/health")
    assert resp.status_code == 503
    assert resp.get_json()["status"] == "unhealthy"


def test_publisher_sends_one_keyed_event_per_symbol(monkeypatch):
    import publisher

    sent = []

    class FakeProducer:
        def __init__(self, _config):
            pass

        def produce(self, topic, key, value, on_delivery):
            sent.append((topic, key, json.loads(value)))
            on_delivery(None, None)

        def poll(self, _timeout):
            pass

    monkeypatch.setattr(publisher, "Producer", FakeProducer)
    results = []
    pub = publisher.KafkaPublisher("unused:9092", "prices", on_result=results.append)
    pub.publish({"ALPHA": 1.5, "BRAVO": 2.5}, seq=7)

    assert [(t, k) for t, k, _ in sent] == [("prices", b"ALPHA"), ("prices", b"BRAVO")]
    assert sent[0][2]["price"] == 1.5 and sent[0][2]["seq"] == 7
    assert results == [True, True]


def test_publisher_counts_full_buffer_as_failure(monkeypatch):
    import publisher

    class FullProducer:
        def __init__(self, _config):
            pass

        def produce(self, *args, **kwargs):
            raise BufferError("queue full")

        def poll(self, _timeout):
            pass

    monkeypatch.setattr(publisher, "Producer", FullProducer)
    results = []
    publisher.KafkaPublisher("x", "prices", on_result=results.append).publish({"A": 1.0}, 1)
    assert results == [False]


def test_metrics_exposes_prices_and_requests(client):
    client.get("/price/ALPHA")
    body = client.get("/metrics").get_data(as_text=True)
    assert 'price{symbol="ALPHA"}' in body
    assert "price_age_seconds" in body
    assert 'http_requests_total{path="/price/<symbol>",status="200"}' in body
