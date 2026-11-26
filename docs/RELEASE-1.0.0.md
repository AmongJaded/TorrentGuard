# TorrentGuard 1.0.0 — artifacts

Built 2026-11-26 on SteamOS/Linux. Source commit is the packaging commit.

| Artifact | Size | SHA-256 |
|---|---:|---|
| `TorrentGuard-1.0.0-steamos.run` | 166 MB | `6f40d91bf415e4583c2b56fa09de4b6f61590e6a7a0724b5e9291885d7663d3e` |
| `TorrentGuard-1.0.0-steamos.tar.gz` | 166 MB | `283c6457fb60a148257a12aec18c8ec3ccf4f416b41389f509c25f4627c3ee41` |
| `TorrentGuard-1.0.0-windows-source.zip` | 12 MB | `bd5504beceb817349e6ccc292f7e8b1e5f9b72e29d4fc62ace928c9c8581f979` |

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
