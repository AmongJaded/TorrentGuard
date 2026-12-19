# TorrentGuard

A torrent client that **only downloads** by default, never uploads a single byte
unless you explicitly share one specific torrent, opens
**no network port**, verifies every block cryptographically, and inspects what
it downloaded before you can run anything.

It is written from scratch in plain Python. The application uses only the
standard library; the optional bundled ClamAV engine is a separate
GPL-2.0-licensed component, not a hidden application dependency. There is no
libtorrent and no third-party Python package to trust: the application code is
**14,278 lines of Python** you can read.

> **Windows note:** the Windows build includes the GUI, download engine,
> type/structure checks, bundled ClamAV content scanning with freshclam,
> VPN interface detection/binding, sharing and detached jobs. Windows uses an
> **AppContainer** filesystem sandbox for isolated shares/downloads (the Linux
> build uses bubblewrap); there is no separate Unix upload user. AppContainer
> blocks loopback, so sandboxed downloads from a peer on the same machine need
> the sandbox switch off; remote peers work. Tested under Wine and in a native
> Windows GitHub Actions runner.

**Download:** [TorrentGuard v0.1](https://github.com/AmongJaded/TorrentGuard/releases/tag/v0.1) — SteamOS/Steam Deck: `.run`; other Linux: AppImage or Flatpak; Windows: portable `.zip`.

```
  ┌──────────────────────────────────────────────────────────────┐
  │  .torrent ──► preflight ──► download ──► verify ──► scan     │
  │              (risk map)    (no upload)  (SHA-1)   (firewall) │
  └──────────────────────────────────────────────────────────────┘
```

---

![TorrentGuard main window](docs/screenshots/main-jobs.png)

## What it actually protects you from

| Attack / risk | What TorrentGuard does |
|---|---|
| **Malware launched from a torrent** (`.exe`, `.scr`, `.js`, `.msi`, `.apk`, `.lnk`, macro docs) | **Safe mode**: executable/script files are *not downloaded at all*. They are excluded at the piece-selection layer, so their bytes never touch your disk. |
| **A file that lies about its type** (`holiday.jpg` is really a Windows `.exe`) | Magic-number inspection after download; a name/content mismatch is a hard DANGER, and the file is quarantined at mode `0000`. |
| **Archives hiding payloads** (zip/rar/7z/Office with `setup.exe`, `vbaProject.bin`, zip bombs) | ZIP-compatible archives are read (not extracted) and their entry names checked for executables, macros, setuid bits, traversal paths, and absurd compression ratios. |
| **Path traversal** (`../../.ssh/authorized_keys`) | Every path component is validated: no `..`, no absolute paths, no control characters, no Windows device names, and the final path must stay inside the download folder. |
| **Right-to-left override tricks** (`photo\u202Egnp.exe` shown as `photo.exe.png`) | Bidi/zero-width characters are stripped and flagged before the file is created. |
| **Hacking you through the client** | The process never calls `listen()`. There is no port, no daemon, no remote parser. `torrentguard audit` proves it from `/proc`. |
| **Poisoned or corrupt peers** | Every piece is SHA-1 checked against the torrent before it is written. A peer that sends bad data gets two strikes and is disconnected; the bytes are discarded. |
| **Unsolicited/malformed protocol data** | Message lengths are capped, every index/offset is range-checked, and a block you did not request disconnects the peer. |
| **LAN probing by a malicious tracker** | Peers with private/loopback/multicast addresses are dropped before any connection is attempted. |
| **Information leaking through the app itself** | No environment proxies, no redirects, no DHT broadcasting, no persistent client fingerprint (peer id rotates every session). |
| **IP leak when you use a VPN** | Optional VPN binding: outbound sockets are bound to the VPN interface's address and the session **fails closed** if the interface disappears. Mesh VPNs (Tailscale/ZeroTier) are deliberately not accepted as leak protection, because they do not hide your IP. |
| **Accidental execution later** | Every downloaded file is created `0600`; execute bits are stripped after the scan; quarantined files are `0000`. |
| **Known malware** | Full ClamAV content scan of every regular file, in parallel with a quarter of the cores; files over ClamAV’s 2 GiB limit are scanned in 1.5 GiB overlapping chunks, so no file is skipped by size. EICAR self-test each run; keygen/PUA signatures are advisories, not malware. |
| **Symlinks planted by a torrent** | Writes use `O_NOFOLLOW`; symlinks in the download are removed and reported. |

## Known limitations

* No tray icon: this desktop lacks the AppIndicator typelib; closing the window
  keeps jobs running, so reopening it is the substitute.
* The interface is English-only and Tk's screen-reader support is limited;
  keyboard shortcuts and the Help dialog cover the main actions.
* DHT is deliberately absent; trackerless magnets need `--peer` or a
  `.torrent`. No libtorrent, no upload with downloads, no listening port.

## What it can *not* do (read this)

* **No antivirus is 100 %.** ClamAV is a signature/heuristic engine: it checks
  bytes, not the meaning of code, and it can miss a freshly written payload.
  The type/structure rules are there as a fail-closed secondary layer. Full
  scans of hundreds of GB take hours; that is the cost of checking every byte.
  Files over 2 GiB are scanned in overlapping chunks, which covers every byte
  but cannot reconstruct archive/container context across a chunk boundary.
* **A torrent's hashes prove integrity, not innocence.** SHA-1 tells you the
  file matches what the torrent author published; the author can be malicious.
  That is why type-based blocking and preflight matter more than the hashes.
* **Your IP is visible** to trackers and to peers you connect to. That is how
  BitTorrent works. Only a VPN (or not torrenting) changes it. The app can bind
  to a VPN interface, but it cannot invent one.
* **Mesh VPNs are not anonymity VPNs.** Tailscale, ZeroTier and similar are for
  reaching *your own* devices; they do not hide your IP from peers. TorrentGuard
  therefore never offers them as a VPN target and never auto-selects them — and
  it does not touch routes, firewall rules or DNS, so your Tailscale setup keeps
  working exactly as before while you download.
* **Upload isolation is not a VM.** The uploader runs as a separate user inside
  bubblewrap with ACLs limited to the shared folder. It is a strong boundary for
  a desktop app, not a hardware-virtualised one.
* **No upload by default.** The download engine still never uploads. Uploading
  requires you to opt in **per torrent** (Share in the main window, or
  `torrentguard seed`), and that runs a separate, sandboxed seeder that only
  serves that torrent's hash-verified pieces. It dials peers instead of
  listening by default, so sharing reach is narrower than a classic seeder;
  `--listen PORT` opts in to inbound peers (and opens a port) if a tracker
  requires one.
* **Magnets work; DHT does not (on purpose).** A magnet is resolved with the
  BEP 10 extension protocol + BEP 9 `ut_metadata`, and the fetched `info` dict
  is checked against the magnet's info hash before anything is shown or
  downloaded. Peer discovery still comes from the magnet's own trackers (or
  `--peer`). There is no DHT: it announces your IP to strangers and adds a
  whole protocol to the attack surface. If a magnet carries no tracker, use
  the site's `.torrent` or add `--tracker`.

