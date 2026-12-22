<#
.SYNOPSIS
    Build Moodle Hermes into a self-contained Windows folder: dist\MoodleHermes\MoodleHermes.exe.

.DESCRIPTION
    One script, five steps, and it stops at the first thing that is wrong instead of building
    something subtly broken:

      1. Python 3.12 via `py -3.12` (never the system interpreter: pywebview's Windows backend)
      2. a .venv beside the repo, created once and reused
      3. the exact pins in requirements.txt
      4. the offline gates: `moodle_hermes selftest` and the pytest suite without browser tests
      5. PyInstaller from scripts\MoodleHermes.spec, then a check of the produced tree

    It is idempotent: a second run reuses the venv, reinstalls only what is missing, and replaces
    dist\. Every path it touches is printed, so the log answers "where did that go".

    It never downloads a Chromium browser. The app drives the Brave/Chrome/Edge the user already
    has; `playwright install` is deliberately absent.

.PARAMETER Clean
    Delete .venv and build\ first. Use it when a dependency pin changed or the build misbehaves.

.PARAMETER SkipTests
    Build without running selftest/pytest. For a throwaway smoke build - never for a release.

.PARAMETER Spec
    Path to the .spec file. Defaults to scripts\MoodleHermes.spec next to this script.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\build-windows.ps1

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\build-windows.ps1 -Clean
#>
[CmdletBinding()]
param(
    [switch]$Clean,
    [switch]$SkipTests,
    [string]$Spec
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

# --- where everything lives -----------------------------------------------------------------
$Here   = Split-Path -Parent $MyInvocation.MyCommand.Path
$Root   = Split-Path -Parent $Here
$Venv   = Join-Path $Root '.venv'
$Python = Join-Path $Venv 'Scripts\python.exe'
$Req    = Join-Path $Root 'requirements.txt'
$Src    = Join-Path $Root 'src'
$Dist   = Join-Path $Root 'dist'
$Work   = Join-Path $Root 'build'
$AppDir = Join-Path $Dist 'MoodleHermes'
$ExeOut = Join-Path $AppDir 'MoodleHermes.exe'
$Icon   = Join-Path $Root 'assets\brand\icon.ico'

if (-not $Spec) { $Spec = Join-Path $Here 'MoodleHermes.spec' }

function Write-Step { param([string]$Message) Write-Host "  $Message" }
function Write-Head { param([string]$Message) Write-Host ''; Write-Host $Message -ForegroundColor Cyan }
function Fail {
    param([string]$Message, [string[]]$Hint = @())
    Write-Host ''
    Write-Host "FAIL  $Message" -ForegroundColor Red
    foreach ($line in $Hint) { Write-Host "      $line" }
    exit 1
}

Write-Host ''
Write-Host 'Moodle Hermes - Windows build'
Write-Host '============================='
Write-Step "repo      : $Root"
Write-Step "spec      : $Spec"
Write-Step "output    : $AppDir"

# --- 1. Python 3.12, never an arbitrary interpreter -----------------------------------------
Write-Head '1/5  Python 3.12'
$py312 = $null
try { $py312 = & py -3.12 -c "import sys; print(sys.executable)" 2>$null } catch { $py312 = $null }
if (-not $py312) {
    # Fallback for CI runners (e.g. actions/setup-python) where Python 3.12 is on PATH without py.exe registration.
    try {
        $cand = & python -c "import sys; print(sys.executable if sys.version_info[:2] == (3, 12) else '')" 2>$null
        if ($cand) { $py312 = $cand.Trim() }
    } catch { $py312 = $null }
}
if (-not $py312) {
    Write-Host ''
    Write-Host 'FAIL  Python 3.12 is not installed (a newer interpreter alone is not enough).' -ForegroundColor Red
    Write-Host ''
    Write-Host 'The build pins 3.12 because that is the newest version pywebview tests on Windows.'
    Write-Host 'Install it, then run this script again:'
    Write-Host ''
    Write-Host '    winget install --id Python.Python.3.12 -e --scope user' -ForegroundColor Cyan
    Write-Host ''
    Write-Host '  or download it from https://www.python.org/downloads/release/python-3129/'
    Write-Host '  (leave "Add python.exe to PATH" unticked; this script uses the py launcher)'
    Write-Host ''
    Write-Step 'nothing was created or changed'
    exit 2
}
Write-Step "python    : $py312"

# --- 2. the venv ----------------------------------------------------------------------------
Write-Head '2/5  virtual environment'
if ($Clean) {
    foreach ($path in @($Venv, $Work, $Dist)) {
        if (Test-Path $path) {
            Remove-Item -Recurse -Force $path
            Write-Step "deleted   : $path"
        }
    }
}

if (-not (Test-Path $Python)) {
    # No interpreter at $Python means the venv is absent, half-created by an interrupted run, or
    # built for another OS/paths. `venv` refuses to write into an existing directory that is not a
    # working environment ("a venv already exists" with no python.exe), so clear it first - unless
    # something that is clearly not ours is there, which is worth stopping for.
    if (Test-Path $Venv) {
        $markers = @('pyvenv.cfg', 'Scripts', 'bin', 'Lib', 'lib')
        $looksLikeVenv = @($markers | Where-Object { Test-Path (Join-Path $Venv $_) }).Count -gt 0
        if (-not $looksLikeVenv) {
            Fail "$Venv exists and is not a virtual environment" @(
                'move it away or delete it, then run this script again')
        }
        Remove-Item -Recurse -Force $Venv
        Write-Step "deleted   : $Venv (incomplete or not usable)"
    }
    & $py312 -m venv $Venv
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $Python)) {
        Fail "the virtual environment was not created at $Venv" @(
            "expected the interpreter at $Python",
            "delete $Venv and run this script again")
    }
    Write-Step "created   : $Venv"
} else {
    Write-Step "reused    : $Venv"
}
Write-Step "python    : $Python"

