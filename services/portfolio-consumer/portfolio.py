"""Portfolio math and event parsing. No Kafka here, so it is easy to test."""

import json
import threading
import time

# Fixed, made-up holdings (shares per symbol).
DEFAULT_POSITIONS = {
    "ALPHA": 100,
    "BRAVO": 200,
    "CHARLIE": 50,
    "DELTA": 150,
    "ECHO": 1000,
}


def parse_event(raw):
    """Turn a Kafka message value into {"symbol", "price"}; raise ValueError if bad.

    Bad messages are skipped and counted instead of crashing the consumer
    (one malformed message should not stop the whole pipeline).
    """
    try:
        data = json.loads(raw)
        symbol = str(data["symbol"]).upper()
        price = float(data["price"])
    except (TypeError, KeyError, ValueError) as exc:
        raise ValueError(f"malformed price event: {exc}") from exc
    if not symbol or price <= 0:
        raise ValueError("price event has empty symbol or non-positive price")
    event = {"symbol": symbol, "price": price}
    # Producer timestamp (optional): lets us tell how OLD a price is, not just
    # when it arrived. A consumer working through a backlog receives prices
    # every few ms, but they can be minutes old.
    try:
        event["ts"] = float(data["ts"])
    except (KeyError, TypeError, ValueError):
        pass
    return event


class Portfolio:
    def __init__(self, positions=None):
        self._lock = threading.Lock()
        self.positions = dict(positions or DEFAULT_POSITIONS)
        self.prices = {}
        # When WE last received a price (our clock, not the producer's).
        self.last_price_at = None
        # Producer timestamp of the newest price applied (event time).
        self.last_event_ts = None

    def apply(self, event, now=None):
        """Record a price. Returns False for symbols we don't hold."""
        if event["symbol"] not in self.positions:
            return False
        with self._lock:
            self.prices[event["symbol"]] = event["price"]
            self.last_price_at = now if now is not None else time.time()
            if "ts" in event:
                self.last_event_ts = max(self.last_event_ts or 0.0, event["ts"])
        return True

    def event_age_seconds(self, now=None):
        """How old the newest price is by the PRODUCER's clock, or None.

        Same host here, so clocks agree. Across machines this needs NTP-synced
        clocks, or it measures skew as well as delay.
        """
        if self.last_event_ts is None:
            return None
        return (now if now is not None else time.time()) - self.last_event_ts

    def nav(self):
        """Net asset value: sum of shares x latest price for priced symbols."""
        with self._lock:
            return round(sum(qty * self.prices[s] for s, qty in self.positions.items()
                             if s in self.prices), 2)

    def is_complete(self):
        """True once every held symbol has at least one price."""
        with self._lock:
            return all(s in self.prices for s in self.positions)

    def price_age_seconds(self, now=None):
        """Seconds since the last price arrived, or None if none has arrived."""
        if self.last_price_at is None:
            return None
        return (now if now is not None else time.time()) - self.last_price_at

    def snapshot(self):
        with self._lock:
            return {
                s: {"shares": q, "price": self.prices.get(s),
                    "value": round(q * self.prices[s], 2) if s in self.prices else None}
                for s, q in self.positions.items()
            }
