# Make a throwaway venv with Python 3.12 and run the pywebview CSP probe.
#
# Deliberately uses a temp venv: it must not touch the app's own .venv, and it must not use the
# system 3.14. Everything it creates is under %TEMP% and it prints every path it touches.

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$Here    = Split-Path -Parent $MyInvocation.MyCommand.Path
$Probe   = Join-Path $Here 'probe-webview.py'
$Root    = Join-Path $env:TEMP ("moodle-hermes-probe-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
$Venv    = Join-Path $Root 'venv'
$Python  = Join-Path $Venv 'Scripts\python.exe'

function Write-Step($message) { Write-Host "  $message" }

Write-Host ''
Write-Host 'Moodle Hermes - pywebview CSP probe'
Write-Host '==================================='
Write-Step "temp root : $Root"
Write-Step "probe     : $Probe"

if (-not (Test-Path $Probe)) {
    Write-Host "FAIL  the probe script is missing: $Probe" -ForegroundColor Red
    exit 2
}

# --- Python 3.12, never the system 3.14 -----------------------------------------------------
$py312 = $null
try { $py312 = & py -3.12 -c "import sys; print(sys.executable)" 2>$null } catch { $py312 = $null }

if (-not $py312) {
    Write-Host ''
    Write-Host 'FAIL  Python 3.12 is not installed (this machine only has a newer one).' -ForegroundColor Red
    Write-Host ''
    Write-Host 'The app pins 3.12 because that is the newest version pywebview actually tests on Windows.'
    Write-Host 'Install it, then run this script again:'
    Write-Host ''
    Write-Host '    winget install --id Python.Python.3.12 -e --scope user' -ForegroundColor Cyan
    Write-Host ''
    Write-Host '  or download it from https://www.python.org/downloads/release/python-3129/'
    Write-Host '  (leave "Add python.exe to PATH" unticked; the py launcher is what we use)'
    Write-Host ''
    Write-Step "nothing was installed; $Root was never created"
    exit 2
}

Write-Step "python    : $py312"
New-Item -ItemType Directory -Path $Root -Force | Out-Null
Write-Step "created   : $Root"

& py -3.12 -m venv $Venv
if (-not (Test-Path $Python)) {
    Write-Host "FAIL  the venv was not created at $Venv" -ForegroundColor Red
    exit 2
}
Write-Step "venv      : $Venv"

& $Python -m pip install --quiet --upgrade pip
Write-Step 'installing pywebview and pythonnet (this is the only thing it downloads)'
& $Python -m pip install --quiet 'pywebview==6.2.1' 'pythonnet==3.2.1'
if ($LASTEXITCODE -ne 0) {
    Write-Host 'FAIL  pip could not install pywebview/pythonnet' -ForegroundColor Red
    exit 2
}

Write-Host ''
& $Python $Probe
$code = $LASTEXITCODE

Write-Host ''
if ($code -eq 0) {
    Write-Host 'Result: PASS - the file:// design holds under the strict CSP.' -ForegroundColor Green
} elseif ($code -eq 2) {
    Write-Host 'Result: could not run (see the message above).' -ForegroundColor Yellow
} else {
    Write-Host 'Result: FAIL - send me the checks above and I will use the nonce fallback.' -ForegroundColor Red
}
Write-Host "The temp venv is still at $Root - delete it when you are done:"
Write-Host "    Remove-Item -Recurse -Force `"$Root`"" -ForegroundColor DarkGray
exit $code
