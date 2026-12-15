# Market Data Mission Control

A small, local market-data platform built to practice production operations end to end:
**stream data → monitor it → alert on it → ship releases safely → break it on purpose →
measure → fix → measure again.**

A price service streams simulated prices through **Kafka** to a portfolio service that values a
portfolio live. **Prometheus** and **Alertmanager** watch the whole pipeline, and a
**blue/green** deploy script releases new versions behind **nginx** and rolls them back
automatically when they misbehave. Everything runs in Docker Compose on one machine.

> **Scope:** one host, one Kafka broker, simulated prices (not real market data), synthetic
> traffic. It shows streaming, observability, alert design, release safety and failure testing.
> It does **not** show high availability, real production traffic, scale or Kubernetes.

**Want to run it yourself?** [GETTING_STARTED.md](GETTING_STARTED.md) explains it in plain
language and has every command.

| Bad release rolled back automatically | Price service down: 3 alerts firing |
|---|---|
| ![Deploy script rolling back a release that stopped publishing](docs/img/01-auto-rollback.png) | ![Status screen during a price-service outage: router down, nothing publishing, prices 81 s old, ServiceDown and StalePrices firing](docs/img/02-alert-firing.png) |
| **Price age during a failure and recovery** | **...but only 1 page per outage** |
| ![Graph of price age spiking and recovering](docs/img/03-price-age-graph.png) | ![Pager history: one ServiceDown page per outage (a portfolio-service pause, then the price-service outage); StalePrices was silenced](docs/img/04-one-page-pager.png) |

---

## Architecture

```mermaid
flowchart LR
    clients([Clients]) --> router[nginx router]
    router --> price["Price service<br/>blue + green"]
    price -->|prices| kafka[(Kafka)]
    kafka --> portfolio[Portfolio service]

    price -.-> prom[Prometheus]
    kafka -.-> prom
    portfolio -.-> prom
    prom --> am[Alertmanager] --> pager[Alert sink]

    deploy{{deploy script}} -->|switch / roll back| router
```

Solid arrows are data; dotted arrows are monitoring.

### How the pieces fit

| # | Flow | What happens |
|---|---|---|
| 1 | **Data path** | The live price color updates 5 fake tickers every second and publishes each tick to Kafka (keyed by symbol). The consumer applies each price, revalues the portfolio (NAV) and tracks two ages: when the newest price **arrived**, and how old it **is** by the producer's timestamp. |
| 2 | **User path** | Clients call the price API through nginx on `:8000`. nginx forwards to whichever color is live. `/admin` is blocked at the router. |
| 3 | **Monitoring path** | Prometheus scrapes every service's `/metrics` every 5 s, and blackbox-exporter probes health **from outside**: HTTP `/health` through the router and on the consumer, TCP on Kafka. Alertmanager groups alerts, suppresses symptom alerts when the cause is known, and sends them to the alert sink. |
| 4 | **Release path** | `deploy.ps1` starts the new version on the idle color, gates on health, switches the router and the Kafka publisher, then watches the router **and** Prometheus alerts. 3 failed checks in a row trigger an automatic rollback to the still-running old color. |

### Containers

| Service | Role | Tech | Host port |
|---|---|---|---|
| `price-blue`, `price-green` | Price API + Kafka producer (two copies for blue/green) | Python 3.12, Flask, gunicorn, confluent-kafka | via router |
| `price-router` | Routes traffic to the live color | nginx (unprivileged) | `8000` |
| `kafka` / `kafka-init` | Single broker (KRaft) / one-shot topic creation | Apache Kafka 4.0 | none (internal only) |
| `portfolio-consumer` | Values the portfolio from the price stream | Python, Flask, confluent-kafka | `8001` |
| `lag-monitor` | Consumer lag from Kafka's committed offsets | Python, confluent-kafka AdminClient | none |
| `blackbox` | Health probes from outside the services | prom/blackbox-exporter | none |
| `prometheus` | Metrics, alert rules | Prometheus 3.1 | `9090` |
| `alertmanager` | Routing, grouping, inhibition | Alertmanager 0.28 | `9093` |
| `alert-sink` | Logs every notification (stands in for a pager) | Python stdlib | `9095` |
| `traffic` | Steady synthetic client load | Python stdlib | none |

All host ports bind to `127.0.0.1` only. The Python containers run as a non-root user with a
read-only filesystem, all Linux capabilities dropped, and `no-new-privileges`.

### Release flow

```mermaid
flowchart LR
    start[Start new version] --> gate{Healthy?}
    gate -->|no| stop[Blocked]
    gate -->|yes| switch[Switch traffic]
    switch --> watch{"Healthy for 90 s?<br/>(router + alerts)"}
    watch -->|yes| done[Released]
    watch -->|no| back[Roll back]
```

---

## Alerts

| Alert | Fires when | Severity | Why this design |
|---|---|---|---|
| `ServiceDown` | A health probe fails 3 times in a row (~15 s). Covers price API, consumer, Kafka | critical | Probed from outside; one blip doesn't page |
| `StalePrices` | Newest price > 10 s old, by arrival time **or** producer time | critical | Symptom alert on what matters, whatever the cause. Event time catches backlogs |
| `ConsumerLag` | Group > 50 messages behind for 1 min | warning | Measured outside the consumer, so it survives restarts |
| `LagMonitorFailing` | Lag can't be measured for 2 min | warning | Watches the watcher |
| `HighErrorRate` | > 5% of API requests 5xx for 1 min | warning | Brief blips during a rollback don't page |
| `ProbeFailing` | First failed health probe; stays on 45 s after recovery | info | **Never pages.** Exists only to suppress `StalePrices` (below) |

