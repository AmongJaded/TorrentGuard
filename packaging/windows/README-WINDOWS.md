# TorrentGuard on Windows — status

This is a **source installer / build kit**, not a verified Windows `.exe`.
It was produced on SteamOS; no Windows host was available to execute it.

## Run the source installer

1. Install Python 3.11 or newer from python.org, with **tkinter** and
   "Add Python to PATH".
2. Extract the zip and run:

   ```powershell
   powershell -ExecutionPolicy Bypass -File install.ps1
   ```

3. Start TorrentGuard from the Start Menu or the desktop shortcut.
   Uninstall from the Start Menu entry or:

   ```powershell
   powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\TorrentGuard\install.ps1" -Uninstall
   ```

## Build a standalone installer on Windows

On a Windows 10/11 build machine:

```powershell
powershell -ExecutionPolicy Bypass -File packaging\windows\build.ps1
```

This creates `dist\TorrentGuard\TorrentGuard.exe` with PyInstaller and, if
Inno Setup 6 is installed, `dist\TorrentGuard-1.0.0-windows-setup.exe`.
`TorrentGuard.iss` is the installer definition.

## Important limitation

The current code is developed and tested on Linux/SteamOS. Some features are
POSIX-specific and have not been ported or verified on Windows:

- detached jobs use POSIX process groups/signals (`pause`/`resume`/`stop`)
- network/VPN detection reads Linux interfaces and `/proc`
- sandboxing uses bubblewrap, and optional seeding uses a separate Unix user
- desktop notifications use `notify-send`
- ClamAV discovery uses the vendored Linux engine (install ClamAV for Windows
  separately or expect type-rule scanning only)

The download engine, torrent parsing, GUI shell and scanning logic are Python
stdlib/Tk and are expected to be portable, but **do not treat this as a
supported Windows release** until it is tested on Windows and those layers are
ported. The SteamOS/Linux artifact is the verified one.
