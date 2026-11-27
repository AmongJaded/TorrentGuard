# Changelog

## 0.1.0 — 2026-11-28

- Added AppImage, Flatpak and portable Windows build recipes and artifacts.
  AppImage and Flatpak bundle their own Python/Tk and ClamAV runtime libraries;
  the Windows portable kit bundles Python/Tk and falls back to type scanning
  because ClamAV/VPN/sandbox features are Linux-only.

- Window sizing pass: the main window scrolls at compact heights, health badges wrap, and the VPN, Settings/Appearance, file picker, Peers and Quarantine dialogs have minimum sizes that keep their controls and footers visible.

- Clicking the VPN health item opens a focused VPN configuration window with
  interface detection, fail-closed binding, a KDE Network Settings shortcut and
  NordVPN-on-SteamOS manual OpenVPN instructions. Tailscale/mesh interfaces are
  shown separately and remain independent: torrent traffic binds to the exit
  VPN, while Tailscale keeps its own routes for device access. The VPN window
  now sizes itself to the screen, scrolls its body when height is short, and
  keeps Save/Close/Open-network buttons fixed and visible.

- ClamAV definitions now update automatically with `freshclam` on app start and
  every six hours in a background thread. The newest definition date appears in
  the health strip; definitions older than three days are marked amber, and
  missing/failed updates are marked red.
- Clean and advisory ClamAV results are treated as **caution**, not safe, until
  at least one definition update has succeeded. Update failures are logged and
  never interrupt the app.
- CLI `download` and `scan` now run `freshclam` synchronously before scanning
  when definitions are stale (or have never updated), so command-line scans use
  the same freshness policy as the GUI, with a 90-second update cap; on timeout
  the scan continues with the existing definitions.
