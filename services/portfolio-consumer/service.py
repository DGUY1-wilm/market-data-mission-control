"""Portfolio consumer: values a fixed portfolio from the Kafka price stream.

GET /           service info
GET /portfolio  positions, latest prices, NAV
GET /health     200 if the consumer loop is running (liveness); data age is reported too
GET /metrics    Prometheus metrics (NAV, price age, consumer lag, message counts)

Runs under gunicorn with ONE worker: the portfolio lives in memory and only
one Kafka consumer thread should run per container.
"""

import atexit
import os
import socket
import time
from types import SimpleNamespace

from flask import Flask, Response, jsonify
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    generate_latest,
)

from portfolio import Portfolio

APP_VERSION = os.environ.get("APP_VERSION", "1.0.0")
STALE_AFTER = float(os.environ.get("STALE_AFTER_SECONDS", "10"))
KAFKA_BOOTSTRAP = os.environ.get("KAFKA_BOOTSTRAP", "kafka:9092")
KAFKA_TOPIC = os.environ.get("KAFKA_TOPIC", "prices")
GROUP_ID = os.environ.get("KAFKA_GROUP_ID", "portfolio-consumer")
PROCESS_DELAY = float(os.environ.get("PROCESS_DELAY_SECONDS", "0"))
LOOP_STALL_AFTER = float(os.environ.get("LOOP_STALL_AFTER_SECONDS", "15"))


def create_app(portfolio=None, start_consumer=True):
    app = Flask(__name__)
    portfolio = portfolio or Portfolio()
    started_at = time.time()

    registry = CollectorRegistry()
    stats = SimpleNamespace(
        consumed=Counter("messages_consumed_total", "Price events applied", registry=registry),
        invalid=Counter("messages_invalid_total", "Malformed events skipped", registry=registry),
        kafka_errors=Counter("kafka_errors_total", "Kafka client errors", registry=registry),
        lag=Gauge("consumer_lag", "Messages behind the end of the topic", registry=registry),
        # Heartbeat from the consumer loop; /health uses it (liveness).
        last_loop_at=time.time(),
    )
    nav_gauge = Gauge("portfolio_nav", "Portfolio net asset value", registry=registry)
    age_gauge = Gauge(
        "last_price_age_seconds",
        "Seconds since the last price arrived (since startup if none yet)",
        registry=registry,
    )
    event_age_gauge = Gauge(
        "price_event_age_seconds",
        "Age of the newest applied price by producer timestamp (since startup if none yet)",
        registry=registry,
    )
    Gauge("app_info", "Build info", ["version"], registry=registry).labels(
        version=APP_VERSION
    ).set(1)

    if start_consumer:
        from consumer import PriceConsumer  # only needed when running for real

        worker = PriceConsumer(
            portfolio, stats, KAFKA_BOOTSTRAP, KAFKA_TOPIC, GROUP_ID, PROCESS_DELAY
        )
        worker.start()
        # On shutdown (docker stop / SIGTERM), close the Kafka consumer cleanly
        # so it LEAVES the consumer group at once. Without this, Kafka waits for
        # the session timeout before handing the partition to the next consumer.
        atexit.register(worker.shutdown)

    def price_age():
        age = portfolio.price_age_seconds()
        return age if age is not None else time.time() - started_at

    def event_age():
        age = portfolio.event_age_seconds()
        return age if age is not None else time.time() - started_at

    @app.get("/")
    def index():
        return jsonify(service="portfolio-consumer", version=APP_VERSION,
                       host=socket.gethostname())

    @app.get("/portfolio")
    def show_portfolio():
        return jsonify(
            nav=portfolio.nav(),
            complete=portfolio.is_complete(),
            price_age_seconds=round(price_age(), 2),
            event_age_seconds=round(event_age(), 2),
            positions=portfolio.snapshot(),
        )

    @app.get("/health")
    def health():
        # Liveness: is MY consumer loop running? Stale data from upstream is
        # reported (and alerted on by StalePrices) but does not make this
        # service unhealthy. Otherwise one upstream outage pages twice.
        loop_age = time.time() - stats.last_loop_at
        ok = loop_age < LOOP_STALL_AFTER
        data_age = max(price_age(), event_age())
        body = {
            "status": "ok" if ok else "unhealthy",
            "reason": "consumer loop running" if ok
            else f"consumer loop stalled ({loop_age:.1f}s since last poll)",
            "version": APP_VERSION,
            "uptime_s": round(time.time() - started_at, 1),
            "data": {
                "fresh": data_age < STALE_AFTER,
                "age_seconds": round(data_age, 2),
                "limit_seconds": STALE_AFTER,
            },
        }
        return jsonify(body), (200 if ok else 503)

    @app.get("/metrics")
    def metrics():
        nav_gauge.set(portfolio.nav())
        age_gauge.set(price_age())
        event_age_gauge.set(event_age())
        return Response(generate_latest(registry), mimetype=CONTENT_TYPE_LATEST)

    app.config["STATS"] = stats
    return app


if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=8001)
