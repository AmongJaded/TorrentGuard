# TorrentGuard on Windows

The Windows artifacts are `TorrentGuard-0.1.0-windows-portable.zip` and
`TorrentGuard-0.1.0-windows-setup.exe`, tested under Wine. The zip contains:

- `TorrentGuard.exe` — windowed PyInstaller application, no Python install
  needed. Double-click it.
- `tgcli.exe` — console build for the same CLI commands.
- `_internal/vendor/clamav-win` — official Windows ClamAV engine and initial
  database; `freshclam` updates definitions automatically.

The source/build kit (`TorrentGuard-0.1.0-windows-source.zip`) runs
`packaging/windows/build.ps1` on Windows with Python 3.11+, PyInstaller and
Inno Setup 6 or 7.

## Windows features

Working: GUI, torrent parsing, download engine, safe mode, resume, detached
jobs, type/structure scanning, full ClamAV content scanning, ClamAV update,
VPN interface detection/binding, sharing and native pause/resume.

Not equivalent to the Linux security boundary: there is no bubblewrap or
AppContainer filesystem sandbox and no separate upload Unix user. Sharing and
downloads run as your Windows user in separate processes. The Linux
listening-socket proof is replaced by the Windows TCP owner table.
