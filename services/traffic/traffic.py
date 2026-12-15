"""Steady fake client traffic against the price service.

Without traffic, an error-rate alert has nothing to measure. Stdlib only.
"""

import os
import random
import time
import urllib.error
import urllib.request

TARGET = os.environ.get("TARGET_URL", "http://price-service:8000")
RPS = float(os.environ.get("REQUESTS_PER_SECOND", "5"))
SYMBOLS = os.environ.get("SYMBOLS", "ALPHA,BRAVO,CHARLIE,DELTA,ECHO").split(",")
REPORT_EVERY = 60  # seconds


def hit(url):
    try:
        with urllib.request.urlopen(url, timeout=2) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except (urllib.error.URLError, OSError):
        return "conn_error"


def main():
    counts, last_report = {}, time.time()
    print(f"traffic: {RPS} req/s -> {TARGET}", flush=True)
    while True:
        status = hit(f"{TARGET}/price/{random.choice(SYMBOLS)}")
        counts[status] = counts.get(status, 0) + 1
        if time.time() - last_report >= REPORT_EVERY:
            print(f"traffic: last {REPORT_EVERY}s {counts}", flush=True)
            counts, last_report = {}, time.time()
        time.sleep(1 / RPS)


if __name__ == "__main__":
    main()
