# TorrentGuard on Windows

Two Windows artifacts are produced:

- `TorrentGuard-0.1.0-windows-portable.zip` — **tested under Wine**, bundles
  Python 3.14 + Tk and the application. Extract it and run
  `run-torrentguard.cmd`.
- `TorrentGuard-0.1.0-windows-source.zip` — source installer/build kit for a
  Windows host. `packaging/windows/build.ps1` creates an optional PyInstaller
  `.exe` and Inno Setup installer.

## Portable use

Extract the zip, then double-click `run-torrentguard.cmd`. Downloads and
settings go under `%USERPROFILE%`.

## Platform limits

The download engine, torrent parsing, GUI and type/structure scanning are
ported. These remain Linux-only and are disabled on Windows:

- ClamAV content scanning (no Windows ClamAV binary is bundled)
- VPN interface binding
- bubblewrap sandbox / non-root upload user
- Linux listening-socket audit and sharing

Do not treat the Windows build as feature-identical to the SteamOS build.
