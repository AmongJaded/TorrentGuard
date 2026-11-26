<#
TorrentGuard Windows per-user installer.
No admin rights; installs to %LOCALAPPDATA%\TorrentGuard.

  powershell -ExecutionPolicy Bypass -File install.ps1
  powershell -ExecutionPolicy Bypass -File install.ps1 -Uninstall

This is a SOURCE installer: it requires Python 3.11+ with tkinter on PATH.
For a standalone .exe, run packaging/windows/build.ps1 on a Windows host.
#>
param([switch]$Uninstall)
$ErrorActionPreference = "Stop"
$AppName = "TorrentGuard"
$Dest = Join-Path $env:LOCALAPPDATA $AppName
$StartMenu = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\$AppName"
$DesktopShortcut = Join-Path ([Environment]::GetFolderPath("Desktop")) "$AppName.lnk"

function Remove-Shortcuts {
    foreach ($path in @($StartMenu, $DesktopShortcut)) {
        if (Test-Path -LiteralPath $path) {
            Remove-Item -LiteralPath $path -Recurse -Force
        }
    }
}

if ($Uninstall) {
    Remove-Shortcuts
    if (Test-Path -LiteralPath $Dest) {
        Remove-Item -LiteralPath $Dest -Recurse -Force
    }
    Write-Host "TorrentGuard removed. Downloads and settings were left untouched."
    exit 0
}

$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) {
    throw "Python 3.11+ is required. Install it from python.org and tick 'Add Python to PATH'."
}
& python -c "import sys, tkinter; assert sys.version_info >= (3, 11)" 2>$null
if ($LASTEXITCODE -ne 0) {
    throw "Python 3.11+ with tkinter is required."
}
$pythonw = Get-Command pythonw -ErrorAction SilentlyContinue
if (-not $pythonw) { $pythonw = $python }

$Source = Join-Path $PSScriptRoot "app"
if (-not (Test-Path -LiteralPath (Join-Path $Source "TorrentGuard.py"))) {
    throw "app\TorrentGuard.py is missing; extract the whole zip first."
}

if (Test-Path -LiteralPath $Dest) {
    Remove-Item -LiteralPath $Dest -Recurse -Force
}
New-Item -ItemType Directory -Path $Dest | Out-Null
Copy-Item -Path (Join-Path $Source "*") -Destination $Dest -Recurse -Force
Copy-Item -LiteralPath $PSCommandPath -Destination (Join-Path $Dest "install.ps1") -Force
New-Item -ItemType Directory -Path $StartMenu -Force | Out-Null

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut((Join-Path $StartMenu "$AppName.lnk"))
$shortcut.TargetPath = $pythonw.Source
$shortcut.Arguments = "`"$(Join-Path $Dest 'TorrentGuard.py')`""
$shortcut.WorkingDirectory = $Dest
$shortcut.IconLocation = Join-Path $Dest "assets\icon.ico"
$shortcut.Description = "Download-only torrent client with a malware firewall"
$shortcut.Save()

$uninstall = $shell.CreateShortcut((Join-Path $StartMenu "Uninstall $AppName.lnk"))
$uninstall.TargetPath = "powershell.exe"
$uninstall.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$(Join-Path $Dest 'install.ps1')`" -Uninstall"
$uninstall.WorkingDirectory = $Dest
$uninstall.Save()

$desktop = $shell.CreateShortcut($DesktopShortcut)
$desktop.TargetPath = $pythonw.Source
$desktop.Arguments = "`"$(Join-Path $Dest 'TorrentGuard.py')`""
$desktop.WorkingDirectory = $Dest
$desktop.IconLocation = Join-Path $Dest "assets\icon.ico"
$desktop.Description = "TorrentGuard"
$desktop.Save()

Write-Host "Installed to $Dest"
Write-Host "Start it from the Start Menu or the desktop shortcut."
Write-Host "Uninstall with: powershell -File `"$(Join-Path $Dest 'install.ps1')`" -Uninstall"
