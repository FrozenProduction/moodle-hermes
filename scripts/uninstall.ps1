<#
.SYNOPSIS
    Uninstall Moodle Hermes for the current user, and decide what to do with its data.

.DESCRIPTION
    Removes the program files and both shortcuts, always. Then asks separately about the two
    directories that hold the user's own state, each defaulting to NO:

      %APPDATA%\MoodleHermes\        config.json - the uni/ folder, profiles, routing, skip list
      %LOCALAPPDATA%\MoodleHermes\   the browser profile (the Moodle session) and the logs

    Asking is the point: deleting the config silently would mean choosing the uni/ folder again on
    the next install, and deleting the browser profile would sign the user out. Neither is a
    "cleanup" - both are the user's data. -KeepData answers No to both without prompting.

    Idempotent: running it when nothing is installed prints what is already gone and exits 0.

.PARAMETER KeepData
    Remove the program and shortcuts, keep config and data. No prompt. This is the upgrade-safe
    choice when reinstalling later.

.PARAMETER RemoveConfig
    Also delete %APPDATA%\MoodleHermes\ without asking. Cannot be combined with -KeepData.

.PARAMETER RemoveData
    Also delete %LOCALAPPDATA%\MoodleHermes\ (browser profile + logs) without asking.

.PARAMETER Force
    Uninstall even if MoodleHermes.exe is running (it is stopped first).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\uninstall.ps1

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\uninstall.ps1 -KeepData
#>
[CmdletBinding()]
param(
    [switch]$KeepData,
    [switch]$RemoveConfig,
    [switch]$RemoveData,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

if ($KeepData -and ($RemoveConfig -or $RemoveData)) {
    Write-Host 'FAIL  -KeepData cannot be combined with -RemoveConfig or -RemoveData' -ForegroundColor Red
    exit 2
}

$AppName   = 'Moodle Hermes'
$Target    = Join-Path $env:LOCALAPPDATA 'Programs\MoodleHermes'
$ConfigDir = Join-Path $env:APPDATA 'MoodleHermes'
$DataDir   = Join-Path $env:LOCALAPPDATA 'MoodleHermes'
$StartDir  = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
$StartLnk  = Join-Path $StartDir "$AppName.lnk"

function Resolve-DesktopPath {
    <# Same lookup as install.ps1: a redirected (OneDrive) Desktop first, env fallbacks second, and
       $null when there is no profile at all - so no caller has to Join-Path an empty string. #>
    $known = [Environment]::GetFolderPath('Desktop')
    if ($known) { return $known }
    foreach ($candidate in @($env:OneDriveDesktop, $(if ($env:OneDrive) { Join-Path $env:OneDrive 'Desktop' }),
                             $(if ($env:USERPROFILE) { Join-Path $env:USERPROFILE 'Desktop' }))) {
        if ($candidate -and (Test-Path -LiteralPath $candidate -PathType Container)) { return $candidate }
    }
    if ($env:USERPROFILE) { return (Join-Path $env:USERPROFILE 'Desktop') }
    return $null
}

$DeskRoot  = Resolve-DesktopPath
$DeskLnk   = if ($DeskRoot) { Join-Path $DeskRoot "$AppName.lnk" } else { $null }

function Write-Step { param([string]$Message) Write-Host "  $Message" }

function Get-DirSize {
    param([string]$Path)
    if (-not (Test-Path $Path)) { return 0 }
    return [math]::Round((Get-ChildItem $Path -Recurse -File -ErrorAction SilentlyContinue |
        Measure-Object -Property Length -Sum).Sum / 1MB, 1)
}

function Remove-Tree {
    <# Remove a directory, reporting whether it was there. Never fails the whole uninstall: an
       unwritable leftover is reported and the run continues, because a partially removed app plus a
       clear message is better than an aborted script. #>
    param([string]$Path)
    if (-not (Test-Path $Path)) {
        Write-Step "absent    : $Path"
        return $true
    }
    try {
        Remove-Item -Path $Path -Recurse -Force -ErrorAction Stop
        Write-Step "removed   : $Path"
        return $true
    } catch {
        Write-Step "FAILED    : $Path  ($($_.Exception.Message))"
        return $false
    }
}

function Ask-YesNo {
    <# A prompt that defaults to No on an empty answer AND on a non-interactive host.
       Read-Host in a pipeline returns '' instead of blocking, so a scheduled/by-hand run cannot
       hang - and it cannot silently answer "yes" either. #>
    param([string]$Question)
    try {
        $answer = Read-Host "$Question [y/N]"
    } catch {
        return $false
    }
    if ($null -eq $answer) { return $false }
    return ($answer.Trim() -match '^(y|yes|s|sim)$')
}

$failures = 0

Write-Host ''
Write-Host 'Moodle Hermes - uninstall (current user)'
Write-Host '========================================'
Write-Step "program   : $Target"
Write-Step "shortcuts : $StartLnk"
Write-Step "            $DeskLnk"

# --- 1. stop it if it is running ------------------------------------------------------------
$running = @(Get-Process -Name 'MoodleHermes' -ErrorAction SilentlyContinue)
if ($running.Count -gt 0) {
    if (-not $Force) {
        Write-Host ''
        Write-Host "  ! $($running.Count) MoodleHermes process(es) are running; stopping them" -ForegroundColor Yellow
    }
    foreach ($proc in $running) {
        try {
            Stop-Process -Id $proc.Id -Force -ErrorAction Stop
            Write-Step "stopped   : pid $($proc.Id)"
        } catch {
            Write-Step "could not stop pid $($proc.Id) ($($_.Exception.Message))"
            $failures++
        }
    }
    Start-Sleep -Milliseconds 300       # let the exe's file handle drop before removing the folder
}

# --- 2. the program files -------------------------------------------------------------------
if (-not (Remove-Tree $Target)) { $failures++ }

# --- 3. the shortcuts -----------------------------------------------------------------------
foreach ($lnk in @($StartLnk, $DeskLnk)) {
    if (-not $lnk) { continue }
    if (Test-Path $lnk -PathType Leaf) {
        try {
            Remove-Item -Path $lnk -Force -ErrorAction Stop
            Write-Step "removed   : $lnk"
        } catch {
            Write-Step "FAILED    : $lnk  ($($_.Exception.Message))"
            $failures++
        }
    } else {
        Write-Step "absent    : $lnk"
    }
}

# --- 4. the two data directories, each its own question ------------------------------------
Write-Host ''
Write-Host 'Your own data is separate from the program. Nothing below is removed without a yes.'

$dropConfig = $false
if ($RemoveConfig) {
    $dropConfig = $true
} elseif ($KeepData) {
    $dropConfig = $false
} else {
    $size = Get-DirSize $ConfigDir
    Write-Host ''
    Write-Host "  Config: $ConfigDir  ($size MB)"
    Write-Host '          holds config.json: the uni/ folder, profiles, routing, skip list, session mode.'
    $dropConfig = Ask-YesNo '  Delete the configuration too?'
}
if ($dropConfig) {
    if (-not (Remove-Tree $ConfigDir)) { $failures++ }
} else {
    Write-Step "kept      : $ConfigDir"
}

$dropData = $false
if ($RemoveData) {
    $dropData = $true
} elseif ($KeepData) {
    $dropData = $false
} else {
    $size = Get-DirSize $DataDir
    Write-Host ''
    Write-Host "  Data:   $DataDir  ($size MB)"
    Write-Host '          holds the browser profile (your Moodle session) and the logs.'
    $dropData = Ask-YesNo '  Delete the browser session and logs too?'
}
if ($dropData) {
    if (-not (Remove-Tree $DataDir)) { $failures++ }
} else {
    Write-Step "kept      : $DataDir"
}

# --- 5. the verdict -------------------------------------------------------------------------
Write-Host ''
if ($failures -gt 0) {
    Write-Host "PARTIAL  $failures item(s) could not be removed - see the FAILED lines above." -ForegroundColor Yellow
    Write-Host '         Close any running copy and run this script again.'
    exit 1
}

Write-Host 'OK  Moodle Hermes is uninstalled.' -ForegroundColor Green
if (-not $dropConfig -or -not $dropData) {
    Write-Host ''
    Write-Host '  Kept on purpose:'
    if (-not $dropConfig) { Write-Host "    config : $ConfigDir" }
    if (-not $dropData)   { Write-Host "    data   : $DataDir" }
    Write-Host '  Delete those two folders by hand if you want a completely clean machine.'
}
Write-Host ''
exit 0