**Inhibition:** when the price service, Kafka or the portfolio service is down, `StalePrices`
is an expected consequence, so its notification is suppressed. One incident, one page. The
suppression starts at the first failed probe (`ProbeFailing`), because `StalePrices` can cross
its threshold before `ServiceDown` confirms the outage. That race double-paged in testing; see
[round 3 of the results](results/before-after.md#round-3-the-paging-race-found-during-a-manual-walkthrough).
All rules have unit tests in
[`alerts_test.yml`](monitoring/prometheus/alerts_test.yml). What to do for each:
[docs/runbook.md](docs/runbook.md).

![Alertmanager during the price-service outage, filtered to the pager receiver with "Inhibited" shown: ServiceDown and StalePrices are both listed, but StalePrices only appears because inhibited alerts are included](docs/img/04-one-page-not-three.png)

*Alertmanager during the price-service outage, with inhibited alerts shown. Both alerts reached
it, but `StalePrices` is inhibited, so the only page was `ServiceDown`
([pager history](docs/img/04-one-page-pager.png)).*

---

## Results

Six failure scenarios, 3 runs each, measured before and after fixing the gaps the first round
exposed. Full table and method: [results/before-after.md](results/before-after.md).

| Scenario | Before | After |
|---|---|---|
| Consumer crash (auto-restarted) | 46-49 s stale data, 2 pages | **1-2 s**, 0 pages |
| Price service down 30 s | 3 alerts, 2-3 pages | **1 page** (root cause), 3/3 runs after the paging-race fix |
| Kafka down 30 s | ~110 s stale, 69 s to recover | **~61 s**, 34 s to recover |
| Slow consumer | Staleness **never alerted** | **StalePrices at 24-29 s** |
| Release that breaks its health check | Auto-rollback 31 s after switch | Same |
| Release that silently stops publishing | Deploy said **RELEASED**; manual rollback | **Auto-rollback** 50-52 s after switch |

A later manual walkthrough found that the 1-page result was partly luck (a race between the
symptom and cause alerts). After the fix: **exactly 1 page, naming the cause, in 10 of 10
outage runs** ([round 3](results/before-after.md#round-3-the-paging-race-found-during-a-manual-walkthrough)).

Problems found and fixed during a manual review of the finished lab, in plain language:
**[docs/issues-found.md](docs/issues-found.md)**.

The first gap, written up as a formal incident, is in the
[postmortem](docs/postmortems/2026-12-14-release-stopped-publishing.md).

---

## Design decisions

- **One gunicorn worker per service.** Prices and the portfolio live in memory, so more worker
  processes would each have different state. Threads handle concurrency instead.
- **Only the live color publishes.** A shared `active-color` file decides it, re-read on every
  tick. The hand-off needs no restart, and a restarted container can't start double-publishing.
- **New releases seed prices from the live color**, so the switch doesn't make prices jump
  back to their starting values.
- **Liveness vs. freshness.** The consumer's `/health` means "my loop is running". Stale
  upstream data is reported and alerted on separately, so one upstream outage doesn't page
  as two failures.
- **A failed release is marked, and rollback won't return to it.** After an auto-rollback,
  the standby *is* the bad release (kept for investigation, and still passing its health
  check). Manual rollback refuses to switch to it, which closes a gap found in a walkthrough
  ([issue 7](docs/issues-found.md#7-a-manual-rollback-put-a-broken-release-straight-back-live)).
- **Monitoring starts after the system is healthy.** The router waits for healthy price
  services, and Prometheus waits for the router, consumer and Kafka, so a clean start
  never pages.
- **Bad messages are skipped and counted, not fatal**, so one malformed event can't stop the
  pipeline.
- **The consumer leaves its group cleanly on shutdown**, and the session timeout is 10 s, so a
  restart costs ~1-2 s of data instead of ~45 s.

## Repository layout

| Path | What |
|---|---|
| `services/price-service/` | Price API, price generator, Kafka publisher, release helpers |
| `services/portfolio-consumer/` | Kafka consumer, portfolio math, health and metrics |
| `services/lag-monitor/` | External consumer-lag exporter |
| `services/alert-sink/`, `services/traffic/` | Stand-in pager, synthetic clients |
| `monitoring/` | Prometheus config + alert rules + rule tests, Alertmanager, blackbox |
| `deploy/` | `deploy.ps1`, nginx router config, live deployment state |
| `chaos/run-experiments.ps1` | Failure-experiment harness |
| `scripts/show.ps1` | Readable terminal views: system status, prices, portfolio, pager history (one-shot or live) |
| `results/` | Raw experiment data and the before/after summary |
| `docs/` | [Issues found](docs/issues-found.md) · [Runbook](docs/runbook.md) · [Postmortem](docs/postmortems/) · [Screenshots](docs/img/) |
| `.github/workflows/ci.yml` | CI: lint + tests, alert-rule tests, config checks, image builds, secret scan |

## AI assistance

Built with an AI coding assistant (Claude Code), with me deciding the scope and reviewing the
work. All experiments ran on my machine, and every number in this repo comes from those runs.