---

## Run it

No root, no install step required:

```bash
cd ~/Applications/TorrentGuard
./bin/torrentguard-gui          # the desktop app
./bin/torrentguard doctor       # is everything in place?
./bin/torrentguard --help
```

To add a menu entry and desktop shortcut:

```bash
./install.sh
```

## The desktop app

The main window shows **downloads**, not file lists:

![main window](docs/screenshots/main-jobs.png)

The same layout at 1024×768 is in
[main-1024.png](docs/screenshots/main-1024.png); the empty state is
[main-empty.png](docs/screenshots/main-empty.png).

* **Add torrent…** or **Paste magnet…** — the torrent's metadata is resolved
  (magnet links are fetched from peers and hash-checked), then a **file
  selection dialog** opens once:

  ![file selection dialog](docs/screenshots/file-select.png)

  Executable/script files start **unticked** (safe mode); `Safe only` / `All` /
  `None` retick everything, and the totals update live. Clicking
  *Download selected* starts a detached job and the dialog closes.
* The list shows every download and share with kind, status, %, speed, peers,
  size and age. Selecting one shows a progress bar, live stats, an ETA and a
  **speed graph**.
* **One primary action, everything else grouped.** The top bar has only
  **Add torrent**, **Paste magnet** and **Menu** (scan folder, watch folder,
  quarantine, help, settings). The selected job gets one contextual button
  (Resume / Pause / Stop / Open folder) plus **Actions ▾**, which groups the
  rest: restart, share, open, scan, verify, report, log, peers, quarantine,
  pause/resume all, delete and clear. Resume continues paused/stopped jobs from
  their saved pieces; duplicate records prefer the one with the most verified
  progress. Double-clicking a row resumes it.
