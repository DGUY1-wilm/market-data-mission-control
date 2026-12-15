# Postmortem: a release passed every deploy check and stopped publishing prices

**Date:** 2026-12-14 · **Duration of impact:** ~38 s of stale prices · **Severity:** critical
(portfolio valued on stale data) · **Status:** resolved, all action items done

> **Context:** this was a planned failure test, not an accident. Release 1.3.0 was built to
> stop publishing to Kafka 30 s after starting (`BAD_RELEASE=stale`) while its HTTP API kept
> working. The test checked whether the deploy pipeline would catch a release that *looks*
> healthy but breaks the data flow. It didn't. This is written blameless and in the same
> format as a real incident.

## Summary

Release 1.3.0 of the price service passed the pre-switch health gate and all 60 s of
post-switch checks, and the deploy script reported **RELEASED**. During that window the
release stopped publishing prices to Kafka. The `StalePrices` alert fired 9 s **before** the
deploy declared success, but the deploy script didn't consult alerts. A manual rollback
restored the previous release in 0.9 s.

## Impact

- The portfolio consumer valued the portfolio on prices up to ~38 s old.
- The price HTTP API kept answering correctly throughout. Request errors: 0.
- Two pages were sent: `StalePrices` and `ServiceDown/portfolio-consumer`. The second was
  misleading, because the consumer itself was fine.

## Timeline (local time, from `deploy/logs/deploys.log` and the alert-sink log)

| Time | Event |
|---|---|
| 16:02:32 | Deploy of 1.3.0 starts. Live: green 1.1.0. Target: blue. |
| 16:02:38 | New release passes the health gate (3/3). |
| 16:02:39 | Router and Kafka publishing switched to blue 1.3.0. Watch window starts. |
| ~16:03:03 | 1.3.0 stops publishing. Its `/health` and `/price` keep returning 200. |
| 16:03:31 | **`StalePrices` fires** (newest price 13 s old). |
| 16:03:36 | `ServiceDown/portfolio-consumer` fires: the consumer's /health returned 503 for stale data. |
| 16:03:40 | **Deploy script reports "RELEASED 1.3.0"**: no failed checks in 60 s. |
| 16:03:40 | Manual rollback started (`deploy.ps1 -Rollback`). |
| 16:03:41 | Rolled back to green 1.1.0 (0.9 s). |
| 16:04:01 | `StalePrices` resolves. |

Three repeat runs measured 38-40 s of stale data each, with `StalePrices` firing 55 s after the
deploy started every time.

## What went wrong

1. **The deploy only checked what the service said about itself.** The watch loop checked
   `/health` and `/price` through the router. Both kept passing, because the failure was in
   the *data pipeline* (Kafka publishing), which neither endpoint exercised.
2. **The signal existed but wasn't connected.** Prometheus had already raised `StalePrices`, a
   critical alert, while the deploy was still watching. Nothing linked the two.
3. **The release's own metrics looked normal.** Its `kafka_publishing` gauge still read 1
   (the simulated bug drops events silently). Only the rate of `kafka_publish_total` showed
   that nothing was being sent.
4. **One problem, two pages.** The consumer's `/health` failed whenever upstream data was
   stale, so on-call also got a `ServiceDown` page that pointed at the wrong component.

## What went well

- `StalePrices`, a symptom-based alert on the thing users care about, caught the failure
  ~28 s after publishing stopped, whatever the cause.
- Blue/green kept the previous release running as a warm standby, so rollback was a 0.9 s
  switch, not a redeploy.

## Action items (all done)

| # | Action | Result (measured, 3 runs) |
|---|---|---|
| 1 | Deploy watch also fails on any **critical Prometheus alert**; watch window 60 → 90 s | Same bad release now **rolls back automatically** 50-52 s after the switch; stale time 38-40 s → **22-25 s** |
| 2 | Deploy **refuses to start** while a critical alert is firing (`-Force` to override) | Prevents stacking a change on top of an active incident |
| 3 | Consumer `/health` changed to **liveness** (is my loop running?); freshness reported but not failing | No misleading `ServiceDown/portfolio-consumer` in the repeat runs |
| 4 | Alertmanager **inhibit rule**: `ServiceDown` for price-service or Kafka suppresses the `StalePrices` page | Price-service outage: 2-3 pages → **1 page** |
| 5 | `StalePrices` also uses **event age** (producer timestamp), not just arrival time | Catches a backlog that "arrival age" misses: slow consumer now alerts at 24-29 s instead of never |

## Lesson

A health check answers "is this process OK?", not "is the system doing its job?". Releases
need to be judged on end-to-end signals (here, whether fresh prices reach the consumer), and
the deploy tooling has to actually read them.
