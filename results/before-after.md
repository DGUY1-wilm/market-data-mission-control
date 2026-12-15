# Failure experiments: before vs. after fixes

Measured 2026-12-14 with `chaos/run-experiments.ps1`, 3 runs per experiment, 1-second
sampling (timings are good to about +/- 1-2 s). Raw data: `experiments-baseline.csv`,
`experiments-after-fixes.csv` and the matching `.log` files. Ranges are min-max over the 3 runs.

- **Stale** = seconds the consumer's newest price was over 10 s old, or the consumer was unreachable.
- **Pages** = notifications that actually reached the alert sink. Alerts that only fired inside
  Prometheus, or that Alertmanager inhibited, don't count.
- **Recover** = seconds from the fix (or from the failure, when recovery is automatic) until
  no alerts were active and data was fresh.

| Experiment | Before | After |
|---|---|---|
| **Consumer crash** (SIGTERM, Docker restarts it) | 46-49 s stale, 2 pages (ServiceDown + StalePrices), recover 55-56 s | **1-2 s stale, 0 pages**, recover 20 s (the harness waits at least 20 s) |
| **Price service down 30 s** | detected 20-25 s, 3 alerts / 2-3 pages (incl. a misleading ServiceDown for the consumer) | detected 20-22 s, **1 page** (ServiceDown/price-service; StalePrices inhibited). See round 3: this was not reliable until a later fix |
| **Kafka down 30 s** | 109-111 s stale, recover 69 s after Kafka restart, no alert named Kafka | **60-62 s stale, recover 34 s**, ServiceDown/kafka at 19 s, 1-2 pages (1 page in 3/3 after round 3) |
| **Slow consumer** (0.5 s/message for 150 s) | ConsumerLag at 119-120 s; the actual staleness was **never alerted**. The StalePrices/ServiceDown that did fire came from the restart gap. 4-5 pages | **StalePrices at 24-29 s** (event age), ConsumerLag at 84 s, 2 pages (StalePrices + ConsumerLag: two different signals, both expected) |
| **Bad release: health breaks** | auto-rollback 31 s after switch, 27-49 failed requests | same: 31 s, 28-50 failed requests (no fix targeted this) |
| **Bad release: silently stops publishing** | deploy reported **RELEASED**, StalePrices at 55 s, rollback had to be manual, 38-40 s stale* | **auto-rollback 50-52 s after switch**, 22-25 s stale, 1 page |

\* The "before" harness rolled back the instant the deploy finished, which is faster than a
person would. Real-world staleness before the fix would have been longer.

## What each fix changed

1. **Event-time staleness:** the consumer tracks how old the newest price is by the producer's
   timestamp, not only when it arrived. This is why a slow consumer now raises StalePrices at
   ~25 s instead of never.
2. **Clean consumer-group exit + 10 s session timeout:** on shutdown the consumer leaves the
   group, so its replacement gets the partition at once. Consumer crash went from 46-49 s stale
   to 1-2 s. Kafka recovery roughly halved.
3. **External lag monitor:** lag is measured from Kafka's committed offsets, outside the
   consumer. It no longer resets to 0 on restart (`max_lag_ext` in the CSV). ConsumerLag fired
   at 84 s vs. 120 s, partly because offsets are now committed every 1 s.
4. **Fewer, better pages:** the consumer's /health now means "my loop is running", not
   "upstream is healthy". Kafka has its own health probe. Alertmanager inhibits StalePrices
   when the price service or Kafka is the cause. One incident, one page.
5. **Deploy watches alerts:** the deploy's watch window also fails on any critical Prometheus
   alert, runs 90 s instead of 60, and refuses to start during an active incident. The "looks
   healthy but broke the pipeline" release now rolls back by itself.

## Round 3: the paging race (found during a manual walkthrough)

The "after" table above showed 1 page for the price-service outage in 3 of 3 runs. A manual
re-test later the same day got **2 pages** for the same failure, and a 25 s pause of the
portfolio service also paged twice. The 1-page result had partly been luck.

**Why:** `StalePrices` crosses its 10 s threshold a few seconds *before* `ServiceDown` can
confirm a dead service (3 failed probes, ~15-20 s). The inhibit rule only suppresses a
notification once the cause alert is already firing, so the symptom sometimes paged first. Two
related Alertmanager effects made it worse:

- Prometheus re-sends *resolved* alerts for 15 minutes, so a repeat outage joins an existing
  alert group. That group skips `group_wait` and waits for the next `group_interval` tick.
- With `group_interval: 30s`, a ~25 s outage alert could fire and resolve *between* ticks and
  **never page at all** (seen in 2 runs).

Measured fix attempts, producer-down ×3 and kafka-down ×3 each (raw data in the matching CSVs):

| Attempt | Change | Result |
|---|---|---|
| `pager-race-fix`, `after-pager-fix` | Hold `StalePrices` notifications 20 s (`group_wait`) | Still 2 pages in 2 of 6 runs; one run sent 0 pages |
| `pager-fix-final` | Silent `ProbeFailing` alert (first failed probe, never pages) also inhibits `StalePrices` | 1 run with 2 pages: `StalePrices` paged *after* Kafka recovered, while the backlog drained. 1 run sent 0 pages |
| **`pager-fix-v3`** | + `ProbeFailing` keeps firing 45 s after recovery (`keep_firing_for`), `group_interval: 5s` | **Exactly 1 page, naming the cause, in all 10 runs:** price service ×3, Kafka ×3, consumer paused 25 s ×3, silent-stop release ×1 (still auto-rolled back, 46 s after switch) |

The same runs also caught a lag-monitor bug: after a Kafka restart its admin client sometimes
stayed wedged (every request timed out) until the *next* Kafka restart, ~10 minutes later
(`pager-race-fix`, kafka-down run 1). It now rebuilds its Kafka clients after 3 failed checks
in a row, and recovered within seconds in every later run.

**Startup page:** a fresh `docker compose up` paged `ServiceDown/price-service` once, because
Prometheus probed the router while the price service was still booting (the router returned 502
for ~15 s). Docker Compose now starts the router only after both price colors are healthy, and
Prometheus only after the router, consumer and Kafka are up. Two fresh starts afterwards: 0
pages.

## Still open / limits

- Kafka down still means ~60 s of stale data. The broker restart itself takes time, and with a
  single broker there is no failover.
- The bad "health" release still causes ~5-8 s of errors before rollback, because 3 failed
  checks 2 s apart are needed to roll back. Fewer checks would roll back faster but risk
  rolling back on a blip.
- Single host, single broker, simulated prices. These numbers show behaviour, not production
  capacity.
