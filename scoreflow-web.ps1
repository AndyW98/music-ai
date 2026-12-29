# Set up the Scoreflow environment if needed and start the web interface.
# Extra arguments go to "python -m scoreflow web".
# If PowerShell blocks scripts, run: powershell -ExecutionPolicy Bypass -File .\scoreflow-web.ps1
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

function Test-Python([string]$Exe, [string[]]$Prefix) {
    if (-not $Exe) { return $false }
    & $Exe @Prefix -c "import sys; raise SystemExit(sys.version_info < (3, 12))" 2>$null
    return $LASTEXITCODE -eq 0
}

function Stop-WithMessage([string]$Message) {
    Write-Host $Message
    Read-Host "Press Enter to close"
    exit 1
}

$exe = $null
$prefix = @()
$venv = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (Test-Path -LiteralPath $venv) {
    if (-not (Test-Python $venv @())) {
        Stop-WithMessage "The environment in .venv uses Python older than 3.12. Delete the .venv folder and run this again."
    }
    $exe = $venv
}

if (-not $exe) {
    $candidates = @(
        @{ Name = "py"; Prefix = @("-3.12") },
        @{ Name = "py"; Prefix = @("-3.13") },
        @{ Name = "py"; Prefix = @("-3.14") },
        @{ Name = "py"; Prefix = @("-3") },
        @{ Name = "python"; Prefix = @() },
        @{ Name = "python3"; Prefix = @() }
    )
    foreach ($c in $candidates) {
        $found = Get-Command $c.Name -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($found -and (Test-Python $found.Source $c.Prefix)) {
            $exe = $found.Source
            $prefix = $c.Prefix
            break
        }
    }
}

if (-not $exe) {
    Stop-WithMessage "Python 3.12 or later is needed. Install it from https://www.python.org/downloads/ and run this again."
}

if (-not (Test-Path -LiteralPath $venv)) {
    Write-Host "Creating the environment in .venv ..."
    & $exe @prefix -m venv .venv
    if (-not (Test-Path -LiteralPath $venv)) {
        Stop-WithMessage "The environment could not be created in .venv."
    }
}
$exe = $venv

& $exe -c "import scoreflow.web.server" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Installing the requirements ..."
    $uv = Get-Command uv -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($uv) {
        & $uv.Source pip install --python $exe -r requirements.txt
    } else {
        & $exe -m pip install -r requirements.txt
    }
    & $exe -c "import scoreflow.web.server" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Stop-WithMessage "The requirements could not be installed. Check your internet connection and run this again."
    }
}

& $exe -m scoreflow web @args
$code = $LASTEXITCODE
if ($code -ne 0) {
    Write-Host ""
    Write-Host "Scoreflow stopped with error $code."
    Read-Host "Press Enter to close"
}
exit $code
