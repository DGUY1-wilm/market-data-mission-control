<#
.SYNOPSIS
    Human-friendly views of the running lab. The services themselves return JSON;
    this script turns it into short, colored tables.

.EXAMPLE
    .\scripts\show.ps1 status       # one screen: every component, live version, freshness, alerts
    .\scripts\show.ps1 watch        # status, refreshed every 2 s (Ctrl+C to stop)
    .\scripts\show.ps1 prices       # current prices
    .\scripts\show.ps1 portfolio    # positions, total value and price ages
    .\scripts\show.ps1 live         # portfolio, refreshed every second (Ctrl+C to stop)
    .\scripts\show.ps1 pager        # alert notifications that were sent, as a timeline
#>
param(
    [ValidateSet('status', 'watch', 'prices', 'portfolio', 'live', 'pager')]
    [string]$View = 'status',
    [int]$Last = 15   # pager: how many notifications to show
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Router = 'http://127.0.0.1:8000'
$Consumer = 'http://127.0.0.1:8001'
$Prom = 'http://127.0.0.1:9090'
$AlertManager = 'http://127.0.0.1:9093'
$Sink = 'http://127.0.0.1:9095'

# ---------- helpers ----------

function Get-AgeColor([double]$Seconds) {
    if ($Seconds -lt 2) { 'Green' } elseif ($Seconds -le 10) { 'Yellow' } else { 'Red' }
}

function Write-Title([string]$Text) {
    # Title with the time right after it, and a rule just as long.
    $time = Get-Date -Format 'HH:mm:ss'
    Write-Host ''
    Write-Host "  $Text" -ForegroundColor Cyan -NoNewline
    Write-Host "   $time" -ForegroundColor DarkGray
    Write-Host ('  ' + ('-' * ($Text.Length + 3 + $time.Length))) -ForegroundColor DarkGray
}

function Write-Table {
    # Format-Table output, indented to line up with the titles, without blank edges.
    process {
        ($_ | Out-String).Trim("`r", "`n") -split "`r?`n" | ForEach-Object { Write-Host "  $_" }
    }
}

function Get-Json([string]$Url) {
    try { Invoke-RestMethod $Url -TimeoutSec 2 } catch { $null }
}

function Get-PromValue([string]$Expr) {
    $r = Get-Json "$Prom/api/v1/query?query=$([uri]::EscapeDataString($Expr))"
    if ($r -and $r.data.result.Count -gt 0) { return [double]$r.data.result[0].value[1] }
    return $null
}

function Get-EnvVersion([string]$Color) {
    $file = Join-Path $Root "deploy\active\$Color.env"
    if (-not (Test-Path $file)) { return '?' }
    $line = (Get-Content $file) -match '^APP_VERSION='
    if ($line) { return ($line -replace '^APP_VERSION=', '') } else { return '?' }
}

function Write-Row([string]$Name, [string]$Check, [bool]$Ok, [string]$Note = '') {
    $state = if ($Ok) { 'UP  ' } else { 'DOWN' }
    $color = if ($Ok) { 'Green' } else { 'Red' }
    Write-Host ('  {0,-22}{1,-16}' -f $Name, $Check) -NoNewline
    Write-Host $state -ForegroundColor $color -NoNewline
    Write-Host ("  $Note") -ForegroundColor DarkGray
}

# ---------- views ----------

function Show-Status {
    Write-Title 'Mission Control - system status'

    # Which release is live.
    $live = Get-Json "$Router/"
    $activeFile = Join-Path $Root 'deploy\active\active-color'
    $activeColor = if (Test-Path $activeFile) { (Get-Content $activeFile -Raw).Trim() } else { '?' }
    $standby = if ($activeColor -eq 'blue') { 'green' } else { 'blue' }
    if ($live) {
        Write-Host ('  Live release : ') -NoNewline
        Write-Host ('{0} {1}' -f $live.color, $live.version) -ForegroundColor White -NoNewline
        Write-Host ('     standby: {0} {1}' -f $standby, (Get-EnvVersion $standby)) -ForegroundColor DarkGray
    } else {
        Write-Host '  Live release : router not answering' -ForegroundColor Red
    }
    Write-Host ''

    # Component health, as Prometheus sees it (outside probes + metrics scrapes).
    $promUp = $null -ne (Get-Json "$Prom/-/ready")
    $up = @{}
    $probe = @{}
    if ($promUp) {
        $r = Get-Json "$Prom/api/v1/query?query=up%7Bjob%3D%22services%22%7D"
        if ($r) { foreach ($s in $r.data.result) { $up[$s.metric.instance] = ($s.value[1] -eq '1') } }
        $r = Get-Json "$Prom/api/v1/query?query=probe_success"
        if ($r) { foreach ($s in $r.data.result) { $probe[$s.metric.service] = ($s.value[1] -eq '1') } }
    }
    Write-Host ('  {0,-22}{1,-16}{2}' -f 'Component', 'Checked by', 'State') -ForegroundColor DarkGray
    Write-Row 'Price API (router)' 'health probe' ([bool]$probe['price-service'])
    Write-Row 'price-blue' 'metrics' ([bool]$up['price-blue:8000']) $(if ($activeColor -eq 'blue') { 'live' } else { 'standby' })
    Write-Row 'price-green' 'metrics' ([bool]$up['price-green:8000']) $(if ($activeColor -eq 'green') { 'live' } else { 'standby' })
    Write-Row 'Kafka' 'TCP probe' ([bool]$probe['kafka'])
    Write-Row 'Portfolio service' 'health probe' ([bool]$probe['portfolio-consumer'])
    Write-Row 'Lag monitor' 'metrics' ([bool]$up['lag-monitor:9308'])
    Write-Row 'Prometheus' 'direct' $promUp
    Write-Row 'Alertmanager' 'direct' ($null -ne (Get-Json "$AlertManager/-/ready"))
    if (-not $promUp) {
        Write-Host '  (Prometheus is down, so the component checks above are unknown)' -ForegroundColor Yellow
    }
    Write-Host ''

    # Data freshness and lag.
    $p = Get-Json "$Consumer/portfolio"
    Write-Host '  Price freshness : ' -NoNewline
    if ($p) {
        $age = [Math]::Max([double]$p.price_age_seconds, [double]$p.event_age_seconds)
        Write-Host ('{0:N1}s old' -f $age) -ForegroundColor (Get-AgeColor $age) -NoNewline
        Write-Host '   (alert above 10s)' -ForegroundColor DarkGray
    } else {
        Write-Host 'unknown (portfolio service not answering)' -ForegroundColor Red
    }
    # Who is actually publishing prices to Kafka (a release can look healthy and publish nothing).
    Write-Host '  Publishing      : ' -NoNewline
    $r = Get-Json "$Prom/api/v1/query?query=$([uri]::EscapeDataString('sum by (color) (rate(kafka_publish_total{result="ok"}[30s]))'))"
    $pubs = @()
    if ($r) { $pubs = @($r.data.result | Where-Object { [double]$_.value[1] -gt 0.1 }) }
    if ($pubs.Count -eq 0) {
        Write-Host 'NOTHING - no prices are being sent' -ForegroundColor Red
    } else {
        $text = ($pubs | ForEach-Object { '{0:N1} prices/s from {1}' -f [double]$_.value[1], $_.metric.color }) -join ', '
        Write-Host $text -ForegroundColor Green -NoNewline
        Write-Host '   (30s average)' -ForegroundColor DarkGray
    }
    $lag = Get-PromValue 'sum(kafka_consumergroup_lag)'
    Write-Host '  Consumer lag    : ' -NoNewline
    if ($null -ne $lag) {
        $lagColor = if ($lag -le 10) { 'Green' } elseif ($lag -le 50) { 'Yellow' } else { 'Red' }
        Write-Host ('{0:N0} messages behind' -f $lag) -ForegroundColor $lagColor -NoNewline
        Write-Host '   (alert above 50 for 1 min)' -ForegroundColor DarkGray
    } else {
        Write-Host 'unknown' -ForegroundColor Yellow
    }
    Write-Host ''

    # Alerts.
    $alerts = @()
    $r = Get-Json "$Prom/api/v1/alerts"
    if ($r) { $alerts = @($r.data.alerts) }
    if ($alerts.Count -eq 0) {
        Write-Host '  Alerts          : ' -NoNewline
        Write-Host 'none - all quiet' -ForegroundColor Green
    } else {
        Write-Host '  Alerts:' -ForegroundColor White
        foreach ($a in $alerts) {
            $color = if ($a.labels.severity -eq 'info') { 'DarkGray' } elseif ($a.state -ne 'firing') { 'Yellow' } elseif ($a.labels.severity -eq 'critical') { 'Red' } else { 'Yellow' }
            $state = if ($a.state -eq 'firing') { 'FIRING ' } else { 'pending' }
            Write-Host ('    {0}  {1,-18}{2,-10}{3}' -f $state, $a.labels.alertname, $a.labels.severity, $a.labels.service) -ForegroundColor $color
        }
        Write-Host '    (pending = problem seen, waiting to be sure before paging)' -ForegroundColor DarkGray
    }
    Write-Host ''
}

function Show-Prices {
    $r = Invoke-RestMethod "$Router/prices"
    Write-Title 'Prices (simulated)'
    $r.prices.PSObject.Properties |
        ForEach-Object { [pscustomobject]@{ Symbol = $_.Name; Price = $_.Value } } |
        Format-Table Symbol, @{ Label = 'Price'; Expression = { $_.Price }; FormatString = 'N2'; Align = 'Right' } |
        Out-String | Write-Table
    Write-Host ''
    Write-Host ('  Age: {0}s' -f $r.age_seconds) -ForegroundColor (Get-AgeColor $r.age_seconds)
    Write-Host ''
}

$script:LastPortfolio = $null
$script:LastSeen = $null

function Show-Portfolio {
    $down = $false
    try {
        $p = Invoke-RestMethod "$Consumer/portfolio" -TimeoutSec 2
        $script:LastPortfolio = $p
        $script:LastSeen = Get-Date
    } catch {
        $down = $true
        $p = $script:LastPortfolio
    }
    if ($down) {
        Write-Host ''
        if (-not $p) {
            Write-Host '  Portfolio service not answering (paused or down).' -ForegroundColor Red
            Write-Host ''
            return
        }
        $ago = [math]::Round(((Get-Date) - $script:LastSeen).TotalSeconds)
        Write-Host ("  Portfolio service NOT ANSWERING - last known values from {0}s ago" -f $ago) -ForegroundColor Red
    } else {
        Write-Title 'Portfolio'
    }
    $p.positions.PSObject.Properties |
        ForEach-Object {
            [pscustomobject]@{ Symbol = $_.Name; Shares = $_.Value.shares; Price = $_.Value.price; Value = $_.Value.value }
        } |
        Format-Table Symbol,
            @{ Label = 'Shares'; Expression = { $_.Shares }; FormatString = 'N0'; Align = 'Right' },
            @{ Label = 'Price'; Expression = { $_.Price }; FormatString = 'N2'; Align = 'Right' },
            @{ Label = 'Value'; Expression = { $_.Value }; FormatString = 'N2'; Align = 'Right' } |
        Out-String | Write-Table
    Write-Host ''
    Write-Host ('  NAV (total value) : {0:N2}' -f $p.nav) -ForegroundColor White
    if ($down) {
        Write-Host '  Ages unknown while the service is not answering' -ForegroundColor Red
    } else {
        Write-Host ('  Arrival age       : {0}s   (when the newest price arrived)' -f $p.price_age_seconds) `
            -ForegroundColor (Get-AgeColor $p.price_age_seconds)
        Write-Host ('  Event age         : {0}s   (how old that price is)' -f $p.event_age_seconds) `
            -ForegroundColor (Get-AgeColor $p.event_age_seconds)
    }
    Write-Host '  green < 2s   yellow 2-10s   red > 10s (StalePrices alert)' -ForegroundColor DarkGray
    Write-Host ''
}

function Show-Pager {
    $all = @((Invoke-RestMethod "$Sink/alerts" -TimeoutSec 3))
    Write-Title 'Pager - notifications sent (local time)'
    if ($all.Count -eq 0) {
        Write-Host '  No notifications yet - nothing has paged.' -ForegroundColor Green
        Write-Host ''
        return
    }
    $shown = @($all | Select-Object -Last $Last)
    if ($all.Count -gt $shown.Count) {
        Write-Host ('  showing the last {0} of {1}  (use -Last N for more)' -f $shown.Count, $all.Count) -ForegroundColor DarkGray
    }
    Write-Host ('  {0,-10}{1,-10}{2,-17}{3,-10}{4}' -f 'Time', 'Status', 'Alert', 'Severity', 'Service') -ForegroundColor DarkGray
    foreach ($n in $shown) {
        $time = ([DateTimeOffset]::Parse($n.received_at)).ToLocalTime().ToString('HH:mm:ss')
        $color = if ($n.status -eq 'RESOLVED') { 'Green' } elseif ($n.severity -eq 'critical') { 'Red' } else { 'Yellow' }
        Write-Host ('  {0,-10}{1,-10}{2,-17}{3,-10}{4}' -f $time, $n.status, $n.alertname, $n.severity, $n.service) -ForegroundColor $color
        if ($n.status -eq 'FIRING' -and $n.summary) {
            # Drop the leading "service:" the summary repeats.
            $why = $n.summary -replace ('^' + [regex]::Escape($n.service) + ':?\s*'), ''
            Write-Host ('            {0}' -f $why) -ForegroundColor DarkGray
        }
    }
    $firing = @($all | Where-Object { $_.status -eq 'FIRING' }).Count
    Write-Host ''
    Write-Host ('  {0} page(s) sent, {1} resolved message(s)' -f $firing, ($all.Count - $firing)) -ForegroundColor White
    Write-Host ''
}

switch ($View) {
    'status' { Show-Status }
    'prices' { Show-Prices }
    'portfolio' { Show-Portfolio }
    'pager' { Show-Pager }
    'live' {
        while ($true) {
            Clear-Host
            Show-Portfolio
            Write-Host '  refreshing every 1s - Ctrl+C to stop' -ForegroundColor DarkGray
            Start-Sleep -Seconds 1
        }
    }
    'watch' {
        while ($true) {
            Clear-Host
            Show-Status
            Write-Host '  refreshing every 2s - Ctrl+C to stop' -ForegroundColor DarkGray
            Start-Sleep -Seconds 2
        }
    }
}
