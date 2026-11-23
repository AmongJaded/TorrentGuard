"""Tkinter GUI: a manager for background download/share jobs.

The main window shows **downloads**, not file lists.  Adding a torrent or a
magnet opens a one-time file-selection dialog (safe mode pre-ticks the safe
files and leaves executables unticked), then the work is handed to a detached
job so the window can be closed without interrupting anything.
"""

from __future__ import annotations

import os
import shutil
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import guard, netshield
from .appstate import AppState, Phase, Settings, human, human_time

BG = "#14161a"
PANEL = "#1d2027"
FG = "#e8e9ec"
MUTED = "#8d93a1"
OK = "#3ec46b"
WARN = "#e2b13c"
BAD = "#e5534b"
ACCENT = "#4c8dff"


class TorrentGuardGUI:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.state = AppState()
        self.state.on_change = self._schedule
        self._dirty = True
        self._job_sig: tuple = ()
        self._log_len = 0
        self._jobs: dict[str, dict] = {}
        self._resolving_since = 0.0
        self._build()
        self.state.log("ready — add a .torrent or paste a magnet link")
        self.root.after(600, self._tick)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # -- styling ---------------------------------------------------------
    def _apply_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(".", background=BG, foreground=FG, fieldbackground=PANEL,
                        font=("DejaVu Sans", 11))
        style.configure("TFrame", background=BG)
        style.configure("Panel.TFrame", background=PANEL)
        style.configure("TLabel", background=BG, foreground=FG)
        style.configure("Muted.TLabel", background=BG, foreground=MUTED)
        style.configure("Panel.TLabel", background=PANEL, foreground=FG)
        style.configure("PanelMuted.TLabel", background=PANEL, foreground=MUTED)
        style.configure("Title.TLabel", background=BG, foreground=FG,
                        font=("DejaVu Sans", 20, "bold"))
        style.configure("Sub.TLabel", background=BG, foreground=MUTED)
        style.configure("JobTitle.TLabel", background=PANEL, foreground=FG,
                        font=("DejaVu Sans", 14, "bold"))
        style.configure("TButton", padding=(10, 6), background="#262a33",
                        foreground=FG, bordercolor="#343945")
        style.map("TButton",
                  background=[("active", "#323845"), ("pressed", "#1b1f27")],
                  foreground=[("disabled", "#5c6270")])
        style.configure("Accent.TButton", padding=(12, 7), background=ACCENT,
                        foreground="#0b0d10",
                        font=("DejaVu Sans", 11, "bold"))
        style.map("Accent.TButton",
                  background=[("active", "#77a7ff"), ("pressed", "#3a72d6")])
        style.configure("Panel.TCheckbutton", background=PANEL, foreground=FG)
        style.map("Panel.TCheckbutton",
                  background=[("active", PANEL)],
                  foreground=[("disabled", "#5c6270")])
        style.configure("TCheckbutton", background=BG, foreground=FG)
        style.configure("Treeview", background=PANEL, fieldbackground=PANEL,
                        foreground=FG, rowheight=26, borderwidth=0)
        style.configure("Treeview.Heading", background="#262a33", foreground=FG,
                        font=("DejaVu Sans", 10, "bold"))
        style.map("Treeview", background=[("selected", "#2b3a55")])
        style.configure("TProgressbar", background=OK, troughcolor="#0f1115",
                        bordercolor=PANEL, lightcolor=OK, darkcolor=OK,
                        borderwidth=0)
        style.configure("TNotebook", background=BG, bordercolor="#2a2e38",
                        tabmargins=(2, 4, 2, 0))
        style.configure("TNotebook.Tab", background=PANEL, foreground=MUTED,
                        padding=(16, 7), font=("DejaVu Sans", 10, "bold"))
        style.map("TNotebook.Tab",
                  background=[("selected", "#2b3a55")],
                  foreground=[("selected", FG)])
        style.configure("TEntry", fieldbackground="#0f1115", foreground=FG,
                        insertcolor=FG)

    # -- construction ----------------------------------------------------
    def _build(self) -> None:
        self.root.title("TorrentGuard — downloads")
        self.root.configure(bg=BG)
        self.root.geometry("1180x760")
        self.root.minsize(900, 600)
        self._apply_styles()

        outer = ttk.Frame(self.root, padding=14)
        outer.pack(fill="both", expand=True)

        head = ttk.Frame(outer)
        head.pack(fill="x")
        ttk.Label(head, text="TorrentGuard", style="Title.TLabel").pack(side="left")
        ttk.Label(head, text="   download-only · hash-verified · malware firewall",
                  style="Sub.TLabel").pack(side="left", pady=(8, 0))
        self._badge_labels: list[tk.Label] = []
        self.badges = ttk.Frame(outer)
        self.badges.pack(fill="x", pady=(6, 0))

        # toolbar
        bar = ttk.Frame(outer)
        bar.pack(fill="x", pady=(12, 8))
        ttk.Button(bar, text="＋ Add torrent…", style="Accent.TButton",
                   command=self._add_torrent).pack(side="left")
        ttk.Button(bar, text="Paste magnet…", command=self._paste_magnet).pack(
            side="left", padx=(8, 0))
        ttk.Button(bar, text="Settings…", command=self._open_settings).pack(
            side="left", padx=(8, 0))
        ttk.Button(bar, text="Scan download folder",
                   command=self._scan_folder).pack(side="left", padx=(8, 0))
        self.active_label = ttk.Label(bar, text="", style="Muted.TLabel")
        self.active_label.pack(side="right")

        # jobs table
        jobs_frame = ttk.Frame(outer, style="Panel.TFrame", padding=(10, 8))
        jobs_frame.pack(fill="both", expand=True)
        top = ttk.Frame(jobs_frame, style="Panel.TFrame")
        top.pack(fill="x")
        ttk.Label(top, text="Downloads", style="Panel.TLabel",
                  font=("DejaVu Sans", 12, "bold")).pack(side="left")
        ttk.Button(top, text="Stop", command=self._stop_selected).pack(side="right")
        ttk.Button(top, text="Open folder",
                   command=self._open_folder).pack(side="right", padx=6)
        ttk.Button(top, text="Peers…", command=self._peers_selected).pack(
            side="right", padx=6)
        ttk.Button(top, text="Share", command=self._share_selected).pack(
            side="right", padx=6)
        ttk.Button(top, text="Remove", command=self._remove_selected).pack(
            side="right", padx=6)
        ttk.Button(top, text="Clear finished",
                   command=self._clear_finished).pack(side="right", padx=6)

        wrap = ttk.Frame(jobs_frame, style="Panel.TFrame")
        wrap.pack(fill="both", expand=True, pady=(8, 0))
        self.tree = ttk.Treeview(
            wrap, columns=("kind", "name", "status", "percent", "speed", "peers",
                           "downloaded", "added"),
            show="headings", selectmode="browse", height=10)
        for col, label, width in (
                ("kind", "Kind", 70), ("name", "Name", 300), ("status", "Status", 90),
                ("percent", "%", 70), ("speed", "Speed", 100),
                ("peers", "Peers", 70), ("downloaded", "Downloaded", 110),
                ("added", "Added", 80)):
            self.tree.heading(col, text=label)
            self.tree.column(col, width=width,
                             anchor="w" if col == "name" else "center")
        scroll = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._select_changed())

        # details
        details = ttk.Frame(outer, style="Panel.TFrame", padding=12)
        details.pack(fill="x", pady=(8, 0))
        self.job_title = ttk.Label(details, text="No download selected",
                                   style="JobTitle.TLabel")
        self.job_title.pack(anchor="w")
        self.job_status = ttk.Label(details, text="", style="PanelMuted.TLabel")
        self.job_status.pack(anchor="w", pady=(2, 6))
        self.progress = ttk.Progressbar(details, mode="determinate", maximum=100)
        self.progress.pack(fill="x")
        self.spark = tk.Canvas(details, height=54, bg="#0f1115",
                               highlightthickness=0)
        self.spark.pack(fill="x", pady=(8, 0))

        # log
        logframe = ttk.Frame(outer, style="Panel.TFrame", padding=8)
        logframe.pack(fill="x", pady=(8, 0))
        self.log_text = tk.Text(logframe, height=5, bg="#0f1115", fg=MUTED,
                                relief="flat", font=("DejaVu Sans Mono", 9),
                                insertbackground=FG, wrap="word")
        log_scroll = ttk.Scrollbar(logframe, orient="vertical",
                                   command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        log_scroll.pack(side="right", fill="y")

        self._refresh_badges()
        self._refresh_jobs()

    # -- polling ---------------------------------------------------------
    def _schedule(self) -> None:
        self._dirty = True

    def _tick(self) -> None:
        try:
            self._refresh_jobs()
            self._refresh_log()
            if self._dirty:
                self._dirty = False
                self._refresh_badges()
        finally:
            try:
                self.root.after(900, self._tick)
            except tk.TclError:
                pass

    def _refresh_badges(self) -> None:
        clam = guard.find_clamscan()
        try:
            audit = netshield.audit()
            no_port = audit.get("no_listener", True)
        except Exception:
            no_port = True
        shares = [job for job in self._jobs.values()
                  if job.get("kind") == "seed" and job.get("status") == "running"]
        badges = [
            ("no upload" if not shares else f"sharing {len(shares)}", True),
            ("no open port", no_port),
            ("hash-verified", True),
            ("ClamAV on" if clam else "heuristics only", bool(clam)),
            ("sandboxed" if shutil.which("bwrap") else "no sandbox",
             bool(shutil.which("bwrap"))),
            ("VPN off" if not self.state.settings.vpn_iface
             else f"VPN {self.state.settings.vpn_iface}", True),
        ]
        if len(badges) != len(self._badge_labels):
            for label in self._badge_labels:
                label.destroy()
            self._badge_labels = []
            for _text, _ok in badges:
                label = tk.Label(self.badges, font=("DejaVu Sans", 10, "bold"),
                                 bg=PANEL, fg=OK, padx=8, pady=3)
                label.pack(side="left", padx=3)
                self._badge_labels.append(label)
        for label, (text, ok) in zip(self._badge_labels, badges):
            label.configure(text=f" {text} ", fg=OK if ok else WARN)

    def _refresh_jobs(self) -> None:
        try:
            fetched = self.state.jobs()
        except Exception:
            fetched = []
        self._jobs = {job["id"]: job for job in fetched}
        signature = tuple(
            (job["id"], job.get("status"), round(job.get("percent", 0), 1),
             int(job.get("rate", 0) // 1024), job.get("peers", 0))
            for job in fetched)
        if signature != self._job_sig:
            self._job_sig = signature
            selected = self.tree.selection()[0] if self.tree.selection() else ""
            self.tree.delete(*self.tree.get_children())
            for job in fetched:
                self.tree.insert(
                    "", "end", iid=job["id"],
                    values=(job.get("kind", "?"),
                            job.get("label", "?"),
                            job.get("status", "?"),
                            f"{job.get('percent', 0):.1f}%"
                            if job.get("kind") == "download" else "-",
                            f"{human(job.get('rate', 0))}/s"
                            if job.get("status") == "running" else "-",
                            job.get("peers", "-"),
                            human(job.get("downloaded", 0)),
                            _age(job.get("started", 0))))
            if selected and selected in self._jobs:
                self.tree.selection_set(selected)
            elif fetched:
                self.tree.selection_set(fetched[0]["id"])
        active = sum(1 for job in fetched if job.get("status") == "running")
        self.active_label.configure(
            text=f"{active} running · {len(fetched)} total")
        self._refresh_details()

    def _selected_job(self) -> dict | None:
        selection = self.tree.selection()
        if not selection:
            return None
        return self._jobs.get(selection[0])

    def _select_changed(self) -> None:
        self._refresh_details()

    def _refresh_details(self) -> None:
        job = self._selected_job()
        if not job:
            self.job_title.configure(text="No download selected")
            self.job_status.configure(text="add a torrent to start")
            self.progress.configure(value=0)
            self._draw_sparkline([])
            return
        self.job_title.configure(
            text=f"{job.get('label', '?')}   ·   {job.get('status', '?')}")
        if job.get("kind") == "download":
            text = self.state.job_progress_text(job)
            if job.get("files"):
                text += f"   ·   {job['files']} file(s)"
        elif job.get("kind") == "seed":
            text = (f"sharing · {human(job.get('uploaded', 0))} uploaded · "
                    f"{job.get('peers', 0)} peer(s) · "
                    f"{job.get('slots', 0)} slot(s)")
        else:
            text = job.get("status", "")
        self.job_status.configure(text=text)
        percent = 0.0
        if job.get("kind") == "download":
            percent = float(job.get("percent", 0) or 0)
            if job.get("status") == "done":
                percent = 100.0
        self.progress.configure(value=percent)
        self._draw_sparkline(job.get("rate_history") or [])

    def _draw_sparkline(self, history: list) -> None:
        self.spark.delete("all")
        width = max(10, self.spark.winfo_width())
        height = max(10, self.spark.winfo_height())
        self.spark.create_line(0, height - 1, width, height - 1,
                               fill="#262a33")
        if not history:
            self.spark.create_text(8, height // 2, anchor="w",
                                   text="speed graph appears while downloading",
                                   fill="#4b5261", font=("DejaVu Sans", 9))
            return
        peak = max(max(history), 1)
        step = width / max(1, len(history) - 1)
        points = []
        for index, value in enumerate(history):
            x = index * step
            y = height - 3 - (value / peak) * (height - 8)
            points.extend([x, y])
        if len(points) >= 4:
            self.spark.create_line(*points, fill=OK, width=2, smooth=True)
        self.spark.create_text(width - 6, 8, anchor="e",
                               text=f"peak {human(peak)}/s", fill=MUTED,
                               font=("DejaVu Sans", 9))

    def _refresh_log(self) -> None:
        lines = self.state.log_lines
        if len(lines) != self._log_len:
            self._log_len = len(lines)
            self.log_text.delete("1.0", "end")
            self.log_text.insert("1.0", "\n".join(lines[-200:]))
            self.log_text.see("end")

    # -- adding downloads ------------------------------------------------
    def _add_torrent(self) -> None:
        path = filedialog.askopenfilename(
            title="Open a .torrent",
            filetypes=[("Torrent files", "*.torrent"), ("All files", "*.*")])
        if path:
            self._begin(path)

    def _paste_magnet(self) -> None:
        dialog = tk.Toplevel(self.root)
        dialog.title("Paste a magnet link")
        dialog.configure(bg=BG)
        dialog.geometry("720x150")
        dialog.transient(self.root)
        dialog.grab_set()
        ttk.Label(dialog, text="Magnet link", style="TLabel").pack(
            anchor="w", padx=14, pady=(14, 4))
        var = tk.StringVar()
        entry = tk.Entry(dialog, textvariable=var, bg="#0f1115", fg=FG,
                         insertbackground=FG, relief="flat",
                         highlightthickness=1, highlightbackground="#2a2e38",
                         font=("DejaVu Sans", 10))
        entry.pack(fill="x", padx=14, ipady=5)
        entry.focus_set()

        def submit() -> None:
            text = var.get().strip()
            dialog.destroy()
            if text:
                self._begin(text)

        row = ttk.Frame(dialog)
        row.pack(fill="x", padx=14, pady=12)
        ttk.Button(row, text="Add", style="Accent.TButton",
                   command=submit).pack(side="right")
        ttk.Button(row, text="Cancel", command=dialog.destroy).pack(
            side="right", padx=6)
        entry.bind("<Return>", lambda _e: submit())

    def _begin(self, source: str) -> None:
        ok = self.state.resolve(source)
        if not ok:
            messagebox.showerror("TorrentGuard", self.state.error or "cannot open")
            return
        if self.state.phase == Phase.SELECTING:
            self._open_file_dialog()
            return
        self._wait_for_selection()

    def _wait_for_selection(self) -> None:
        if self.state.phase == Phase.SELECTING:
            self._open_file_dialog()
        elif self.state.phase == Phase.ERROR:
            messagebox.showerror("TorrentGuard",
                                 self.state.error or "cannot resolve magnet")
        else:
            self.root.after(350, self._wait_for_selection)

    def _open_file_dialog(self) -> None:
        dialog = FileSelectDialog(self.root, self.state)
        self.root.wait_window(dialog)
        if dialog.started and dialog.job_id:
            self._refresh_jobs()
            if dialog.job_id in self._jobs:
                self.tree.selection_set(dialog.job_id)
            self.state.phase = Phase.RUNNING
            self._dirty = True

    # -- job actions -----------------------------------------------------
    def _stop_selected(self) -> None:
        job = self._selected_job()
        if job and job.get("status") == "running":
            if messagebox.askyesno("TorrentGuard",
                                   f"Stop “{job.get('label', '')}”?"):
                self.state.stop_job(job["id"])
                self._refresh_jobs()

    def _clear_finished(self) -> None:
        self.state.clear_finished()
        self._job_sig = ()
        self._refresh_jobs()

    def _remove_selected(self) -> None:
        job = self._selected_job()
        if job:
            self.state.remove_job(job["id"])
            self._job_sig = ()
            self._refresh_jobs()

    def _open_folder(self) -> None:
        self.state.open_folder(self._selected_job())

    def _share_selected(self) -> None:
        job = self._selected_job()
        if not job:
            return
        if job.get("status") != "done":
            messagebox.showinfo("TorrentGuard",
                                "Sharing is available for finished downloads.")
            return
        job_id = self.state.share_job(job)
        if job_id:
            self._refresh_jobs()
            self.tree.selection_set(job_id)

    def _peers_selected(self) -> None:
        job = self._selected_job()
        if not job:
            return
        PeersDialog(self.root, job)

    def _scan_folder(self) -> None:
        self.state.scan_folder()
        self._refresh_jobs()

    def _open_settings(self) -> None:
        SettingsWindow(self.root, self.state, self)

    def _on_close(self) -> None:
        running = sum(1 for job in self._jobs.values()
                      if job.get("status") == "running")
        if running:
            if not messagebox.askyesno(
                    "TorrentGuard",
                    f"{running} job(s) are still running in the background.\n\n"
                    "Close the window anyway? They keep running; reopen "
                    "TorrentGuard to see them."):
                return
        self.root.destroy()


def _age(started: float) -> str:
    if not started:
        return "-"
    import time
    seconds = max(0, int(time.time() - started))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    return f"{seconds // 3600}h"


class FileSelectDialog(tk.Toplevel):
    """One-time file picker for a torrent/magnet before it starts downloading."""

    def __init__(self, parent: tk.Misc, state: AppState) -> None:
        super().__init__(parent)
        self.state = state
        self.started = False
        self.job_id = ""
        meta = state.meta
        self.title("Choose files to download")
        self.configure(bg=BG)
        self.geometry("980x620")
        self.transient(parent)
        self.grab_set()

        head = ttk.Frame(self, style="Panel.TFrame", padding=12)
        head.pack(fill="x")
        name = meta.name if meta else "?"
        total = human(meta.total_length) if meta else "?"
        self.header = ttk.Label(head, text=f"{name}   ·   {total}",
                                style="JobTitle.TLabel")
        self.header.pack(anchor="w")
        if meta:
            counts = meta.risk_summary()["counts"]
            ttk.Label(head,
                      text=f"safe {counts['safe']} · caution {counts['caution']} "
                           f"· danger {counts['danger']}  —  executable/script "
                           f"files start unticked (safe mode)",
                      style="PanelMuted.TLabel").pack(anchor="w", pady=(2, 0))

        table = ttk.Frame(self, style="Panel.TFrame", padding=(12, 8))
        table.pack(fill="both", expand=True)
        bar = ttk.Frame(table, style="Panel.TFrame")
        bar.pack(fill="x")
        ttk.Button(bar, text="Safe only",
                   command=lambda: self._bulk("safe")).pack(side="left")
        ttk.Button(bar, text="All",
                   command=lambda: self._bulk("all")).pack(side="left", padx=6)
        ttk.Button(bar, text="None",
                   command=lambda: self._bulk("none")).pack(side="left")
        self.totals = ttk.Label(bar, text="", style="PanelMuted.TLabel")
        self.totals.pack(side="right")

        wrap = ttk.Frame(table, style="Panel.TFrame")
        wrap.pack(fill="both", expand=True, pady=(8, 0))
        self.tree = ttk.Treeview(wrap, columns=("take", "risk", "file", "size"),
                                 show="headings", selectmode="browse")
        for col, label, width in (("take", "Take", 60), ("risk", "Risk", 80),
                                  ("file", "File", 700), ("size", "Size", 100)):
            self.tree.heading(col, text=label)
            self.tree.column(col, width=width,
                             anchor="center" if col != "file" else "w")
        scroll = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.tag_configure("danger", foreground=BAD)
        self.tree.tag_configure("caution", foreground=WARN)
        self.tree.tag_configure("safe", foreground=FG)
        self.tree.tag_configure("off", foreground="#5c6270")
        self.tree.bind("<ButtonRelease-1>", self._clicked)

        foot = ttk.Frame(self, style="Panel.TFrame", padding=12)
        foot.pack(fill="x")
        self.start_btn = ttk.Button(foot, text="Download selected",
                                    style="Accent.TButton", command=self._start)
        self.start_btn.pack(side="right")
        ttk.Button(foot, text="Cancel", command=self.destroy).pack(
            side="right", padx=8)
        self.note = ttk.Label(foot, text="", style="PanelMuted.TLabel")
        self.note.pack(side="left")
        self._fill()

    def _fill(self) -> None:
        self.tree.delete(*self.tree.get_children())
        for row in self.state.rows:
            if row.risk == 2:
                tag = "danger"
            elif row.risk == 1:
                tag = "caution"
            elif row.selected:
                tag = "safe"
            else:
                tag = "off"
            self.tree.insert("", "end", iid=str(row.number),
                             values=(row.mark, row.badge, row.relpath,
                                     human(row.size)), tags=(tag,))
        self._update_totals()

    def _clicked(self, event) -> None:
        item = self.tree.identify_row(event.y)
        if item:
            self.state.toggle_row(int(item))
            row = next(r for r in self.state.rows if r.number == int(item))
            self.tree.set(item, "take", row.mark)
            self._fill()

    def _bulk(self, what: str) -> None:
        if what == "safe":
            self.state.select_safe_only()
        elif what == "all":
            self.state.select_all(True)
        else:
            self.state.select_all(False)
        self._fill()

    def _update_totals(self) -> None:
        selected = len(self.state.selected_rows())
        self.totals.configure(
            text=f"{selected}/{len(self.state.rows)} selected · "
                 f"{human(self.state.selected_bytes())}")
        danger = self.state.danger_selected()
        if danger:
            self.note.configure(
                text=f"{danger} executable/script file(s) ticked explicitly")
        else:
            self.note.configure(text="")
        ok, reason = self.state.can_start()
        self.start_btn.configure(state="normal" if ok else "disabled")
        if not ok:
            self.note.configure(text=reason)

    def _start(self) -> None:
        ok, reason = self.state.can_start()
        if not ok:
            messagebox.showinfo("TorrentGuard", reason)
            return
        self.job_id = self.state.start_download()
        self.started = bool(self.job_id)
        if not self.started:
            messagebox.showerror("TorrentGuard",
                                 self.state.error or "could not start download")
            return
        self.destroy()


class PeersDialog(tk.Toplevel):
    def __init__(self, parent: tk.Misc, job: dict) -> None:
        super().__init__(parent)
        self.title(f"Peers — {job.get('label', '')}")
        self.configure(bg=BG)
        self.geometry("620x420")
        peers = job.get("peers_detail") or []
        ttk.Label(self, text=f"{len(peers)} peer(s) connected",
                  style="TLabel").pack(anchor="w", padx=12, pady=(12, 6))
        wrap = ttk.Frame(self, style="Panel.TFrame", padding=8)
        wrap.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        tree = ttk.Treeview(wrap, columns=("addr", "down", "choked", "pending"),
                            show="headings")
        for col, label, width in (("addr", "Peer", 240), ("down", "Received", 110),
                                  ("choked", "Choking us", 100),
                                  ("pending", "Requests", 90)):
            tree.heading(col, text=label)
            tree.column(col, width=width, anchor="w")
        for peer in peers:
            tree.insert("", "end", values=(
                peer.get("addr", "?"), human(peer.get("downloaded", 0)),
                "yes" if peer.get("choked") else "no",
                peer.get("pending", 0)))
        tree.pack(fill="both", expand=True)


class SettingsWindow(tk.Toplevel):
    def __init__(self, parent: tk.Misc, state: AppState, app: TorrentGuardGUI) -> None:
        super().__init__(parent)
        self.state = state
        self.app = app
        self.title("TorrentGuard — settings")
        self.configure(bg=BG)
        self.geometry("840x580")
        nb = ttk.Notebook(self)
        self.nb = nb
        nb.pack(fill="both", expand=True, padx=12, pady=12)
        self._build_limits(nb)
        self._build_sharing(nb)
        self._build_background(nb)

    # limits -------------------------------------------------------------
    def _build_limits(self, nb: ttk.Notebook) -> None:
        tab = ttk.Frame(nb, style="Panel.TFrame", padding=16)
        nb.add(tab, text="Speed limits")
        s = self.state.settings
        self.dl_var = tk.StringVar(value=f"{s.max_download_kbps:g}")
        self.ul_var = tk.StringVar(value=f"{s.max_upload_kbps:g}")
        ttk.Label(tab, text="Download limit", style="Panel.TLabel").grid(
            row=0, column=0, sticky="w", pady=6)
        ttk.Entry(tab, textvariable=self.dl_var, width=12).grid(
            row=0, column=1, sticky="w", padx=8)
        ttk.Label(tab, text="KiB/s (0 = unlimited)",
                  style="PanelMuted.TLabel").grid(row=0, column=2, sticky="w")
        ttk.Label(tab, text="Upload limit", style="Panel.TLabel").grid(
            row=1, column=0, sticky="w", pady=6)
        ttk.Entry(tab, textvariable=self.ul_var, width=12).grid(
            row=1, column=1, sticky="w", padx=8)
        ttk.Label(tab, text="KiB/s applied to sharing",
                  style="PanelMuted.TLabel").grid(row=1, column=2, sticky="w")
        self.sandbox_dl = tk.BooleanVar(value=s.sandbox_downloads)
        ttk.Checkbutton(tab, text="Sandbox downloads (bubblewrap: only the "
                                  "download folder is writable)",
                        variable=self.sandbox_dl,
                        style="Panel.TCheckbutton").grid(
            row=2, column=0, columnspan=3, sticky="w", pady=(14, 0))
        self.sandbox_ul = tk.BooleanVar(value=s.sandbox_uploads)
        ttk.Checkbutton(tab, text="Sandbox uploads (only the shared folder is "
                                  "visible, read-only)",
                        variable=self.sandbox_ul,
                        style="Panel.TCheckbutton").grid(
            row=3, column=0, columnspan=3, sticky="w", pady=(6, 0))
        self.notify_var = tk.BooleanVar(value=s.notify)
        ttk.Checkbutton(tab, text="Desktop notifications when a job finishes",
                        variable=self.notify_var,
                        style="Panel.TCheckbutton").grid(
            row=4, column=0, columnspan=3, sticky="w", pady=(6, 0))
        self.download_dir_var = tk.StringVar(value=s.download_dir)
        ttk.Label(tab, text="Download folder", style="Panel.TLabel").grid(
            row=5, column=0, sticky="w", pady=(14, 0))
        ttk.Entry(tab, textvariable=self.download_dir_var, width=54).grid(
            row=5, column=1, columnspan=2, sticky="we", padx=8, pady=(14, 0))
        ttk.Button(tab, text="Save", command=self._save).grid(
            row=6, column=0, sticky="w", pady=(18, 0))

    def _save(self) -> None:
        s = self.state.settings
        try:
            s.max_download_kbps = max(0.0, float(self.dl_var.get() or 0))
        except ValueError:
            s.max_download_kbps = 0.0
        try:
            s.max_upload_kbps = max(0.0, float(self.ul_var.get() or 0))
        except ValueError:
            s.max_upload_kbps = 0.0
        s.sandbox_downloads = self.sandbox_dl.get()
        s.sandbox_uploads = self.sandbox_ul.get()
        s.notify = self.notify_var.get()
        folder = self.download_dir_var.get().strip()
        if folder:
            s.download_dir = os.path.abspath(os.path.expanduser(folder))
        self.state.log(f"settings saved: download {s.max_download_kbps:g} KiB/s, "
                       f"upload {s.max_upload_kbps:g} KiB/s, "
                       f"sandbox downloads={'on' if s.sandbox_downloads else 'off'}")

    # sharing ------------------------------------------------------------
    def _build_sharing(self, nb: ttk.Notebook) -> None:
        tab = ttk.Frame(nb, style="Panel.TFrame", padding=16)
        nb.add(tab, text="Sharing (upload)")
        ttk.Label(tab, text="Share one finished torrent",
                  style="Panel.TLabel",
                  font=("DejaVu Sans", 12, "bold")).grid(
            row=0, column=0, columnspan=3, sticky="w")
        ttk.Label(tab,
                  text="Runs in a bubblewrap sandbox that can only see the "
                       "folder below (read-only), the app code and the network. "
                       "Nothing else in your home is visible. It never opens a "
                       "port unless you set one. Upload is enabled for this one "
                       "torrent only.",
                  style="PanelMuted.TLabel", justify="left",
                  wraplength=700).grid(row=1, column=0, columnspan=3,
                                       sticky="w", pady=(8, 14))
        self.share_torrent_var = tk.StringVar()
        ttk.Label(tab, text="Torrent file", style="Panel.TLabel").grid(
            row=2, column=0, sticky="w")
        ttk.Entry(tab, textvariable=self.share_torrent_var, width=52).grid(
            row=2, column=1, sticky="we", padx=8)
        ttk.Button(tab, text="Choose…",
                   command=self._choose_torrent).grid(row=2, column=2)
        self.share_dir_var = tk.StringVar()
        ttk.Label(tab, text="Finished folder", style="Panel.TLabel").grid(
            row=3, column=0, sticky="w", pady=6)
        ttk.Entry(tab, textvariable=self.share_dir_var, width=52).grid(
            row=3, column=1, sticky="we", padx=8)
        ttk.Button(tab, text="Choose…",
                   command=self._choose_share_dir).grid(row=3, column=2)
        self.share_rows_var = tk.StringVar(value="0")
        self.listen_var = tk.StringVar(value="0")
        ttk.Label(tab, text="Stop after", style="Panel.TLabel").grid(
            row=4, column=0, sticky="w", pady=6)
        ttk.Entry(tab, textvariable=self.share_rows_var, width=12).grid(
            row=4, column=1, sticky="w", padx=8)
        ttk.Label(tab, text="GiB uploaded (0 = no limit)",
                  style="PanelMuted.TLabel").grid(row=4, column=2, sticky="w")
        ttk.Label(tab, text="Listen port", style="Panel.TLabel").grid(
            row=5, column=0, sticky="w", pady=6)
        ttk.Entry(tab, textvariable=self.listen_var, width=12).grid(
            row=5, column=1, sticky="w", padx=8)
        ttk.Label(tab, text="0 = dial-out only, no open port (recommended)",
                  style="PanelMuted.TLabel").grid(row=5, column=2, sticky="w")
        from . import upload_user
        info = upload_user.detect()
        user_note = (f"upload user: {info['user']} (uid {info['uid']}) — "
                     f"separate UID + bubblewrap"
                     if info["available"] else
                     "upload user: not set up (optional; run "
                     "tools/install_upload_user.sh with sudo)")
        ttk.Label(tab, text=user_note, style="PanelMuted.TLabel",
                  wraplength=700).grid(row=6, column=0, columnspan=3,
                                       sticky="w", pady=(10, 0))
        ttk.Button(tab, text="Start sharing", style="Accent.TButton",
                   command=self._start_sharing).grid(
            row=7, column=0, columnspan=2, sticky="w", pady=(16, 0))
        self.share_status = ttk.Label(tab, text="", style="PanelMuted.TLabel")
        self.share_status.grid(row=8, column=0, columnspan=3, sticky="w",
                               pady=(10, 0))
        tab.columnconfigure(1, weight=1)

    def _choose_torrent(self) -> None:
        path = filedialog.askopenfilename(
            title="Torrent to share", filetypes=[("Torrent files", "*.torrent")])
        if path:
            self.share_torrent_var.set(path)

    def _choose_share_dir(self) -> None:
        path = filedialog.askdirectory(
            title="Folder with the finished files",
            initialdir=self.state.settings.download_dir)
        if path:
            self.share_dir_var.set(path)

    def _start_sharing(self) -> None:
        torrent = self.share_torrent_var.get().strip()
        folder = self.share_dir_var.get().strip()
        if not (torrent and os.path.isfile(torrent)):
            self.share_status.configure(text="choose a .torrent first")
            return
        if not (folder and os.path.isdir(folder)):
            self.share_status.configure(text="choose the finished folder")
            return
        try:
            share_bytes = int(float(self.share_rows_var.get() or 0) * 1024 ** 3)
            listen_port = int(self.listen_var.get() or 0)
        except ValueError:
            self.share_status.configure(text="numbers expected")
            return
        self._save()
        job_id = self.state.share_paths(torrent, folder,
                                        listen_port=listen_port,
                                        share_bytes=share_bytes)
        self.share_status.configure(
            text=f"sharing as job {job_id}" if job_id else "could not start")
        self.app._refresh_jobs()

    # background ---------------------------------------------------------
    def _build_background(self, nb: ttk.Notebook) -> None:
        tab = ttk.Frame(nb, style="Panel.TFrame", padding=16)
        nb.add(tab, text="Background")
        ttk.Label(tab, text="Closing this window does not stop downloads",
                  style="Panel.TLabel",
                  font=("DejaVu Sans", 12, "bold")).pack(anchor="w")
        ttk.Label(tab,
                  text="Every download and share runs as a detached job with a "
                       "log under ~/.local/state/torrentguard/logs. Reopen "
                       "TorrentGuard to see them again.",
                  style="PanelMuted.TLabel", wraplength=700,
                  justify="left").pack(anchor="w", pady=(6, 12))
        wrap = ttk.Frame(tab, style="Panel.TFrame")
        wrap.pack(fill="both", expand=True)
        self.bg_tree = ttk.Treeview(
            wrap, columns=("id", "kind", "status", "label"),
            show="headings", height=10)
        for col, label, width in (("id", "Job", 90), ("kind", "Kind", 80),
                                  ("status", "Status", 100),
                                  ("label", "What", 380)):
            self.bg_tree.heading(col, text=label)
            self.bg_tree.column(col, width=width, anchor="w")
        self.bg_tree.pack(fill="both", expand=True)
        row = ttk.Frame(tab, style="Panel.TFrame")
        row.pack(fill="x", pady=(10, 0))
        ttk.Button(row, text="Stop selected", command=self._stop_bg).pack(
            side="left")
        ttk.Button(row, text="Stop all running", command=self._stop_all).pack(
            side="left", padx=8)
        ttk.Button(row, text="Refresh", command=self._refresh_bg).pack(
            side="left")
        self._refresh_bg()

    def _refresh_bg(self) -> None:
        if not hasattr(self, "bg_tree"):
            return
        self.bg_tree.delete(*self.bg_tree.get_children())
        for job in self.state.jobs():
            self.bg_tree.insert("", "end", iid=job["id"],
                                values=(job["id"], job.get("kind", "?"),
                                        job.get("status", "?"),
                                        job.get("label", "")))
        try:
            self.after(2000, self._refresh_bg)
        except tk.TclError:
            pass

    def _stop_bg(self) -> None:
        selection = self.bg_tree.selection()
        if selection:
            self.state.stop_job(selection[0])
            self._refresh_bg()

    def _stop_all(self) -> None:
        for job in self.state.jobs():
            if job.get("status") == "running":
                self.state.stop_job(job["id"])
        self._refresh_bg()


def run(argv: list[str] | None = None) -> int:
    argv = list(argv or [])
    root = tk.Tk()
    app = TorrentGuardGUI(root)
    if argv:
        app._begin(argv[0])
    root.mainloop()
    return 0


def selftest() -> int:
    root = tk.Tk()
    app = TorrentGuardGUI(root)
    root.update_idletasks()
    root.update()
    app._refresh_jobs()
    widgets = 0
    stack = [root]
    while stack:
        widget = stack.pop()
        widgets += 1
        stack.extend(widget.winfo_children())
    root.destroy()
    print(f"GUI OK: {widgets} widgets built and refreshed")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        raise SystemExit(selftest())
    raise SystemExit(run([a for a in sys.argv[1:] if not a.startswith("--")]))
