<#
.SYNOPSIS
  Blue/green release of the price service with a health gate and auto-rollback.

.DESCRIPTION
  0. Pre-flight: refuse to deploy while a critical alert is firing (don't
     change things in the middle of an incident; -Force overrides).
  1. Start the IDLE color with the new version (it copies prices from the live color).
  2. Health gate: the new color must pass /health 3 times in a row, or the
     release is blocked and live traffic is never touched.
  3. Switch: point the router at the new color (graceful nginx reload) and hand
     Kafka publishing to it.
  4. Watch for -WatchSeconds. Each check fails if EITHER
       - /health or /price through the router fails, or
       - Prometheus has a critical alert firing (e.g. StalePrices: catches a
         release that looks healthy over HTTP but breaks the data pipeline).
     3 failed checks in a row -> automatic rollback to the old color.
  The old color stays running as a warm standby, so rollback is just a switch back.

.EXAMPLE
  .\deploy\deploy.ps1 -Version 1.1.0
  .\deploy\deploy.ps1 -Version 1.2.0 -BadRelease health   # fails after switch -> rollback
  .\deploy\deploy.ps1 -Version 1.3.0 -BadRelease stale    # stops publishing; caught via alerts
  .\deploy\deploy.ps1 -Rollback                           # manual: switch back to the standby
                                                          # (refused if the standby already failed)

  Exit codes: 0 = released, 1 = rolled back, 2 = blocked by health gate,
              3 = refused (critical alert already firing),
              4 = manual rollback refused (standby is a release that already failed).
