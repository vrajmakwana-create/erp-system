# Stops the services started by run_all.ps1: each tab (or window) wrote its process id to .run\<name>.pid.
# taskkill /T stops that PowerShell and the Python process inside it, which also closes the tab.
$root = $PSScriptRoot
$pidFiles = @(Get-ChildItem (Join-Path $root ".run") -Filter *.pid -ErrorAction SilentlyContinue)
$legacy = Join-Path $root ".pids"  # written by older versions of run_all.ps1
if (-not $pidFiles -and -not (Test-Path $legacy)) { Write-Host "Nothing to stop (no .run\*.pid files)."; exit 0 }

foreach ($file in $pidFiles) {
    $id = (Get-Content $file -ErrorAction SilentlyContinue | Select-Object -First 1)
    if ($id -and (Get-Process -Id $id -ErrorAction SilentlyContinue)) {
        taskkill /PID $id /T /F | Out-Null
        Write-Host ("stopped {0,-14} pid {1}" -f $file.BaseName, $id)
    }
    Remove-Item $file
}
if (Test-Path $legacy) {
    foreach ($id in Get-Content $legacy) {
        if (Get-Process -Id $id -ErrorAction SilentlyContinue) {
            taskkill /PID $id /T /F | Out-Null
            Write-Host "stopped old window pid $id"
        }
    }
    Remove-Item $legacy
}
