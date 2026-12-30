# Stops the services started by run_all.ps1: each tab (or window) wrote its process id to .run\<name>.pid.
# taskkill /T stops that PowerShell and the Python process inside it, which also closes the tab.
$root = $PSScriptRoot
$pidFiles = @(Get-ChildItem (Join-Path $root ".run") -Filter *.pid -ErrorAction SilentlyContinue)
$legacy = Join-Path $root ".pids"  # written by older versions of run_all.ps1
if (-not $pidFiles -and -not (Test-Path $legacy)) { Write-Host "Nothing to stop (no .run\*.pid files)."; exit 0 }

foreach ($file in $pidFiles) {
    # FullName: in Windows PowerShell 5.1 a FileInfo passed as a path becomes just its name
    $id = (Get-Content -LiteralPath $file.FullName -ErrorAction SilentlyContinue | Select-Object -First 1)
    if ($id -and (Get-Process -Id $id -ErrorAction SilentlyContinue)) {
        taskkill /PID $id /T /F | Out-Null
        Write-Host ("stopped {0,-14} pid {1}" -f $file.BaseName, $id)
    } else {
        Write-Host ("{0,-22} was not running" -f $file.BaseName)
    }
    Remove-Item -LiteralPath $file.FullName -ErrorAction SilentlyContinue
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