* **Settings** has six tabs — speed limits, downloads/scanning, network/VPN,
  sharing, appearance, and background jobs:

  ![settings window](docs/screenshots/settings.png)

* **It waits as long as it takes.** There is no stall give-up: if a swarm is
  slow, choking or empty, the download keeps announcing and retrying until you
  stop it (the tray shows `waiting for peers`). `--give-up-after SECONDS` brings
  back an optional timeout; the default is forever.
* **A vanished download folder doesn't stop a download.** If the chosen folder
  cannot be created or written (for example a symlink to an unplugged drive),
  TorrentGuard falls back to the user `Downloads` folder and records the real
  destination on the job. A normally absent folder is still created, and the
  chosen path is left intact so it works again when the drive returns.
* **Problems are red.** The badge row is a live health strip: `VPN off` (or a
  configured VPN that is down), missing ClamAV, missing sandbox and an open port
  are red; shares are amber; healthy checks are green. Clicking the VPN item
  opens a focused setup window with interface detection, fail-closed binding and
  NordVPN-on-SteamOS instructions. Tailscale/mesh is shown separately and is
  never used as the torrent exit; it keeps its own routes while torrent traffic
  binds to Nord. Job rows are coloured by
  state, and a stalled/erroring download turns its progress bar red.
* **A calm telemetry hierarchy.** Live speed is the focal figure, with peers,
  downloaded and ETA quieter beside it. Health is a dot+label strip and job
  state is a dot+label, not another button. Empty states hide table chrome.
* **Themes.** Settings → Appearance shows clickable palette swatches for
  **twenty colour-only themes**: Linen (warm default), Midnight, Graphite,
  Nord, Daylight, Rose, Indigo, Sage, Ember, Plum, Ocean, Sand, Porcelain,
  Neon, Cyber, Ultraviolet, Acid, Solar, Candy and Cobalt.
  The choice applies instantly and is remembered in
  `~/.config/torrentguard/settings.json`. No character art is bundled.

  ![appearance and theme swatches](docs/screenshots/appearance.png)

* **Scans show progress and are reversible.** A scan streams
  `files done / total`, the current file and live dangerous/caution counts into
  the job; Stop cancels it. *Menu → Quarantine* lists every quarantined file
  with the reason, and can restore (without execute permission) or delete it.
  CLI: `torrentguard quarantine <dir> [--recursive] [--restore NAME|#]
  [--restore-clean] [--delete NAME|#] [--restore-all|--delete-all]`.
* **Scanning starts before the download ends.** As soon as every piece of a
  file is verified, that file goes to a background live scanner while the next
  files are still downloading. Its verdict is reused in the final report, so a
  multi-file torrent no longer waits for the whole download before scanning
  starts. A single-file torrent can only be scanned once it is complete.
* **Scans are real, full-content malware scans.** Every regular file is
  scanned — no size exemption. Four ClamAV workers (a quarter of this 16-core
  machine) scan size-balanced batches; files over ClamAV's 2 GiB per-file
  limit are split into 1.5 GiB chunks with 64 MiB overlap, so every byte is
  inspected. The job shows the file/byte phase and current path; a 200 GB game
  folder legitimately takes hours, and Stop cancels it.
  **Only confirmed malware-family signatures are quarantined.** Keygen,
  HackTool, PUA, Riskware and generic heuristic signatures are reported as
  **advisories and kept**, so keygens don't trigger false quarantine. Clean
  executables are type warnings, not danger; unknown Xbox/game data is safe
  after a clean scan. Structural findings (disguised file, symlink, setuid,
  malicious archive/PDF actions) stay dangerous. The EICAR self-test proves
  the engine/database work; if ClamAV is missing or the self-test fails, the
  type rules apply fail-closed and the scan is amber. **Menu → Quarantine →
  Restore clean** brings back files ClamAV explicitly cleared.
  *Menu → Scan folder* / **Actions ▾ → Scan selected** run in the background and open the report.
* **Scan CPU is yours.** Settings → Downloads → *Scan threads* is 0 for
  automatic (a quarter of the cores) or an explicit count. Automatic checks the
  system load: 4 workers when idle, 2 under moderate load, and **1 when the
  machine is busy** (games/rendering), so downloads and the desktop stay
  responsive. The live and final scans use the same setting.
