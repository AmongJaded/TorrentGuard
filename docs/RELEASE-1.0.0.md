# TorrentGuard 1.0.0 — artifacts

Built 2026-11-26 on SteamOS/Linux. Source commit is the packaging commit.

| Artifact | Size | SHA-256 |
|---|---:|---|
| `TorrentGuard-1.0.0-steamos.run` | 166 MB | `4d1798a668bb84aded7ff472b9ad6d24176901d9910476d5cb3d83f9e4e197b5` |
| `TorrentGuard-1.0.0-steamos.tar.gz` | 166 MB | `db8f4b4d447e21be2c6d4c857f2bebb0e1ee01c63afd343ec2b13ea810302ce1` |
| `TorrentGuard-1.0.0-windows-source.zip` | 12 MB | `ba327affcc40ec5ddc6ef293f38e9b1a040fe172ee253cd5b7135ffc951e1025` |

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
