# TorrentGuard 1.0.0 — artifacts

Built 2026-11-26 on SteamOS/Linux. Source commit is the packaging commit.

| Artifact | Size | SHA-256 |
|---|---:|---|
| `TorrentGuard-1.0.0-steamos.run` | 166 MB | `f8c522f6f90b7a9f0e95f9bc362ef23fc16c80f9039bdb12b405c23962357a86` |
| `TorrentGuard-1.0.0-steamos.tar.gz` | 166 MB | `2f9a0ba75a620ad3cf695eb3708a640c023923c088dc15bc1c22831170258e6b` |
| `TorrentGuard-1.0.0-windows-source.zip` | 1.2 MB | `c5be551690f6054cb1079d26f6942c0d16b36eaead206b21ab245f80b6d7059a` |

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