* **Queues, schedules and watch folders.** Settings → Downloads can cap active
  downloads (extras are queued and start automatically), start downloads only on
  AC power or between hours (e.g. `23-7`), and use incremental scans. *Menu → Watch folder* watches the download folder for dropped `.torrent`/`.magnet`
  files. Per-download “Scan when finished” is in the file picker.
* **Verify finished files.** *Actions ▾ → Verify files* re-hashes a completed
  torrent and reports missing/corrupt pieces with a JSON report; CLI:
  `torrentguard verify file.torrent -d DIR`. Incremental scans reuse unchanged
  files from the last scan (`scan --incremental`).
* **Magnet modal that fits.** The paste dialog is an in-window card with
  **Add magnet**, **Cancel** and **Paste from clipboard** always visible, plus
  right-click **Paste/Cut/Copy/Select all**. The link field wraps long magnets;
  the header has a close control and Escape closes the card. An in-window modal
  avoids the Tk/X11 stacking holes seen with a separate window.
* **Clickable notifications.** Completion/failure/scan/verify notifications
  carry an **Open folder** action; clicking the notification (or its button)
  opens the download folder. If the desktop doesn’t show notification actions,
  the app also shows an in-app banner with an **Open folder** button when a
  running job finishes while the window is open.
* **Logs, cleanup, settings portability.** *Actions ▾* has view-log, delete
  data+record, pause all/resume all, quarantine, scan selected. Keyboard:
  `Ctrl+O` add torrent, `Ctrl+N` magnet, `Ctrl+,` settings, `F5` refresh.
  Settings → Appearance can export/import the settings JSON.
* **No stale numbers at the finish line.** When a download completes, the job
  record is rewritten with the final snapshot: 100 %, zero speed/peers, no ETA,
  the final size and an empty peer list. The UI also ignores live counters for
  jobs that are not running, so an older finished job displays `— / 0 / size / —`
  instead of the speed it had a second before completion.
* **It fits the screen.** The window opens at a size the display can actually
  show (no more 1200x820 on a 1280x800 panel), keeps the job table sized to the
  remaining space with no clipped partial rows, shrinks table columns so every
  header stays visible, and
  clamps every dialog (file picker, settings, peers, magnet) inside the screen.
  The chosen window geometry is saved on close and restored next time only if
  it still fits. A `--selftest`/headless render verifies it at 1280x800 and
  1024x768.
* **Closing the window does not stop anything.** Downloads and shares are
  detached jobs; the app asks before closing while jobs run, sends a desktop
  notification when one finishes, and reopening TorrentGuard shows them again.
  (A tray icon would need the AppIndicator typelib, which this system does not
  ship — closing/reopening is the equivalent, without a new dependency.)
* The shield icon and header art were generated with the local Short Studio
  diffusion service (`/home/deck/MoneyPrinterTurbo`), then composed into
  `assets/` — no external assets, no network calls at runtime.

### Sharing, limits, scheduling

```bash
# share one finished torrent, sandboxed, upload-capped, stop after 2 GiB
torrentguard seed my.torrent --share ~/Downloads/TorrentGuard/my-torrent \
    --limit 500 --share-bytes 2147483648 --isolated

# share only at night, only on mains power, with a desktop notification
torrentguard seed my.torrent --share ./my-torrent --night 23-7 --only-on-ac --notify

# optionally accept inbound peers too (opens a port; off by default)
torrentguard seed my.torrent --share ./my-torrent --listen 51413

# sandbox a download: only the target folder is writable
torrentguard download big.torrent --isolated --max-download 800

# background jobs
torrentguard download big.torrent --detach
torrentguard jobs            # running and paused jobs
torrentguard jobs --all      # include finished ones
torrentguard jobs pause <id>     # freeze a live job
torrentguard jobs resume <id>    # continue paused, or relaunch a stopped job
torrentguard jobs restart <id>   # stop and start again
```

## Why the last percent can crawl (and what the app does about it)

BitTorrent's tail is inherently awkward. During the bulk of a download every
peer works on a different piece, but at the end only a few blocks remain and
they may sit on peers that are choking you — and this client never uploads, so
it is choked more often than a classic client. A naive engine assigns each piece
to **one** peer, so the last piece crawls on a single connection while everyone
else idles: exactly the "speed falls off a cliff at 99%" pattern.