# --- 3. the exact pins ----------------------------------------------------------------------
Write-Head '3/5  dependencies'
if (-not (Test-Path $Req)) { Fail "requirements.txt is missing: $Req" }

& $Python -m pip install --quiet --upgrade pip
if ($LASTEXITCODE -ne 0) { Fail 'pip could not upgrade itself' @("check the network, then run: $Python -m pip install --upgrade pip") }

Write-Step "installing: $Req  (exact pins)"
# No --require-hashes: requirements.txt pins ==versions but carries no hashes, and that flag is a
# no-value switch (passing `=false` makes pip exit with an error before installing anything).
& $Python -m pip install --quiet -r $Req
if ($LASTEXITCODE -ne 0) {
    Fail 'pip could not install the pinned dependency set' @('the pins in requirements.txt and the versions on PyPI must match exactly')
}
& $Python -c "import playwright, platformdirs, psutil, webview, PyInstaller; print('  ok        : playwright', playwright.__version__ if hasattr(playwright,'__version__') else '', '| pyinstaller', PyInstaller.__version__)"
if ($LASTEXITCODE -ne 0) { Fail 'a pinned dependency is installed but not importable' }

# --- 4. the offline gates -------------------------------------------------------------------
Write-Head '4/5  tests'
if ($SkipTests) {
    Write-Step 'skipped   : -SkipTests was passed (do not ship such a build)'
} else {
    Push-Location $Root
    $env:PYTHONPATH = $Src
    try {
        & $Python -m moodle_hermes selftest
        if ($LASTEXITCODE -ne 0) { Fail 'the engine self-test failed' @('the build stopped before PyInstaller ran') }

        & $Python -m pytest -q tests -m 'not browser'
        if ($LASTEXITCODE -ne 0) { Fail 'the test suite failed' @('the build stopped before PyInstaller ran') }
    } finally {
        Remove-Item Env:\PYTHONPATH -ErrorAction SilentlyContinue
        Pop-Location
    }
}

