<#
Build a standalone TorrentGuard Windows app with PyInstaller, then an Inno
Setup installer. Run on Windows 10/11 with Python 3.11+ and Inno Setup 6.
The Linux host can also cross-build a tested portable .exe with
tools/make_windows_exe.sh (Wine + PyInstaller). This script is the native
Windows build recipe.

  powershell -ExecutionPolicy Bypass -File packaging\windows\build.ps1
#>
$ErrorActionPreference = "Stop"
$Root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
Set-Location $Root

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    throw "Python 3.11+ is required on the build machine."
}
python -c "import sys; assert sys.version_info >= (3, 11)"
python -m venv .build-venv
$py = Join-Path $Root ".build-venv\Scripts\python.exe"
& $py -m pip install --upgrade pip pyinstaller
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

$dataArgs = @("--add-data", "assets;assets")
$winClam = Join-Path $Root "vendor\clamav-win"
if (-not (Test-Path (Join-Path $winClam "clamscan.exe"))) {
    $fetch = Join-Path $PSScriptRoot "fetch-clamav.ps1"
    if (Test-Path $fetch) { & $fetch }
}
if (Test-Path $winClam) {
    $dataArgs += @("--add-data", "vendor\clamav-win;vendor\clamav-win")
}
& $py -m PyInstaller --noconfirm --clean --windowed --name TorrentGuard `
  --distpath dist-gui --workpath build-gui `
  @dataArgs TorrentGuard.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

# Console entry point for `tgcli ...` commands (the GUI exe is windowed).
& $py -m PyInstaller --noconfirm --clean --console --name tgcli `
  --distpath dist-cli --workpath build-cli `
  @dataArgs TorrentGuardCLI.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller console build failed" }
Copy-Item "dist-cli\tgcli\tgcli.exe" "dist-gui\TorrentGuard\tgcli.exe"
if (Test-Path "dist\TorrentGuard") { Remove-Item "dist\TorrentGuard" -Recurse -Force }
Copy-Item "dist-gui\TorrentGuard" "dist\TorrentGuard" -Recurse
Copy-Item "packaging\windows\run-torrentguard.cmd" "dist\TorrentGuard\run-torrentguard.cmd" -Force
Copy-Item "packaging\windows\README-WINDOWS.md" "dist\TorrentGuard\README-WINDOWS.txt" -Force
Copy-Item "LICENSE" "dist\TorrentGuard\LICENSE" -Force
Compress-Archive -Path "dist\TorrentGuard" -DestinationPath "dist\TorrentGuard-0.1.0-windows-portable.zip" -Force

$iscc = Get-Command ISCC.exe -ErrorAction SilentlyContinue
if (-not $iscc) {
    $candidates = @(
      "$env:LOCALAPPDATA\Programs\Inno Setup 7\ISCC.exe",
      "C:\Program Files\Inno Setup 7\ISCC.exe",
      "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
      "C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
    )
    foreach ($candidate in $candidates) {
        if (Test-Path $candidate) { $iscc = Get-Item $candidate; break }
    }
}
if (-not $iscc) {
    Write-Host "PyInstaller build is in dist\TorrentGuard."
    Write-Host "Install Inno Setup 6, then run: ISCC.exe packaging\windows\TorrentGuard.iss"
    exit 0
}
& $iscc.Source "packaging\windows\TorrentGuard.iss"
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }
Write-Host "Built dist\TorrentGuard-0.1.0-windows-setup.exe"