TorrentGuard detects the end game (≤4 pieces or ≤64 blocks left) and switches
mode: every connected peer joins the closest-to-finished piece, requests the
remaining blocks (racing duplicates, the first copy wins), and runs with a 3×
request pipeline. Duplicate blocks are discarded, never stored twice. So the
tail is still limited by the swarm's slowest peer *for the blocks only it has*,
but no peer sits idle and no piece waits on a single choke.

If you changed nothing else, a download started by an older build won't pick up
engine fixes mid-flight: stop it and start it again — existing pieces are
re-verified and kept, so resume is quick.

## Peer performance: keep the fast, replace the dead

Every connection is measured. Two samples a second become a per-peer rate, and
that rate drives three decisions:

* **Deeper pipelines for fast peers.** The request depth starts at 12 blocks;
  peers above 64 KiB/s get 16, above 256 KiB/s 24, above 1 MiB/s 40, slow ones
  are trimmed to 6. The tail multiplies the depth by three.
* **Eviction of peers that are not helping.** After a 20 s grace period a peer
  is dropped when it has no pieces we still need, when it choked us and never
  sent anything, when it has been idle for 35 s, or when it stays below
  8 KiB/s while idle. A peer that is the *only* source of a remaining piece is
  protected until 4x that idle time, so rare pieces are not lost to churn.
* **Finding replacements.** A freed slot wakes the tracker immediately (at most
  one early announce per 15 s) instead of waiting for the normal interval, and
  peers that performed well before are dialled first. Evicted peers get a
  cooldown (5 min; 1 min for a sole source) so they are not reconnected in a
  loop.

This is what turns "99 peers, 0 bytes" into a searching client: dead,
choking and actively-trickling slow connections make room for ones that
actually send data. The live details show how many peers were replaced, and the
job record keeps the most recent churn reasons. A peer below `peer_min_kbps` is evicted after the grace
period when the swarm is full or better candidates are known, even if it sends
a tiny block often enough to avoid the idle timer; zero-rate new peers and sole
sources are protected. All thresholds are `EngineConfig` fields
(`peer_grace_seconds`, `peer_idle_seconds`, `peer_min_kbps`,
`peer_bad_cooldown`, `min_pipeline`, `max_pipeline`, `peer_churn`). The download CLI exposes
`--peer-min-kbps N` and `--no-peer-churn` for per-job tuning. `torrentguard doctor` still reports the same invariants: no
listening, no upload.

## What is remembered across restarts

* **Downloads and shares are detached jobs.** Each has a JSON record and a log
  under `~/.local/state/torrentguard/`. Closing the window does not stop them;
  reopening lists them again, and a stopped job can be resumed from that record
  even after a reboot. Finished records are pruned after an hour.
* **All settings** live in `~/.config/torrentguard/settings.json` (0600):
  download folder, speed limits, sandbox switches, notifications, safe mode,
  scan-after, quarantine-caution, magnet timeout, VPN interface/require, theme.
  Settings → Downloads / Network / Sharing / Appearance / Speed limits each
  have Save (theme applies immediately).
* **Not remembered:** window geometry, the selected row and the in-app log are
  per-session. Running jobs keep the limits they were started with; new limits
  apply to new jobs.
* Stopping a job is immediate (exited/zombie processes are detected, not waited
  on for five seconds).

## Sharing and isolation (upload is optional, per torrent)

Uploading is off by default and is **never a global switch**. You share exactly
the torrent you point the app at — after a finished download press **Share**, or
use *Settings… → Sharing*, or the CLI.

What the seeder does and does not do:

| | |
|---|---|
| Serves | only pieces whose SHA-1 matches the torrent, re-checked from disk before every block |
| Opens | **no port by default** — it dials peers itself; `--listen PORT` opts into accepting inbound peers |
| Uploads | only the torrent you named; nothing else is readable by it |
| Isolation | **two boundaries**: a separate Unix user (`tgupload`, no login shell) **and** `bubblewrap` with only the share folder visible, read-only; the rest of `$HOME` is a private empty tmpfs |
| Access | POSIX ACLs grant the uploader read/traverse on *that folder, its `.torrent` and the app code only* — not the rest of your files |
| Limits | `--limit KiB/s`, `--share-bytes`, `--share-ratio`, one slot per peer, 8 peers by default |
| Scheduling | `--only-on-ac`, `--night 23-7` |
| Notifications | `notify-send` when a share target or a download job finishes |
| Windows | AppContainer + ACL sandbox; no separate upload user |
| Stop | the main window's **Stop**, or `torrentguard jobs stop <id>` |

