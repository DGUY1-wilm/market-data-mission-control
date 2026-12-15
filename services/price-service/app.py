"""Price service: serves simulated prices plus health and metrics.

GET /                service info
GET /prices          all current prices
GET /price/<symbol>  one price (404 if the symbol is unknown)
GET /health          200 if prices are fresh, 503 if they are stale
GET /metrics         Prometheus metrics

If KAFKA_BOOTSTRAP is set, every tick is also published to the Kafka topic,
but only by the ACTIVE color when running blue/green (see release.py).

Runs under gunicorn with ONE worker (threads are fine): the price book lives
in memory, so more workers would mean different prices per worker.
"""

import os
import random
import socket
import time

from flask import Flask, Response, g, jsonify, request
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

from pricebook import PriceBook, Ticker
from release import BadRelease, fetch_seed_prices, publishing_allowed

APP_VERSION = os.environ.get("APP_VERSION", "1.0.0")
COLOR = os.environ.get("COLOR", "")  # "blue" / "green", empty outside blue/green
ACTIVE_COLOR_FILE = os.environ.get("ACTIVE_COLOR_FILE", "")
TICK_INTERVAL = float(os.environ.get("TICK_INTERVAL_SECONDS", "1.0"))
STALE_AFTER = float(os.environ.get("STALE_AFTER_SECONDS", "10"))
KAFKA_BOOTSTRAP = os.environ.get("KAFKA_BOOTSTRAP", "")  # empty = don't publish
KAFKA_TOPIC = os.environ.get("KAFKA_TOPIC", "prices")
# Fault injection for testing alerts: fraction of /price requests that return 500.
INJECT_ERROR_RATE = float(os.environ.get("INJECT_ERROR_RATE", "0"))
# Simulated bad release for testing rollback: "", "health" or "stale".
BAD_RELEASE = os.environ.get("BAD_RELEASE", "")
FAIL_AFTER = float(os.environ.get("FAIL_AFTER_SECONDS", "30"))
SEED_FROM_URL = os.environ.get("SEED_FROM_URL", "")


def create_app(book=None, start_ticker=True, error_rate=None, bad_release=None):
    app = Flask(__name__)
    if book is None:
        book = PriceBook(tickers=fetch_seed_prices(SEED_FROM_URL) if start_ticker else None)
    error_rate = INJECT_ERROR_RATE if error_rate is None else error_rate
    bad = bad_release or BadRelease(BAD_RELEASE, FAIL_AFTER)
    rng = random.Random()
    started_at = time.time()

    # Own registry per app so tests can build several apps without clashes.
    registry = CollectorRegistry()
    requests_total = Counter(
        "http_requests_total",
        "HTTP requests by path and status code",
        ["path", "status"],
        registry=registry,
    )
    request_seconds = Histogram(
        "http_request_duration_seconds",
        "Request latency by path",
        ["path"],
        registry=registry,
    )
    price_gauge = Gauge("price", "Current simulated price", ["symbol"], registry=registry)
    age_gauge = Gauge(
        "price_age_seconds", "Seconds since prices last updated", registry=registry
    )
    ticks_gauge = Gauge("price_ticks", "Number of price updates so far", registry=registry)
    info_gauge = Gauge("app_info", "Build info", ["version", "color"], registry=registry)
    info_gauge.labels(version=APP_VERSION, color=COLOR or "none").set(1)
    publish_total = Counter(
        "kafka_publish_total",
        "Price events sent to Kafka, by result",
        ["result"],
        registry=registry,
    )
    publishing_gauge = Gauge(
        "kafka_publishing", "1 if this instance is the active publisher", registry=registry
    )

    if start_ticker:
        on_tick = None
        if KAFKA_BOOTSTRAP:
            from publisher import KafkaPublisher  # only needed when Kafka is configured

            pub = KafkaPublisher(
                KAFKA_BOOTSTRAP,
                KAFKA_TOPIC,
                on_result=lambda ok: publish_total.labels(result="ok" if ok else "error").inc(),
            )

            def on_tick(snapshot, seq):
                active = publishing_allowed(COLOR, ACTIVE_COLOR_FILE)
                publishing_gauge.set(1 if active else 0)
                # A "stale" bad release drops events silently: the gauge still
                # says 1, exactly like a real bug that nobody's checks notice.
                if active and not bad.breaks_publishing():
                    pub.publish(snapshot, seq)

        Ticker(book, TICK_INTERVAL, on_tick=on_tick).start()

    def route_label():
        # Use the route pattern (/price/<symbol>), not the raw path, to keep
        # metric labels bounded.
        return request.url_rule.rule if request.url_rule else "unmatched"

    @app.before_request
    def _start_timer():
        g.start = time.perf_counter()

    @app.after_request
    def _record(response):
        path = route_label()
        if path != "/metrics":
            requests_total.labels(path=path, status=str(response.status_code)).inc()
            request_seconds.labels(path=path).observe(time.perf_counter() - g.start)
        return response

    @app.get("/")
    def index():
        return jsonify(
            service="price-service",
            version=APP_VERSION,
            color=COLOR or None,
            host=socket.gethostname(),
            note="Simulated prices, not real market data.",
        )

    @app.get("/prices")
    def prices():
        return jsonify(prices=book.snapshot(), age_seconds=round(book.age_seconds(), 2))

    @app.get("/price/<symbol>")
    def price(symbol):
        if bad.breaks_http():
            return jsonify(error="bad release (BAD_RELEASE=health)"), 500
        if error_rate and rng.random() < error_rate:
            return jsonify(error="injected error (INJECT_ERROR_RATE)"), 500
        value = book.get(symbol)
        if value is None:
            return jsonify(error=f"unknown symbol: {symbol}"), 404
        return jsonify(symbol=symbol.upper(), price=value, age_seconds=round(book.age_seconds(), 2))

    @app.get("/health")
    def health():
        age = book.age_seconds()
        fresh = age < STALE_AFTER
        release_ok = not bad.breaks_http()
        healthy = fresh and release_ok
        body = {
            "status": "ok" if healthy else "unhealthy",
            "version": APP_VERSION,
            "color": COLOR or None,
            "uptime_s": round(time.time() - started_at, 1),
            "checks": {
                "prices_fresh": {
                    "ok": fresh,
                    "age_seconds": round(age, 2),
                    "limit_seconds": STALE_AFTER,
                },
                "release": {"ok": release_ok},
            },
        }
        return jsonify(body), (200 if healthy else 503)

    @app.get("/metrics")
    def metrics():
        for symbol, value in book.snapshot().items():
            price_gauge.labels(symbol=symbol).set(value)
        age_gauge.set(book.age_seconds())
        ticks_gauge.set(book.tick_count)
        return Response(generate_latest(registry), mimetype=CONTENT_TYPE_LATEST)

    app.config["BOOK"] = book
    return app


if __name__ == "__main__":
    # Local dev only: python app.py  (in Docker, gunicorn calls create_app())
    create_app().run(host="127.0.0.1", port=8000)
