# Verification log

Everything here was executed on the machine the app was built for
(SteamOS, Python 3.14, no root). Commands and their real output are recorded so
the claims in the README can be checked, not just believed.

Date: 2026-11-23.

> **Post-release audit, 2026-12-01:** the current tree runs **311 tests with 0
> failures**.  See the audit fixes in README/commit history; the historical
> output below is kept as the original release evidence.

---

## 0. Windows `.exe` build (Wine + native CI, 2026-12-01)

The Windows build is cross-compiled on this Linux host with portable Wine +
WinPython, and built/tested natively in GitHub Actions with Python 3.14,
PyInstaller and Inno Setup 7. Native artifacts:

- `TorrentGuard-0.1.0-windows-portable.zip` — `TorrentGuard.exe`,
  `tgcli.exe`, `_internal/vendor/clamav-win`, `LICENSE`
- `TorrentGuard-0.1.0-windows-setup.exe` — Inno Setup 7 installer

Executed evidence:

```
GUI OK: 94 widgets built and refreshed
doctor: ClamAV engine ...clamscan.exe
doctor: ClamAV self-test infected: Eicar-Test-Signature
doctor: network default=enp6s0 vpn=none
scan EICAR: danger 1, quarantined 1, content scan 1/1, ClamAV self-test ok
detached download: status done, 100.0%, 20000 verified bytes
sharing: Linux requester received 2/2 correct pieces from the Windows seeder
installer: silent install rc 0; installed GUI selftest 94 widgets;
           installed doctor found bundled ClamAV and EICAR
```

Windows media/VPN code was exercised against the same Wine host: adapter
enumeration, default route, source-address binding, pause/resume, ClamAV
download scan and quarantine. **Not native Windows**; this is a Wine test.
The Windows build uses a native AppContainer + ACL sandbox (no separate Unix
upload user). A native Windows GitHub Actions runner passed doctor, EICAR,
GUI selftest, native normal download, native installer/install, sandboxed
sharing and sandboxed pause/resume. AppContainer loopback isolation blocks a
local same-host peer; remote downloads are the supported path. Wine also
covered installer behavior. The Linux build keeps bubblewrap + the upload user.

## 1. Unit + integration suite

```bash
cd ~/Applications/TorrentGuard
python3 -m unittest discover -s tests
```

```
Ran 133 tests in 32.102s
OK
```

The suite is hermetic: it builds real `.torrent` files with the in-tree
torrent writer, runs a real BitTorrent seeder over loopback, and asserts
byte-exact downloads. It also asserts the download-only invariants directly.

---

## 2. "It never uploads" — asserted, not promised

The loopback seeder records every message the client sends:

```python
self.assertEqual(peer.piece_messages_from_client, 0)
self.assertEqual(peer.have_messages_from_client, 0)
self.assertEqual(set(peer.client_bitfield), {0})   # empty bitfield
self.assertGreater(peer.requests_from_client, 0)
```

* `piece` messages sent by the client: **0** (a `piece` message is the only way
  BitTorrent data can be uploaded).
* `have` messages sent: **0**.
* The client's published bitfield is **empty**: it owns no pieces, so peers
  know there is nothing to request.
* `EngineConfig(upload_enabled=True)` raises: upload is not a supported mode.

Several tests also assert `snap["uploaded"] == 0` and
`snap["requests_ignored"] == 0` after a completed download.

---

## 3. "No listening port" — asserted from `/proc`

`netshield.our_listening_sockets()` maps `/proc/self/fd` socket inodes onto
the LISTEN rows of `/proc/net/tcp*`. Tests start a listener and require it to
be *detected*, then require the app process to have none:

```bash
python3 -m torrentguard audit
```

```
  listening sockets (this process): 0
  no inbound port open: True
```

`torrentguard doctor` reports the same check as `OK no listener`.

---

## 4. Real swarm download, byte-identical to the official release

Torrent: *Fedora-Workstation-Live-x86_64-45* (2.72 GiB, 11 159 pieces of
256 KiB, `mktorrent 1.1`), tracker `http://torrent.fedoraproject.org:6969`.

First pass (fresh download, 60 s sample):

```
2.97%  21.53 MB/s  peers=25/152 pieces=331/11159 wasted=16384 bad=0 up=0 ignored_req=0
FINAL: {'percent': 2.9753..., 'pieces_done': 332, 'verified': 87031808,
        'downloaded': 88178688, 'wasted': 16384, 'bad_pieces': 0,
        'uploaded': 0, 'requests_ignored': 0}
```

Then a full download of the same torrent:

```
python3 -m torrentguard download _testdata/fedora.torrent -d _live_full \
        --recheck --announce-port 6881
```

```
  100.0%  0 B/s  peers 0/0  pieces 11158/11159  left 256.0 KiB  eta --:--  up 0B
  downloaded 256.0 KiB  verified 2.7 GiB  wasted 0 B  bad pieces 0
  uploaded 0 bytes (always 0)   upload requests received 0 (all ignored)
scanned      : 2 file(s)
clamav       : used
  WARN ...Fedora-Workstation-Live-45-1.4.x86_64.iso  [diskimage] keep
        - content matches: ISO 9660 disk image
report       : _live_full/.torrentguard/reports/scan-20261123-224148.json
```

Independent integrity check against Fedora's published checksum:

```
$ sha256sum Fedora-Workstation-Live-45-1.4.x86_64.iso
68338c6bfe4f0d64151f2e47efe9f44a8855ad05b460e56b844fb3fa2c9a3beb
$ grep SHA256 Fedora-Workstation-45-1.4-x86_64-CHECKSUM
SHA256 (Fedora-Workstation-Live-45-1.4.x86_64.iso) = 68338c6b...2c9a3beb
```

**Byte-identical.** The pipeline (tracker → peers → piece verification → disk)
produced exactly the release image.

### Bug this test found