Sandboxed downloads use the same mechanism with the download folder writable:
`torrentguard download big.torrent --isolated`, or the *Sandbox downloads*
switch in Settings.

### The separate uploader user (one-time sudo step)

Creating a system user needs root, so there is a one-time setup script:

```bash
sudo bash tools/install_upload_user.sh   # creates tgupload + a narrow sudo rule
# if `torrentguard doctor` says the rule is overridden (SteamOS sudoers order):
sudo bash tools/fix_upload_sudo.sh
```

After that, sharing automatically runs as `tgupload` (uid ~960) inside
bubblewrap: a different UID *and* a mount namespace. The app detects it
(`torrentguard doctor` shows `upload user: tgupload (uid 960)`), and Settings →
Sharing displays it. `--run-as USER` overrides the user, `--no-run-as` forces
the same-user sandbox.

How the file access works: at share time the app adds POSIX ACLs
(`u:tgupload:rX`, plus `x` on parent directories so it can traverse but not
list them) to exactly the shared folder, the `.torrent` file and the app code.
Nothing else is reachable, and the files themselves are not modified or copied.

**Caveats.** The sudoers rule lets your desktop user run `bwrap`/`python3` as
`tgupload` without a password — that is a privilege *drop*, not an escalation
(`tgupload` has no special rights). SteamOS may reset `/etc/sudoers` on a system
update; `torrentguard doctor` notices and tells you to re-run the fix script.
The sandbox remains process isolation, not a virtual machine: it stops the
uploader from touching files outside the share, but it is not a defence against
kernel-level attacks.

## Command line

```bash
# inspect before downloading (no network traffic)
torrentguard info ~/Downloads/fedora.torrent

# magnet link: metadata is fetched and verified, then the same safe flow
torrentguard download 'magnet:?xt=urn:btih:...&tr=http%3A%2F%2Ftracker...'

# a magnet with no tracker in it: point it at any peer you trust
torrentguard download 'magnet:?xt=urn:btih:...' --peer 1.2.3.4 51413

# download; executables are skipped automatically
torrentguard download ~/Downloads/fedora.torrent

# only media files, from a torrent that also contains executables
torrentguard download pack.torrent --only-ext mp4,mkv,flac

# refuse to run unless a VPN interface is up, and bind to it
torrentguard download x.torrent --vpn wg0 --require-vpn

# optional: give up after N seconds without progress (default: wait forever)
torrentguard download big.torrent --give-up-after 600

# resume is automatic; --recheck re-hashes what is already on disk
torrentguard download big.torrent --recheck

# add a tracker when the torrent's own tracker is dead
torrentguard download old.torrent --tracker udp://tracker.opentrackr.org:1337/announce

# scan an existing folder and quarantine dangerous files
torrentguard scan ~/Downloads/TorrentGuard

# network / attack-surface report
torrentguard audit

# create a .torrent from a folder (to share your own files)
torrentguard create ~/Videos/MyFilm
```

Exit codes: `0` ok, `1` error/refused, `2` finished but something was
quarantined or the download was incomplete.

Artifact checksums and the exact verified/unverified split are in
[docs/RELEASE-0.1.0.md](docs/RELEASE-0.1.0.md).

## Installation

Build every locally producible artifact with:

```bash
./tools/make_all_builds.sh
```

### SteamOS / Linux (verified)

A self-extracting per-user installer and a plain tarball are built by
`tools/make_release.sh`:

```bash
./dist/TorrentGuard-0.1.0-steamos.run
# or extract TorrentGuard-0.1.0-steamos.tar.gz and run ./install.sh
./dist/TorrentGuard-0.1.0-steamos.run --uninstall
```

The `.run` installs to `~/.local/opt/TorrentGuard`, writes menu/desktop
launchers and symlinks `torrentguard`/`torrentguard-gui` into `~/.local/bin`.
It needs Python 3.11+; the vendored ClamAV is included. Verified in a temporary
HOME: install, `torrentguard --version`, `doctor`, installed `--selftest`,
desktop entry (755) and uninstall. `dist/TorrentGuard-0.1.0-steamos.tar.gz` is
the same tree for manual installation.

### AppImage

