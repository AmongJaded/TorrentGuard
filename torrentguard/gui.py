"""Tkinter GUI: a thin renderer over AppState.

Layout is deliberately plain and large-target (it also has to be usable on a
Steam Deck's 1280x800 screen): header with safety chips, one file table with
per-file selection, a few switches, one big Download button, live stats and a
log.  All logic lives in AppState so it is tested without a display.
"""

from __future__ import annotations

import os
import sys
import tkinter as tk
from tkinter import filedialog, ttk

from .appstate import AppState, Phase, Settings, human
from . import netshield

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
        self.state.on_change = self._on_state_change
        self._dirty = True
        self._rows_key: tuple = ()
        self._log_len = 0
        self._build()
        self.root.after(180, self._tick)
        self.state.log("ready — open a .torrent file to inspect it first")

    # -- construction ----------------------------------------------------
    def _build(self) -> None:
        self.root.title("TorrentGuard — download-only torrent client")
        self.root.configure(bg=BG)
        self.max_dl_var = tk.StringVar(value="0")
        self.max_ul_var = tk.StringVar(value="0")
        self.root.geometry("1180x760")
        self.root.minsize(900, 600)
        self._apply_styles()

        outer = ttk.Frame(self.root, padding=16)
        outer.pack(fill="both", expand=True)

        # 1. header -------------------------------------------------------
        head = ttk.Frame(outer)
        head.pack(side="top", fill="x")
        ttk.Label(head, text="TorrentGuard", style="Title.TLabel").pack(side="left")
        ttk.Label(head, text="   download-only · hash-verified · no open port",
                  style="Sub.TLabel").pack(side="left", pady=(8, 0))
        self.badges_frame = ttk.Frame(head)
        self.badges_frame.pack(side="right")
        self._badge_labels: list[ttk.Label] = []

        # 2. torrent source ----------------------------------------------
        src = ttk.Frame(outer, style="Panel.TFrame", padding=12)
        src.pack(side="top", fill="x", pady=(12, 8))
        row = ttk.Frame(src, style="Panel.TFrame")
        row.pack(fill="x")
        ttk.Label(row, text="Torrent / magnet", style="Panel.TLabel").pack(side="left")
        self.path_var = tk.StringVar()
        self.path_entry = tk.Entry(row, textvariable=self.path_var,
                                   font=("DejaVu Sans", 11), bg="#0f1115", fg=FG,
                                   insertbackground=FG, relief="flat",
                                   highlightthickness=1, highlightbackground="#2a2e38")
        self.path_entry.pack(side="left", fill="x", expand=True, padx=10, ipady=6)
        self.path_entry.bind("<Return>", lambda _e: self._open())
        ttk.Button(row, text="Browse…", command=self._browse_torrent).pack(side="left")
        ttk.Button(row, text="Open", command=self._open).pack(side="left", padx=(8, 0))

        self.summary = tk.Text(src, height=3, bg=PANEL, fg=MUTED, relief="flat",
                               font=("DejaVu Sans Mono", 9), wrap="none")
        self.summary.pack(fill="x", pady=(10, 0))
        self.summary.configure(state="disabled")

        # 3. anchored bottom: log, then actions, then settings -------------
        #    (bottom up: log at the very bottom, settings above the actions)
        logframe = ttk.Frame(outer, style="Panel.TFrame", padding=8)
        logframe.pack(side="bottom", fill="x", pady=(8, 0))
        self.log_text = tk.Text(logframe, height=4, bg="#0f1115", fg=MUTED,
                                relief="flat", font=("DejaVu Sans Mono", 9),
                                insertbackground=FG, wrap="word")
        log_scroll = ttk.Scrollbar(logframe, orient="vertical",
                                   command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        log_scroll.pack(side="right", fill="y")

        act = ttk.Frame(outer)
        act.pack(side="bottom", fill="x", pady=(8, 4))
        btnrow = ttk.Frame(act)
        btnrow.pack(fill="x")
        self.start_btn = ttk.Button(btnrow, text="Download now", style="Big.TButton",
                                    command=self._start)
        self.start_btn.pack(side="left")
        self.cancel_btn = ttk.Button(btnrow, text="Cancel", command=self._cancel)
        self.cancel_btn.pack(side="left", padx=(10, 0))
        ttk.Button(btnrow, text="Scan folder", command=self._scan_folder).pack(
            side="left", padx=(10, 0))
        ttk.Button(btnrow, text="Open folder", command=self._open_folder).pack(
            side="left", padx=(10, 0))
        ttk.Button(btnrow, text="Start in background",
                   command=self._start_background).pack(side="left", padx=(10, 0))
        ttk.Button(btnrow, text="Settings…", command=self._open_settings).pack(
            side="left", padx=(10, 0))
        self.progress_label = ttk.Label(btnrow, text="", style="Muted.TLabel")
        self.progress_label.pack(side="right")
        progrow = ttk.Frame(act)
        progrow.pack(fill="x", pady=(8, 0))
        self.progress = ttk.Progressbar(progrow, mode="determinate", maximum=100)
        self.progress.pack(side="left", fill="x", expand=True)

        opts = ttk.Frame(outer, style="Panel.TFrame", padding=12)
        opts.pack(side="bottom", fill="x", pady=(8, 0))
        line1 = ttk.Frame(opts, style="Panel.TFrame")
        line1.pack(fill="x")
        ttk.Label(line1, text="Save to", style="Panel.TLabel").pack(side="left")
        self.dir_var = tk.StringVar(value=self.state.settings.download_dir)
        self.dir_entry = tk.Entry(line1, textvariable=self.dir_var,
                                  font=("DejaVu Sans", 11), bg="#0f1115", fg=FG,
                                  insertbackground=FG, relief="flat",
                                  highlightthickness=1, highlightbackground="#2a2e38")
        self.dir_entry.pack(side="left", fill="x", expand=True, padx=10, ipady=5)
        ttk.Button(line1, text="Choose…", command=self._browse_dir).pack(side="left")

        line2 = ttk.Frame(opts, style="Panel.TFrame")
        line2.pack(fill="x", pady=(10, 0))
        self.safe_var = tk.BooleanVar(value=True)
        self.scan_var = tk.BooleanVar(value=True)
        self.caution_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(line2, text="Safe mode (never download .exe/.scr/.js…)",
                        variable=self.safe_var, style="Panel.TCheckbutton",
                        command=self._apply_switches).pack(side="left")
        ttk.Checkbutton(line2, text="Scan after download", variable=self.scan_var,
                        style="Panel.TCheckbutton",
                        command=self._apply_switches).pack(side="left", padx=(18, 0))
        ttk.Checkbutton(line2, text="Quarantine documents too",
                        variable=self.caution_var, style="Panel.TCheckbutton",
                        command=self._apply_switches).pack(side="left", padx=(18, 0))

        line3 = ttk.Frame(opts, style="Panel.TFrame")
        line3.pack(fill="x", pady=(8, 0))
        ttk.Label(line3, text="VPN interface", style="Panel.TLabel").pack(side="left")
        self.vpn_var = tk.StringVar(value="none (direct)")
        self.vpn_box = ttk.Combobox(line3, textvariable=self.vpn_var, state="readonly",
                                    width=26, values=["none (direct)"])
        self.vpn_box.pack(side="left", padx=8)
        self.require_vpn_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(line3, text="Refuse to run without VPN",
                        variable=self.require_vpn_var, style="Panel.TCheckbutton",
                        command=self._apply_switches).pack(side="left", padx=(12, 0))
        self.audit_label = ttk.Label(line3, text="", style="PanelMuted.TLabel")
        self.audit_label.pack(side="left", padx=16)

        line4 = ttk.Frame(opts, style="Panel.TFrame")
        line4.pack(fill="x", pady=(8, 0))
        self.share_after_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(line4,
                        text="Share this torrent after it finishes "
                             "(upload — sandboxed, this torrent only)",
                        variable=self.share_after_var, style="Panel.TCheckbutton",
                        command=self._apply_switches).pack(side="left")

        # 4. expanding middle: the file table ------------------------------
        files = ttk.Frame(outer, style="Panel.TFrame", padding=(12, 8))
        files.pack(side="top", fill="both", expand=True, pady=(0, 0))
        bar = ttk.Frame(files, style="Panel.TFrame")
        bar.pack(fill="x")
        ttk.Label(bar, text="Contents", style="Panel.TLabel").pack(side="left")
        ttk.Label(bar, text="   click a row to include or exclude",
                  style="PanelMuted.TLabel").pack(side="left")
        ttk.Button(bar, text="Safe only", command=self._safe_only).pack(side="right")
        ttk.Button(bar, text="None", command=lambda: self.state.select_all(False)).pack(
            side="right", padx=6)
        ttk.Button(bar, text="All", command=lambda: self.state.select_all(True)).pack(
            side="right")

        wrap = ttk.Frame(files, style="Panel.TFrame")
        wrap.pack(fill="both", expand=True, pady=(8, 0))
        self.tree = ttk.Treeview(wrap, columns=("sel", "risk", "name", "size"),
                                 show="headings", selectmode="browse", height=7)
        self.tree.heading("sel", text="Take")
        self.tree.heading("risk", text="Risk")
        self.tree.heading("name", text="File")
        self.tree.heading("size", text="Size")
        self.tree.column("sel", width=60, anchor="center", stretch=False)
        self.tree.column("risk", width=90, anchor="center", stretch=False)
        self.tree.column("name", width=600, anchor="w")
        self.tree.column("size", width=110, anchor="e", stretch=False)
        scroll = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.tag_configure("danger", foreground=BAD)
        self.tree.tag_configure("caution", foreground=WARN)
        self.tree.tag_configure("safe", foreground=FG)
        self.tree.tag_configure("off", foreground="#5c6270")
        self.tree.bind("<ButtonRelease-1>", self._on_tree_click)
        self.tree.bind("<Double-1>", self._on_tree_click)

        self._refresh_badges()
        self._refresh_vpn_choices()
        self._refresh_buttons()

    def _apply_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(".", background=BG, foreground=FG, fieldbackground=PANEL,
                        font=("DejaVu Sans", 11))
        style.configure("Panel.TFrame", background=PANEL)
        style.configure("TFrame", background=BG)
        style.configure("TLabel", background=BG, foreground=FG)
        style.configure("Muted.TLabel", background=BG, foreground=MUTED)
        style.configure("Panel.TLabel", background=PANEL, foreground=FG)
        style.configure("PanelMuted.TLabel", background=PANEL, foreground=MUTED)
        style.configure("Title.TLabel", background=BG, foreground=FG,
                        font=("DejaVu Sans", 20, "bold"))
        style.configure("Sub.TLabel", background=BG, foreground=MUTED)
        style.configure("Big.TButton", font=("DejaVu Sans", 14, "bold"),
                        padding=(22, 12), background=ACCENT, foreground="#0b0d10",
                        bordercolor=ACCENT, focuscolor=ACCENT)
        style.map("Big.TButton",
                  background=[("disabled", "#2a2e38"), ("active", "#77a7ff"),
                              ("pressed", "#3a72d6")],
                  foreground=[("disabled", "#6a707c"), ("active", "#0b0d10")])
        style.configure("TButton", padding=(10, 6), background="#262a33",
                        foreground=FG, bordercolor="#343945")
        style.map("TButton",
                  background=[("active", "#323845"), ("pressed", "#1b1f27")],
                  foreground=[("disabled", "#5c6270")])
        style.configure("Panel.TCheckbutton", background=PANEL, foreground=FG,
                        focuscolor=PANEL)
        style.map("Panel.TCheckbutton", background=[("active", PANEL)],
                  foreground=[("disabled", "#5c6270")])
        style.configure("TCheckbutton", background=BG, foreground=FG)
        style.configure("Treeview", background=PANEL, fieldbackground=PANEL,
                        foreground=FG, rowheight=26, borderwidth=0)
        style.configure("Treeview.Heading", background="#262a33", foreground=FG,
                        font=("DejaVu Sans", 10, "bold"))
        style.map("Treeview", background=[("selected", "#2b3a55")])
        style.configure("TNotebook", background=BG, bordercolor="#2a2e38",
                        tabmargins=(2, 4, 2, 0))
        style.configure("TNotebook.Tab", background=PANEL, foreground=MUTED,
                        padding=(16, 7), font=("DejaVu Sans", 10, "bold"))
        style.map("TNotebook.Tab",
                  background=[("selected", "#2b3a55")],
                  foreground=[("selected", FG)])
        style.configure("TProgressbar", background=OK, troughcolor="#0f1115",
                        bordercolor=PANEL, lightcolor=OK, darkcolor=OK,
                        borderwidth=0)
        style.configure("TCombobox", fieldbackground="#0f1115", background=PANEL,
                        foreground=FG, arrowcolor=FG, selectbackground="#2b3a55",
                        selectforeground=FG, bordercolor="#343945")
        style.map("TCombobox",
                  fieldbackground=[("readonly", "#0f1115")],
                  foreground=[("readonly", FG)])

    # -- callbacks -------------------------------------------------------
    def _on_state_change(self) -> None:
        self._dirty = True

    def _tick(self) -> None:
        if self._dirty:
            self._dirty = False
            self._refresh()
        try:
            self.root.after(180, self._tick)
        except tk.TclError:
            pass

    def _refresh(self) -> None:
        st = self.state
        self.summary.configure(state="normal")
        self.summary.delete("1.0", "end")
        self.summary.insert("1.0", st.summary_text())
        self.summary.configure(state="disabled")

        key = tuple((r.index, r.selected, r.risk) for r in st.rows)
        if key != self._rows_key:
            self._rows_key = key
            self.tree.delete(*self.tree.get_children())
            for row in st.rows:
                if row.risk == 2:
                    tag = "danger"          # always visibly dangerous
                elif row.risk == 1:
                    tag = "caution"
                elif row.selected:
                    tag = "safe"
                else:
                    tag = "off"
                self.tree.insert("", "end", iid=str(row.index),
                                 values=(row.mark, row.badge, row.relpath,
                                         human(row.size)), tags=(tag,))
        self.progress.configure(value=st.snapshot.get("percent", 0)
                                if st.snapshot else 0)
        self.progress_label.configure(text=st.progress_text())
        if len(st.log_lines) != self._log_len:
            self._log_len = len(st.log_lines)
            self.log_text.delete("1.0", "end")
            self.log_text.insert("1.0", "\n".join(st.log_lines[-200:]))
            self.log_text.see("end")
        self._refresh_badges()
        self._refresh_buttons()

    def _refresh_badges(self) -> None:
        badges = self.state.badges()
        if len(badges) != len(self._badge_labels):
            for label in self._badge_labels:
                label.destroy()
            self._badge_labels = []
            for text, good in badges:
                label = tk.Label(self.badges_frame, text=f" {text} ", font=(
                    "DejaVu Sans", 10, "bold"), bg=PANEL,
                    fg=OK if good else WARN, padx=8, pady=3)
                label.pack(side="left", padx=3)
                self._badge_labels.append(label)
        for label, (text, good) in zip(self._badge_labels, badges):
            label.configure(text=f" {text} ", fg=OK if good else WARN)

    def _refresh_vpn_choices(self) -> None:
        try:
            ifaces = netshield.interfaces()
        except netshield.InterfaceError:
            ifaces = []
        choices = ["none (direct)"]
        for iface in ifaces:
            if iface.loopback or not iface.up or not iface.ipv4:
                continue
            # Only real VPN tunnels.  A mesh VPN (Tailscale/ZeroTier) is for
            # reaching your own devices, not for anonymity: binding torrent
            # traffic to it would break downloads and hide nothing.
            if iface.kind != "vpn":
                continue
            label = f"{iface.name}  ({iface.kind})"
            choices.append(label)
        self._vpn_choices = choices
        self.vpn_box.configure(values=choices)
        if self.vpn_var.get() not in choices:
            self.vpn_var.set(choices[0])
        notes = self.state.audit.get("notes", [])
        short = ""
        for note in notes:
            if "plain uplink" in note:
                iface = self.state.audit.get("default_iface") or "uplink"
                short = f"uplink: {iface} — your IP is visible to peers"
                break
        if not short:
            mesh = self.state.audit.get("mesh_ifaces") or []
            if mesh:
                short = (f"{', '.join(mesh)} kept for device access "
                         f"(not a VPN for torrents)")
        if not short and notes:
            short = notes[0][:52]
        self.audit_label.configure(
            text=short or "no open port · uploads disabled")

    def _refresh_buttons(self) -> None:
        ok, reason = self.state.can_start()
        self.start_btn.configure(state="normal" if ok else "disabled")
        busy = self.state.busy
        self.cancel_btn.configure(state="normal" if busy else "disabled")
        if busy:
            self.progress_label.configure(text=self.state.progress_text())
        elif not ok and reason:
            self.progress_label.configure(text=reason)
        else:
            self.progress_label.configure(text=self.state.progress_text())

    def _browse_torrent(self) -> None:
        path = filedialog.askopenfilename(
            title="Open a .torrent file",
            filetypes=[("Torrent files", "*.torrent"), ("All files", "*.*")])
        if path:
            self.path_var.set(path)
            self._open()

    def _browse_dir(self) -> None:
        path = filedialog.askdirectory(title="Choose download folder",
                                       initialdir=self.dir_var.get())
        if path:
            self.dir_var.set(path)
            self._apply_switches()

    def _open(self) -> None:
        if self.state.busy:
            return
        self.state.open_torrent(self.path_var.get())
        self._dirty = True

    def _apply_switches(self) -> None:
        st = self.state
        st.settings.download_dir = self.dir_var.get().strip() or st.settings.download_dir
        st.settings.safe_mode = self.safe_var.get()
        st.settings.scan_after = self.scan_var.get()
        st.settings.quarantine_caution = self.caution_var.get()
        st.settings.require_vpn = self.require_vpn_var.get()
        try:
            st.settings.max_download_kbps = max(0.0, float(self.max_dl_var.get() or 0))
        except ValueError:
            st.settings.max_download_kbps = 0.0
        try:
            st.settings.max_upload_kbps = max(0.0, float(self.max_ul_var.get() or 0))
        except ValueError:
            st.settings.max_upload_kbps = 0.0
        st.settings.share_after = self.share_after_var.get()
        label = self.vpn_var.get()
        st.settings.vpn_iface = None if label.startswith("none") else label.split("  ")[0]
        if st.meta and not st.busy:
            st._apply_selection()
        self._dirty = True

    def _on_tree_click(self, event) -> None:
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        self.state.toggle_row(int(iid))
        self._dirty = True

    def _safe_only(self) -> None:
        self.safe_var.set(True)
        self._apply_switches()
        self.state.select_safe_only()

    def _start(self) -> None:
        self._apply_switches()
        self.state.start()
        self._dirty = True

    def _cancel(self) -> None:
        self.state.cancel()
        self._dirty = True

    def _scan_folder(self) -> None:
        self._apply_switches()
        self.state.scan_existing()
        self._dirty = True

    def _open_folder(self) -> None:
        self.state.open_folder()

    def _start_background(self) -> None:
        self._apply_switches()
        job = self.state.start_background()
        if job:
            self.progress_label.configure(text=f"background job {job}")
        self._dirty = True

    def _open_settings(self) -> None:
        self._apply_switches()
        SettingsWindow(self.root, self.state, self)


class SettingsWindow(tk.Toplevel):
    """Limits, sharing and background jobs in one place."""

    def __init__(self, parent: tk.Misc, state: AppState, app: "TorrentGuardGUI") -> None:
        super().__init__(parent)
        self.title("TorrentGuard — settings")
        self.configure(bg=BG)
        self.geometry("820x560")
        self.state = state
        self.app = app
        nb = ttk.Notebook(self)
        self.nb = nb
        nb.pack(fill="both", expand=True, padx=12, pady=12)
        self._build_limits(nb)
        self._build_sharing(nb)
        self._build_jobs(nb)
        self._refresh_jobs()

    # -- limits ----------------------------------------------------------
    def _build_limits(self, nb: ttk.Notebook) -> None:
        tab = ttk.Frame(nb, style="Panel.TFrame", padding=16)
        nb.add(tab, text="Speed limits")
        ttk.Label(tab, text="Download limit", style="Panel.TLabel").grid(
            row=0, column=0, sticky="w", pady=6)
        ttk.Entry(tab, textvariable=self.app.max_dl_var, width=12).grid(
            row=0, column=1, sticky="w", padx=8)
        ttk.Label(tab, text="KiB/s (0 = unlimited)", style="PanelMuted.TLabel").grid(
            row=0, column=2, sticky="w")
        ttk.Label(tab, text="Upload limit", style="Panel.TLabel").grid(
            row=1, column=0, sticky="w", pady=6)
        ttk.Entry(tab, textvariable=self.app.max_ul_var, width=12).grid(
            row=1, column=1, sticky="w", padx=8)
        ttk.Label(tab, text="KiB/s, used when sharing a torrent",
                  style="PanelMuted.TLabel").grid(row=1, column=2, sticky="w")
        ttk.Button(tab, text="Save", command=self._save_limits).grid(
            row=2, column=0, sticky="w", pady=(16, 0))
        ttk.Label(tab, text="Limits apply immediately to the next start and "
                            "to sharing started from here.",
                  style="PanelMuted.TLabel").grid(
            row=3, column=0, columnspan=3, sticky="w", pady=(12, 0))

    def _save_limits(self) -> None:
        self.app._apply_switches()
        self.state.log(f"limits set: download "
                       f"{self.state.settings.max_download_kbps:g} KiB/s, "
                       f"upload {self.state.settings.max_upload_kbps:g} KiB/s")

    # -- sharing ---------------------------------------------------------
    def _build_sharing(self, nb: ttk.Notebook) -> None:
        tab = ttk.Frame(nb, style="Panel.TFrame", padding=16)
        nb.add(tab, text="Sharing (upload)")
        ttk.Label(tab, text="Share a finished torrent — upload only",
                  style="Panel.TLabel",
                  font=("DejaVu Sans", 12, "bold")).grid(
            row=0, column=0, columnspan=3, sticky="w")
        ttk.Label(tab,
                  text="Runs in a bubblewrap sandbox that can only see the "
                       "folder below (read-only), the app code and the network. "
                       "Nothing else in your home directory is visible to it. "
                       "It never opens a port: it dials peers itself. "
                       "Upload is enabled for this one torrent only.",
                  style="PanelMuted.TLabel", justify="left",
                  wraplength=700).grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(8, 14))
        self.share_torrent_var = tk.StringVar()
        ttk.Label(tab, text="Torrent file", style="Panel.TLabel").grid(
            row=2, column=0, sticky="w")
        ttk.Entry(tab, textvariable=self.share_torrent_var, width=52).grid(
            row=2, column=1, sticky="we", padx=8)
        ttk.Button(tab, text="Choose…", command=self._choose_torrent).grid(
            row=2, column=2, sticky="e")
        self.share_dir_var = tk.StringVar()
        ttk.Label(tab, text="Finished folder", style="Panel.TLabel").grid(
            row=3, column=0, sticky="w", pady=6)
        ttk.Entry(tab, textvariable=self.share_dir_var, width=52).grid(
            row=3, column=1, sticky="we", padx=8)
        ttk.Button(tab, text="Choose…", command=self._choose_share_dir).grid(
            row=3, column=2, sticky="e")
        ttk.Button(tab, text="Start sharing (sandboxed)",
                   command=self._start_sharing).grid(
            row=4, column=0, columnspan=2, sticky="w", pady=(16, 0))
        self.share_status = ttk.Label(tab, text="", style="PanelMuted.TLabel")
        self.share_status.grid(row=5, column=0, columnspan=3, sticky="w",
                               pady=(10, 0))
        tab.columnconfigure(1, weight=1)

    def _choose_torrent(self) -> None:
        path = filedialog.askopenfilename(
            title="Choose the torrent to share",
            filetypes=[("Torrent files", "*.torrent")])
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
        if not torrent or not os.path.isfile(torrent):
            self.share_status.configure(text="pick a .torrent file first")
            return
        if not folder or not os.path.isdir(folder):
            self.share_status.configure(text="pick the finished folder")
            return
        self.app._apply_switches()
        job = self.state.start_sharing(torrent, folder,
                                       self.state.settings.max_upload_kbps)
        self.share_status.configure(
            text=f"sharing as job {job}" if job else "could not start sharing")
        self._refresh_jobs()

    # -- background jobs -------------------------------------------------
    def _build_jobs(self, nb: ttk.Notebook) -> None:
        tab = ttk.Frame(nb, style="Panel.TFrame", padding=16)
        nb.add(tab, text="Background")
        top = ttk.Frame(tab, style="Panel.TFrame")
        top.pack(fill="x")
        ttk.Label(top, text="Background downloads and shares",
                  style="Panel.TLabel",
                  font=("DejaVu Sans", 12, "bold")).pack(side="left")
        ttk.Button(top, text="Stop selected", command=self._stop_selected).pack(
            side="right")
        ttk.Button(top, text="Refresh", command=self._refresh_jobs).pack(
            side="right", padx=6)
        wrap = ttk.Frame(tab, style="Panel.TFrame")
        wrap.pack(fill="both", expand=True, pady=(10, 0))
        self.jobs_tree = ttk.Treeview(
            wrap, columns=("id", "kind", "status", "peers", "up", "label"),
            show="headings", height=12)
        for col, text, width in (("id", "Job", 90), ("kind", "Kind", 80),
                                 ("status", "Status", 90), ("peers", "Peers", 60),
                                 ("up", "Uploaded", 100), ("label", "What", 320)):
            self.jobs_tree.heading(col, text=text)
            self.jobs_tree.column(col, width=width, anchor="w")
        scroll = ttk.Scrollbar(wrap, orient="vertical",
                               command=self.jobs_tree.yview)
        self.jobs_tree.configure(yscrollcommand=scroll.set)
        self.jobs_tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.jobs_note = ttk.Label(
            tab, text="Background jobs keep running when the main window closes. "
                      "Logs are under ~/.local/state/torrentguard/logs.",
            style="PanelMuted.TLabel")
        self.jobs_note.pack(anchor="w", pady=(8, 0))

    def _refresh_jobs(self) -> None:
        try:
            entries = self.state.background_jobs()
        except Exception:
            entries = []
        if not hasattr(self, "jobs_tree"):
            return
        self.jobs_tree.delete(*self.jobs_tree.get_children())
        for job in entries:
            uploaded = job.get("uploaded", 0)
            self.jobs_tree.insert(
                "", "end", iid=job["id"],
                values=(job["id"], job.get("kind", "?"), job.get("status", "?"),
                        job.get("peers", "-"),
                        f"{uploaded / 1048576:.1f} MiB" if uploaded else "-",
                        job.get("label", "")))
        try:
            self.after(2500, self._refresh_jobs)
        except tk.TclError:
            pass

    def _stop_selected(self) -> None:
        selection = self.jobs_tree.selection()
        if not selection:
            return
        self.state.stop_job(selection[0])
        self._refresh_jobs()


def run(argv: list[str] | None = None) -> int:
    argv = list(argv or [])
    root = tk.Tk()
    with_file = None
    if argv:
        with_file = argv[0]
    app = TorrentGuardGUI(root)
    if with_file:
        app.path_var.set(with_file)
        app.state.open_torrent(with_file)
    root.mainloop()
    return 0


def selftest() -> int:
    """Build the whole window, force one refresh, then exit (CI-friendly)."""
    root = tk.Tk()
    app = TorrentGuardGUI(root)
    root.update_idletasks()
    root.update()
    app._refresh()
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
