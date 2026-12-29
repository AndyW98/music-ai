# Start the Scoreflow web interface. Extra arguments go to "python -m scoreflow web".
# If PowerShell blocks scripts, run: powershell -ExecutionPolicy Bypass -File .\scoreflow-web.ps1
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

$exe = $null
$prefix = @()
foreach ($candidate in @(".venv\Scripts\python.exe", ".venv/bin/python")) {
    $path = Join-Path $PSScriptRoot $candidate
    if (Test-Path -LiteralPath $path) { $exe = $path; break }
}
if (-not $exe) {
    foreach ($name in @("python", "python3")) {
        $found = Get-Command $name -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($found) { $exe = $found.Source; break }
    }
}
if (-not $exe) {
    $found = Get-Command py -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($found) { $exe = $found.Source; $prefix = @("-3") }
}
if (-not $exe) {
    Write-Host "Python 3.12 or later was not found. See docs\getting-started.md."
    Read-Host "Press Enter to close"
    exit 1
}

& $exe @prefix -c "import sys; raise SystemExit(sys.version_info < (3, 12))" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Python 3.12 or later is required, but $exe is older or not working."
    Read-Host "Press Enter to close"
    exit 1
}

& $exe @prefix -c "import scoreflow.web.server" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Scoreflow's dependencies are not installed for $exe."
    Write-Host "Create the environment first:"
    Write-Host "  py -m venv .venv"
    Write-Host "  .venv\Scripts\python.exe -m pip install -r requirements.txt"
    Read-Host "Press Enter to close"
    exit 1
}

& $exe @prefix -m scoreflow web @args
$code = $LASTEXITCODE
if ($code -ne 0) {
    Write-Host ""
    Write-Host "Scoreflow stopped with error $code."
    Read-Host "Press Enter to close"
}
exit $code