```bash
./tools/make_appimage.sh
./dist/TorrentGuard-0.1.0-x86_64.AppImage --selftest
```

Built with a bundled Python 3.14/Tk runtime and the vendored ClamAV. Verified
GUI self-test (`94 widgets`), CLI `doctor` (including EICAR detection) and a
detached download job that re-enters the AppImage through
`TORRENTGUARD_SELF`.

### Flatpak

```bash
./tools/make_flatpak.sh
flatpak install --user dist/TorrentGuard-0.1.0-x86_64.flatpak
flatpak run org.torrentguard.TorrentGuard
```

Bundles Python/Tk and the ClamAV shared-library closure needed inside the
sandbox. Verified install, GUI selftest, `doctor` (EICAR detected) and a
detached download.

### Windows

- `TorrentGuard-0.1.0-windows-portable.zip` — **168 MB**, tested under Wine
  and natively. Extract and double-click `TorrentGuard.exe` (no Python install
  needed); a `tgcli.exe` console build is included. Bundles Python 3.14 + Tk
  and the official Windows ClamAV engine/database.
- `TorrentGuard-0.1.0-windows-setup.exe` — **147 MB**, Inno Setup installer
  built natively (current-user install, shortcuts, uninstaller).
- `TorrentGuard-0.1.0-windows-source.zip` — source installer/build kit for a
  Windows host (`packaging/windows/build.ps1` creates both `.exe`s and the
  Inno Setup installer).

Windows runs the GUI, download engine, torrent parsing, type/structure and
full ClamAV content scanning, VPN interface detection/binding, sharing and
detached jobs. Isolated sharing/downloads use a native **AppContainer** plus
ACLs: the worker can see only the app, the named share/download folder, and
its state directory. AppContainer loopback isolation means a sandboxed
download cannot reach a peer on the same PC; remote peers work. The Linux
build additionally uses a separate upload user. Tested under Wine and on a
native Windows runner; see `packaging/windows/README-WINDOWS.md`.

## ClamAV (included, no root needed)

```bash
./tools/install_clamav.sh      # ~300 MB: engine + signature databases
python3 -m torrentguard doctor # should now print "OK ClamAV engine"
```

This unpacks the official ClamAV package into `vendor/clamav` and downloads the
signature databases straight from `database.clamav.net` — nothing is installed
system-wide and no root is used. (On this machine `/` is read-only and there is
no `apt`, which is exactly why the app vendors the engine instead of demanding
a system package.)

The GUI updates definitions with `freshclam` on launch and every six hours in
the background; the health strip shows the definition date. Definitions older
than three days are amber, and a failed/missing update is red. Until one update
has succeeded, a clean ClamAV result is recorded as **caution**, never safe.
Update failures go to the app log and never interrupt downloads or scanning.
CLI `download` and `scan` run `freshclam` before scanning when definitions are
stale or have never updated, capped at 90 seconds; a timeout falls back to the
existing definitions.

Every regular file is content-scanned. Small files are batched, while files
larger than 2 GiB — the hard per-file limit of ClamAV 1.5.4 — are read in
1.5 GiB chunks with 64 MiB overlap and scanned by four workers (one quarter of
this 16-core machine). Nothing is skipped by size; the report says exactly how
many files were content-scanned and whether any chunked file was involved.
A 200 GB folder therefore takes hours, not seconds; scans are background jobs
and can be stopped.

ClamAV findings are split: confirmed malware-family signatures (`Trojan`,
`Worm`, `Virus`, `Backdoor`, `Rootkit`, `Ransom`, etc.) are quarantined at
mode `0000`; keygen/PUA/HackTool/Riskware and generic heuristic signatures are
**advisories** and the file is kept. Clean executables are type warnings, and
unknown game-data extensions are safe after a clean scan. Structural findings
such as a disguised executable still stay dangerous. Each run feeds an EICAR
test file through the engine; `doctor` also runs the self-test.

If no ClamAV is present — or the EICAR self-test fails — the type-based rules
apply as a fail-closed fallback, and the scan result is marked amber. Set
`TORRENTGUARD_DISABLE_CLAMAV=1` to force the fallback. `scan --max-file-mb N`
is available for a deliberately quick scan that reports, rather than hides,
oversized files; `--workers N` overrides the quarter-core default.

---

## How it works

