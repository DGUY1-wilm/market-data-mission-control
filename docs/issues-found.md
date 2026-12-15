# Issues found and fixed during the manual review

Problems found while reviewing the finished lab by hand: what went wrong, how it was found,
who found it, what was done, and the result. Each "after" number was measured.

This page is only for things that turned out to be **broken and had to be fixed**. The lab's
planned failure experiments, and the gaps they exposed in the first version, are covered
separately in [results/before-after.md](../results/before-after.md) and
[the postmortem](postmortems/2026-12-14-release-stopped-publishing.md).

**Who found it**

This lab was built with an AI coding assistant (Claude Code). The "Found by" column is there
to be honest about which problems I caught myself and which the assistant caught:

- **Me:** I noticed it myself while running the lab by hand.
- **Claude:** the AI assistant found it, while re-running tests or checking its own changes.
- **Both:** it showed up during my walkthrough, and Claude worked out what it meant.

"Found by" is about credit, not blame. The fixes target the system, not a person.

---

## Summary

| # | What went wrong | How it was found | Found by | Result after the fix |
|---|---|---|---|---|
| 1 | One outage could send 2 notifications, depending on timing | Manual walkthrough | Both | 1 notification in 10 of 10 tests |
| 2 | A short outage could send **no** notification at all | Re-testing fix 1 | Claude | No missed notifications in the final tests |
| 3 | The lag monitor could get stuck for ~10 minutes after Kafka restarted | Re-testing fix 1 | Claude | Recovers by itself within seconds |
| 4 | The update script stopped checking alarms whenever none were firing | Manual walkthrough | Claude | Checks alarms the whole time |
| 5 | Starting the system sent a false alarm | Manual walkthrough | Me | 0 alarms on startup (2 of 2 fresh starts) |
| 6 | Command output was raw data that was hard to read | Manual walkthrough | Me | Readable, color-coded tables |
| 7 | A manual rollback put a broken release straight back live | Manual walkthrough | Both | Rollback now refuses to switch to a release that already failed |
| 8 | The update script's output showed false or confusing warnings | Manual walkthrough | Both | First check no longer fails on the switch itself; output matches what happened |

---

## Details

### 1. One outage could send two notifications

- **What went wrong:** the "prices are old" alarm can go off a few seconds *before* the
  "service is down" alarm confirms the outage. The system silenced "prices are old" only once
  the cause was known, so sometimes the symptom got through first. The earlier automated tests
  happened to see 1 notification every time, so it looked fine.
- **How it was found:** manual walkthrough. Pausing the portfolio service by hand produced
  2 notifications, and a later check of the price service did too.
- **What was done:** a new silent alarm turns on at the **first** failed health check, before
  the "prices are old" alarm can fire, and silences it. It stays on for 45 s after recovery
  while the backlog clears. It never notifies anyone itself.
