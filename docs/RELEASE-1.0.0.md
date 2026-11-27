# TorrentGuard 1.0.0 — artifacts

Built 2026-11-26 on SteamOS/Linux. Source commit is the packaging commit.

| Artifact | Size | SHA-256 |
|---|---:|---|
| `TorrentGuard-1.0.0-steamos.run` | 166 MB | `7b1d3909517a138d3c5b19b2467b40c2675517d0f6f3338e251f1eb429ae3714` |
| `TorrentGuard-1.0.0-steamos.tar.gz` | 166 MB | `f320700e5bb17d766648429a2667fdd9c3898301dde5ac17bdc67ef2f397baad` |
| `TorrentGuard-1.0.0-windows-source.zip` | 12 MB | `cba6b109a0abdc9cc14b0546abe69d9eee05f1a2f82fa66eebf16f70e0a14d3a` |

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