```
torrentguard/
  bencode.py     strict decoder: depth/size limits, duplicate keys rejected
  metainfo.py    .torrent + magnet parsing, hostile paths, per-file risk
  signatures.py  extensions and magic numbers -> safe / caution / danger
  tracker.py     HTTP(S) announce (own client: IPv4-first, no proxy, no
                 redirects, size-capped) and UDP announce (BEP 15)
  magnet.py      BEP 10 extension handshake + BEP 9 ut_metadata: fetches a
                 magnet's info dict from peers and verifies it against the hash
  wire.py        peer wire codec with hard length/field validation
  storage.py     O_NOFOLLOW writes, 0600 files, piece->file span map, recheck
  engine.py      asyncio peer engine: scheduler, SHA-1 verify, strikes
  seeder.py      upload-only seeder: outbound-only, verified pieces, rate limit
  sandbox.py     bubblewrap isolation for the seeder (share folder only)
  jobs.py        detached background downloads/shares and their JSON registry
  ratelimit.py   token-bucket download/upload pacing
  guard.py       post-download inspection, quarantine, reports, ClamAV bridge
  netshield.py   interface/VPN detection, no-listener proof, audit
  mktorrent.py   writes .torrent files (used by tests and `torrentguard create`)
  appstate.py    GUI logic: resolve sources, file selection, job management
  gui.py         tkinter renderer over appstate
  cli.py         command line interface
```

The engine's invariants are enforced in code, not just documented:

* no `start_server`/`listen` anywhere — only `open_connection`;
* no `piece`/`have`/`unchoke` message is ever sent; an **empty bitfield** is
  published, so peers know you own nothing;
* `stats["uploaded"]` is a counter that is never incremented and is printed in
  every UI and CLI summary;
* a piece is written only after `sha1(piece) == torrent.piece_hash`.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

322 tests, hermetic by default: they build real `.torrent` files, run a real
seeder over loopback, and assert byte-exact downloads, zero uploads, quarantine
behaviour, hostile-metadata rejection, tracker parsing (against local HTTP and
UDP trackers) and interface/VPN detection. No network access is needed.

Verified live against a real swarm: **Fedora Workstation 45, 2.72 GiB,
11 159 pieces, 80 peers, 21.5 MB/s, 0 bytes uploaded**, and the resulting ISO's
SHA-256 is byte-identical to Fedora's published checksum. Details, commands and
the two real bugs that this test found are in [docs/VERIFIED.md](docs/VERIFIED.md).

## Troubleshooting

**"no peers found for this magnet"** — the magnet's tracker did not return peers
or the magnet has no tracker at all. UDP announces are now retried three times
(a single dropped packet used to fail a whole magnet), so this usually means the
tracker is down, rate-limiting you, or the swarm is empty. Add another tracker
or use the `.torrent` file:

```bash
torrentguard download '<magnet>' --tracker udp://tracker.opentrackr.org:1337/announce
```

**A magnet resolves, but the download then says "no peers found"** — the
download announces to the same tracker, and some trackers silently ignore an
announce that asks for a large peer list (this one dropped `numwant=100` but
answered `numwant=50/80` instantly). The client now asks for 50 and retries
with a lower number, retries failed announces within seconds, and reuses the
peers it met while resolving the magnet. If it still happens, add a tracker or
change the advertised port:

```bash
torrentguard download '<magnet>' --tracker udp://tracker.opentrackr.org:1337/announce --announce-port 51413
```

**Peers connect but the download stays at 0 %** — the status line now shows
`(N choking)`. Some swarms (and all fake ones) never unchoke a client that does
not upload, and a very large piece size (16 MiB here) means the percentage stays
at 0 until the first whole piece arrives. The client rotates peers that only
choke it and re-announces while it has received nothing, and the log says so
explicitly when every connected peer is choking. If that message persists, the
swarm is not serving data — try another torrent or tracker; no download-only
client can force peers to send.

**A tracker rejects the announce** — the client advertises port 6881 by default,
which is informational only (nothing listens on it). Some trackers are strict
about the advertised port; override it with `--announce-port <n>`.

**"display is 640x480" / GUI looks clipped** — only relevant to the headless
render helper, not to normal use.

## License

TorrentGuard is released under the **GNU General Public License v3.0 only**
(`GPL-3.0-only`). See [LICENSE](LICENSE).

## Legal

Use it for content you are allowed to download. It is a general BitTorrent
client; what you fetch is your responsibility, and private trackers will not
tolerate a client that never uploads.
