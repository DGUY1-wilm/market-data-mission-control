# Runbook

One section per alert. Each alert's `runbook` annotation links here. All commands run from the
repo root in PowerShell.

**First, for any alert:**

```powershell
.\scripts\show.ps1 status                 # what's UP/DOWN, live version, freshness, publishing, lag, alerts
.\scripts\show.ps1 pager                  # what has paged, and when
docker compose logs --since 10m <service> # what did the service say?
```

Useful pages: Prometheus alerts http://127.0.0.1:9090/alerts · Alertmanager http://127.0.0.1:9093

**If it started right after a deploy, roll back first and investigate second:**

```powershell
.\deploy\deploy.ps1 -Rollback
```

If it says **REFUSED**, the standby is a release that already failed (it was auto-rolled back
or rolled back by hand). Don't force it. Deploy the last good version instead, e.g.
`.\deploy\deploy.ps1 -Version 1.1.0`. `-Force` exists for the rare case where you are sure.

---

## ServiceDown

**Severity:** critical · **Means:** a service failed its health check 3 times in a row (~15 s).
`service` says which one:

| service | Health check | What "down" means |
|---|---|---|
| `price-service` | `GET /health` through the router | Users of the price API get errors; no new prices are published |
| `portfolio-consumer` | `GET /health` on :8001 | The consumer **loop** has stopped polling Kafka (process hung or dead) |
| `kafka` | TCP connect to kafka:9092 | The broker is unreachable; nothing moves through the pipeline |

When the price service, Kafka or the consumer is down, `StalePrices` is expected too.
Alertmanager suppresses its notification (from the first failed probe until 45 s after
recovery, via the silent `ProbeFailing` alert) so you only get paged for the cause.

**Check**

```powershell
.\scripts\show.ps1 status                                                # which piece is DOWN, which color is live
docker compose ps price-blue price-green price-router portfolio-consumer kafka   # stopped, restarting, unhealthy?
```

**Fix**

- Container stopped or exited: `docker compose start <service>` (or `up -d <service>`).
- Live price color broken after a deploy: `.\deploy\deploy.ps1 -Rollback`.
- Consumer running but unhealthy (loop stalled): `docker compose restart portfolio-consumer`.
  It leaves the Kafka group cleanly, so the restart costs only a second or two of data.
- Kafka down: `docker compose start kafka`. Expect ~35 s until everything is clear again (measured).

**Resolved when** the alert clears and `.\scripts\show.ps1 status` shows price freshness under 2 s.

---

## StalePrices

**Severity:** critical · **Means:** the portfolio is being valued on prices more than 10 s old.
It uses the worse of two ages:

- `last_price_age_seconds`: time since a price **arrived**. High means nothing is arriving.
- `price_event_age_seconds`: age of the newest price by the **producer's** timestamp. High
  while the arrival age is low means prices are arriving, but from a backlog.

**Check: which age is high?**

```powershell
.\scripts\show.ps1 portfolio    # Arrival age vs Event age, color-coded
```

| Arrival age | Event age | Likely cause | Next step |
|---|---|---|---|
| high | high | Nothing arriving: price service, Kafka, or publishing stopped | Check `ServiceDown`. If none, check publishing (below). |
| low | high | Consumer is behind (backlog) | See [ConsumerLag](#consumerlag) |

**Is the live price color actually publishing?** A release can look healthy over HTTP and
still publish nothing:

```powershell
.\scripts\show.ps1 status    # look at the "Publishing" line
```

Healthy is about **5 prices/s from the live color**. If it says **NOTHING**, the live release is
not publishing. **Roll back:** `.\deploy\deploy.ps1 -Rollback`.
(See [the postmortem](postmortems/2026-12-14-release-stopped-publishing.md).)

**Resolved when** both ages are under 10 s and the alert clears.

---

## ConsumerLag

**Severity:** warning · **Means:** the consumer group has been more than 50 messages
(~10 s of data) behind for over a minute. Measured by `lag-monitor` from Kafka's committed
offsets, so it keeps rising while the consumer is dead and does not reset when it restarts.

**Check**

```powershell
.\scripts\show.ps1 status                                                  # "Consumer lag" line
docker compose ps portfolio-consumer
docker compose exec -T portfolio-consumer printenv PROCESS_DELAY_SECONDS   # artificial slowdown on?
```

- **Lag rising, consumer healthy:** it's too slow for the incoming rate (5 events/s). In this lab
  that's usually `PROCESS_DELAY_SECONDS` left on. Fix:
  `Remove-Item Env:PROCESS_DELAY_SECONDS; docker compose up -d portfolio-consumer`.
- **Lag rising, consumer down:** treat as [ServiceDown](#servicedown) for the consumer.

**Resolved when** lag is back under ~10 and the alert clears. A 450-message backlog drained
in about 10-15 s in testing.

---

## LagMonitorFailing

**Severity:** warning · **Means:** `lag-monitor` hasn't been able to measure lag for 2 minutes,
so **ConsumerLag can't fire**. The monitoring is partly blind.

**Check / fix**

```powershell
docker compose logs --since 5m lag-monitor
docker compose restart lag-monitor
```

If Kafka is down, this follows from that. Fix Kafka first.

---

## HighErrorRate

**Severity:** warning · **Means:** more than 5% of price API requests returned 5xx for over a
minute.

**Check**

```powershell
Get-Content deploy\active\active-color                         # live color
docker compose exec -T price-blue printenv INJECT_ERROR_RATE    # fault injection left on?
docker compose logs --since 5m price-blue price-green
```

**Fix**

- Started right after a deploy: `.\deploy\deploy.ps1 -Rollback`.
- `INJECT_ERROR_RATE` set: `Remove-Item Env:INJECT_ERROR_RATE; docker compose up -d price-blue price-green`.

**Resolved when** the error rate is under 5% for a minute (the alert clears about 45 s after
the cause is fixed, because it uses a 1-minute window).
