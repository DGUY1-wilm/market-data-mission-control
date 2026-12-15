# Screenshots

Every image in this folder, and where it appears. The pages link these exact file names, so
replacing a file with one of the same name updates the page automatically.

| File | What it shows | Shown in |
|---|---|---|
| [01-auto-rollback.png](01-auto-rollback.png) | The deploy script rolling back a release that stopped publishing prices | [README](../../README.md), top |
| [02-alert-firing.png](02-alert-firing.png) | `show.ps1 watch` during a price-service outage: 3 alerts firing | [README](../../README.md), top |
| [03-price-age-graph.png](03-price-age-graph.png) | Price age spiking during a failure and recovering | [README](../../README.md), top |
| [04-one-page-pager.png](04-one-page-pager.png) | `show.ps1 pager`: one page per outage, `StalePrices` silenced | [README](../../README.md), top |
| [04-one-page-not-three.png](04-one-page-not-three.png) | Alertmanager during the same outage, inhibited alerts shown | [README](../../README.md#alerts), Alerts section |
| [05-portfolio-paused.png](05-portfolio-paused.png) | `show.ps1 live` in red while the portfolio service is paused | [GETTING_STARTED](../../GETTING_STARTED.md#see-the-conveyor-belt-at-work) |
| [06-portfolio-recovered.png](06-portfolio-recovered.png) | `show.ps1 live` back in green seconds after it resumes | [GETTING_STARTED](../../GETTING_STARTED.md#see-the-conveyor-belt-at-work) |
