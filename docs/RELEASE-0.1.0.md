# TorrentGuard 0.1.0 — artifacts

Built 2026-11-28 on SteamOS/Linux; Windows assets refreshed 2026-12-01. Released as tag **v0.1**.

| Artifact | Size | SHA-256 |
|---|---:|---|
| `TorrentGuard-0.1.0-steamos.run` | 166 MB | `5f36d416652475ea5ef6210092b8506ac7cfd32751de1773f30f579d9a63ee01` |
| `TorrentGuard-0.1.0-steamos.tar.gz` | 166 MB | `56ffd9813b2c3275e654926d69c5d11ac6b57bb9a38bc920b2a9d964a0c61bc1` |
| `TorrentGuard-0.1.0-x86_64.AppImage` | 220 MB | `dec742b06d50ecb2f00c45f53a856de46b29d4d8f9eb8ba11d41fac28579fc4d` |
| `TorrentGuard-0.1.0-x86_64.flatpak` | 198 MB | `cc777cd2d10cff8c61c8055e15a417a56cd5fe0620d261d4568b90b904052cdb` |
| `TorrentGuard-0.1.0-windows-portable.zip` | 147 MB | `6cb3ba485c1d251ae80e8cc98b1bb3680c683ab1dc08db85c1f9b6a32743053e` |
| `TorrentGuard-0.1.0-windows-setup.exe` | 134 MB | `59e963b2fc13319e6206e176d9fdf6541d8d3931987147769d53d99263a6b30c` |
| `TorrentGuard-0.1.0-windows-source.zip` | 19 MB | `1ff837f738a41a17bf680b4275abb962adbdd6f0a8d3428476f7b206d56211d9` |

Rebuild everything with `tools/make_all_builds.sh`.

## Verified

* **SteamOS `.run`** in a temporary `HOME`: install rc 0; CLI version
  0.1.0; doctor used the installed ClamAV and passed the EICAR self-test;
  installed GUI self-test **94 widgets**. Tarball integrity checked.
* **AppImage**: CLI version; `doctor` found the bundled ClamAV and detected
  EICAR; GUI self-test **94 widgets**; a detached download completed and its
  child re-entered the AppImage through `TORRENTGUARD_SELF`.
* **Flatpak**: installs from the bundle; CLI version; GUI self-test
  **94 widgets**; `doctor` found the sandboxed ClamAV and detected EICAR; a
  detached download started and downloaded successfully.
* **Windows portable**: extracted and run under Wine with its bundled
  Python/Tk; GUI self-test **94 widgets**; CLI version; a detached download
  wrote the complete ISO. It is tested under Wine, **not native Windows**.

## Windows limitations

The portable Windows build runs the GUI, download engine, torrent parsing,
type/structure scanning, bundled ClamAV content scanning (with freshclam),
VPN interface detection/binding, sharing and detached jobs. The
bubblewrap/upload-user filesystem boundary is Linux-only; Windows tasks run
as the current user in separate processes. This is what was tested under
Wine, not native Windows.

## License

GPL-3.0-only. See [LICENSE](../LICENSE).
