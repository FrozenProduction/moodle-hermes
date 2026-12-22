<#
.SYNOPSIS
    Install Moodle Hermes for the current user: no admin rights, no registry writes, no services.

.DESCRIPTION
    Copies the built app from dist\MoodleHermes\ to %LOCALAPPDATA%\Programs\MoodleHermes\ and puts a
    shortcut in the Start Menu and on the Desktop. Every path it creates or updates is printed.

    Per-user by design: everything lands in the user's own profile, so an uninstall needs no
    elevation either, and no machine-wide state is left behind.

    Idempotent. Running it again replaces the program files and refreshes both shortcuts. It never
    touches the user's config (%APPDATA%\MoodleHermes), the browser profile or the logs - those
    survive an upgrade on purpose.

.PARAMETER Source
    The built app to install. Defaults to dist\MoodleHermes next to this script's parent.

.PARAMETER NoDesktopShortcut
    Skip the Desktop shortcut (Start Menu only).

.PARAMETER Force
    Install even if MoodleHermes.exe looks like it is currently running.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\install.ps1

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -NoDesktopShortcut
#>
[CmdletBinding()]
param(
    [string]$Source,
    [switch]$NoDesktopShortcut,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$Here    = Split-Path -Parent $MyInvocation.MyCommand.Path
$Root    = Split-Path -Parent $Here
$AppName = 'Moodle Hermes'
$ExeName = 'MoodleHermes.exe'

if (-not $Source) { $Source = Join-Path $Root 'dist\MoodleHermes' }

function Resolve-DesktopPath {
    <# The Desktop, in the order Windows itself treats as authoritative.

       `[Environment]::GetFolderPath('Desktop')` honours a redirected Desktop (OneDrive is the common
       case) and is empty only in a context with no user profile. The env fallbacks cover that, and
       returning $null - instead of an empty string - lets the caller fail with a real message
       rather than "Cannot bind argument to parameter 'Path' because it is an empty string". #>
    $known = [Environment]::GetFolderPath('Desktop')
    if ($known) { return $known }
    foreach ($candidate in @($env:OneDriveDesktop, $(if ($env:OneDrive) { Join-Path $env:OneDrive 'Desktop' }),
                             $(if ($env:USERPROFILE) { Join-Path $env:USERPROFILE 'Desktop' }))) {
        if ($candidate -and (Test-Path -LiteralPath $candidate -PathType Container)) { return $candidate }
    }
    if ($env:USERPROFILE) { return (Join-Path $env:USERPROFILE 'Desktop') }
    return $null
}

$Target    = Join-Path $env:LOCALAPPDATA 'Programs\MoodleHermes'
$ExeTarget = Join-Path $Target $ExeName
$IconFile  = Join-Path $Target 'MoodleHermes.ico'
$ConfigDir = Join-Path $env:APPDATA 'MoodleHermes'
$DataDir   = Join-Path $env:LOCALAPPDATA 'MoodleHermes'
$StartDir  = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
$StartLnk  = Join-Path $StartDir "$AppName.lnk"
$DeskRoot  = Resolve-DesktopPath
$DeskLnk   = if ($DeskRoot) { Join-Path $DeskRoot "$AppName.lnk" } else { $null }

function Write-Step { param([string]$Message) Write-Host "  $Message" }
function Fail {
    param([string]$Message, [string[]]$Hint = @())
    Write-Host ''
    Write-Host "FAIL  $Message" -ForegroundColor Red
    foreach ($line in $Hint) { Write-Host "      $line" }
    exit 1
}

Write-Host ''
Write-Host 'Moodle Hermes - install (current user, no admin)'
Write-Host '================================================'
Write-Step "source    : $Source"
Write-Step "target    : $Target"

# --- 1. the build must be there -------------------------------------------------------------
if (-not (Test-Path $Source -PathType Container)) {
    Fail "the build is missing: $Source" @('build it first:  powershell -ExecutionPolicy Bypass -File scripts\build-windows.ps1')
}
$SourceExe = Join-Path $Source $ExeName
if (-not (Test-Path $SourceExe -PathType Leaf)) {
    Fail "there is no $ExeName in $Source" @('the build did not finish; run build-windows.ps1 again')
}

# --- 2. do not replace a running app --------------------------------------------------------
$running = @(Get-Process -Name 'MoodleHermes' -ErrorAction SilentlyContinue)
if ($running.Count -gt 0 -and -not $Force) {
    Fail "$($running.Count) MoodleHermes process(es) are running" @(
        'close the app and run this again, or pass -Force to install over it',
        "(a running exe cannot be replaced: Windows keeps the file locked)")
}
if ($running.Count -gt 0) {
    Write-Step "stopping  : $($running.Count) running MoodleHermes process(es) (-Force)"
    foreach ($proc in $running) {
        try {
            Stop-Process -Id $proc.Id -Force -ErrorAction Stop
        } catch {
            Write-Step "warning   : could not stop pid $($proc.Id) ($($_.Exception.Message))"
        }
    }
    Start-Sleep -Milliseconds 400
}

# --- 3. copy the program files --------------------------------------------------------------
Write-Step 'copying program files'
New-Item -ItemType Directory -Path $Target -Force | Out-Null
Write-Step "ensured   : $Target"

# robocopy /MIR is the right tool on Windows: it mirrors the build, so a DLL from an older build
# cannot survive an in-place upgrade. It is absent outside Windows (and can be blocked by policy),
# so the fallback clears the target and copies - same result, less efficient, and it keeps the
# script runnable for a dry run on a machine without it.
$robocopy = Get-Command robocopy -CommandType Application -ErrorAction SilentlyContinue
if ($robocopy) {
    & $robocopy.Source $Source $Target /MIR /NFL /NDL /NJH /NJS /NP /R:2 /W:1 | Out-Null
    $rc = $LASTEXITCODE
    # 0 nothing to do, 1 copied, 2 extras removed, 3 both, 4-7 mismatches/extras - all success.
    if ($rc -ge 8) {
        Fail "robocopy could not install the files (exit $rc)" @(
            'the failing path is named in the log above',
            "fallback:  Copy-Item -Recurse -Force `"$Source\*`" `"$Target`"")
    }
    Write-Step "copied    : $Source -> $Target (robocopy exit $rc, mirrored)"
} else {
    Write-Step 'warning   : robocopy not found - using Copy-Item without mirroring'
    Get-ChildItem -Path $Target -Force -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -ne 'MoodleHermes.ico' } |      # the icon is ours, re-copied below
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    Copy-Item -Path (Join-Path $Source '*') -Destination $Target -Recurse -Force
    Write-Step "copied    : $Source -> $Target (Copy-Item)"
}

if (-not (Test-Path $ExeTarget -PathType Leaf)) {
    Fail "the executable did not arrive: $ExeTarget"
}

# --- 4. the icon, so a shortcut can point at a file that exists -----------------------------
# The .ico is compiled into the exe by PyInstaller, but a shortcut can only reference a real file,
# and referencing the exe's own embedded icon by index is unreliable across shells. So the brand
# icon is copied beside it.
$brandIcon = Join-Path $Root 'assets\brand\icon.ico'
if (Test-Path $brandIcon -PathType Leaf) {
    # Content-hashed filename busts Windows Explorer's path-keyed shell icon cache on upgrades.
    $iconHash = (Get-FileHash -Path $brandIcon -Algorithm SHA256).Hash.Substring(0, 8).ToLowerInvariant()
    $IconFile = Join-Path $Target "MoodleHermes-$iconHash.ico"
    Get-ChildItem -Path $Target -Filter 'MoodleHermes*.ico' -Force -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -ne $IconFile } |
        Remove-Item -Force -ErrorAction SilentlyContinue
    Copy-Item -Path $brandIcon -Destination $IconFile -Force
    Write-Step "icon      : $IconFile"
} else {
    Write-Step "warning   : no brand icon at $brandIcon - shortcuts fall back to the exe icon"
    $IconFile = $ExeTarget
}

