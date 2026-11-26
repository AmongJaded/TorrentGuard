# TorrentGuard 1.0.0 — artifacts

Built 2026-11-26 on SteamOS/Linux. Source commit is the packaging commit.

| Artifact | Size | SHA-256 |
|---|---:|---|
| `TorrentGuard-1.0.0-steamos.run` | 166 MB | `52f119b659c0c88f8cf781ae0a6869994237e8ce4a05ea86377066fa85c3cd8f` |
| `TorrentGuard-1.0.0-steamos.tar.gz` | 166 MB | `6c069537ad69e0ff18bf679a8b018f7a516fedb3e464efb1fc9ccd5f3cbbc12f` |
| `TorrentGuard-1.0.0-windows-source.zip` | 1.2 MB | `0f6b08a2f8ea561ea82aaeb43d2f485bee4dfcffbaaa407596d802d0e9795a1e` |

The files are in `dist/` (not committed). Rebuild with `tools/make_release.sh`.

## Verified

* SteamOS `.run` in a temporary `HOME`: install rc 0; CLI version 1.0.0;
  doctor used the **installed** ClamAV and passed the EICAR self-test;
  installed `torrentguard-gui --selftest` → 57 widgets; desktop file mode 755;
  uninstall rc 0 removed launchers.
* Tarball integrity (`tar -tzf` OK).
* Windows zip integrity (`unzip -t` OK) and contains the app, icon.ico,
  `install.ps1`, Inno Setup definition and PyInstaller build script.

## Not verified

The Windows package is a **source installer/build kit**, not a `.exe`. No
Windows host was available. The code still has POSIX-only layers (signals/
process groups, `/proc` networking, bubblewrap, notify-send, Linux ClamAV).
Do not advertise Windows as supported until it is ported and tested there.
