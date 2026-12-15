# Getting Started (plain-language guide)

This guide explains, without jargon, what this lab is and how you could try it yourself.
The exact commands are at the end, in [The commands](#the-commands).

## What is this lab?

Think of a small version of the system behind a trading screen. Prices change every second,
and a "portfolio" (a list of investments) needs its total value kept up to date from those
prices. If the prices stop updating, or arrive late, the value you see is wrong, even though
nothing looks broken.

This lab builds that system on your own computer and practices what operations teams do every
day to keep it trustworthy:

1. **Run it.** A price service makes up prices for five pretend stocks, a message system
   carries them, and a portfolio service adds up the total value.
2. **Watch it.** A monitoring tool checks every part every few seconds: is each piece
   running, and are the prices fresh?
3. **Get warned.** If something goes wrong, an alert fires and a "page" is sent, the same
   kind of notification that would wake up an on-call engineer.
4. **Ship updates safely.** New versions go out side by side with the old one. If the new
   one misbehaves, the system switches back by itself.
5. **Break it on purpose.** Stop pieces, slow them down, ship a bad version, and measure how
   fast problems are noticed and fixed.
6. **Fix the gaps and measure again.** The first round of breaking things finds blind spots.
   You fix them, repeat the same tests, and compare before and after.

The interesting part is step 5. In this lab, a bad update passed every check and was called a
success, while the prices had quietly stopped. A slow component valued the portfolio on prices
more than a minute and a half old, with no alarm, because the prices were still "arriving".
Finding and closing gaps like those is the point. Problems found later, while reviewing the
finished lab by hand, are listed in plain language in [docs/issues-found.md](docs/issues-found.md).

## The pieces, in everyday terms

| Piece | Everyday comparison |
|---|---|
| **Price service** (two copies: "blue" and "green") | A shop with two identical counters. Only one is open at a time; the other is ready to take over instantly. |
| **Router** | The greeter who sends customers to whichever counter is open. |
| **Kafka** (message system) | A conveyor belt that carries every price update, in order, so nothing is lost if the next station is briefly busy. |
| **Portfolio service** | The accountant at the end of the belt, keeping the total value up to date. |
| **Prometheus** (monitoring) | A security guard who walks past every station every 5 seconds and writes down what they see. |
| **Alertmanager** | The dispatcher who decides who to call. If the conveyor belt breaks, they call about the belt, not also about every station that stopped getting packages. |
| **Deploy script** | The manager who opens the new counter, watches it for a minute and a half, and reopens the old one if anything goes wrong. |

### See the conveyor belt at work

Here the accountant (portfolio service) is paused for about 15 seconds while prices keep
flowing. The view freezes and turns red. The moment it's resumed, it catches up on every
price it missed and is current again within a second. Nothing was lost.

| Paused: values frozen | Resumed: caught up in about a second |
|---|---|
| ![Portfolio view in red, showing the service not answering and last known values](docs/img/05-portfolio-paused.png) | ![Portfolio view back in green with prices under a second old](docs/img/06-portfolio-recovered.png) |

You can try this yourself in step 3 below.

## What you need

- **A computer** with Windows 10 or 11 (the helper scripts are written for Windows).
- **Docker Desktop** (free for personal use). It runs every piece in its own sealed box,
  so nothing gets installed directly on your computer.
- **A few GB of free memory and disk** (the message system is the hungriest piece).
- **About 1-2 hours** to set up and explore, plus ~1.5 hours if you run the full
  break-it-and-measure tests (mostly waiting).
- **No cloud account, no cost.** Everything runs on your own machine.
- **Optional:** Python, only if you want to run the automated tests.

## The big steps

### 1. Get the files
Download this project from GitHub (or "clone" it with Git) into a folder.

### 2. Start everything with one command
Open PowerShell in that folder and run the start command (see [The commands](#the-commands)). Docker downloads
what it needs and starts about a dozen small services. The first time takes a few minutes.

### 3. Check that it works
Open a few pages in your browser:
- `http://127.0.0.1:8001/portfolio`: the portfolio's total value, changing every second.
- `http://127.0.0.1:9090/alerts`: the list of alarms, all quiet (green).
- `http://127.0.0.1:9093`: the dispatcher, with nothing to report.

These pages only work on your own computer. Nothing is exposed to the internet.

To watch the conveyor belt yourself, open the live portfolio view in one window, then pause
and resume the portfolio service from another (commands in [The commands](#the-commands)).

### 4. Break it on purpose
Stop the price service or the conveyor belt with one command, then watch:
- How many seconds until an alarm fires?
- How many notifications were sent? (Ideally one, naming the real cause.)
- After you start it again, how long until everything is back to normal?

### 5. Ship an update, good and bad
The deploy script can release a pretend new version. You can also ask it to release a
deliberately broken one:
- one that starts failing its health check after 30 seconds, and
- one that looks perfectly healthy but quietly stops sending prices.

Watch whether the system notices and switches back by itself.

### 6. Run the full experiment set (optional)
One script runs six failure scenarios three times each and records the timings in a
spreadsheet-style file. Compare your numbers with this project's
[before-and-after results](results/before-after.md).

### 7. Clean up
One command stops and removes everything. Docker Desktop can then be closed or uninstalled.

## What this lab is (and isn't)

It **is** a realistic practice ground for monitoring, alerting, safe releases and incident
write-ups, at a small scale you can understand completely.

It **isn't** production. It runs on one computer with made-up prices, so it can't show what
happens with real traffic, multiple servers or real money.

## The commands

Type these into **PowerShell**, one block at a time. Text after `#` is just a note and can be
left out.

**Start** (step 1 and 2): download the project and start everything.

```powershell
git clone https://github.com/DGUY1-wilm/market-data-mission-control.git
cd market-data-mission-control
docker compose up -d --build
```

**Check it works** (step 3): wait about a minute, then:

```powershell
.\scripts\show.ps1 status        # every piece UP or DOWN, live version, price freshness, alerts
.\scripts\show.ps1 prices        # current prices
.\scripts\show.ps1 portfolio     # holdings, total value and how fresh the prices are
.\scripts\show.ps1 live          # the portfolio, refreshing every second (Ctrl+C to stop)
```

Everything should say **UP** in green, and alerts should say **none - all quiet**.

**Watch the conveyor belt:** with `show.ps1 live` running, in a second window:

```powershell
docker compose pause portfolio-consumer      # view turns red and freezes; wait ~15 s
docker compose unpause portfolio-consumer    # back to green within a second
```

Then open http://127.0.0.1:9090/targets (all should say **UP**),
http://127.0.0.1:9090/alerts (all quiet) and http://127.0.0.1:9093.

**Break it** (step 4): in one window, keep a live status screen open:

```powershell
.\scripts\show.ps1 watch              # refreshes every 2 s (Ctrl+C to stop)
```

In a second window, stop a piece, watch the status screen turn red, then start it again:

```powershell
docker compose stop price-blue        # the price service: alarm in ~20 s
docker compose start price-blue

docker compose stop kafka             # the conveyor belt: alarm in ~19 s
docker compose start kafka
```

Then see which notifications were actually sent (ideally one per outage):

```powershell
.\scripts\show.ps1 pager
```

**Ship updates** (step 5):

```powershell
.\deploy\deploy.ps1 -Version 1.1.0                         # a good update
.\deploy\deploy.ps1 -Version 1.2.0 -BadRelease health      # breaks after 30 s, switches back by itself
.\deploy\deploy.ps1 -Version 1.3.0 -BadRelease stale       # quietly stops sending prices, also switches back
.\deploy\deploy.ps1 -Rollback                              # switch back by hand
```

The manual rollback refuses to switch back to a version that already failed, and explains
why. To recover from that, deploy a known-good version again.

**Run the full experiment set** (step 6, optional, ~45 min):

```powershell
.\chaos\run-experiments.ps1 -Label my-run
```

Each run prints a short result, and a summary table appears at the end. The full timings are
saved to `results\experiments-my-run.csv`.

In the deploy output, **green** lines mean good, **yellow** means a check failed, and **red**
means the release was stopped or rolled back.

**Run the automated tests** (optional, needs Python 3.12):

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements-dev.txt
.\.venv\Scripts\python -m pytest -q
```

**Clean up** (step 7):

```powershell
docker compose down --rmi local       # stop everything and remove the images it built
git checkout -- deploy/active         # reset the deploy settings to their starting point
```

## Where to go next

| If you want to... | Read |
|---|---|
| See what broke during a hands-on review and how it was fixed | [docs/issues-found.md](docs/issues-found.md) |
| See the design, alerts and results | [README.md](README.md) |
| See what to do when each alarm fires | [docs/runbook.md](docs/runbook.md) |
| Read a real-format incident report | [docs/postmortems/](docs/postmortems/) |
| See the measured results | [results/before-after.md](results/before-after.md) |