# --- 5. PyInstaller -------------------------------------------------------------------------
Write-Head '5/5  PyInstaller'
if (-not (Test-Path $Spec))  { Fail "the spec file is missing: $Spec" }
if (-not (Test-Path $Icon))  { Fail "the app icon is missing: $Icon" @('regenerate it with: python scripts\make_icons.py') }
if (-not (Test-Path $Src))   { Fail "the source tree is missing: $Src" }

# --noconfirm replaces dist\MoodleHermes without asking; --clean drops PyInstaller's own cache.
# The spec owns the data layout, so no --add-data flags here: they would drift from it.
$env:PYTHONPATH = $Src
try {
    & $Python -m PyInstaller --noconfirm --clean --log-level WARN --distpath $Dist --workpath $Work $Spec
    if ($LASTEXITCODE -ne 0) { Fail 'PyInstaller failed' @('the last WARN/ERROR lines above name the missing module or file') }
} finally {
    Remove-Item Env:\PYTHONPATH -ErrorAction SilentlyContinue
}
Write-Step "built     : $AppDir"

# --- verify the produced tree, do not trust the flags --------------------------------------
# The UI must be at <bundle>/moodle_hermes/app/ui, which is where app/main.py looks when frozen.
# A `datas` destination is a DIRECTORY in PyInstaller, and getting that wrong produces
# index.html/index.html: every flag looks right and the installed app opens blank.
Write-Head 'verify'
$Internal = Join-Path $AppDir '_internal'
if (-not (Test-Path $Internal)) { $Internal = $AppDir }   # PyInstaller < 6.0 layout
$UiBundle = Join-Path $Internal 'moodle_hermes\app\ui'

if (-not (Test-Path $ExeOut)) { Fail "the executable was not produced: $ExeOut" }

$requiredUi = @('index.html', 'app.css', 'app.js', 'strings.js', 'icons\LICENSE.md', 'icons\logo-64.png')
foreach ($name in $requiredUi) {
    $path = Join-Path $UiBundle $name
    if (-not (Test-Path $path -PathType Leaf)) { Fail "the bundle is missing $name" @("expected: $path") }
}
$iconCount = @(Get-ChildItem -Path (Join-Path $UiBundle 'icons') -Filter '*.svg' -File -ErrorAction SilentlyContinue).Count
if ($iconCount -lt 20) { Fail "the bundle holds only $iconCount SVG icons" @('the UI expects the full line-icon set') }
Write-Step "ui        : $UiBundle  ($iconCount icons)"

# Playwright's driver must be there (the engine needs node), and no browser may be.
$Driver = Join-Path $Internal 'playwright\driver'
if (-not (Test-Path $Driver)) { Fail 'the Playwright driver is missing from the bundle' @('the app cannot launch a browser without it') }
$NodeExe = Join-Path $Driver 'node.exe'
if (-not (Test-Path $NodeExe)) { Fail "the Playwright driver has no node.exe: $NodeExe" }

$browserDirs = @(Get-ChildItem -Path $AppDir -Recurse -Directory -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -in @('ms-playwright', 'chromium-*') -or $_.Name -like 'chromium-*' })
if ($browserDirs.Count -gt 0) {
    Fail "a browser binary was bundled ($($browserDirs[0].FullName))" @('the app must drive the installed browser, never ship one')
}
Write-Step 'driver    : playwright\driver\node.exe  (no browser bundled)'

$sizeMb = [math]::Round((Get-ChildItem $AppDir -Recurse -File | Measure-Object -Property Length -Sum).Sum / 1MB, 1)
Write-Step "size      : $sizeMb MB"

Write-Host ''
Write-Host "OK  $ExeOut" -ForegroundColor Green
Write-Host ''
Write-Host 'Next: install it for this user (no admin rights):'
Write-Host "    powershell -ExecutionPolicy Bypass -File `"$(Join-Path $Here 'install.ps1')`"" -ForegroundColor Cyan
Write-Host ''
exit 0
