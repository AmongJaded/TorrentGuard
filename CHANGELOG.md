# Changelog

## Unreleased

- Clicking the VPN health item opens a focused VPN configuration window with
  interface detection, fail-closed binding, a KDE Network Settings shortcut and
  NordVPN-on-SteamOS manual OpenVPN instructions.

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
