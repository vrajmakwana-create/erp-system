# Starts the local simulation without Docker: two mock systems and four pipeline workers,
# each in its own PowerShell window so its JSON logs stay readable. Stop with .\stop_all.ps1.
# Needs: local PostgreSQL running, .env filled in, venv created (pip install -r requirements.txt),
# tables created once with:  .\venv\Scripts\python.exe -m sim.cli init-db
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

$pids = @()
foreach ($s in $services) {
    $cmd = "`$Host.UI.RawUI.WindowTitle = 'sim: $($s.Name)'; Set-Location '$root'; & '$py' $($s.Args)"
    $p = Start-Process powershell -ArgumentList "-NoExit", "-Command", $cmd -PassThru
    $pids += $p.Id
    Write-Host ("started {0,-14} window pid {1}" -f $s.Name, $p.Id)
    if ($s.Name -like "mock-*") { Start-Sleep -Seconds 2 }  # mocks first, workers call them
}
$pids | Set-Content (Join-Path $root ".pids")
Write-Host ""
Write-Host "Mock SAP      http://localhost:8001/docs"
Write-Host "Mock FinSight http://localhost:8002/docs"
Write-Host "Metrics       http://localhost:9101/metrics ... 9105/metrics"
Write-Host "Post data:    .\venv\Scripts\python.exe -m sim.cli generate --docs 100 --bad-ratio 0.05   (all 12 sources)"
Write-Host "Check:        .\venv\Scripts\python.exe -m sim.cli status"
