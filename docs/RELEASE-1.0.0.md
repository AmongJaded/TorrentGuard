# TorrentGuard 1.0.0 — artifacts

Built 2026-11-28 on SteamOS/Linux.

| Artifact | Size | SHA-256 |
|---|---:|---|
| `TorrentGuard-1.0.0-steamos.run` | 166 MB | `6201ab91ef0705e7ee777b7c9df4b50d4e00a2a297b5e8de1e6484207aaf22a1` |
| `TorrentGuard-1.0.0-steamos.tar.gz` | 166 MB | `7a17fa218e8d37a6a452347289f376ebc09f81370788e13e6bf11070e36e2278` |
| `TorrentGuard-1.0.0-x86_64.AppImage` | 220 MB | `501cf829e90557734da9d87374d7e4d3ebc7760ecaa26de7d6f357d598a5bad0` |
| `TorrentGuard-1.0.0-x86_64.flatpak` | 197 MB | `b0ea2996741a35698a71e1718ab07f8aa8f9667b09e42e5dc11a4638d6439baf` |
| `TorrentGuard-1.0.0-windows-portable.zip` | 29 MB | `880ca62d5e277327ae23b22181833397c0293c256169abebcdd47f5a1fa6062b` |
| `TorrentGuard-1.0.0-windows-source.zip` | 29 MB | `77b2b7b4165136f676339ef403dc2803ac8235bf71f930f3a39b4757798773e3` |

The files are in `dist/` (not committed). Rebuild everything with
`tools/make_all_builds.sh`.

## Verified

* **SteamOS `.run`** in a temporary `HOME`: install rc 0; CLI version 1.0.0;
  doctor used the installed ClamAV and passed the EICAR self-test; installed
  GUI self-test **94 widgets**. Tarball integrity checked with `tar -tzf`.
* **AppImage**: CLI version; `doctor` found the bundled ClamAV and detected
  EICAR; GUI self-test **94 widgets**; a detached download completed and its
  child argv re-entered the AppImage via `TORRENTGUARD_SELF`.
* **Flatpak**: installs from the `.flatpak` bundle; CLI version; GUI self-test
  **94 widgets**; `doctor` found the sandboxed ClamAV and detected EICAR; a
  detached download started and downloaded successfully. ClamAV's distro
  shared-library closure is bundled inside the sandbox.
* **Windows portable**: extracted and run under Wine with its bundled
  Python/Tk; GUI self-test **94 widgets**; CLI version; a detached download
  wrote the complete ISO. It is tested under Wine, **not on native Windows**.

## Windows limitations

The portable Windows build runs the GUI, download engine, torrent parsing and
type/structure scanning. ClamAV content scanning (no Windows engine bundled),
VPN interface binding, bubblewrap/upload-user isolation and Linux socket audit
are disabled. It is not feature-identical to the SteamOS build.
