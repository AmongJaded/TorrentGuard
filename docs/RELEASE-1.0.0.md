# TorrentGuard 1.0.0 — artifacts

Built 2026-11-26 on SteamOS/Linux. Source commit is the packaging commit.

| Artifact | Size | SHA-256 |
|---|---:|---|
| `TorrentGuard-1.0.0-steamos.run` | 166 MB | `c4c1776c62570869cb938f35e19a48435b6d414562d09aa039b0f6fc6708ca9a` |
| `TorrentGuard-1.0.0-steamos.tar.gz` | 166 MB | `63b4150385e1487aa63b46c199de9663977cdf1cffb578033d00901506d193a1` |
| `TorrentGuard-1.0.0-windows-source.zip` | 12 MB | `c26798ac096902e07954730a8688d858e642e30d1c08f65ec9d7e3d0e1150a8f` |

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