# --- 5. the two shortcuts -------------------------------------------------------------------
function New-Shortcut {
    param([string]$Path, [string]$TargetPath, [string]$IconPath, [string]$Description)

    $parent = Split-Path -Parent $Path
    if (-not (Test-Path $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
        Write-Step "created   : $parent"
    }
    $existed = Test-Path $Path

    try {
        $shell = New-Object -ComObject WScript.Shell
        try {
            $lnk = $shell.CreateShortcut($Path)
            $lnk.TargetPath       = $TargetPath
            $lnk.WorkingDirectory = Split-Path -Parent $TargetPath
            $lnk.IconLocation     = "$IconPath,0"
            $lnk.Description      = $Description
            $lnk.WindowStyle      = 1
            $lnk.Save()
        } finally {
            if ($shell) { [void][Runtime.InteropServices.Marshal]::ReleaseComObject($shell) }
        }
    } catch {
        Fail "the shortcut could not be written: $Path" @(
            "WScript.Shell is unavailable in this session: $($_.Exception.Message)",
            'run it in a normal user session (not a service or a Linux shell)')
    }

    if (-not (Test-Path $Path -PathType Leaf)) { Fail "the shortcut was not created: $Path" }
    if ($existed) { Write-Host "  updated   : $Path" } else { Write-Host "  created   : $Path" }
}

$desc = 'Sincroniza o material do Moodle para a pasta uni/'
New-Shortcut -Path $StartLnk -TargetPath $ExeTarget -IconPath $IconFile -Description $desc

if ($NoDesktopShortcut) {
    Write-Step 'skipped   : the Desktop shortcut (-NoDesktopShortcut)'
    if ($DeskLnk -and (Test-Path $DeskLnk)) { Write-Step "kept      : an older Desktop shortcut still exists: $DeskLnk" }
} elseif (-not $DeskLnk) {
    Write-Step 'warning   : no Desktop folder could be located - Start Menu shortcut only'
} else {
    New-Shortcut -Path $DeskLnk -TargetPath $ExeTarget -IconPath $IconFile -Description $desc
}

# Notify Windows Explorer so Desktop and Start Menu shortcuts immediately repaint the updated icon.
try {
    Add-Type -Namespace 'MHIconRefresh' -Name 'Shell32' -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("shell32.dll")]
public static extern void SHChangeNotify(int wEventId, int uFlags, System.IntPtr dwItem1, System.IntPtr dwItem2);
'@ -ErrorAction SilentlyContinue
    [MHIconRefresh.Shell32]::SHChangeNotify(0x08000000, 0x0000, [System.IntPtr]::Zero, [System.IntPtr]::Zero)
} catch { }

# --- 6. what the user has now ---------------------------------------------------------------
Write-Host ''
Write-Host "OK  installed for $env:USERNAME" -ForegroundColor Green
Write-Host ''
Write-Host '  launch    : Start Menu -> Moodle Hermes   (or the Desktop shortcut)'
Write-Host "  program   : $Target"
Write-Host "  config    : $ConfigDir   (kept across upgrades)"
Write-Host "  data/logs : $DataDir   (kept across upgrades)"
Write-Host ''
Write-Host '  uninstall : powershell -ExecutionPolicy Bypass -File scripts\uninstall.ps1'
Write-Host ''
exit 0
