<#
.SYNOPSIS
  Failure experiments: break something on purpose, measure how fast it is
  detected and how long it takes to recover. Appends one row per run to
  results/experiments-<Label>.csv and a readable log to results/experiments-<Label>.log.

.EXAMPLE
  .\chaos\run-experiments.ps1 -Label baseline
  .\chaos\run-experiments.ps1 -Label after-fixes -Experiments kafka-down -Runs 1

  Experiments:
    consumer-crash      SIGTERM the consumer process; Docker restarts it
    producer-down       stop the live price-service color for 30 s
    kafka-down          stop the Kafka broker for 30 s
    slow-consumer       consumer takes 0.5 s per message for 150 s
    bad-release-health  deploy a release whose health breaks 30 s after start
    bad-release-stale   deploy a release that silently stops publishing after 30 s

  Every number in the CSV is measured by this script (1-second sampling),
  so timings are accurate to about +/- 1-2 s.
#>
param(
  [string[]]$Experiments = @('consumer-crash', 'producer-down', 'kafka-down',
    'slow-consumer', 'bad-release-health', 'bad-release-stale'),
  [int]$Runs = 3,
  [Parameter(Mandatory)][string]$Label
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$resultsDir = Join-Path $root 'results'
New-Item -ItemType Directory -Force $resultsDir | Out-Null
$csv = Join-Path $resultsDir "experiments-$Label.csv"
$logFile = Join-Path $resultsDir "experiments-$Label.log"
$deployLog = Join-Path $root 'deploy\logs\deploys.log'
$Prom = 'http://127.0.0.1:9090'
$Deploy = Join-Path $root 'deploy\deploy.ps1'

# (Not "$Expected": PowerShell names are case-insensitive, so it would clash with $expected below.)
$ExpectedAlert = @{
  'consumer-crash' = ''; 'producer-down' = 'StalePrices'; 'kafka-down' = 'StalePrices'
  'slow-consumer' = 'ConsumerLag'; 'bad-release-health' = ''; 'bad-release-stale' = 'StalePrices'
}

function Write-Log([string]$m) {
  $line = '{0} [{1}] {2}' -f (Get-Date -Format 'HH:mm:ss'), $Label, $m
  Write-Host $line
  Add-Content -Path $logFile -Value $line
}
function Invoke-DC {
  $ErrorActionPreference = 'Continue'
  & docker compose @args 2>&1 | Out-Null
}
function Get-Alerts {
  # Paging-relevant alerts only: severity=info (ProbeFailing) exists for inhibition and
  # lingers 45 s after recovery by design, so it must not count as "still broken".
  try {
    @((Invoke-RestMethod "$Prom/api/v1/alerts" -TimeoutSec 3).data.alerts |
        Where-Object { $_.labels.severity -ne 'info' })
  } catch { @() }
}
function Get-Metric([string]$expr) {
  try {
    $r = Invoke-RestMethod "$Prom/api/v1/query?query=$([uri]::EscapeDataString($expr))" -TimeoutSec 3
    if ($r.data.result.Count -gt 0) { return [double]$r.data.result[0].value[1] }
  } catch { }
  return $null
}
function Get-Consumer {
  # Returns the worst price age the consumer reports, or $null if unreachable.
  try {
    $p = Invoke-RestMethod 'http://127.0.0.1:8001/portfolio' -TimeoutSec 2
    $age = [double]$p.price_age_seconds
    if ($p.PSObject.Properties['event_age_seconds'] -and $null -ne $p.event_age_seconds) {
      $age = [Math]::Max($age, [double]$p.event_age_seconds)
    }
    return $age
  } catch { return $null }
}
function Test-RouterUp {
  try { (Invoke-WebRequest 'http://127.0.0.1:8000/health' -UseBasicParsing -TimeoutSec 2).StatusCode -eq 200 } catch { $false }
}

function Write-Field([string]$Name, [string]$Value, [string]$Color = 'Gray') {
  Write-Host ('    {0,-26}' -f $Name) -NoNewline -ForegroundColor DarkGray
  Write-Host $Value -ForegroundColor $Color
}
function Write-RunSummary($r) {
  Write-Host ''
  Write-Host ("  Result: {0}, run {1}" -f $r.experiment, $r.run) -ForegroundColor Cyan
  if ($r.expected_alert) {
    $c = if ($r.detect_s -eq 'not detected') { 'Red' } else { 'Green' }
    $v = if ($r.detect_s -eq 'not detected') { 'NOT DETECTED' } else { "$($r.detect_s)s" }
    Write-Field "Detected ($($r.expected_alert))" $v $c
  }
  $pc = if ($r.pages -le 1) { 'Green' } else { 'Yellow' }
  $pl = if ($r.pages_list) { "  ($($r.pages_list))" } else { '' }
  Write-Field 'Pages sent' "$($r.pages)$pl" $pc
  $sc = if ($r.stale_s -le 5) { 'Green' } elseif ($r.stale_s -le 30) { 'Yellow' } else { 'Red' }
  Write-Field 'Stale data' "$($r.stale_s)s" $sc
  if ($r.router_fail_s -gt 0) { Write-Field 'Price API down' "$($r.router_fail_s)s" 'Yellow' }
  if ($r.app_5xx -ne '' -and [double]$r.app_5xx -gt 0) { Write-Field 'Failed requests (5xx)' "$($r.app_5xx)" 'Yellow' }
  if ($r.max_lag_ext -gt 0) { Write-Field 'Max consumer lag' ('{0:N0} messages' -f $r.max_lag_ext) }
  if ($r.deploy_result) {
    $dc = if ($r.deploy_result -eq 'auto-rollback') { 'Green' } elseif ($r.deploy_result -eq 'released') { 'Red' } else { 'Yellow' }
    $dv = $r.deploy_result
    if ($r.rollback_after_switch_s) { $dv += " ($($r.rollback_after_switch_s)s after switch)" }
    Write-Field 'Deploy outcome' $dv $dc
  }
  Write-Field 'Back to normal after' "$($r.recover_s)s"
  if ($r.notes) { Write-Field 'Notes' $r.notes 'DarkGray' }
  Write-Host ''
}
function Write-FinalTable {
  # One table of this session's runs, so the whole result fits on one screen.
  if (-not (Test-Path $csv)) { return }
  Write-Host ''
  Write-Host "  Summary: $Label" -ForegroundColor Cyan
  Import-Csv $csv | Where-Object { $_.label -eq $Label } |
    Format-Table @{ L = 'Experiment'; E = { $_.experiment } }, @{ L = 'Run'; E = { $_.run } },
      @{ L = 'Detected'; E = { if ($_.detect_s) { if ($_.detect_s -eq 'not detected') { 'NO' } else { "$($_.detect_s)s" } } else { '-' } } },
      @{ L = 'Pages'; E = { $_.pages } }, @{ L = 'Stale'; E = { "$($_.stale_s)s" } },
      @{ L = 'Deploy'; E = { if ($_.deploy_result) { $_.deploy_result } else { '-' } } },
      @{ L = 'Recovered'; E = { "$($_.recover_s)s" } } -AutoSize |
    Out-String | ForEach-Object { $_.Trim("`r", "`n") } | Write-Host
  Write-Host ''
  Write-Host "  Full data: $csv" -ForegroundColor DarkGray
}

function New-State { @{ First = [ordered]@{}; StaleS = 0; RouterFailS = 0; MaxLagSelf = 0; MaxLagExt = 0 } }

function Step-Sample($st, [datetime]$t0) {
  # One ~1 s sample: alert first-firing times, staleness, router, lag.
  $now = ((Get-Date) - $t0).TotalSeconds
  $alerts = Get-Alerts
  foreach ($a in $alerts) {
    $key = "$($a.labels.alertname)/$($a.labels.service)"
    if ($a.state -eq 'firing' -and -not $st.First.Contains($key)) { $st.First[$key] = [Math]::Round($now, 0) }
  }
  $age = Get-Consumer
  if ($null -eq $age -or $age -gt 10) { $st.StaleS++ }
  if (-not (Test-RouterUp)) { $st.RouterFailS++ }
  $l = Get-Metric 'max(consumer_lag)'; if ($null -ne $l -and $l -gt $st.MaxLagSelf) { $st.MaxLagSelf = $l }
  $l = Get-Metric 'max(kafka_consumergroup_lag)'; if ($null -ne $l -and $l -gt $st.MaxLagExt) { $st.MaxLagExt = $l }
  Start-Sleep -Milliseconds 700
  return $alerts
}

function Test-Clean {
  $age = Get-Consumer
  return ((Get-Alerts).Count -eq 0 -and $null -ne $age -and $age -lt 5 -and (Test-RouterUp))
}
function Wait-Steady {
  $t = Get-Date
  while (-not (Test-Clean)) {
    if (((Get-Date) - $t).TotalSeconds -gt 300) { Write-Log 'WARN: system not steady after 300 s, continuing'; return $false }
    Start-Sleep 3
  }
  Start-Sleep 5   # a little settle time
  return $true
}
# Sample until the system is clean (after at least $MinSeconds), or $MaxSeconds.
function Wait-Recovered($st, [datetime]$t0, [int]$MinSeconds, [int]$MaxSeconds) {
  $tR = Get-Date
  while ($true) {
    $alerts = Step-Sample $st $t0
    $elapsed = ((Get-Date) - $tR).TotalSeconds
    if ($elapsed -ge $MinSeconds -and $alerts.Count -eq 0 -and (Test-Clean)) { return [Math]::Round($elapsed, 0) }
    if ($elapsed -ge $MaxSeconds) { return "> $MaxSeconds" }
  }
}
function Get-DeployTimes([int]$skipLines) {
  $lines = @(Get-Content $deployLog | Select-Object -Skip $skipLines)
  $out = @{ Result = 'unknown'; SwitchS = ''; RollbackS = '' }
  foreach ($l in $lines) {
    if ($l -match 't\+\s*([\d.]+)s\s+SWITCHED') { $out.SwitchS = [double]$Matches[1] }
    if ($l -match 'RELEASED') { $out.Result = 'released' }
    if ($l -match 'BLOCKED') { $out.Result = 'blocked' }
    if ($l -match 'REFUSED') { $out.Result = 'refused' }
    if ($l -match 'ROLLED BACK.*\(([\d.]+)s after switch\)') { $out.Result = 'auto-rollback'; $out.RollbackS = [double]$Matches[1] }
  }
  return $out
}

Write-Log "=== $Label : $($Experiments -join ', ') x $Runs ==="
$version = 0
foreach ($exp in $Experiments) {
  foreach ($run in 1..$Runs) {
    if (-not (Wait-Steady)) { }
    $st = New-State
    $notes = @()
    $deployInfo = @{ Result = ''; SwitchS = ''; RollbackS = '' }
    $t0 = Get-Date
    Write-Log "--- $exp run $run"

    switch ($exp) {
      'consumer-crash' {
        Invoke-DC exec -T portfolio-consumer python -c 'import os,signal; os.kill(1, signal.SIGTERM)'
        $recover = Wait-Recovered $st $t0 20 240
      }
      'producer-down' {
        $color = (Get-Content 'deploy\active\active-color' -Raw).Trim()
        Invoke-DC stop price-$color
        while (((Get-Date) - $t0).TotalSeconds -lt 30) { [void](Step-Sample $st $t0) }
        Invoke-DC start price-$color
        $recover = Wait-Recovered $st $t0 5 240
      }
      'kafka-down' {
        Invoke-DC stop kafka
        while (((Get-Date) - $t0).TotalSeconds -lt 30) { [void](Step-Sample $st $t0) }
        Invoke-DC start kafka
        $recover = Wait-Recovered $st $t0 5 300
      }
      'slow-consumer' {
        $env:PROCESS_DELAY_SECONDS = '0.5'
        Invoke-DC up -d portfolio-consumer
        while (((Get-Date) - $t0).TotalSeconds -lt 150) { [void](Step-Sample $st $t0) }
        Remove-Item Env:PROCESS_DELAY_SECONDS
        Invoke-DC up -d portfolio-consumer
        $recover = Wait-Recovered $st $t0 5 300
      }
      { $_ -like 'bad-release-*' } {
        $mode = $exp -replace '^bad-release-', ''
        $version++
        $ver = "9.$version.0-$mode"
        $skip = @(Get-Content $deployLog -ErrorAction SilentlyContinue).Count
        $job = Start-Job -ScriptBlock {
          param($script, $v, $m) & $script -Version $v -BadRelease $m *> $null; $LASTEXITCODE
        } -ArgumentList $Deploy, $ver, $mode
        while ($job.State -eq 'Running') { [void](Step-Sample $st $t0) }
        $exit = Receive-Job $job -Wait -AutoRemoveJob
        $deployInfo = Get-DeployTimes $skip
        if ($deployInfo.Result -eq 'released') {
          # Automation missed it. Act like on-call: roll back once the alert is seen.
          $alertSeen = (Get-Alerts | Where-Object { $_.labels.alertname -eq 'StalePrices' -and $_.state -eq 'firing' })
          $notes += "deploy exit $exit; StalePrices firing at deploy end: $([bool]$alertSeen); manual rollback"
          & $Deploy -Rollback *> $null
        } else {
          $notes += "deploy exit $exit"
        }
        $recover = Wait-Recovered $st $t0 5 300
      }
    }

    $duration = [Math]::Ceiling(((Get-Date) - $t0).TotalSeconds) + 10
    $app5xx = Get-Metric "sum(increase(http_requests_total{service=`"price-service`",status=~`"5..`"}[${duration}s]))"
    $expected = $ExpectedAlert[$exp]
    $detect = ''
    if ($expected) {
      $hit = $st.First.Keys | Where-Object { $_ -like "$expected/*" } | Select-Object -First 1
      $detect = if ($hit) { $st.First[$hit] } else { 'not detected' }
    }
    # Pages = notifications that actually reached the alert sink (after
    # Alertmanager grouping and inhibition), vs. alerts merely firing in Prometheus.
    $pages = @()
    try {
      # Parentheses matter: PS 5.1 passes a JSON array down the pipe as ONE object.
      $pages = @((Invoke-RestMethod 'http://127.0.0.1:9095/alerts' -TimeoutSec 3) | Where-Object {
          $_.status -eq 'FIRING' -and [DateTimeOffset]::Parse($_.received_at) -ge [DateTimeOffset]$t0 } |
        ForEach-Object { "$($_.alertname)/$($_.service)" })
    } catch { }
    $row = [pscustomobject]@{
      label = $Label; experiment = $exp; run = $run; started = $t0.ToString('s')
      expected_alert = $expected; detect_s = $detect
      alerts_fired = (($st.First.GetEnumerator() | ForEach-Object { "$($_.Key)@$($_.Value)s" }) -join '; ')
      alert_count = $st.First.Count
      pages = $pages.Count; pages_list = ($pages -join '; ')
      stale_s = $st.StaleS; router_fail_s = $st.RouterFailS
      app_5xx = if ($null -ne $app5xx) { [Math]::Round($app5xx, 0) } else { '' }
      max_lag_self = $st.MaxLagSelf; max_lag_ext = $st.MaxLagExt
      deploy_result = $deployInfo.Result; switch_s = $deployInfo.SwitchS; rollback_after_switch_s = $deployInfo.RollbackS
      recover_s = $recover; notes = ($notes -join ' | ')
    }
    $row | Export-Csv -Path $csv -Append -NoTypeInformation
    # Compact line for the log file...
    Add-Content -Path $logFile -Value ('{0} [{1}] pages={12} detect={2} alerts=[{3}] stale={4}s router_fail={5}s 5xx={6} lag(self/ext)={7}/{8} deploy={9} rollback={10} recover={11} {13}' -f `
        (Get-Date -Format 'HH:mm:ss'), $Label, $row.detect_s, $row.alerts_fired, $row.stale_s, $row.router_fail_s,
        $row.app_5xx, $row.max_lag_self, $row.max_lag_ext, $row.deploy_result, $row.rollback_after_switch_s,
        $row.recover_s, $row.pages, $row.notes)
    # ...and a readable block for the screen.
    Write-RunSummary $row
  }
}
Write-Log "=== $Label done ==="
Write-FinalTable
