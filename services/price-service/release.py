"""Blue/green release helpers for the price service.

- Which color publishes to Kafka: decided by a shared file (deploy/active/
  active-color) that the deploy script writes. It is re-read on every tick, so
  the hand-off needs no restart and survives a container restart.
- Simulated bad releases (BAD_RELEASE), for testing the rollback:
    "health"  after FAIL_AFTER_SECONDS, /health returns 503 and /price returns 500
    "stale"   after FAIL_AFTER_SECONDS, Kafka publishing silently stops while
              the HTTP API still looks perfectly healthy
- Seeding: a new color copies the current prices from the live color, so the
  switch does not make prices jump back to their starting values.
"""

import json
import logging
import time
import urllib.error
import urllib.request

log = logging.getLogger(__name__)

BAD_MODES = {"", "health", "stale"}


def publishing_allowed(color, active_color_file):
    """True if this container should publish to Kafka right now."""
    if not active_color_file or not color:
        return True  # not running blue/green: always publish
    try:
        with open(active_color_file) as fh:
            return fh.read().strip() == color
    except OSError:
        return False  # can't tell: safer not to double-publish


class BadRelease:
    def __init__(self, mode="", fail_after=30.0, started_at=None):
        mode = (mode or "").strip().lower()
        if mode not in BAD_MODES:
            raise ValueError(f"BAD_RELEASE must be one of {sorted(BAD_MODES)}, got {mode!r}")
        self.mode = mode
        self.fail_after = fail_after
        self.started_at = started_at if started_at is not None else time.time()

    def _tripped(self):
        return bool(self.mode) and time.time() - self.started_at >= self.fail_after

    def breaks_http(self):
        return self.mode == "health" and self._tripped()

    def breaks_publishing(self):
        return self.mode == "stale" and self._tripped()


def fetch_seed_prices(url, timeout=3):
    """Get {symbol: price} from another price service's /prices, or None."""
    if not url:
        return None
    try:
        with urllib.request.urlopen(f"{url.rstrip('/')}/prices", timeout=timeout) as resp:
            prices = json.load(resp)["prices"]
        return {str(k): float(v) for k, v in prices.items()}
    except (urllib.error.URLError, OSError, KeyError, ValueError, TypeError) as exc:
        log.warning("could not seed prices from %s: %s", url, exc)
        return None