The 2.9 GB run stalled at **11158/11159 pieces with 50 peers connected and 0 B/s**.
Root cause: when a peer disconnects mid-piece, its `PieceJob` stayed in
`self.jobs` with `peer=None`, and `pick_piece()` skipped every piece already in
`self.jobs` — so that piece could never be picked up again. Fixed by making
orphaned jobs selectable again (they keep their received blocks), releasing a
job when a peer chokes, and letting stale jobs be stolen in the endgame.
Regression test: `TestEndgame.test_piece_orphaned_by_dead_peer_is_finished`
(uses a `FlakyPeer` that serves one block then drops the connection).

---

## 5. Real antivirus, without root

SteamOS has an immutable `/`, no `apt`, no root. ClamAV was extracted into
`vendor/` from the distribution package and its signatures downloaded from
`database.clamav.net`:

```bash
./tools/install_clamav.sh
```

```
  package: clamav-1.5.4-2-x86_64.pkg.tar.zst
  signatures: main.cvd / daily.cvd / bytecode.cvd
  engine works: the EICAR test file was detected
```

Detection, in the app's own scanner:

```bash
$ python3 -m torrentguard scan /tmp/clam2
  invoice.txt  risk=2 action=quarantine clamav='infected: Eicar-Test-Signature'
  quarantine: ['invoice.txt.json', 'invoice.txt']   # file at mode 0000
```

Performance: signatures are loaded **once per scan** and all files are passed
in one batch (`clamav_scan_paths`). Measured: 41 files → **7.4 s**, versus
~280 s if each file were scanned separately (6.8 s of that is database load).

A bug this found: with `--infected`, ClamAV prints nothing for clean files and
returns 1 when *any* file is infected, so clean files were being re-scanned one
by one. Fixed by treating "not listed" as clean whenever the run itself
succeeded.

---

## 6. Hostile input

| Input | Result |
|---|---|
| `path` = `["..","..","evil.sh"]` | `TorrentError: path contains a relative traversal component` |
| `path` = `["/etc/cron.d/pwn"]` | sanitised to `_etc_cron.d_pwn` inside the download dir |
| `path` = `["CON.txt"]` | renamed `_CON.txt` (Windows device name) |
| filename with U+202E (RTL override) | character stripped before any file is created |
| NUL byte in a path | `TorrentError` |
| duplicate paths | `TorrentError: torrent contains duplicate file paths` |
| piece table not matching file sizes | `TorrentError` |
| `piece length` = 1 KiB or 1 GiB | `TorrentError` |
| 30 GB of files with a 30-byte piece table | rejected before any write |
| peer sends a block nobody requested | peer disconnected (`WireError`) |
| peer sends 2 GiB message header | rejected before allocation |
| peer sends corrupt piece | piece discarded, peer gets a strike, disconnected on the second |
| tracker returns `javascript:` URL | dropped |
| tracker returns private/loopback peers | dropped before connecting |

---

## 7. The GUI, actually rendered

There is no X server usable by the agent session, but `kwin_wayland --virtual`
provides a headless framebuffer, and `Xwayland :99` on top of it gives real X11:

```bash
XDG_RUNTIME_DIR=/tmp/tgxdg kwin_wayland --virtual --socket tg-wl --width 1280 --height 800 &
DISPLAY=:99 xrandr --output XWAYLAND0 --mode 1280x800
DISPLAY=:99 python3 TorrentGuard.py --selftest
# -> GUI OK: 52 widgets built and refreshed
```

Screenshots taken from that framebuffer
([preflight](screenshots/preflight.png), [downloading](screenshots/downloading.png),
[complete](screenshots/complete.png)) exposed four real UI bugs that no unit
test could catch, all fixed:

1. the primary button rendered as an empty box (clam theme drew light text on
   a light background) — explicit button colours + state maps;
2. the VPN combo box and progress bar were unreadable for the same reason;
3. the expanding file table was packed before the fixed bottom panels, so it
   ate their space and the actions/log vanished — repacked bottom-up;
4. the status label showed "already running" instead of the live
   percentage/rate/ETA during a download.

The last screenshot shows the whole cycle: 8.1 MiB downloaded, progress bar
100 %, log lines `download complete: 8.1 MiB verified, uploaded 0 bytes` and
`scan: 4 checked, 0 dangerous, 0 quarantined`, and the report written.

## 8. Magnet links (BEP 10 + BEP 9), verified live

A magnet carries only an info hash. `magnet.py` connects to the magnet's
trackers, finds peers, performs the BEP 10 extension handshake, asks for the
`info` dict with `ut_metadata`, and **verifies the result against the magnet's
info hash** before the preflight is shown.

Live run against Fedora's swarm:

```
magnet a59398317beeeae3ab57039338a8811c86b892c7 — fetching metadata from peers …
  tracker http://torrent.fedoraproject.org:6969/announce: 80 peer(s)
  asking 12 peer(s) for the torrent metadata
  metadata received and verified against the magnet info hash
metadata resolved in 0.6s
  name : Fedora-Workstation-Live-x86_64-45
  size : 2.7 GiB in 2 file(s)   pieces: 11159 x 256.0 KiB
```

Then the normal guarded path (CLI, live):

```
downloaded 7.0 MiB  verified 5.8 MiB  wasted 16.0 KiB  bad pieces 0
uploaded 0 bytes (always 0)   upload requests received 0 (all ignored)
    4.1 MiB/s  peers 48/52  pieces 13/11159
```

and in the GUI (screenshot [magnet.png](screenshots/magnet.png)) the log reads
`metadata received and verified against the magnet info hash` and the preflight
table appears as usual.

Two protocol bugs were found only by testing against real clients:

1. **BEP 10 reserved bit position.** The extension bit is bit 20 counted from
   the *end* of the 8-byte reserved field, i.e. `reserved[5] & 0x10` -- not
   `reserved[2] & 0x10` as first implemented. With the wrong bit every real
   peer looked like it had no extension support.
