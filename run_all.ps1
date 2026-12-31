# Starts the local simulation without Docker: two mock systems, four GL workers and the domain pipeline,
# each in its own tab of one Windows Terminal window, so every service's JSON logs stay readable.
# Without Windows Terminal (wt.exe) each service gets its own PowerShell window instead. Stop with .\stop_all.ps1.
# Needs: local PostgreSQL running, .env filled in, venv created (pip install -r requirements.txt),
# tables created once with:  .\venv\Scripts\python.exe -m sim.cli init-db
#
#   .\run_all.ps1            start everything
#   .\run_all.ps1 -Windows   one window per service (the old behaviour)
#   .\run_all.ps1 -DryRun    print what would be started, start nothing
param([switch]$Windows, [switch]$DryRun)
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$py = Join-Path $root "venv\Scripts\python.exe"
if (-not (Test-Path $py)) { throw "venv not found. Run: python -m venv venv; .\venv\Scripts\pip install -r requirements.txt" }
if (-not (Test-Path (Join-Path $root ".env"))) { throw ".env not found. Copy .env.example to .env and set the password." }

$services = @(
    @{ Name = "mock-sap";      Args = "-m uvicorn sim.mock_sap.app:app --host 127.0.0.1 --port 8001" },
    @{ Name = "mock-finsight"; Args = "-m uvicorn sim.mock_finsight.app:app --host 127.0.0.1 --port 8002" },
    @{ Name = "extractor";     Args = "-m sim.extractor" },
    @{ Name = "transformer";   Args = "-m sim.transformer" },
    @{ Name = "loader";        Args = "-m sim.loader" },
    @{ Name = "reconciler";    Args = "-m sim.reconciler" },
    @{ Name = "domains";       Args = "-m sim.domains" }
)

# Each tab or window writes its own process id to .run\<name>.pid, so stop_all.ps1 can stop it.
$runDir = Join-Path $root ".run"
if (-not $DryRun) {
    New-Item -ItemType Directory -Force $runDir | Out-Null
    Get-ChildItem $runDir -Filter *.pid | Remove-Item
}

function Get-TabCommand($service) {
    # Workers wait a moment so the mocks are listening before the first call.
    $wait = if ($service.Name -like "mock-*") { "" } else { "Start-Sleep -Seconds 3; " }
    $pidFile = Join-Path $runDir "$($service.Name).pid"
    $script = "`$Host.UI.RawUI.WindowTitle = 'sim: $($service.Name)'; `$PID | Set-Content '$pidFile'; " +
              "Set-Location '$root'; $wait& '$py' $($service.Args)"
    # Encoded, so quotes and ';' in the command need no escaping for wt.exe or Start-Process
    return [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($script))
}

$useTabs = (-not $Windows) -and [bool](Get-Command wt.exe -ErrorAction SilentlyContinue)
if ($useTabs) {
    $tabs = foreach ($s in $services) {
        "new-tab --title `"sim: $($s.Name)`" --suppressApplicationTitle powershell -NoExit -EncodedCommand $(Get-TabCommand $s)"
    }
    $wtArgs = "--window new " + ($tabs -join " ; ")
    if ($DryRun) { Write-Host "wt.exe $wtArgs"; return }
    Start-Process wt.exe -ArgumentList $wtArgs
    Write-Host "started $($services.Count) tabs in one Windows Terminal window: $(($services | % { $_.Name }) -join ', ')"
} else {
    if (-not $Windows) { Write-Host "wt.exe (Windows Terminal) not found: starting one window per service." }
    foreach ($s in $services) {
        $command = "-NoExit -EncodedCommand $(Get-TabCommand $s)"
        if ($DryRun) { Write-Host "powershell $command"; continue }
        Start-Process powershell -ArgumentList $command | Out-Null
        Write-Host ("started {0,-14} in its own window" -f $s.Name)
    }
    if ($DryRun) { return }
}

Write-Host ""
Write-Host "Mock SAP      http://localhost:8001/docs"
Write-Host "Mock FinSight http://localhost:8002/docs"
Write-Host "Metrics       http://localhost:9101/metrics ... 9105/metrics"
Write-Host "Post data:    .\venv\Scripts\python.exe -m sim.cli generate --docs 100 --bad-ratio 0.05   (all 12 sources)"
Write-Host "Check:        .\venv\Scripts\python.exe -m sim.cli status"
Write-Host "Stop:         .\stop_all.ps1"
