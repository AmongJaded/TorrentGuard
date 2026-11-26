@echo off
setlocal
where python >nul 2>nul
if errorlevel 1 (
  echo Python 3.11+ is required. Install it from python.org and tick "Add Python to PATH".
  pause
  exit /b 1
)
python "%~dp0app\TorrentGuard.py" %*
