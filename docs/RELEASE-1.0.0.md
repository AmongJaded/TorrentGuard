# TorrentGuard 1.0.0 — artifacts

Built 2026-11-26 on SteamOS/Linux. Source commit is the packaging commit.

| Artifact | Size | SHA-256 |
|---|---:|---|
| `TorrentGuard-1.0.0-steamos.run` | 166 MB | `2deeb9809748c7589452177dc0d74d09c4e9f38c21f113a7cb3159a630f4080f` |
| `TorrentGuard-1.0.0-steamos.tar.gz` | 166 MB | `fa4eefed9a84fa12b0bb874eb5b2634b7ed07fc78e54c12a7f6255071e1fc963` |
| `TorrentGuard-1.0.0-windows-source.zip` | 1.2 MB | `978910dd0223f87fb904ec363efce3e25aa4c3902e25b9b2f89fcb42afe85f2a` |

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
