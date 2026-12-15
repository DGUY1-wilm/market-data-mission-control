"""Alert sink: receives Alertmanager webhooks and logs one line per alert.

Stands in for a pager/Slack/email. Stdlib only.
POST /alerts  Alertmanager webhook endpoint
GET  /alerts  last 200 alert lines as JSON (handy for demos and measuring)
"""

import json
import os
from collections import deque
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "9095"))
HISTORY = deque(maxlen=200)


def format_alerts(payload, received_at=None):
    """One record per alert in an Alertmanager webhook payload."""
    received_at = received_at or datetime.now(UTC).isoformat(timespec="seconds")
    records = []
    for alert in payload.get("alerts", []):
        labels = alert.get("labels", {})
        records.append(
            {
                "received_at": received_at,
                "status": alert.get("status", "unknown").upper(),
                "alertname": labels.get("alertname", "?"),
                "severity": labels.get("severity", "?"),
                "service": labels.get("service", "-"),
                "summary": alert.get("annotations", {}).get("summary", ""),
                "starts_at": alert.get("startsAt"),
                "ends_at": alert.get("endsAt"),
            }
        )
    return records


def log_line(rec):
    """One readable, column-aligned line per notification (UTC time)."""
    time = (rec["received_at"] or "")[11:19] or "--:--:--"
    summary = rec["summary"]
    prefix = f"{rec['service']}: "
    summary = summary.removeprefix(prefix)
    line = (
        f"{time} UTC  {rec['status']:<9}{rec['alertname']:<17}"
        f"{rec['severity']:<10}{rec['service']}"
    )
    if rec["status"] == "FIRING" and summary:
        line += f"  - {summary}"
    return line


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/alerts":
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length", 0))
        try:
            payload = json.loads(self.rfile.read(length))
        except json.JSONDecodeError:
            self.send_error(400, "invalid JSON")
            return
        for rec in format_alerts(payload):
            HISTORY.append(rec)
            print(log_line(rec), flush=True)
        self.send_response(200)
        self.end_headers()

    def do_GET(self):
        if self.path == "/alerts":
            body = json.dumps(list(HISTORY)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/health":
            self.send_response(200)
            self.end_headers()
        else:
            self.send_error(404)

    def log_message(self, *_args):  # keep stdout for alert lines only
        pass


if __name__ == "__main__":
    print(f"alert-sink listening on :{PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
