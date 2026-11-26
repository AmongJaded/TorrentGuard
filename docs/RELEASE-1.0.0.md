# TorrentGuard 1.0.0 — artifacts

Built 2026-11-26 on SteamOS/Linux. Source commit is the packaging commit.

| Artifact | Size | SHA-256 |
|---|---:|---|
| `TorrentGuard-1.0.0-steamos.run` | 170 MB | `405c88cb278ab6e753c81ad8d23e6ca2844db3dd0ce79318ee796f9b9f51c23b` |
| `TorrentGuard-1.0.0-steamos.tar.gz` | 170 MB | `9634ea9711cf11bfa0834c52bac9c6af2abc2cf546a3011647185713f309ef85` |
| `TorrentGuard-1.0.0-windows-source.zip` | 5.0 MB | `97da4610cb23bf685178d856a5ff86a9d97c4326d535d3e546ccf86b687e6e75` |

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
