# TorrentGuard 1.0.0 — artifacts

Built 2026-11-26 on SteamOS/Linux. Source commit is the packaging commit.

| Artifact | Size | SHA-256 |
|---|---:|---|
| `TorrentGuard-1.0.0-steamos.run` | 166 MB | `377e2b7045c4a34f7c308ca90c5f0263268c59eb57e453dcf6dd064b21afe5df` |
| `TorrentGuard-1.0.0-steamos.tar.gz` | 166 MB | `8dd519e782c4062da3c33e49412e97ede07453bdec203aeb4ab7eb349c31d2ea` |
| `TorrentGuard-1.0.0-windows-source.zip` | 1.2 MB | `2158164a051ee1e18c787291a679eb12a58f733b49a7aef9c683050d89879d63` |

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
