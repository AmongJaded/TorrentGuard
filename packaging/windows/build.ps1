<#
Build a standalone TorrentGuard Windows app with PyInstaller, then an Inno
Setup installer. Run on Windows 10/11 with Python 3.11+ and Inno Setup 6.
The Linux host cannot produce or verify a Windows .exe; this script is the
reproducible recipe for a Windows build machine.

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

& $py -m PyInstaller --noconfirm --clean --windowed --name TorrentGuard `
  --add-data "assets;assets" `
  TorrentGuard.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

$iscc = Get-Command ISCC.exe -ErrorAction SilentlyContinue
if (-not $iscc) {
    $candidates = @(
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
