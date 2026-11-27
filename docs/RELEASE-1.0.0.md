# TorrentGuard 1.0.0 — artifacts

Built 2026-11-26 on SteamOS/Linux. Source commit is the packaging commit.

| Artifact | Size | SHA-256 |
|---|---:|---|
| `TorrentGuard-1.0.0-steamos.run` | 166 MB | `962bbffed13639ddbdd76a2ed0b833ed7fdeb554ab93d7d585d4c5da847dd519` |
| `TorrentGuard-1.0.0-steamos.tar.gz` | 166 MB | `72a313f0c19ad6770a1402df198ec5808102f5d42866b98de43fe549bf5f5f4f` |
| `TorrentGuard-1.0.0-windows-source.zip` | 12 MB | `0b4037400e7eb193f4f37063332905af9ad0ef652395185cff2c6c3227e9b157` |

The files are in `dist/` (not committed). Rebuild with `tools/make_release.sh`.

## Verified

* SteamOS `.run` in a temporary `HOME`: install rc 0; CLI version 1.0.0;
  doctor used the **installed** ClamAV and passed the EICAR self-test;
  installed `torrentguard-gui --selftest` → 86 widgets; desktop file mode 755;
  uninstall rc 0 removed launchers.
* Tarball integrity (`tar -tzf` OK).
* Windows zip integrity (`unzip -t` OK) and contains the app, icon.ico,
  `install.ps1`, Inno Setup definition and PyInstaller build script.

## Not verified

The Windows package is a **source installer/build kit**, not a `.exe`. No
Windows host was available. The code still has POSIX-only layers (signals/
process groups, `/proc` networking, bubblewrap, notify-send, Linux ClamAV).
Do not advertise Windows as supported until it is ported and tested there.
