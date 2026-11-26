# TorrentGuard 1.0.0 — artifacts

Built 2026-11-26 on SteamOS/Linux. Source commit is the packaging commit.

| Artifact | Size | SHA-256 |
|---|---:|---|
| `TorrentGuard-1.0.0-steamos.run` | 166 MB | `8c83fab903f2b0f96c802cc9fa8f158d1a0a8642bd4bd854dc0f8d1503345953` |
| `TorrentGuard-1.0.0-steamos.tar.gz` | 166 MB | `d41edb4710af10c9757ad562c41fa793daa3b0fe0826d44bd13da70b7612eacc` |
| `TorrentGuard-1.0.0-windows-source.zip` | 1.2 MB | `66f3792ea24358cdce1c80af9828ffeeac792218a071d22826a5c634bba26803` |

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
