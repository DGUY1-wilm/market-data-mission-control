"""Simulated price book: fake tickers that move by a small random walk.

Prices are NOT real market data. Each tick nudges every price by a small
random percentage, which is enough to make "is the data still moving?"
a meaningful health question.
"""

import random
import threading
import time

DEFAULT_TICKERS = {
    "ALPHA": 120.00,
    "BRAVO": 45.50,
    "CHARLIE": 310.25,
    "DELTA": 78.10,
    "ECHO": 15.75,
}


class PriceBook:
    def __init__(self, tickers=None, seed=None, volatility=0.002):
        self._lock = threading.Lock()
        self._prices = dict(tickers or DEFAULT_TICKERS)
        self._rng = random.Random(seed)
        self._volatility = volatility
        self.tick_count = 0
        self.last_tick_at = time.time()

    def tick(self):
        """Move every price one step. Prices never go below 0.01."""
        with self._lock:
            for symbol, price in self._prices.items():
                change = self._rng.gauss(0, self._volatility)
                self._prices[symbol] = max(0.01, round(price * (1 + change), 2))
            self.tick_count += 1
            self.last_tick_at = time.time()

    def get(self, symbol):
        with self._lock:
            return self._prices.get(symbol.upper())

    def snapshot(self):
        with self._lock:
            return dict(self._prices)

    def age_seconds(self):
        """Seconds since the last tick (how stale the prices are)."""
        return time.time() - self.last_tick_at


class Ticker(threading.Thread):
    """Background thread that ticks the price book on an interval."""

    def __init__(self, book, interval=1.0, on_tick=None):
        super().__init__(daemon=True, name="price-ticker")
        self.book = book
        self.interval = interval
        self.on_tick = on_tick  # called with a snapshot after each tick
        self._stop_event = threading.Event()

    def run(self):
        while not self._stop_event.wait(self.interval):
            self.book.tick()
            if self.on_tick:
                self.on_tick(self.book.snapshot(), self.book.tick_count)

    def stop(self):
        self._stop_event.set()