- **Result:** exactly 1 notification, naming the cause, in 10 of 10 tests (price service ×3,
  Kafka ×3, portfolio service paused ×3, broken update ×1). Two simpler fixes were tried first
  and still failed in some runs. Both attempts are recorded in
  [the results](../results/before-after.md#round-3-the-paging-race-found-during-a-manual-walkthrough).

### 2. A short outage could send no notification at all

- **What went wrong:** the alarm dispatcher only sent updates for a repeat problem every 30 s.
  A ~25 s outage could start and end between two sends, and nobody was told.
- **How it was found:** re-testing the fix for issue 1 (one test run sent 0 notifications).
- **What was done:** updates are now sent every 5 s.
- **Result:** every outage in the final 10 tests sent its notification.

### 3. The lag monitor could get stuck

- **What went wrong:** after Kafka restarted, the lag monitor sometimes kept failing for about
  10 minutes, until Kafka restarted *again*. Its connection was stuck and never retried from
  scratch.
- **How it was found:** re-testing the fix for issue 1 (one Kafka test took over 5 minutes to
  recover).
- **What was done:** after 3 failed checks in a row, the lag monitor throws away its connection
  and makes a new one.
- **Result:** recovered within seconds in every later Kafka test. Recovery back to 30-35 s.

### 4. The update script stopped checking alarms when none were firing

- **What went wrong:** a small programming mistake. When the alarm list was empty, the update
  script thought the monitoring system was unreachable, printed a warning every 2 s, and only
  checked the health page during those quiet periods.
- **How it was found:** manual walkthrough (a test update while making the output readable).
- **What was done:** fixed the mistake, and the warning now prints once at most.
- **Result:** alarms are checked the whole time. No earlier result was affected, because
  rollbacks only happen while an alarm *is* firing, and that case always worked.

### 5. Starting the system sent a false alarm

- **What went wrong:** on a fresh start, monitoring began checking the price service before it
  had finished starting up. About 15 s of failed checks sent a "price service is down"
  notification every time the system started.
- **How it was found:** manual walkthrough (the notification list wasn't empty after a fresh
  start).
- **What was done:** the system now starts in order: the price services first, then the router
  once they're healthy, then monitoring once there's a healthy system to watch.
- **Result:** 0 notifications in 2 of 2 fresh starts.

### 6. Command output was hard to read

- **What went wrong:** checking the system meant reading raw data (JSON). It was correct, but
  hard to take in at a glance, especially for someone new.
- **How it was found:** manual walkthrough.
- **What was done:** added [scripts/show.ps1](../scripts/show.ps1) with readable, color-coded
  views (system status, prices, portfolio, notification history). The update and experiment
  scripts also print colored, labelled results.
- **Result:** every command in the guides now shows a short table. Green means fine, yellow
  means warning, red means a problem.

### 7. A manual rollback put a broken release straight back live

- **What went wrong:** the system keeps the previous version running on standby, so rolling
  back is just a switch. But right after a bad update is rolled back *automatically*, the
  version on standby **is the bad update**, kept running so someone can investigate it. The
  manual rollback command switched to whatever was on standby, without asking. The bad update
  still answered "I'm healthy", so nothing stopped it. Running a manual rollback at that moment
  put the broken update back live. Prices stopped again, and a stale-price notification went
  out about 16 s later. It took a second rollback to fix, about 40 s of old prices in total.
- **How it was found:** manual walkthrough. The steps were: ship a bad update, watch it roll
  back by itself, then try a manual rollback. Someone on call reaching for "rollback" in a
  hurry would make the same move.
- **What was done:** when an update is rolled back, or blocked at the health check, it is now
  marked as failed. A manual rollback refuses to switch to a failed update and says why (live
  traffic stays where it is). It can still be forced on purpose. A version you roll back by
  hand is also marked, so a second rollback can't bounce traffic straight back onto it. The
  mark clears the next time a new version is deployed there.
- **Result:** tested both ways. After an automatic rollback, the manual rollback was refused,
  and the good version stayed live with fresh prices. After a manual rollback, a second one
  was refused.

### 8. The update script showed false or confusing warnings

- **What went wrong:** three small things seen in the update script's output:
  1. The very first check after switching failed. The router was still finishing its
     reload and answered with the old version for a moment, so a perfectly good update
     started with a warning.
  2. A "checks passing" progress line could appear between "FAIL 2/3" and "FAIL 3/3".
  3. An ordinary information line was colored yellow like a warning, because it contained
     the word "fails".
- **How it was found:** manual walkthrough (reviewing the screenshot of an automatic rollback).
- **What was done:** the watch now waits up to 5 s for the router to serve the new version
  before its first check. Progress lines only print while checks are passing, and warning
  colors only match real warnings.
- **Result:** in the next test updates, the first check passed straight after the switch, and
  the output showed only real failures.

---

## Known and not fixed

Both of these can be fixed. They're left as they are on purpose: mostly because this is a lab
running on one laptop, and partly because one of them is a trade-off with no free answer.

### Kafka down still means about a minute of old prices

- **Why:** there is only one Kafka server. If it stops, nothing takes over, so prices wait
  until it's back.
- **The real-world fix:** run 3 Kafka servers that copy each other's data. If one dies, the
  others carry on with no gap.
- **Why not here:** it's a lab on one laptop. Three servers would roughly triple Kafka's memory
  use, and since they'd all share one machine, they'd still go down together if that machine
  did. The lab is about *noticing and recovering* from failures, not about never failing.

### A broken update causes about 5-8 s of errors before it is rolled back

- **Why:** the update script waits for 3 failed checks in a row (2 s apart) before rolling back,
  so a single hiccup doesn't throw away a good release.
- **The trade-off:** fewer checks would roll back faster, but would also roll back good releases
  for nothing. Neither choice is free.
- **The real-world fix:** a "canary" release. The new version gets only 5-10% of traffic first,
  and everyone is switched over only once it looks good. A bad release then only reaches a few
  users for those seconds.
- **Why not here:** it's doable in this lab, but it's a feature for a later version, not a bug.
  The lab already shows the core idea: detect a bad release and roll it back automatically.
