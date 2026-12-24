# Stops the windows started by run_all.ps1 (and the Python processes inside them).
$root = $PSScriptRoot
$file = Join-Path $root ".pids"
if (-not (Test-Path $file)) { Write-Host "No .pids file; nothing to stop."; exit 0 }
foreach ($id in Get-Content $file) {
    $p = Get-Process -Id $id -ErrorAction SilentlyContinue
    if ($p) {
        # taskkill /T stops the PowerShell window and its child python process
        taskkill /PID $id /T /F | Out-Null
        Write-Host "stopped window pid $id"
    }
}
Remove-Item $file
