# Changelog

## Unreleased

- ClamAV definitions now update automatically with `freshclam` on app start and
  every six hours in a background thread. The newest definition date appears in
  the health strip; definitions older than three days are marked amber, and
  missing/failed updates are marked red.
- Clean and advisory ClamAV results are treated as **caution**, not safe, until
  at least one definition update has succeeded. Update failures are logged and
  never interrupt the app.