#>
[CmdletBinding(DefaultParameterSetName = 'Deploy')]
param(
  [Parameter(Mandatory, ParameterSetName = 'Deploy')][string]$Version,
  # Manual rollback: switch straight back to the warm standby color.
  [Parameter(Mandatory, ParameterSetName = 'Rollback')][switch]$Rollback,
  [ValidateSet('none', 'health', 'stale')][string]$BadRelease = 'none',
  [int]$FailAfterSeconds = 30,   # bad releases break this long after they start
  [int]$WatchSeconds = 90,
  [switch]$Force,                # deploy during a critical alert / roll back to a failed release
  [string]$RouterUrl = 'http://127.0.0.1:8000',
  [string]$PrometheusUrl = 'http://127.0.0.1:9090'
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$state = Join-Path $PSScriptRoot 'active'
$logDir = Join-Path $PSScriptRoot 'logs'
New-Item -ItemType Directory -Force $logDir | Out-Null
$logFile = Join-Path $logDir 'deploys.log'
$t0 = Get-Date

function Write-Log([string]$msg) {
  $line = '{0}  t+{1,5:N1}s  {2}' -f (Get-Date -Format 'HH:mm:ss'), ((Get-Date) - $t0).TotalSeconds, $msg
  # Console colors: green = good outcome, red = stopped/rolled back, yellow = warning.
  $color = switch -Regex -CaseSensitive ($msg) {
    '^ROLLED BACK.*after switch|^BLOCKED|^REFUSED|^ABORTED' { 'Red'; break }   # release failed
    '^RELEASED|passed|^ROLLED BACK' { 'Green'; break }                         # incl. manual rollback done
    'FAIL|WARNING' { 'Yellow'; break }
    '^===' { 'Cyan'; break }
    default { 'Gray' }
  }
  Write-Host $line -ForegroundColor $color
  Add-Content -Path $logFile -Value $line
}
function Set-StateFile([string]$name, [string]$text) {
  # No BOM: nginx and the services read these files.
  [IO.File]::WriteAllText((Join-Path $state $name), $text)
}
function Invoke-Compose {
  # Compose prints progress on stderr; don't let that count as a PowerShell error.
  $ErrorActionPreference = 'Continue'
  & docker compose @args 2>&1 | Out-Null
  if ($LASTEXITCODE -ne 0) { throw "docker compose $args failed ($LASTEXITCODE)" }
}
function Set-Failed([string]$color, [string]$why) {
  # Mark a color's release as failed, so a later manual -Rollback won't switch
  # traffic back to it. The mark lives in the env file, which the next deploy to
  # that color rewrites (clearing it).
  Add-Content -Path (Join-Path $state "$color.env") -Value "RELEASE_STATUS=failed ($why)" -Encoding ascii
}
function Get-ReleaseStatus([string]$color) {
  $line = (Get-Content (Join-Path $state "$color.env")) -match '^RELEASE_STATUS='
  if ($line) { return ($line -replace '^RELEASE_STATUS=', '') } else { return '' }
}
function Wait-RouterVersion([string]$want) {
  # nginx reloads gracefully, so the old version can answer for a moment after the
  # switch. Wait (max 5 s) until the router serves the new one, so the watch's first
  # check doesn't fail on the reload itself.
  $deadline = (Get-Date).AddSeconds(5)
  while ((Get-Date) -lt $deadline) {
    try { if ((Invoke-RestMethod "$RouterUrl/" -TimeoutSec 2).version -eq $want) { return } } catch { }
    Start-Sleep -Milliseconds 250
  }
}
function Switch-To([string]$color) {
  Set-StateFile 'upstream.conf' "server price-${color}:8000;`n"
  Invoke-Compose exec -T price-router nginx -s reload
  Set-StateFile 'active-color' "$color`n"
}
function Get-CriticalAlerts {
  # Names of critical alerts firing in Prometheus; $null if Prometheus is unreachable.
  try {
    $alerts = (Invoke-RestMethod "$PrometheusUrl/api/v1/alerts" -TimeoutSec 3).data.alerts
    $names = @($alerts | Where-Object { $_.state -eq 'firing' -and $_.labels.severity -eq 'critical' } |
        ForEach-Object { "$($_.labels.alertname)/$($_.labels.service)" })
    # The leading comma keeps an EMPTY list as a list. Without it PowerShell returns
    # $null, which would read as "Prometheus unreachable" whenever nothing is firing.
    return , $names
  } catch { return $null }
}
function Test-Router {
  # Returns $null if healthy, else a short reason.
  $health = (curl.exe -s -m 3 -w "`n%{http_code}" "$RouterUrl/health") -join "`n"
  $code = ($health -split "`n")[-1]
  if ($code -ne '200') { return "health HTTP $code" }
  $body = ($health -split "`n")[0..(($health -split "`n").Count - 2)] -join ''
  $live = (ConvertFrom-Json $body).version
  if ($live -ne $Version) { return "router serving version $live, expected $Version" }
  $price = curl.exe -s -m 3 -o NUL -w '%{http_code}' "$RouterUrl/price/ALPHA"
  if ($price -ne '200') { return "price HTTP $price" }
  $critical = Get-CriticalAlerts
  if ($null -eq $critical) {
    if (-not $script:warnedProm) {
      Write-Log 'watch: WARNING Prometheus unreachable; checking HTTP only until it is back'
      $script:warnedProm = $true
    }
  } elseif ($critical.Count -gt 0) {
    return "critical alert firing: $($critical -join ', ')"
  }
  return $null
}

Push-Location $root
try {
  $active = (Get-Content (Join-Path $state 'active-color') -Raw).Trim()
  $idle = if ($active -eq 'blue') { 'green' } else { 'blue' }
  $oldVersion = ((Get-Content (Join-Path $state "$active.env")) -match '^APP_VERSION=') -replace '^APP_VERSION=', ''

  if ($Rollback) {
    $standbyVersion = ((Get-Content (Join-Path $state "$idle.env")) -match '^APP_VERSION=') -replace '^APP_VERSION=', ''
    Write-Log "=== MANUAL ROLLBACK: live $active $oldVersion -> standby $idle $standbyVersion ==="
    $standbyStatus = Get-ReleaseStatus $idle
    if ($standbyStatus -and -not $Force) {
      # Found in a walkthrough: right after an auto-rollback, the standby IS the bad
      # release. Its health check passes, so without this a manual rollback put the
      # broken release (and stale prices) straight back into production.
      Write-Log "REFUSED: standby $idle $standbyVersion is a release that $standbyStatus. Live $active $oldVersion stays. Use -Force to switch anyway."
      exit 4
    }
    $ErrorActionPreference = 'Continue'
    $out = docker compose exec -T price-$idle python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=2).status)" 2>$null
    $ErrorActionPreference = 'Stop'
    if ("$out".Trim() -ne '200') {
      Write-Log "ABORTED: standby price-$idle is not healthy; not switching."
      exit 2
    }
    Switch-To $idle
    # Someone rolled this release back on purpose: don't let a second -Rollback
    # bounce traffic straight back onto it.
    Set-Failed $active "manually rolled back"
    Write-Log "ROLLED BACK to $idle $standbyVersion. price-$active left idle for investigation."
    exit 0
  }

  Write-Log "=== deploy $Version (bad release: $BadRelease) | live: $active $oldVersion -> target: $idle ==="

  # 0. Pre-flight: don't deploy into an active incident.
  $critical = Get-CriticalAlerts
  if ($critical -and $critical.Count -gt 0 -and -not $Force) {
    Write-Log "REFUSED: critical alert(s) already firing: $($critical -join ', '). Fix first or use -Force."
    exit 3
  }

  # 1. Start the idle color with the new version.
  $mode = if ($BadRelease -eq 'none') { '' } else { $BadRelease }
  Set-StateFile "$idle.env" ("APP_VERSION=$Version`nBAD_RELEASE=$mode`n" +
    "FAIL_AFTER_SECONDS=$FailAfterSeconds`nSEED_FROM_URL=http://price-${active}:8000`n")
  Invoke-Compose up -d --no-deps --force-recreate price-$idle
  Write-Log "started price-$idle; health gate: needs 3 passes in a row (max 45s)"

  # 2. Health gate: 3 passes in a row within 45 s.
  $passes = 0; $gateStart = Get-Date
  while ($passes -lt 3) {
    if (((Get-Date) - $gateStart).TotalSeconds -gt 45) {
      Write-Log "BLOCKED: price-$idle never passed the health gate. Live traffic untouched on $active."
      Set-Failed $idle "blocked by health gate"
      exit 2
    }
    $ErrorActionPreference = 'Continue'
    $out = docker compose exec -T price-$idle python -c "import urllib.request,json;r=urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=2);print(r.status,json.load(r)['version'])" 2>$null
    $ErrorActionPreference = 'Stop'
    if ("$out".Trim() -eq "200 $Version") { $passes++ } else { $passes = 0 }
    Start-Sleep -Seconds 1
  }
  Write-Log "health gate passed (3/3)"

  # 3. Switch traffic and Kafka publishing.
  Switch-To $idle
  $switchAt = Get-Date
  Write-Log "SWITCHED router + publishing: $active -> $idle"
  Wait-RouterVersion $Version

  # 4. Watch through the router AND the alerts; roll back after 3 failures in a row.
  $fails = 0; $lastProgress = 0
  Write-Log "watching for ${WatchSeconds}s: router health + price + critical alerts (3 fails in a row = rollback)"
  while (((Get-Date) - $switchAt).TotalSeconds -lt $WatchSeconds) {
    $problem = Test-Router
    if ($problem) {
      $fails++
      Write-Log "watch: FAIL $fails/3 ($problem)"
      if ($fails -ge 3) {
        Switch-To $active
        Set-Failed $idle "auto-rolled back: $problem"
        Write-Log ("ROLLED BACK to $active $oldVersion ({0:N1}s after switch). price-$idle left idle for investigation." -f ((Get-Date) - $switchAt).TotalSeconds)
        exit 1
      }
    } else {
      if ($fails -gt 0) { Write-Log 'watch: recovered, check OK again' }
      $fails = 0
    }
    # Progress line every ~15 s so a quiet, healthy watch doesn't look frozen.
    $elapsed = ((Get-Date) - $switchAt).TotalSeconds
    if ($fails -eq 0 -and $elapsed - $lastProgress -ge 15) {
      $lastProgress = [Math]::Floor($elapsed)
      Write-Log ('watch: {0:N0}s of {1}s, checks passing' -f $elapsed, $WatchSeconds)
    }
    Start-Sleep -Seconds 2
  }
  Write-Log "RELEASED $Version on $idle. $active ($oldVersion) kept as warm standby."
  exit 0
}
finally {
  Pop-Location
}
