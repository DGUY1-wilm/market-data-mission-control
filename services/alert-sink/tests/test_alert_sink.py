import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sink import format_alerts


def test_format_firing_and_resolved():
    payload = {
        "alerts": [
            {
                "status": "firing",
                "labels": {"alertname": "StalePrices", "severity": "critical",
                           "service": "portfolio-consumer"},
                "annotations": {"summary": "prices 12s old"},
                "startsAt": "2026-12-14T10:00:00Z",
            },
            {"status": "resolved", "labels": {"alertname": "ServiceDown"}},
        ]
    }
    recs = format_alerts(payload, received_at="T")
    assert recs[0]["status"] == "FIRING"
    assert recs[0]["service"] == "portfolio-consumer"
    assert recs[0]["summary"] == "prices 12s old"
    assert recs[1]["status"] == "RESOLVED"
    assert recs[1]["severity"] == "?"


def test_empty_payload():
    assert format_alerts({}) == []


def test_log_line_is_readable():
    from sink import log_line

    rec = {
        "received_at": "2026-12-14T22:42:36+00:00",
        "status": "FIRING",
        "alertname": "StalePrices",
        "severity": "critical",
        "service": "portfolio-consumer",
        "summary": "portfolio-consumer: newest price is 22.91s old (limit 10s)",
    }
    line = log_line(rec)
    assert line.startswith("22:42:36 UTC  FIRING")
    assert line.endswith("- newest price is 22.91s old (limit 10s)")
    assert "portfolio-consumer: " not in line  # service name not repeated

    resolved = log_line({**rec, "status": "RESOLVED"})
    assert "newest price" not in resolved  # resolved lines stay short