2. **BEP 10 extended message id direction.** A peer sends extension messages
   using the id *we* advertised in our handshake (1), while we must send ours
   using the id *they* advertised (often 2). Comparing incoming messages
   against the peer's id silently dropped every metadata reply: the fetch
   waited until timeout while a manual probe succeeded.

Both are covered by tests (`test_magnet.py`), including a corrupt-metadata
peer, a rejecting peer, an oversized-metadata peer and a peer without BEP 10.

### Follow-up bug from a real user magnet

Reported magnet: `btih:465d6a0e…b9590` with a single UDP tracker
`open.tracker.cl:1337`. The app said "no peers found ... tracker timed out",
yet a manual announce with a different port returned **80 peers / 3400 seeders**.
Two defects:

1. **No retry on the UDP announce.** A single lost datagram failed the whole
   announce (UDP is lossy; the same tracker answered one attempt in 0.8 s and
   dropped the next). Fixed: 3 connect attempts *and* 3 announce attempts with
   fresh transaction ids.
2. **Announced `port=0`.** Some trackers ignore announces with port 0. Default
   is now 6881 (informational only, nothing listens); `--announce-port` still
   overrides it.

`--tracker` also now feeds magnet *resolution* (it previously only applied
after metadata was fetched, which was useless for a magnet with a dead
tracker), and the error lists the trackers that were tried.
After the fix the reported magnet resolves in about a second (108 files,
208.5 GiB, verified against the magnet's hash) and the whole suite is green.

### And a second one: resolving worked, downloading still had no peers

The user then reported that the download itself stopped with
"no peers found for this torrent". Reproduced: the magnet's tracker answered
direct announces in under a second with 80 peers, but the **engine's** announce
timed out and its tracker log stayed empty, so no peers were ever added.

The difference was one field. Measured against the same tracker:

| `numwant` | result |
|---|---|
| 50 | ok, 50 peers, ~1.0 s |
| 80 | ok, 80 peers, 0.8 s |
| **100** | **silent drop → timeout** |
| **200** | **silent drop → timeout** |

The engine defaulted to `numwant=100`; the tracker ignores announces above its
cap instead of replying with an error. Combined with a 300 s backoff after a
failed round and a `no_peers_timeout` of 90 s, the download could never start.
Fixes: default `numwant=50`, retry with <=50 when an announce times out,
deadline-bounded announces (was up to ~60 s) with an outer `wait_for`, failed
tracker rounds retried in 10/20/40 s, and peers met during metadata resolution
are passed to the engine as hints. Verified: after the change the engine had
3 live peers connected 0.5 s after start, without waiting for the tracker.

## 9. Still not supported

* **DHT (BEP 5)** is deliberately absent: it announces your IP to strangers and
  adds a protocol to the attack surface. Consequence: a magnet whose URI has no
  tracker needs `--peer` or the site's `.torrent` file.
* **Private-tracker ratio**: this client never uploads, so ratio-based private
  trackers will not accept it.
* **Swarms that will not upload to a leech.** Diagnosed with the same magnet a
  day later: metadata was served by real clients, the tracker reported
  ~3 350 seeders / ~19 500 leechers, yet **43 of 43 connected peers choked the
  client and 0 bytes arrived in 60 s**. The same build downloaded the Fedora
  torrent at 21-38 MB/s in the same session, so this is swarm-side, not a
  client bug. A 16 MiB piece size compounds it: no piece can verify until
  16 MiB have arrived, so progress shows 0 % for a while. The client now
  rotates peers that only choke (when replacements are waiting), re-announces
  every 60 s while starved, shows `(N choking)` in the status line and logs one
  clear warning when every connected peer chokes.
* **Upload ban vs. private trackers**: a legitimate consequence of the design,
  documented in the README.
* **Mesh VPNs**: the machine runs Tailscale (`tailscale0`, 100.126.91.10) for
  remote device access. `--require-vpn` correctly refuses because a mesh VPN
  does not hide the user's IP, and the GUI no longer lists mesh interfaces as a
  VPN target. TorrentGuard changes no routes/firewall rules, so Tailscale is
  unaffected by running it.

## 10. Upload, background and limits (optional features)

Added after the download-only core was complete. The default download engine
still never uploads; sharing is a separate process you opt into **per torrent**.

### Sandboxed seeder, verified end to end

A test peer requested every piece through the real CLI path
(`torrentguard seed <torrent> --share <dir> --isolated`):

```
pieces received: 4  ok: True  data matches: True
sandbox: only the share folder is visible (read-only); network shared
```

The seeder is upload-only and deliberately **never listens**: it dials peers and
serves them on those outbound connections, so the app still opens no port.
Pieces are re-hashed from disk at startup and re-checked from a small cache
before every block; a piece that no longer matches is dropped from the bitfield
instead of being served (`test_corrupted_piece_is_dropped`).

### What the sandbox actually hides

`test_sandbox.py` runs commands inside the real bubblewrap invocation:

| Check | Result |
|---|---|
| `ls /home` | empty — the user's home is a private tmpfs |
| read a canary file in `$HOME` | `No such file or directory` |
| list the share folder | visible at `/share` (read-only) |
| `import torrentguard` from `/opt/torrentguard` | works |
| write into the app state dir (the only rw bind) | works |
| upload rate limit 64 KiB/s | 128 KiB took > 0.8 s |

### Background jobs

```
$ torrentguard seed demo.torrent --share ./share --detach --duration 20
  sharing in the background: job 5f4665a274
$ torrentguard jobs
  id         kind     status   peers        up  label
  5f4665a274 seed     running  0             0  share
$ torrentguard jobs stop 5f4665a274
  stopped: 5f4665a274
```

Downloads accept `--detach` the same way; both write a JSON record and a log
under `~/.local/state/torrentguard/` so they survive closing the window.

### Speed limits

`--max-download KiB/s` paces block delivery through a token bucket
(`ratelimit.py`), and `--limit KiB/s` paces the seeder. Measured: the limiter
unit test shows a 128 KiB transfer at 64 KiB/s taking about a second, while the
unlimited case returns immediately.

### UI

The settings window (speed limits, sharing, background jobs) and the new main
window controls were rendered and screenshotted with the headless capture tool:
[settings.png](screenshots/settings.png), [preflight.png](screenshots/preflight.png).

Full suite after these changes: **168 tests pass**.

## 11. GUI redesign, background jobs, limits and sandboxed transfers

This round replaced the single-download window with a **downloads manager** and
closed the remaining optional features.

### Main window and file selection

The main window lists downloads (kind, status, %, speed, peers, size, age) with
a details panel, progress bar, ETA, speed sparkline and a peer table. Adding a
torrent or magnet opens a **file-selection dialog once**; safe mode pre-ticks
everything except executables/scripts, and the ticks become an explicit
`--files 1,3,5` argument for the job. Rendered and screenshotted on the headless
framebuffer: [main-jobs.png](screenshots/main-jobs.png),
[file-select.png](screenshots/file-select.png), [settings.png](screenshots/settings.png).

### Background and multiples

Every download/share is a detached `torrentguard` job (JSON record + log under
`~/.local/state/torrentguard/`). The window can be closed while jobs run, the
app asks first, jobs keep going, and reopening shows them. Multiple downloads
run concurrently. `jobs list`, `jobs --all` and `jobs stop <id>` manage them;
finished records are pruned after an hour.

### Sandboxed downloads (new)

`download --isolated` runs the downloader under bubblewrap with only the
download folder and the app state writable. Verified by an end-to-end test: a
local seeder served a 40 KB torrent to the sandboxed CLI and the file matched
byte for byte (`tests/test_sandbox.py::TestSandboxedDownload`).

### Seeder: listen mode, targets, scheduling, notifications (new)

* `--listen PORT` accepts inbound peers (off by default; the download engine
  still never listens). Verified by a test where a peer connects *to* the
  seeder and receives every piece.
* `--share-bytes` / `--share-ratio` stop the share when reached; the byte-target
  test asserts the seeder stops itself and uploaded at least the target.
* `--only-on-ac` and `--night H-H` gate dialling newly discovered peers.
* `--notify` sends a desktop notification on start/stop/target.
* `--files` for downloads, `--limit` for uploads, `--max-download` for
  downloads.

### Suggestions that could not be implemented without more than this box allows

* **Tray icon**: PyGObject/Gtk3 are present but the AppIndicator typelib is not
  installed, so a real tray icon needs a new dependency. The equivalent
  behaviour is implemented: closing the window keeps jobs running and notifies,
  and reopening lists them.
* **Separate Unix user for uploads**: requires root to create the user and set
  permissions. The bubblewrap sandbox is the strongest isolation available to a
  normal user; the README says so explicitly.

Full suite after these changes: **173 tests pass** (seeder serving/limits/
listen/targets/scheduling, sandbox visibility and sandboxed download, job
lifecycle, GUI state, CLI `--files`, notifications).

## 12. Separate uploader user (configured live with the user's sudo password)

Creating a Unix user needs root, which this session does not have without the
account password. The user opened a Konsole for password entry and typed it
twice: once for the initial setup and once for a sudoers-ordering fix.

What exists now, verified from the command line:

```
$ id tgupload
uid=960(tgupload) gid=958(tgupload) groups=958(tgupload)
$ sudo -n -u tgupload /usr/bin/python3 -c 'import os;print(os.getuid())'
960
$ torrentguard doctor | grep upload
  OK  upload user        tgupload (uid 960)
```

End-to-end: the normal seeder command (no flags) auto-detected the user and
served a test torrent to a peer over loopback:

```
upload user: tgupload (uid 960) — separate UID + read-only sandbox
pieces: 4  ok: True  data matches: True
status: {"share_dir": "/share", "uid": 960, "gid": 958, "verified_pieces": 4, ...}
```

`share_dir` is `/share` because the process is inside bubblewrap; `uid 960`
proves the UID switch happened. ACL tests assert `user:<name>:r--` on files and
`r-x` recursively on directories (`tests/test_upload_user.py`), and that the
uploader **cannot** read a file outside the share.

Two real problems were found and fixed along the way:

1. **sudoers ordering.** SteamOS ships a later `(ALL) ALL` rule, and sudoers
   uses the *last* matching rule, so a drop-in `NOPASSWD` rule was silently
   overridden (`sudo -n` kept asking for a password even though `sudo -l`
   listed the rule). `tools/fix_upload_sudo.sh` appends the rule at the very end
   of `/etc/sudoers` (after a backup) and verifies as the desktop user.
2. **Stale status file.** A detached share pointed at a status file left over
   from an earlier run, so the job looked finished immediately. Jobs now use a
   status path both users can reach (the shared state dir when `tgupload`
   exists), and `jobs.refresh()` ignores a status file older than the job.

Full suite: **181 tests pass**.

## 13. Endless retry, live health colours, themes, generated art

* **No give-up timeout.** `EngineConfig.no_peers_timeout` and
  `no_progress_timeout` now default to `0` (= disabled). A new engine test runs
  a torrent with no reachable peers for 1.5 s and asserts the engine is still
  waiting (not stopped, no error), then stops it; another asserts the defaults.
  Trackers are still re-announced every ≤60 s while starved, so waiting is not
  passive. `--give-up-after N` restores the old behaviour.
* **Red means something is wrong.** The badge row uses three states: green for
  healthy (`no upload`, `no open port`, `hash-verified`, `ClamAV on`,
  `sandboxed`), amber for attention (active share), red for dangerous
  (`VPN off` or configured VPN down, `no antivirus`, `unsandboxed`, `port
  open`). Job rows are tinted green/red/grey and the progress bar switches to a
  red style on error, amber while waiting for peers.
* **Themes.** Four palettes (Midnight, Graphite, Nord, Daylight) in
  `torrentguard/theme.py`; switching rebuilds the window live and persists to
  `~/.config/torrentguard/settings.json` (0600). Verified visually in both dark
  and light: [main-jobs.png](screenshots/main-jobs.png),
  [main-jobs-light.png](screenshots/main-jobs-light.png).
* **Generated art.** The app icon and header strip were produced with the
  local Short Studio image service (`POST 127.0.0.1:8790/generate`, model
  `realvis-xl-lightning`), then cropped/composited with Pillow into
  `assets/icon.png`, `icon-64.png`, `header.png` and the desktop icon. The
  runtime only loads PNGs — no model, GPU or network at start.

Full suite: **189 tests pass**.

## 14. End-game racing, settings completeness, restart persistence

**The tail problem.** The engine assigned each piece to one peer
(`job.peer`), so when ≤4 pieces remained, all other connections idled and the
last piece was fetched by a single — often choking — peer. That is the observed
"99% and 1 KiB/s with 10 peers" behaviour (visible on the live
`[SubsPlease] Solo Leveling - 22` job while this was written).

Fix: `Engine._in_endgame()` (≤4 pieces or ≤64 remaining blocks),
`_join_progress_job()` (peers join the closest-to-finished piece),
`_endgame_block()` (different blocks first, then raced duplicates), a 3×
pipeline in the tail, and duplicate acceptance in `on_block` (wasted, never
stored twice). Unit tests assert that two peers take *different* blocks first,
that a third peer then races an already-requested block, that duplicates are
discarded, and that a joining peer can complete and hash-verify the piece.

**Persistence audit.** Settings were only partly exposed and saved. Added
Downloads (safe mode, scan-after, quarantine-caution, magnet timeout) and
Network (VPN interface, require-VPN) tabs; `_save()` now writes every field.
`tests/test_ui_prefs.py` round-trips all 13 fields and verifies a job record is
visible from a brand-new `AppState` (i.e. after a restart). Theme/layout were
already persisted; not persisted by design: window geometry, selected row,
in-app log.

**Stop latency.** `jobs.stop()` waited the full 5 s because exited children
appear as zombies and `os.kill(pid, 0)` still succeeds. `_alive()` now reads
`/proc/<pid>/stat` and treats state `Z` as finished; stop returns in ~0.1 s and
the test suite dropped from 10 s to 0.1 s for that case.

Full suite: **193 tests pass**.

## 15. Resume / Pause / Restart

The GUI had Stop but no way back, and the user's three downloads were all
`stopped` (processes gone), which reads as "paused jobs I cannot unpause".

* `jobs.pause(id)` sends SIGSTOP to the **whole process tree** (download python,
  or `sudo -> bwrap -> python` for the separate uploader) and records
  `paused_pids`; `resume` sends SIGCONT. Paused jobs count as active, survive a
  window restart, and are never pruned while alive.
* `jobs.resume(id)` on a **stopped** job relaunches it from the stored `argv`
  and metadata with a fresh record on the same id, so resume works after the
  process (or the whole app) is gone. `jobs.restart(id)` stops first and does
  the same. Resuming with current code means a download stopped before the
  end-game fix now continues with block racing enabled.
* `jobs.stop` also signals the tree now (it previously left sandbox children
  behind), and resumes paused jobs before terminating them.
* GUI: Resume (accent, double-click too), Pause, Restart, Stop, Share and a
  `Actions ▾` menu (folder/peers/remove/clear); the row shows `paused` in amber and
  the details panel explains how to continue.
* Tests (`tests/test_job_control.py`): pause freezes the process (`/proc` state
  `T`), pause covers the whole tree, resume continues the same pid, resume of a
  stopped job gets a new pid and `running` status, restart replaces the pid,
  paused jobs appear in `active_only`.

Full suite: **198 tests pass**.

## 16. Peer performance churn (fast peers kept, dead ones replaced)

The engine used to keep every connected peer regardless of output. In a swarm
where most peers choke a non-uploading client, that fills all 80 slots with
sockets that send nothing and starves the ones that would.

Added a policy loop every 0.5 s:

* per-peer rate from two samples/second; `pipeline_for()` gives fast peers up
  to 48 outstanding blocks and trims slow ones to 6 (3x in the end game);
* eviction after a 20 s grace when a peer has no needed pieces, chokes without
  ever sending, is idle for 35 s, or stays below 8 KiB/s; a sole source of a
  remaining piece is protected until 4x idle (140 s) and readmitted after 60 s;
* an early tracker announce when a slot frees or the swarm is empty, debounced
  to 15 s; candidates that performed well before are dialled first; evicted
  peers are cooled down for 5 minutes and filtered in both `add_peer_hint()`
  and `_candidate_ok()`;
* `snapshot()` exposes `peers_kicked`, `early_announces`, and per-peer
  `rate`/`idle`; the Peers dialog shows speed and idle time.

Tests (`tests/test_engine.py::TestPeerChurn`): idle peer is evicted; a peer
with no wanted pieces is evicted; a sole source is protected at 2x idle and
evicted at 4x; fast peers get a deeper pipeline than slow ones; and an
integration run with a working seeder plus a choking peer completes while
kicking at least one peer, with `uploaded == 0` throughout.

Full suite: **203 tests pass**.

## 17. Windows that fit, with the page layout left alone

The first sizing attempt went too far: it compacted the page, changed table
packing and added a row budget, which at large window sizes left the table
narrow and the page looking different. The user asked to keep the previous
style and only fix how windows open.

Final state:

* the downloads page is the previous layout again — full-width table,
  original paddings, cards, sparkline and a three-line log on tall windows;
* the main window opens fitted to the screen (about 1200x720 on 1280x800,
  1200x820 when there is room), saves its geometry on close and restores it
  only when it fits; no manual stretching is needed;
* the table columns redistribute to the real width (so `Added` stays visible
  at 1024), while the table itself fills the window as before;
* when the window is shorter than 780/700 px the log uses 2/1 lines instead of
  3 — the only adaptive change, so the details and log are not clipped;
* the file picker, settings, peers and paste-magnet dialogs keep their previous
  sizes but are clamped and parent-centred on smaller screens.

Evidence: 1280x800 → full-width table, details, cards, sparkline and log all
visible; 1024x768 → all columns and the log visible; settings 840x580 fits.
Layout helper tests remain; full suite **212 tests pass**.

## 18. Completed jobs kept "live" numbers

A finished download showed `complete` while the cards stayed at the last
pre-completion values (`21 MiB/s`, `70 peers`, a stale ETA and 99.9 %). Cause:
the job record was updated every ~2 s while running, but on completion only
`status` was written. The last progress tick (taken before the final pieces
landed) therefore stayed in the record forever.

Fix:

* `cli.final_progress_fields(snap, history)` builds the post-run record:
  `percent` 100 (or the real percent when incomplete), `rate` 0, `peers` 0,
  `eta` null, `peers_detail` empty, `size` = the snapshot's wanted total,
  `downloaded` = final bytes, and a `rate_history` that ends in 0. `_cmd_download`
  writes it as soon as the engine returns.
* the GUI treats non-running downloads as static: speed `—`, peers `0` for done
  (`—` for stopped), ETA `—`, progress 100 % for done; the table shows 100 %
  and no peer count; for old records with a stale `downloaded`, the completed
  size is displayed; the Peers dialog says the job is not running.

Verified live: a detached download of a local 60 KB torrent finished with
`status=done percent=100.0 rate=0 peers=0 size=60000 downloaded=60000
peers_detail=0 eta=None`, and the completed screenshot shows
`— / 0 / 6.9 GiB / —` with 100 %. Regression tests:
`tests/test_cli.py::TestFinalProgress` (complete + partial snapshots).
Full suite: **212 tests pass**.

## 19. A successful scan with findings looked like a failure

The GUI marked an ordinary scan as `error` with an empty message. The scan had
actually completed: it found **32 dangerous and 174 caution** files and wrote a
report. `cmd_scan` exits 2 when `report.dangerous` is non-empty (a scripting
contract covered by a test), but the generic job wrapper marked the job done
only for exit code 0.

Fix:

* the scan subcommand declares `job_ok_codes = {0, 2}`; the wrapper records
  `done` for code 2 and, for other commands, stores `exited with code N` as the
  error instead of leaving it blank;
* `cmd_scan` writes `dangerous`, `caution`, `scan_errors` and `report` into the
  job record and sends a notification when dangers are found;
* the GUI shows `scan finished — N dangerous · M caution · report saved` (red
  when dangers exist), leaves the download cards empty, and adds **Scan
  selected** (only that torrent's folder) and **Open scan report** to the More
  menu;
* `AppState.scan_job()` scans `<download_dir>/<torrent name>` when that folder
  exists, instead of re-scanning the whole library.

Verified live: a scan job over a temp folder containing a `.dll` finished
`status=done dangerous=1 report=<json>`; the report exists; the screenshot shows
the red findings summary. Regression tests: the scan parser's accepted exit
codes and `scan_job` path selection. Full suite: **214 tests pass**.

## 20. Scan progress, cancel, and quarantine management

**Progress/cancel.** `guard.scan_download()` already accepted a `progress`
callback. `cmd_scan` now uses it to update the job record (throttled to ~0.8 s):
`percent`, `files_done`, `files_total`, `current`, live `dangerous`/`caution`.
The GUI renders the scan progress bar, `N/M files` in the downloaded card, the
current file and counts; the table shows the scan percentage and file count.
Stop sends SIGTERM to the scan job as before, so cancel is the normal Stop
button. Final record has `percent 100` and the report path.

**Quarantine manager.** `guard.list_quarantine()`,
`restore_quarantine()`, `delete_quarantine()` walk
`.torrentguard-quarantine` folders (recursively when asked), read the sidecar
verdicts, and refuse path traversal. Restore puts the file back at its recorded
`relpath` under the download root with mode 0600 (never execute), refusing to
overwrite an existing file; delete removes data + sidecar. Exposed as
`torrentguard quarantine <dir> [--recursive] [--restore NAME|#]
[--delete NAME|#] [--restore-all|--delete-all] [--json]` and as
*Menu → Quarantine* (list, reason, restore/delete, refresh).

Tests: progress callback visits every file, list/restore/delete round-trip,
path-traversal refusal, recursive discovery, plus a CLI scan→list→restore
round-trip. Full suite: **219 tests pass**.

## 21. Verification, incremental scans, queue/schedule/watch, logs and cleanup

* **Incremental scan**: `ScanReport.cached`, a per-root
  `.torrentguard-reports/scan-cache.json` keyed by relpath with size/mtime_ns;
  `scan_download(incremental=True)` reuses unchanged verdicts (marked
  `cached`), writes the cache after every scan, and rescans changed files.
  CLI/GUI `--incremental`; test proves unchanged files are cached and a
  modified file is rescanned.
* **Hash verification**: `torrentguard verify <torrent> -d DIR` re-hashes wanted
  pieces with `Storage.recheck`, maps them to files, writes a
  `verify-*.json` report, stores counts on the job and returns 0/1 (code 1 is
  findings, accepted for jobs). GUI *More → Verify files*; test corrupts one
  piece and confirms the MISSING report/exit 1, and a clean run exits 0.
* **Queue**: `jobs.enqueue()`/`start_queued()`, queued jobs are active and not
  pruned; `max_active_downloads` queues extras, `AppState.process_queue()`
  starts them when slots free; GUI shows queued rows/counts, Pause all/Resume
  all. Tests cover enqueue/start and the limit.
* **Schedule**: `only_on_ac` + `night` gate new/queued download starts (existing
  running jobs are not interrupted); Settings → Downloads exposes both.
* **Watch folder**: `torrentguard watch DIR [-d DIR] [--interval N] [--once]`
  validates top-level `.torrent`/`.magnet` files after they stop growing,
  queues a download job, archives the source under `.torrentguard-watched/`.
  GUI *More → Watch folder*. Tests: queue+archive, magnet, invalid file,
  ignore subfolders, fresh-file settle pass.
* **Per-download scan toggle**: file picker checkbox → `--no-scan` when off,
  stored on the job.
* **Logs/cleanup/duplicates**: More → View log; Delete data + record (refuses
  running, stays inside the download folder); duplicate detection warns before
  re-adding the same torrent; non-download job failures notify.
* **Settings portability + shortcuts**: export/import JSON, Ctrl+O/Ctrl+N/
  Ctrl+,/F5; tray remains unavailable (AppIndicator typelib absent).

Full suite: **235 tests pass**.

## 22. Real malware scanning: every byte, no keygen false alarms

Two successive problems surfaced:

1. A 226-file scan had `clamav: clean` for every file, yet 32 clean DLLs were
   quarantined as `danger` and 174 Xbox `.rpf`/`.ttpf` files were warned as
   “unknown → caution”: type rules overrode the clean content result.
2. The “clean” claim was itself false for large files: ClamAV 1.5.4 silently
   skips files over **2 GiB** and assumes them clean. This folder contains 36
   files above 512 MB, including a 76 GB `levels.rpf`; they had never been
   inspected.

Fixes:

* **Full content coverage.** `clamav_max_file_mb` defaults to `0` — every
  regular file is scanned. Files below 2 GiB are batched; files above are read
  in **1.5 GiB chunks with a 64 MiB overlap** and scanned, so every byte is
  covered. The report records `content_scanned`, `not_scanned`,
  `chunked_files`, `workers` and `max_file_mb`; a file that ClamAV cannot
  inspect is never called clean.
* **¼ of the cores.** Four size-balanced ClamAV workers run in parallel on this
  16-core machine (`scan_workers=0` auto-selects `cpu_count//4`); `--workers N`
  overrides it. No timeout is imposed by default, so a 76 GB file can finish;
  Stop kills the job tree.
* **ClamAV content is the authority** for scanned files: clean content clears
  type/unknown heuristics. Clean executables/scripts become `type_warning`, not
  danger; unknown game data is safe. Structural findings (disguise, symlink,
  setuid, archive payloads, PDF JavaScript/actions) stay `danger`.
* **No keygen false alarms.** Confirmed malware-family signatures (`Trojan`,
  `Worm`, `Virus`, `Backdoor`, `Rootkit`, `Ransom`, ...) are quarantined.
  `Keygen`, `PUA`, `HackTool`, `Riskware`, `Unwanted`, `Tool.` and generic
  `Heuristics.*` names are recorded as `advisory`, kept, and never quarantined.
* **EICAR self-test** is folded into the same ClamAV batch; `clamav_verified`
  is recorded. If it fails, ClamAV results are discarded and the type rules
  apply fail-closed (scan amber). `doctor` runs the test too.
* **Cache version 3** rejects all older heuristic/clean verdicts, so the next
  incremental scan actually re-inspects the bytes.
* **Restore clean** (`quarantine --restore-clean`, GUI button) restores the 42
  old ClamAV-clean quarantine entries; the GUI labels them `clean`.

Evidence: a real scan of a temp folder with a clean DLL, `.rpf`, keygen and
EICAR reports `content scan 4/4 · scan workers 4 · not scanned 0 · danger 1`
(EICAR) with the clean DLL/keygen/`.rpf` kept. A chunk-boundary test embeds a
marker across a chunk edge and detects it; a 120 MB file is no longer skipped
by default. The GUI clean scan shows `0 malware · 32 type warnings · ClamAV
self-test ok`, and the quarantine dialog shows the ClamAV column and Restore
clean. **256 tests pass.**

Known limits: ClamAV is signature/heuristic based, not semantic execution; a
chunked >2 GiB file loses container context across chunk boundaries (every
byte is still scanned); a 200 GB folder takes hours; no antivirus is 100%.

## 23. Live per-file scanning, scan-CPU control, icon and UI polish

* **Live scanner** (`livescan.py`): while the download runs, a feeder watches
  `engine.have`; when every piece overlapping a file is verified, the file is
  queued to a daemon scanner. It batches up to 32 files (2 s coalescing), runs
  ClamAV once per batch on the selected workers, applies the policy immediately
  (quarantine/strip), and stores the verdict. Downloading never blocks.
  The final `scan_download` receives those verdicts as `prescanned` and only
  scans leftovers; `pre-scanned` appears in the report/CLI.
* **Completion math**: a file is complete only when *all* pieces overlapping
  its byte range are in `have`, so a piece shared with the next file cannot
  cause a premature scan. Resume/partial torrents work the same way.
* **Fast-download bug found and fixed**: the feeder task was cancelled as soon
  as the fast engine finished, losing the last files (`pre-scanned: 0`). It is
  now awaited for up to 5 s so `engine.done` is observed and every completed
  file is handed over. Regression assertion: magnet download must print
  `live scan:`.
* **Scan CPU control**: `scan_workers` (0 = automatic) and `scan_adaptive` are
  in Settings → Downloads and in the CLI: `--workers N` / `--no-adaptive`.
  Automatic is a quarter of the cores (4 on this 16-core machine), halves under
  moderate load, and drops to **1 worker when load ≥ 45 % of cores**. The
  setting covers live, final, manual scans and post-download scans. A manual
  count overrides the load heuristic.
* **UI polish without behaviour changes**: outer icon corners are now genuinely
  transparent and rounded (stdlib PNG rewrite, sizes 512/256/64/32; square
  backup kept), plus an empty-state card, tooltips for toolbar/health/table,
  a separator under the toolbar, and a clearer scan-thread hint. Layout,
  job handling, buttons and window fitting are unchanged.
* **Magnet dialog rebuilt**: the old fixed 720x150 dialog clipped its own
  entry/actions. The new one uses a header icon/accent strip, a bordered
  multi-line magnet field, a status line, and a footer that is gridded
  independently of the expanding body — Add/Cancel are visible at open.
  **Paste from clipboard** button reads the clipboard; right-click on the field
  offers Paste/Cut/Copy/Select all; long magnets wrap; the dialog is resizable
  with a 620x290 minimum. Verified by invoking the Paste button with a test
  clipboard value (`magnet:?xt=urn:btih:abc123&dn=Test`) and reading the field
  back; screenshot updated at `docs/screenshots/magnet.png`.
* **Evidence**: 258 tests pass; a real two-file download printed `live scan: 2
  file(s) already checked`, final `safe 2 · content scan 2/2 · pre-scanned 2`;
  the empty-state and scan-thread settings screenshots were rendered and read
  back; `_save` persisted `scan_workers=4, scan_adaptive=False`.

## 24. Control systemization, teal visual pass, stress tests and packages

**Direction.** Quiet graphite instrument panel, one teal accent taken from the
shield, one primary action per area, everything secondary in grouped menus.
Sentence-case labels, quieter health strip, 4/8/12/16 spacing, hairline panel
border.

**Control system.** The main window went from ten visible actions to five:
Add torrent, Paste magnet, Menu, one contextual job action, Actions. All former
buttons (Resume/Pause/Restart/Stop/Share) and every old More item live in the
Actions menu, grouped by job/inspect/share/bulk/cleanup. Settings, scan folder,
watch folder, quarantine and help moved into the app Menu. The preflight
dialog's three selection buttons became a single **Select ▾** menu; the magnet
Toplevel became an opaque in-window modal after a real Tk/X11 stacking hole was
reproduced (main controls showed through the window). The magnet modal also
hides stale tooltips and binds Escape on every control.

**Testing.** 275 tests pass (268 baseline + 6 stress + contextual-action test).
Stress coverage: rapid pause/resume/restart/stop storm with process cleanup,
malformed/JSON-list job records, 120-job queue storm, truncated torrent,
garbage magnet and path-escape input. GUI smoke built help/settings/quarantine/
log/peers/file-select/magnet windows successfully; `--selftest` reports 57
widgets; main states rendered at 1280×800 and the fitted 976×708 window at
1024×768. Context labels were verified for queued→Resume, done→Open folder,
paused→Resume, running→Pause.

**Final visual refinement.** The generated banner was replaced by a flat
brand header (rounded icon, wordmark, save destination, version), the UI font
is Cantarell, buttons are flat with a single teal primary, the health strip is
dots plus muted text, table headers/rows were rebalanced, telemetry cards lost
their boxes, save-path and status-badge updates were wired live, and the
native white form controls/scrollbars were restyled for dark mode. Live speed
is now the focal 22 pt teal figure, the active-download bar uses the same teal
signal, the job state is a dot+text rather than a button-like chip, the native
Treeview field border was removed while keeping headings, and the empty graph
strip is a deliberate "Live speed / waiting for samples" telemetry area. The
empty state hides the table header/scrollbar entirely. These changes are presentation-only: 275 tests still pass, GUI smoke
builds all dialogs, and `--selftest` reports 86 widgets.

**Themes.** Added **Linen**, a warm paper surface with deep forest ink, muted
brass warnings and no cold blue; it is the new default for fresh settings and
is now active on this machine. A one-time theme migration changes an unchosen
old Daylight default to Linen, even if the previous running process writes its
old settings on exit; choosing any theme sets `theme_chosen` and prevents
further migration. Appearance no longer relies on a bare
dropdown: five clickable swatches preview each palette (surface, secondary,
accent) and apply immediately. Dark themes remain selectable. Theme tests pass
for every palette; GUI self-test grew to 87 widgets and the settings dialog to
112.

**Colour-only themes.** The three former anime themes are now Rose, Indigo
and Sage, with the same colour relationships but no character art or image
assets. Ember, Plum, Ocean, Sand and Porcelain were added, then vivid Neon,
Cyber, Ultraviolet, Acid, Solar, Candy and Cobalt, for twenty palettes total. Appearance shows palette-only swatches and a dropdown; no
backdrop or skin code remains in the GUI.

**Packages.** `tools/make_release.sh` produced:
`TorrentGuard-0.1.0-steamos.run` (166 MB, vendored ClamAV included),
`TorrentGuard-0.1.0-steamos.tar.gz`, and
`TorrentGuard-0.1.0-windows-source.zip`. The SteamOS `.run` was installed in a
temporary HOME: install rc 0, installed `--version` 0.1.0, `doctor` found the
**installed** ClamAV path (wrapper isolation fixed with `python -P`), desktop
entry mode 755, installed `--selftest` OK, uninstall rc 0. The Windows zip is a
source installer/build kit only; it was not run because this host is Linux and
the code still has POSIX-only layers. No Windows `.exe` is claimed.

## 25. Incident during verification

While cleaning up the headless test compositor, a pattern-match killed the
desktop session's own `kwin_wayland`/`Xwayland` instead of only the test ones.
The session recovered on its own (sddm relaunched Plasma within seconds; no
files were touched). The lesson is recorded in memory: never `pkill -f` a
pattern that appears in the calling script; use PID files and match `argv[0]`.
