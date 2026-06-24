# Daily occupancy feed-lag check for Windows Task Scheduler.
# Runs `python manage.py check_occupancy_feed_lag` using the project venv and appends a log line.

$ErrorActionPreference = 'Stop'

$ProjectRoot = 'C:\Users\CharlotteRamirez\OneDrive - Olympus Property\Desktop\olympus-django-app'
$Python      = Join-Path $ProjectRoot 'venv\Scripts\python.exe'
$LogDir      = 'Z:\Charlotte\Occupancy'
$LogFile     = Join-Path $LogDir 'check_occupancy_feed_lag.log'

Set-Location -LiteralPath $ProjectRoot
if (-not (Test-Path $LogDir)) { New-Item -ItemType Directory -Path $LogDir | Out-Null }

$timestamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
try {
    $output = & $Python 'manage.py' 'check_occupancy_feed_lag' '--skip-checks' 2>&1
    $exit = $LASTEXITCODE
    if ($exit -ne 0) {
        Add-Content -LiteralPath $LogFile -Value "[$timestamp] FAILED (exit=$exit): $($output -join ' | ')"
        exit $exit
    }
    Add-Content -LiteralPath $LogFile -Value "[$timestamp] OK: $($output -join ' | ')"
} catch {
    Add-Content -LiteralPath $LogFile -Value "[$timestamp] EXCEPTION: $($_.Exception.Message)"
    throw
}
