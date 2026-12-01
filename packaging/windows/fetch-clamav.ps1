<#
Download the official Windows ClamAV runtime for a source build.
Run from packaging\windows or let build.ps1 call it.  The initial database may
be absent; TorrentGuard's freshclam updater fetches it on the first scan.
#>
param(
    [string]$Version = "1.5.5"
)
$ErrorActionPreference = "Stop"
$Root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
$Cache = Join-Path $Root "vendor\clamav-win"
$Zip = Join-Path $Root "packaging\windows\clamav-$Version.win.x64.zip"
if (Test-Path (Join-Path $Cache "clamscan.exe")) { exit 0 }
$Url = "https://github.com/Cisco-Talos/clamav/releases/download/clamav-$Version/clamav-$Version.win.x64.zip"
if (-not (Test-Path $Zip)) {
    Write-Host "Downloading ClamAV $Version for Windows..."
    Invoke-WebRequest -Uri $Url -OutFile "$Zip.part"
    Move-Item "$Zip.part" $Zip
}
$Tmp = Join-Path ([System.IO.Path]::GetTempPath()) ("tg-clamav-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $Tmp | Out-Null
try {
    Expand-Archive -Path $Zip -DestinationPath $Tmp -Force
    $Src = Join-Path $Tmp "clamav-$Version.win.x64"
    New-Item -ItemType Directory -Path $Cache -Force | Out-Null
    Copy-Item (Join-Path $Src "clamscan.exe") $Cache -Force
    Copy-Item (Join-Path $Src "freshclam.exe") $Cache -Force
    Copy-Item (Join-Path $Src "*.dll") $Cache -Force
    Copy-Item (Join-Path $Src "certs") $Cache -Recurse -Force
    if (Test-Path (Join-Path $Src "COPYING.txt")) { Copy-Item (Join-Path $Src "COPYING.txt") $Cache -Force }
    if (Test-Path (Join-Path $Src "COPYING")) { Copy-Item (Join-Path $Src "COPYING") $Cache -Recurse -Force }
} finally {
    Remove-Item $Tmp -Recurse -Force -ErrorAction SilentlyContinue
}
Write-Host "ClamAV Windows runtime installed under vendor\clamav-win"
