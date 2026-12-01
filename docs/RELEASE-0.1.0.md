# TorrentGuard 0.1.0 — artifacts

Built 2026-11-28 on SteamOS/Linux; Windows assets refreshed 2026-12-01. Released as tag **v0.1**.

| Artifact | Size | SHA-256 |
|---|---:|---|
| `TorrentGuard-0.1.0-steamos.run` | 166 MB | `5f36d416652475ea5ef6210092b8506ac7cfd32751de1773f30f579d9a63ee01` |
| `TorrentGuard-0.1.0-steamos.tar.gz` | 166 MB | `56ffd9813b2c3275e654926d69c5d11ac6b57bb9a38bc920b2a9d964a0c61bc1` |
| `TorrentGuard-0.1.0-x86_64.AppImage` | 220 MB | `dec742b06d50ecb2f00c45f53a856de46b29d4d8f9eb8ba11d41fac28579fc4d` |
| `TorrentGuard-0.1.0-x86_64.flatpak` | 198 MB | `cc777cd2d10cff8c61c8055e15a417a56cd5fe0620d261d4568b90b904052cdb` |
| `TorrentGuard-0.1.0-windows-portable.zip` | 168 MB | `00b941cc4b660994e0308a7c1cbea52ee4e2e5371665aebacee376fa90c61785` |
| `TorrentGuard-0.1.0-windows-setup.exe` | 147 MB | `389e3e7e2734656fe2ecb196b578e56f68010dac17c629590a33c89cce045537` |
| `TorrentGuard-0.1.0-windows-source.zip` | 19 MB | `dca3462f434c742838be4a09f9944b0fc9f0dd2bd0ee1f2fce61f7c311fa4864` |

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
VPN interface detection/binding, sharing and detached jobs. Isolated
sharing/downloads use a native Windows AppContainer plus ACLs, with network
capabilities and no home-directory access. Native CI also verified a normal
download and the installer. AppContainer loopback isolation blocks a
same-host peer; remote sandboxed downloads are supported. Tested under Wine
and in a native Windows GitHub Actions runner.

## License

GPL-3.0-only. See [LICENSE](../LICENSE).
