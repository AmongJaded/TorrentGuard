# TorrentGuard 1.0.0 — artifacts

Built 2026-11-26 on SteamOS/Linux. Source commit is the packaging commit.

| Artifact | Size | SHA-256 |
|---|---:|---|
| `TorrentGuard-1.0.0-steamos.run` | 166 MB | `cb8382f23bc143fa1d17cab59b55992daf356a45e8ddd61eb57f450be1541a6f` |
| `TorrentGuard-1.0.0-steamos.tar.gz` | 166 MB | `995804024f91bba6016f76cf2cccc5cbe9bca5177c66cc5dd00151cb1ae9aa1f` |
| `TorrentGuard-1.0.0-windows-source.zip` | 12 MB | `af23a22f0a02f0f62b113b3dae9d830aa49a6b165afea30ee65e36f4ebfe8410` |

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
