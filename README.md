# TorrentGuard

A torrent client that **only downloads** by default, never uploads a single byte
unless you explicitly share one specific torrent, opens
**no network port**, verifies every block cryptographically, and inspects what
it downloaded before you can run anything.

It is written from scratch in plain Python (standard library only). There is
no libtorrent, no bundled binary, no third-party dependency to trust: the whole
codebase is ~4,000 lines you can read.

```
  ┌──────────────────────────────────────────────────────────────┐
  │  .torrent ──► preflight ──► download ──► verify ──► scan     │
  │              (risk map)    (no upload)  (SHA-1)   (firewall) │
  └──────────────────────────────────────────────────────────────┘
```

---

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
| **Known malware** | Optional ClamAV integration (one batched pass per download, works with a root-less vendored engine — see below). |
| **Symlinks planted by a torrent** | Writes use `O_NOFOLLOW`; symlinks in the download are removed and reported. |

## What it can *not* do (read this)

* **No antivirus is 100 %.** The guard is a policy firewall (type, structure,
  behaviour), not a signature engine. Install ClamAV and it is used
  automatically (see below), but a determined, freshly written payload in a
  format you open anyway can still be dangerous.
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
* **No upload by default.** The download engine still never uploads. Uploading
  requires you to opt in **per torrent** (the "Share after download" switch or
  `torrentguard seed`), and that runs a separate, sandboxed seeder that only
  serves that torrent's hash-verified pieces. Because it never listens for
  incoming connections, sharing reach is narrower than a classic seeder: it
  serves the peers it finds, but peers cannot connect to it. Private trackers
  that require a listening port will still not be satisfied.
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

![TorrentGuard preflight window](docs/screenshots/preflight.png)

* Open a `.torrent` **or paste a magnet link** (metadata is fetched from peers
  and verified against the link's info hash before the preflight is shown).
* You get a **preflight**: every file with a `safe` / `warn` / **`BLOCK`** badge
  *before* anything downloads. Click a row to include or exclude it.
* `Download now` — progress, peers, rate, ETA, plus a log.
* When it finishes it scans the folder, quarantines anything dangerous, strips
  execute bits, and writes a JSON report.
* Interrupted downloads **resume**: verified pieces are recorded in
  `.torrentguard-state/` and reused next time (`--recheck` re-hashes the files
  instead of trusting that record).

Settings live in their own window with three tabs — speed limits, sharing, and
background jobs:

![settings window](docs/screenshots/settings.png)

| Downloading | Finished (scan result included) |
|---|---|
| ![in progress](docs/screenshots/downloading.png) | ![complete](docs/screenshots/complete.png) |

A magnet link resolves through real peers, then gets the same preflight:

![magnet preflight](docs/screenshots/magnet.png)

## Sharing a torrent (optional, per torrent)

Uploading is off by default and is **never a global switch**. After a download
finishes you can share that one torrent:

* in the app: tick **"Share this torrent after it finishes (upload — sandboxed,
  this torrent only)"**, or use **Settings… → Sharing** to point at a finished
  `.torrent` and its folder;
* in the CLI: `torrentguard seed my.torrent --share ~/Downloads/TorrentGuard/my-torrent --limit 500`

What the seeder does and does not do:

| | |
|---|---|
| Serves | only pieces whose SHA-1 matches the torrent, re-checked from disk |
| Opens | **no listening port** — it dials peers itself (peers cannot connect in) |
| Uploads | only the torrent you named; nothing else is readable by it |
| Isolation | runs under `bubblewrap` with **only the share folder visible, read-only**, plus the app code and network; `$HOME`, other projects and keys are invisible (`--isolated`) |
| Limit | `--limit KiB/s`, and one slot per peer with 8 peers by default |
| Stop | Settings → Background → Stop, or `torrentguard jobs stop <id>` |

The sandbox is process isolation for the same user, not a virtual machine: it
stops the seeder from reading anything outside the shared folder, but it is not
a defence against kernel-level attacks. Files shared are the files you point it
at.

## Speed limits and background running

```bash
# download limit (KiB/s) — 0 means unlimited
torrentguard download big.torrent --max-download 500

# run without a window; keep downloading after the app closes
torrentguard download big.torrent --detach
torrentguard jobs                 # list background downloads and shares
torrentguard jobs stop <id>       # stop one
```

In the app: **Settings… → Speed limits** sets the download and upload caps, and
**Start in background** detaches the current download. Background jobs write
logs under `~/.local/state/torrentguard/logs/` and a JSON record each, so they
survive closing the window.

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

The whole download is scanned in **one** ClamAV pass (loading 100 MB of
signatures costs seconds, so batching matters): measured **7.4 s for 41 files**
versus ~280 s file-by-file. Anything ClamAV flags is quarantined at mode
`0000`, whatever its name says.

If no ClamAV is present the type firewall and quarantine still work; the
scanner is additive. Set `TORRENTGUARD_DISABLE_CLAMAV=1` to force it off.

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
  appstate.py    UI-independent application logic (fully tested)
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

133 tests, hermetic by default: they build real `.torrent` files, run a real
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

## Legal

Use it for content you are allowed to download. It is a general BitTorrent
client; what you fetch is your responsibility, and private trackers will not
tolerate a client that never uploads.
