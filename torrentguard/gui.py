"""Tkinter GUI: a manager for background download/share jobs.

The main window shows **downloads**, not file lists.  Adding a torrent or a
magnet opens a one-time file-selection dialog (safe mode pre-ticks the safe
files and leaves executables unticked), then the work is handed to a detached
job so the window can be closed without interrupting anything.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import __version__, clamupdate, guard, netshield, win_sandbox
from .appstate import (AppState, Phase, context_action,
                       download_totals, human, human_time)
from .theme import LABELS as THEME_LABELS, PALETTES
from .theme import name_of, palette
from .ui_layout import (center_geometry, clamp_geometry, dialog_geometry,
                        fit_window)

UI_FONT = "Cantarell"
MONO_FONT = "DejaVu Sans Mono"

# filled in by _use_theme() before any widget is built
BG = PANEL = PANEL_ALT = FIELD = FG = MUTED = OK = WARN = BAD = ACCENT = ""
ACCENT_FG = BORDER = SELECTION = BANNER = ""


def _mix(colour: str, other: str, amount: float) -> str:
    """Blend two #rrggbb colours (amount=0 -> colour, 1 -> other)."""
    try:
        a = tuple(int(colour[i:i + 2], 16) for i in (1, 3, 5))
        b = tuple(int(other[i:i + 2], 16) for i in (1, 3, 5))
    except (ValueError, IndexError):
        return colour
    out = tuple(round(x + (y - x) * amount) for x, y in zip(a, b))
    return "#%02x%02x%02x" % out


def _use_theme(name: str) -> str:
    global BG, PANEL, PANEL_ALT, FIELD, FG, MUTED, OK, WARN, BAD, ACCENT
    global ACCENT_FG, BORDER, SELECTION, BANNER
    name = name_of(name)
    p = palette(name)
    BG, PANEL, PANEL_ALT = p["bg"], p["panel"], p["panel_alt"]
    FIELD, FG, MUTED = p["field"], p["fg"], p["muted"]
    OK, WARN, BAD = p["ok"], p["warn"], p["bad"]
    ACCENT, ACCENT_FG = p["accent"], p["accent_fg"]
    BORDER, SELECTION = p["border"], p["selection"]
    BANNER = p["header"]
    return name


class TorrentGuardGUI:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        # Keep the fixed-width instrument layout predictable on 4K desktops.
        try:
            root.tk.call("tk", "scaling", 1.0)
        except tk.TclError:
            pass
        self._load_window_icons()
        self.state = AppState()
        self._theme = _use_theme(self.state.settings.theme)
        self._screen_w = max(640, root.winfo_screenwidth())
        self._screen_h = max(480, root.winfo_screenheight())
        try:
            self._scale = max(1.0, root.winfo_fpixels("1i") / 96.0)
        except tk.TclError:
            self._scale = 1.0
        saved = clamp_geometry(self.state.settings.window_geometry,
                               self._screen_w, self._screen_h,
                               margin_height=60)
        if saved:
            root.geometry(saved)
        else:
            width, height = fit_window(int(1200 * self._scale),
                                       int(820 * self._scale),
                                       self._screen_w, self._screen_h,
                                       margin_height=60)
            root.geometry(center_geometry(width, height,
                                          self._screen_w, self._screen_h))
        root.minsize(min(900, self._screen_w - 48), 520)
        self.state.on_change = self._schedule
        self._dirty = True
        self._clam_updater = None
        self._job_sig: tuple | None = None
        self._log_len = 0
        self._jobs: dict[str, dict] = {}
        self._known_status: dict[str, str] = {}
        self._toast_job: dict | None = None
        self._selection_opening = False
        self._build()
        self.root.after(80, self._fit_columns)
        self.root.bind("<Configure>", self._on_configure)
        self.root.bind("<Control-o>", lambda _e: self._add_torrent())
        self.root.bind("<Control-n>", lambda _e: self._paste_magnet())
        self.root.bind("<Control-comma>", lambda _e: self._open_settings())
        self.root.bind("<F5>", lambda _e: self._refresh_jobs())
        for sequence in ("<Button-4>", "<Button-5>", "<MouseWheel>"):
            self.root.bind(sequence, self._main_wheel, add="+")
        self.state.log("ready — add a .torrent or paste a magnet link")
        self.root.after(600, self._tick)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _load_window_icons(self) -> None:
        """Give the WM/taskbar the shield, not Tk's generic X icon."""
        assets = os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "assets")
        self.icon_img = None
        self.icon_32 = None
        self.icon_256 = None
        for attr, name in (("icon_img", "icon-64.png"),
                           ("icon_32", "icon-32.png"),
                           ("icon_256", "icon-256.png")):
            path = os.path.join(assets, name)
            if not os.path.isfile(path):
                continue
            try:
                setattr(self, attr, tk.PhotoImage(file=path))
            except tk.TclError:
                setattr(self, attr, None)
        # Tk's X11 iconphoto is reliable with a single image; passing
        # several sizes produced an empty _NET_WM_ICON in testing.
        icon = self.icon_img or self.icon_256 or self.icon_32
        if icon is not None:
            try:
                self.root.iconphoto(True, icon)
                self.root.wm_iconname("TorrentGuard")
            except tk.TclError:
                pass

    # -- styling ---------------------------------------------------------
    def _apply_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        hover = _mix(PANEL_ALT, "#ffffff", 0.08)
        pressed = _mix(PANEL_ALT, "#000000", 0.15)
        style.configure(".", background=BG, foreground=FG, fieldbackground=FIELD,
                        font=(UI_FONT, 11), bordercolor=BORDER,
                        focuscolor=ACCENT)
        style.configure("TFrame", background=BG)
        style.configure("Panel.TFrame", background=PANEL)
        style.configure("Card.TFrame", background=PANEL_ALT, relief="flat")
        style.configure("TLabel", background=BG, foreground=FG)
        style.configure("Muted.TLabel", background=BG, foreground=MUTED)
        style.configure("Panel.TLabel", background=PANEL, foreground=FG)
        style.configure("PanelMuted.TLabel", background=PANEL, foreground=MUTED)
        style.configure("CardValue.TLabel", background=PANEL_ALT, foreground=FG,
                        font=(UI_FONT, 15, "bold"))
        style.configure("CardLabel.TLabel", background=PANEL_ALT, foreground=MUTED,
                        font=(UI_FONT, 9))
        style.configure("Title.TLabel", background=BG, foreground=FG,
                        font=(UI_FONT, 21, "bold"))
        style.configure("Sub.TLabel", background=BG, foreground=MUTED)
        style.configure("JobTitle.TLabel", background=PANEL, foreground=FG,
                        font=(UI_FONT, 15, "bold"))
        style.configure("TButton", padding=(12, 6), background=PANEL_ALT,
                        foreground=FG, bordercolor=PANEL_ALT, borderwidth=1,
                        lightcolor=PANEL_ALT, darkcolor=PANEL_ALT,
                        relief="flat", focuscolor=ACCENT)
        style.map("TButton",
                  background=[("active", hover), ("pressed", pressed)],
                  foreground=[("disabled", MUTED)])
        style.configure("Accent.TButton", padding=(14, 7), background=ACCENT,
                        foreground=ACCENT_FG, bordercolor=ACCENT,
                        lightcolor=ACCENT, darkcolor=ACCENT,
                        borderwidth=0, relief="flat",
                        font=(UI_FONT, 11, "bold"))
        style.map("Accent.TButton",
                  background=[("disabled", PANEL_ALT),
                              ("active", _mix(ACCENT, "#ffffff", 0.18)),
                              ("pressed", _mix(ACCENT, "#000000", 0.15))],
                  foreground=[("disabled", MUTED),
                              ("active", ACCENT_FG), ("pressed", ACCENT_FG)],
                  bordercolor=[("disabled", BORDER)])
        style.configure("Panel.TCheckbutton", background=PANEL, foreground=FG,
                        focuscolor=ACCENT)
        style.map("Panel.TCheckbutton",
                  background=[("active", PANEL)],
                  foreground=[("disabled", MUTED)])
        style.configure("TCheckbutton", background=BG, foreground=FG,
                        focuscolor=ACCENT)
        style.configure("Treeview", background=PANEL, fieldbackground=PANEL,
                        foreground=FG, rowheight=30, borderwidth=0,
                        relief="flat", font=(UI_FONT, 9))
        style.configure("Treeview.Heading", background=PANEL,
                        foreground=_mix(MUTED, FG, 0.35),
                        font=(UI_FONT, 9, "bold"), borderwidth=0,
                        padding=(6, 5))
        style.layout("Treeview", [
            ("Treeview.field", {"sticky": "nswe", "border": "0", "children": [
                ("Treeview.padding", {"sticky": "nswe", "children": [
                    ("Treeview.treearea", {"sticky": "nswe"})]})]})])
        style.map("Treeview", background=[("selected", SELECTION)],
                  foreground=[("selected", FG)])
        for name, colour in (("Gov", OK), ("Accent", ACCENT),
                             ("Bad", BAD), ("Wait", WARN)):
            style.configure(f"{name}.Horizontal.TProgressbar", background=colour,
                            troughcolor=FIELD, bordercolor=PANEL,
                            lightcolor=colour, darkcolor=colour, borderwidth=0,
                            thickness=6)
        style.configure("TProgressbar", background=OK, troughcolor=FIELD,
                        bordercolor=PANEL, lightcolor=OK, darkcolor=OK,
                        borderwidth=0, thickness=6)
        style.configure("TNotebook", background=BG, bordercolor=BORDER,
                        tabmargins=(2, 4, 2, 0))
        style.configure("TNotebook.Tab", background=PANEL, foreground=MUTED,
                        padding=(16, 7), font=(UI_FONT, 10, "bold"),
                        bordercolor=BORDER)
        style.map("TNotebook.Tab",
                  background=[("selected", SELECTION)],
                  foreground=[("selected", FG)])
        style.configure("TEntry", fieldbackground=FIELD, background=FIELD,
                        foreground=FG, insertcolor=FG, bordercolor=BORDER,
                        lightcolor=FIELD, darkcolor=FIELD, padding=(6, 3))
        style.map("TEntry",
                  fieldbackground=[("readonly", FIELD), ("disabled", PANEL)],
                  foreground=[("disabled", MUTED)])
        style.configure("TCombobox", fieldbackground=FIELD, background=FIELD,
                        foreground=FG, arrowcolor=MUTED, bordercolor=BORDER,
                        lightcolor=FIELD, darkcolor=FIELD, padding=(6, 3))
        style.map("TCombobox",
                  fieldbackground=[("readonly", FIELD)],
                  background=[("readonly", FIELD), ("active", PANEL_ALT)],
                  foreground=[("readonly", FG), ("disabled", MUTED)])
        style.configure("TSpinbox", fieldbackground=FIELD, background=FIELD,
                        foreground=FG, arrowcolor=MUTED, bordercolor=BORDER,
                        lightcolor=FIELD, darkcolor=FIELD, padding=(6, 3))
        style.configure("Panel.TCheckbutton", background=PANEL,
                        foreground=FG, indicatorbackground=FIELD,
                        indicatorforeground=ACCENT, focuscolor=ACCENT,
                        bordercolor=BORDER)
        style.map("Panel.TCheckbutton",
                  background=[("active", PANEL)],
                  indicatorbackground=[("selected", ACCENT),
                                       ("active", PANEL_ALT)])
        style.configure("TCheckbutton", background=BG, foreground=FG,
                        indicatorbackground=FIELD, indicatorforeground=ACCENT,
                        focuscolor=ACCENT, bordercolor=BORDER)
        style.map("TCheckbutton",
                  background=[("active", BG)],
                  indicatorbackground=[("selected", ACCENT),
                                       ("active", PANEL_ALT)])
        style.configure("Vertical.TScrollbar", background=BORDER,
                        troughcolor=PANEL, arrowcolor=MUTED,
                        bordercolor=PANEL, lightcolor=PANEL,
                        darkcolor=PANEL, borderwidth=0,
                        arrowsize=0, width=10)

    # -- construction ----------------------------------------------------
    def _build(self) -> None:
        self.root.title("TorrentGuard — downloads")
        self.root.configure(bg=BG)
        self._apply_styles()

        host = ttk.Frame(self.root)
        host.pack(fill="both", expand=True)
        canvas = tk.Canvas(host, bg=BG, highlightthickness=0,
                           borderwidth=0)
        scroll = tk.Scrollbar(host, orient="vertical", width=14,
                              command=canvas.yview, bg=BORDER,
                              troughcolor=PANEL_ALT, activebackground=ACCENT,
                              highlightthickness=0, bd=0)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        outer = ttk.Frame(canvas, padding=(14, 10))
        window = canvas.create_window((0, 0), window=outer, anchor="nw")
        outer.bind("<Configure>", self._on_outer_configure)
        canvas.bind("<Configure>", self._on_canvas_configure)
        self._main_canvas = canvas
        self._main_scroll = scroll
        self._main_window = window
        self.outer = outer
        self._build_header(outer)

        bar = ttk.Frame(outer)
        bar.pack(fill="x", pady=(14, 10))
        self.btn_add = ttk.Button(bar, text="Add torrent",
                                 style="Accent.TButton",
                                 command=self._add_torrent)
        self.btn_add.pack(side="left")
        self.btn_paste = ttk.Button(bar, text="Paste magnet",
                                   command=self._paste_magnet)
        self.btn_paste.pack(side="left", padx=(8, 0))
        ToolTip(self.btn_add, "Add a .torrent file (Ctrl+O)")
        ToolTip(self.btn_paste, "Paste a magnet link (Ctrl+N)")
        app_menu = ttk.Menubutton(bar, text="Menu ▾", style="TButton")
        menu = tk.Menu(app_menu, tearoff=0, bg=PANEL, fg=FG,
                       activebackground=SELECTION, activeforeground=FG,
                       bd=0, activeborderwidth=0)
        menu.add_command(label="Scan folder", command=self._scan_folder)
        menu.add_command(label="Watch folder", command=self._watch_folder)
        menu.add_command(label="Quarantine", command=self._open_quarantine)
        menu.add_separator()
        menu.add_command(label="Keyboard shortcuts", command=self._open_help)
        menu.add_command(label="Settings", command=self._open_settings)
        app_menu.configure(menu=menu)
        app_menu.pack(side="right")
        ToolTip(app_menu, "Scan folder, watch folder, quarantine, help and settings")
        self.toolbar = bar
        self.toast = tk.Frame(outer, bg=PANEL_ALT)
        self.toast_label = tk.Label(self.toast, text="", bg=PANEL_ALT, fg=FG,
                                    anchor="w", font=(UI_FONT, 10, "bold"))
        self.toast_label.pack(side="left", fill="x", expand=True, padx=12,
                              pady=6)
        ttk.Button(self.toast, text="Dismiss",
                   command=self._hide_toast).pack(side="right", padx=(0, 8),
                                                  pady=4)
        ttk.Button(self.toast, text="Open folder", style="Accent.TButton",
                   command=self._open_toast).pack(side="right", padx=(0, 6),
                                                  pady=4)

        ttk.Separator(outer).pack(fill="x", pady=(0, 8))
        jobs_border = tk.Frame(outer, bg=BORDER)
        jobs_border.pack(fill="both", expand=True)
        jobs_frame = ttk.Frame(jobs_border, style="Panel.TFrame",
                               padding=(14, 10))
        jobs_frame.pack(fill="both", expand=True, padx=1, pady=1)
        top = ttk.Frame(jobs_frame, style="Panel.TFrame")
        top.pack(fill="x")
        accent = tk.Frame(top, bg=ACCENT, width=3, height=22)
        accent.pack(side="left", padx=(0, 9))
        accent.pack_propagate(False)
        ttk.Label(top, text="Downloads", style="Panel.TLabel",
                  font=(UI_FONT, 15, "bold")).pack(side="left")
        self.active_label = ttk.Label(top, text="", style="PanelMuted.TLabel")
        self.active_label.pack(side="left", padx=(12, 0))
        actionbox = ttk.Frame(top, style="Panel.TFrame")
        actionbox.pack(side="right")
        self.context_btn = ttk.Button(actionbox, text="Resume",
                                      style="Accent.TButton",
                                      command=self._context_action,
                                      state="disabled")
        self.context_btn.pack(side="left")
        ToolTip(self.context_btn, "Act on the selected download")
        actions = ttk.Menubutton(actionbox, text="Actions ▾", style="TButton")
        menu = tk.Menu(actions, tearoff=0, bg=PANEL, fg=FG,
                       activebackground=SELECTION, activeforeground=FG,
                       bd=0, activeborderwidth=0)
        for label, command in (("Pause", self._pause_selected),
                               ("Resume", self._resume_selected),
                               ("Restart", self._restart_selected),
                               ("Stop", self._stop_selected)):
            menu.add_command(label=label, command=command)
        menu.add_separator()
        for label, command in (("Open folder", self._open_folder),
                               ("Scan selected", self._scan_selected),
                               ("Verify files", self._verify_selected),
                               ("Open report", self._open_report_selected),
                               ("View log", self._open_log_selected),
                               ("Peers", self._peers_selected),
                               ("Quarantine", self._open_quarantine)):
            menu.add_command(label=label, command=command)
        menu.add_separator()
        menu.add_command(label="Share", command=self._share_selected)
        menu.add_separator()
        menu.add_command(label="Pause all", command=self._pause_all)
        menu.add_command(label="Resume all", command=self._resume_all)
        menu.add_separator()
        menu.add_command(label="Delete data + record",
                         command=self._delete_data_selected)
        menu.add_command(label="Remove record", command=self._remove_selected)
        menu.add_command(label="Clear finished", command=self._clear_finished)
        actions.configure(menu=menu)
        actions.pack(side="left", padx=(8, 0))
        self.actions_btn = actions
        ToolTip(actions, "All download actions, grouped")

        wrap = ttk.Frame(jobs_frame, style="Panel.TFrame")
        wrap.pack(fill="both", expand=True, pady=(10, 0))
        self.tree = ttk.Treeview(
            wrap, columns=("kind", "name", "status", "percent", "speed", "peers",
                           "downloaded", "added"),
            show="headings", selectmode="browse", height=4)
        for col, label, width in (
                ("kind", "Kind", 95), ("name", "Name", 177),
                ("status", "Status", 80), ("percent", "%", 50),
                ("speed", "Speed", 80), ("peers", "Peers", 50),
                ("downloaded", "Downloaded", 95), ("added", "Added", 60)):
            self.tree.heading(col, text=label)
            self.tree.column(col, width=width,
                             anchor="w" if col == "name" else "center")
        self.tree.tag_configure("running", foreground=OK)
        self.tree.tag_configure("error", foreground=BAD)
        self.tree.tag_configure("done", foreground=MUTED)
        self.tree.tag_configure("paused", foreground=WARN)
        self.tree.tag_configure("queued", foreground=ACCENT)
        self.tree.tag_configure("stopped", foreground=MUTED)
        self.tree.tag_configure("odd", background=_mix(PANEL, PANEL_ALT, 0.45))
        scroll = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview,
                           style="Vertical.TScrollbar")
        self.tree.configure(yscrollcommand=scroll.set)
        xscroll = ttk.Scrollbar(wrap, orient="horizontal",
                                command=self.tree.xview,
                                style="Horizontal.TScrollbar")
        self.tree.configure(xscrollcommand=xscroll.set)
        xscroll.pack(side="bottom", fill="x")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree_scroll = scroll
        scroll.pack(side="right", fill="y")
        self.empty_state = tk.Frame(wrap, bg=PANEL)
        self._empty_icon = None
        try:
            empty_path = os.path.join(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__))), "assets", "icon-256.png")
            if os.path.isfile(empty_path):
                self._empty_icon = tk.PhotoImage(file=empty_path).subsample(
                    3, 3)
                tk.Label(self.empty_state, image=self._empty_icon,
                         bg=PANEL).pack(pady=(0, 8))
        except tk.TclError:
            self._empty_icon = None
        tk.Label(self.empty_state, text="No downloads yet",
                 bg=PANEL, fg=FG,
                 font=(UI_FONT, 15, "bold")).pack()
        tk.Label(self.empty_state,
                 text="Add a .torrent or paste a magnet to get started.",
                 bg=PANEL, fg=MUTED).pack(pady=(4, 0))
        ToolTip(self.tree, "Double-click a job to resume it; select one for details")
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._select_changed())
        self.tree.bind("<Double-1>", lambda _e: self._resume_selected())
        self.tree.bind("<Configure>",
                       lambda _e: self.root.after_idle(self._fit_columns),
                       add="+")

        tk.Frame(outer, bg=BORDER, height=1).pack(fill="x", pady=(10, 0))
        details = ttk.Frame(outer, style="Panel.TFrame", padding=(16, 12))
        details.pack(fill="x")
        title_row = ttk.Frame(details, style="Panel.TFrame")
        title_row.pack(fill="x")
        self.job_title = ttk.Label(title_row, text="No download selected",
                                   style="JobTitle.TLabel")
        self.job_title.pack(side="left")
        self.job_badge = tk.Label(title_row, text="", bg=PANEL, fg=MUTED,
                                  padx=0, pady=0,
                                  font=(UI_FONT, 9, "bold"))
        self.job_status = tk.Label(details, text="", bg=PANEL, fg=MUTED,
                                   font=(UI_FONT, 10), anchor="w")
        self.job_status.pack(fill="x", pady=(3, 10))
        self.progress = ttk.Progressbar(details, mode="determinate", maximum=100,
                                        style="Gov.Horizontal.TProgressbar")
        self.progress.pack(fill="x")

        cards = ttk.Frame(details, style="Panel.TFrame")
        cards.pack(fill="x", pady=(12, 0))
        self.card_speed = self._card(cards, "Speed", emphasis=True)
        self.card_peers = self._card(cards, "Peers")
        self.card_downloaded = self._card(cards, "Downloaded")
        self.card_eta = self._card(cards, "ETA")
        for index, card in enumerate((self.card_speed, self.card_peers,
                                      self.card_downloaded, self.card_eta)):
            if index:
                tk.Frame(cards, bg=BORDER, width=1,
                         height=38).pack(side="left", fill="y", padx=(0, 16))
            card[0].pack(side="left", fill="x", expand=True)

        self.spark = tk.Canvas(details, height=42, bg=PANEL,
                               highlightthickness=0)
        self.spark.pack(fill="x", pady=(8, 0))

        tk.Frame(outer, bg=BORDER, height=1).pack(fill="x", pady=(10, 0))
        logframe = ttk.Frame(outer, style="Panel.TFrame", padding=(16, 10))
        logframe.pack(fill="x", pady=(0, 0))
        self.log_text = tk.Text(logframe, height=3, bg=PANEL, fg=MUTED,
                                relief="flat", font=(MONO_FONT, 9),
                                insertbackground=FG, wrap="word",
                                borderwidth=0, highlightthickness=0)
        log_scroll = ttk.Scrollbar(logframe, orient="vertical",
                                   command=self.log_text.yview,
                                   style="Vertical.TScrollbar")
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        log_scroll.pack(side="right", fill="y")

        self._refresh_badges()
        self._refresh_jobs()

    def _build_header(self, outer: ttk.Frame) -> None:
        self.header_img = None
        head = tk.Frame(outer, bg=BANNER)
        head.pack(fill="x")
        inner = tk.Frame(head, bg=BANNER)
        inner.pack(fill="x", padx=20, pady=(14, 12))
        if self.icon_img is not None:
            tk.Label(inner, image=self.icon_img, bg=BANNER).pack(
                side="left", padx=(0, 14))
        text = tk.Frame(inner, bg=BANNER)
        text.pack(side="left")
        tk.Label(text, text="TorrentGuard", bg=BANNER, fg=FG,
                 font=(UI_FONT, 21, "bold"), anchor="w").pack(fill="x")
        tk.Label(text,
                 text="Download-only · hash-verified · no listening port",
                 bg=BANNER, fg=MUTED,
                 font=(UI_FONT, 10), anchor="w").pack(fill="x", pady=(2, 0))
        right = tk.Frame(inner, bg=BANNER)
        right.pack(side="right")
        tk.Label(right, text="Save to", bg=BANNER, fg=MUTED,
                 font=(UI_FONT, 9), anchor="e").pack(fill="x")
        self.save_path_label = tk.Label(
            right, text="", bg=BANNER, fg=_mix(MUTED, FG, 0.35),
            font=(MONO_FONT, 9), anchor="e")
        self.save_path_label.pack(fill="x")
        tk.Label(right, text=f"v{__version__}", bg=BANNER, fg=MUTED,
                 font=(MONO_FONT, 8), anchor="e").pack(fill="x", pady=(2, 0))
        tk.Frame(head, bg=_mix(BORDER, ACCENT, 0.35),
                 height=1).pack(fill="x", side="bottom")

        self.badges = tk.Frame(outer, bg=BG)
        self.badges.pack(fill="x", pady=(10, 0))
        self._badge_labels: list[tuple] = []
        self._refresh_header()

    def _refresh_header(self) -> None:
        path = os.path.expanduser(self.state.settings.download_dir)
        shown = path.replace(os.path.expanduser("~"), "~", 1)
        try:
            narrow = self.root.winfo_width() < 1000
        except tk.TclError:
            narrow = False
        if narrow:
            shown = "…/" + os.path.basename(shown)
        elif len(shown) > 42:
            shown = "…" + shown[-41:]
        try:
            if self.save_path_label.cget("text") != shown:
                self.save_path_label.configure(text=shown)
        except (AttributeError, tk.TclError):
            pass

    def _card(self, parent: ttk.Frame, caption: str, *,
              emphasis: bool = False):
        frame = tk.Frame(parent, bg=PANEL, pady=2)
        value = tk.Label(frame, text="—", bg=PANEL, fg=FG,
                         font=(UI_FONT, 22 if emphasis else 15, "bold"),
                         anchor="w")
        value.pack(anchor="w")
        tk.Label(frame, text=caption, bg=PANEL, fg=MUTED,
                 font=(UI_FONT, 9), anchor="w").pack(anchor="w", pady=(1, 0))
        return frame, value

    # -- responsive width / log height -----------------------------------
    def _main_wheel(self, event) -> str | None:
        widget = event.widget
        for inner in (self.tree, self.log_text):
            if widget is inner:
                return None
        if getattr(event, "num", None) == 4:
            amount = -1
        elif getattr(event, "num", None) == 5:
            amount = 1
        else:
            amount = -1 if getattr(event, "delta", 0) > 0 else 1
        self._main_canvas.yview_scroll(amount, "units")
        return "break"

    def _on_canvas_configure(self, event) -> None:
        # Fill the window when it is taller than the content; otherwise use
        # the content height so the scrollbar can reach everything.
        height = max(event.height, self.outer.winfo_reqheight())
        self._main_canvas.itemconfigure(self._main_window,
                                        width=max(1, event.width),
                                        height=max(1, height))

    def _on_outer_configure(self, _event=None) -> None:
        canvas = self._main_canvas
        try:
            box = canvas.bbox("all")
            if box is None:
                return
            canvas.configure(scrollregion=box)
            # Keep the scrollbar available: at compact sizes the lower
            # details/log are off-screen and must remain reachable.
        except tk.TclError:
            pass

    def _layout_badges(self) -> None:
        if not self._badge_labels:
            return
        try:
            columns = 7 if self.root.winfo_width() >= 1180 else 4
        except tk.TclError:
            columns = 4
        for index, (frame, _dot, _word) in enumerate(self._badge_labels):
            frame.grid(row=index // columns, column=index % columns,
                       sticky="w", padx=(0, 14), pady=(0, 2))

    def _on_configure(self, event) -> None:
        if event.widget is not self.root:
            return
        self._layout_badges()
        width = self.root.winfo_width()
        if width < 1150:
            if self.context_btn.winfo_manager():
                self.context_btn.pack_forget()
        elif not self.context_btn.winfo_manager():
            self.context_btn.pack(side="left", before=self.actions_btn)
        height = self.root.winfo_height()
        lines = 3 if height >= 780 else 2 if height >= 700 else 1
        if int(self.log_text.cget("height")) != lines:
            self.log_text.configure(height=lines)
        self._fit_columns()

    def _fit_columns(self) -> None:
        """Keep every job column visible at any window width."""
        width = self.tree.winfo_width()
        if width < 80:
            return
        specs = {
            "kind": (110, 0.06), "name": (190, 0.30), "status": (90, 0.09),
            "percent": (60, 0.07), "speed": (90, 0.11), "peers": (60, 0.07),
            "downloaded": (125, 0.12), "added": (75, 0.08),
        }
        minimum = sum(minimum for minimum, _weight in specs.values())
        extra = max(0, width - minimum - 4)
        weight_sum = sum(weight for _minimum, weight in specs.values())
        widths = {}
        left = extra
        for column, (min_width, weight) in specs.items():
            share = int(extra * weight / weight_sum)
            widths[column] = min_width + share
            left -= share
        widths["name"] += max(0, left)
        for column, value in widths.items():
            if int(float(self.tree.column(column, "width"))) != value:
                self.tree.column(column, width=value)

    # -- polling ---------------------------------------------------------
    def _schedule(self) -> None:
        self._dirty = True

    def _tick(self) -> None:
        try:
            try:
                self.state.process_queue()
            except Exception:                        # noqa: BLE001
                pass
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
        bwrap = bool(shutil.which("bwrap"))
        if os.name == "nt":
            if win_sandbox.available():
                sandbox_text, sandbox_state = "AppContainer", 0
                sandbox_tip = ("Windows AppContainer sandbox: workers see only "
                               "the granted share/download folders.")
            else:
                sandbox_text, sandbox_state = "no fs sandbox", 1
                sandbox_tip = ("Windows sandbox is unavailable; sharing runs "
                               "as your user in a separate process.")
        else:
            sandbox_text, sandbox_state = (
                "sandboxed" if bwrap else "unsandboxed",
                0 if bwrap else 2)
            sandbox_tip = "bubblewrap sandbox is available for sharing."
        try:
            no_port = netshield.audit().get("no_listener", True)
        except Exception:
            no_port = True
        running = [job for job in self._jobs.values()
                   if job.get("status") == "running"]
        shares = [job for job in running if job.get("kind") == "seed"]
        listening = [job for job in running
                     if "--listen" in (job.get("argv") or [])]
        settings = self.state.settings
        vpn_state, vpn_label = 2, "VPN off"
        if settings.vpn_iface:
            try:
                ok, _reason = netshield.make_vpn_guard(
                    settings.vpn_iface, require=True)()
            except Exception:
                ok = False
            vpn_state = 0 if ok else 2
            vpn_label = (f"VPN {settings.vpn_iface}" if ok
                         else f"VPN {settings.vpn_iface} down")
        try:
            defs = clamupdate.load_status()
        except Exception:                       # noqa: BLE001
            defs = {"date_text": "", "not_updated": True, "stale": False,
                    "age_days": None, "error": "status unavailable"}
        if defs.get("not_updated"):
            defs_text = ("defs " + defs["date_text"] + " !"
                         if defs.get("date_text") else "defs not updated")
            defs_state = 2
        elif defs.get("stale"):
            days = int(defs.get("age_days") or 0)
            defs_text = f"defs {defs['date_text']} · {days}d"
            defs_state = 1
        else:
            defs_text = f"defs {defs.get('date_text') or 'ready'}"
            defs_state = 0
        if defs.get("not_updated"):
            if defs.get("date_text"):
                defs_tip = (
                    "ClamAV definitions dated " + defs["date_text"] +
                    " have not been updated by TorrentGuard. Clean scans "
                    "are treated as caution, not safe. "
                    + (defs.get("error") or "Update has not succeeded yet."))
            else:
                defs_tip = ("ClamAV definitions have not been updated; clean "
                            "scans are treated as caution. "
                            + (defs.get("error") or
                               "Update has not succeeded yet."))
        elif defs.get("stale"):
            defs_tip = (f"ClamAV definitions are {defs.get('age_days', 0):.1f} "
                        f"days old (dated {defs.get('date_text')}); update "
                        "failed or has not run recently.")
        else:
            defs_tip = (f"ClamAV definitions dated {defs.get('date_text')} "
                        "are current; updated automatically.")
        badges = [
            ("no upload" if not shares else f"sharing {len(shares)}",
             2 if shares else 0),
            ("port open" if not no_port or listening else "no open port",
             2 if (not no_port or listening) else 0),
            ("hash-verified", 0),
            ("ClamAV on" if clam else "no antivirus", 0 if clam else 2),
            (defs_text, defs_state),
            (sandbox_text, sandbox_state),
            (vpn_label, vpn_state),
        ]
        badge_tips = (
            "Downloads never upload; sharing is a separate, opt-in seed job.",
            "Nothing listens on a port; the downloader is outbound-only.",
            "Every piece was SHA-1 checked against the torrent before writing.",
            "ClamAV content scanning is active; keygen/PUA signatures are advisories.",
            defs_tip,
            sandbox_tip,
            "Optional VPN binding; a configured VPN that is down fails closed. Click to configure.",
        )
        if len(badges) != len(self._badge_labels):
            for frame, _dot, _word in self._badge_labels:
                frame.destroy()
            self._badge_labels = []
            self._badge_tooltips = []
            for index, (_text, _state) in enumerate(badges):
                frame = tk.Frame(self.badges, bg=self.badges.cget("bg"))
                dot = tk.Label(frame, text="●", font=(UI_FONT, 8),
                               bg=self.badges.cget("bg"), fg=OK)
                dot.pack(side="left")
                word = tk.Label(frame, text="", font=(UI_FONT, 9),
                                bg=self.badges.cget("bg"), fg=MUTED)
                word.pack(side="left", padx=(4, 0))
                self._badge_labels.append((frame, dot, word))
                self._badge_tooltips.append(
                    ToolTip(frame, badge_tips[index]))
                if index == 6:
                    for widget in (frame, dot, word):
                        widget.configure(cursor="hand2")
                        widget.bind("<Button-1>",
                                    lambda _e: self._open_vpn_settings())
        self._layout_badges()
        for (frame, dot, word), (text, state) in zip(self._badge_labels,
                                                     badges):
            colour = (OK, WARN, BAD)[state]
            dot.configure(fg=colour)
            word.configure(text=text, fg=colour if state else MUTED)
        if len(self._badge_tooltips) > 4:
            self._badge_tooltips[4].text = defs_tip

    def _refresh_jobs(self) -> None:
        try:
            fetched = self.state.jobs()
        except Exception:
            fetched = []
        self._jobs = {job["id"]: job for job in fetched}
        for job in fetched:
            previous = self._known_status.get(job["id"])
            if (previous == "running" and job.get("status") == "done"
                    and job.get("kind") in ("download", "scan", "verify")):
                self._show_toast(job)
        self._known_status = {job["id"]: job.get("status", "")
                              for job in fetched}
        signature = tuple(
            (job["id"], job.get("status"), round(job.get("percent", 0), 1),
             int(job.get("rate", 0) // 1024), job.get("peers", 0))
            for job in fetched)
        if signature != self._job_sig:
            self._job_sig = signature
            selected = self.tree.selection()[0] if self.tree.selection() else ""
            self.tree.delete(*self.tree.get_children())
            glyphs = {"download": "Download", "seed": "Seed"}
            if fetched:
                if not self.tree.winfo_ismapped():
                    self.tree.pack(side="left", fill="both", expand=True)
                if not self.tree_scroll.winfo_ismapped():
                    self.tree_scroll.pack(side="right", fill="y")
                self.tree.configure(show="headings")
                self.empty_state.place_forget()
            else:
                self.tree.pack_forget()
                self.tree_scroll.pack_forget()
                self.empty_state.place(relx=0.5, rely=0.5, anchor="center")
                self.empty_state.lift()
            for index, job in enumerate(fetched):
                status = job.get("status", "?")
                tag = ("running" if status == "running" else
                       "paused" if status == "paused" else
                       "queued" if status == "queued" else
                       "error" if status in ("error", "failed") else
                       "done" if status == "done" else "stopped")
                shown = ("sharing" if job.get("kind") == "seed"
                         and status == "running" else
                         "done" if status == "done" else status)
                shown = "● " + shown
                self.tree.insert(
                    "", "end", iid=job["id"],
                    tags=(tag, "odd") if index % 2 else (tag,),
                    values=(glyphs.get(job.get("kind"), job.get("kind", "?")),
                            job.get("label", "?"), shown,
                            f"{100.0 if status == 'done' else job.get('percent', 0):.1f}%"
                            if job.get("kind") in ("download", "scan", "verify") else "-",
                            f"{human(job.get('rate', 0))}/s"
                            if status == "running"
                            and job.get("kind") == "download" else "-",
                            (job.get("peers", "-")
                             if status == "running" else "-"),
                            (f"{job.get('files_done') or 0}/"
                             f"{job.get('files_total')} files"
                             if job.get("kind") == "scan"
                             and job.get("files_total") else
                             human(max(job.get("downloaded", 0),
                                       job.get("size", 0) or 0)
                                   if status == "done"
                                   else job.get("downloaded", 0))),
                            _age(job.get("started", 0))))
            if selected and selected in self._jobs:
                self.tree.selection_set(selected)
            elif fetched:
                self.tree.selection_set(fetched[0]["id"])
        running = sum(1 for job in fetched if job.get("status") == "running")
        paused = sum(1 for job in fetched if job.get("status") == "paused")
        queued = sum(1 for job in fetched if job.get("status") == "queued")
        self.active_label.configure(
            text=f"{running} running · {paused} paused · "
                 f"{queued} queued · {len(fetched)} total")
        self._refresh_header()
        self._refresh_actions()
        self._refresh_details()

    def _selected_job(self) -> dict | None:
        selection = self.tree.selection()
        if not selection:
            return None
        return self._jobs.get(selection[0])

    def _select_changed(self) -> None:
        self._refresh_actions()
        self._refresh_details()

    def _refresh_actions(self) -> None:
        job = self._selected_job()
        label, action = context_action(job)
        self.context_btn.configure(
            text=label, state="normal" if action else "disabled")

    def _context_action(self) -> None:
        job = self._selected_job()
        _label, action = context_action(job)
        {"pause": self._pause_selected,
         "stop": self._stop_selected,
         "open_folder": self._open_folder,
         "resume": self._resume_selected}.get(action, lambda: None)()

    def _refresh_details(self) -> None:
        job = self._selected_job()
        if not job:
            self.job_title.configure(text="No download selected")
            self.job_badge.pack_forget()
            self.job_status.configure(text="add a torrent to start", fg=MUTED)
            self.progress.configure(value=0,
                                    style="Gov.Horizontal.TProgressbar")
            for _frame, value in (self.card_speed, self.card_peers,
                                  self.card_downloaded, self.card_eta):
                value.configure(text="—")
            self._draw_sparkline([])
            return
        status = job.get("status", "?")
        kind = job.get("kind", "download")
        rate = job.get("rate", 0) or 0
        peers = job.get("peers", 0) or 0
        downloaded, total = download_totals(job)
        live = status == "running"
        if not live:
            rate = 0
            peers = 0
        if status == "done" and total:
            downloaded = max(downloaded, total)
        name = str(job.get("label", "?"))
        if len(name) > 72:
            name = name[:71] + "…"
        self.job_title.configure(text=name)
        badge = ("sharing" if kind == "seed" and status == "running" else
                 "complete" if status == "done" else status)
        badge_colour = {"running": OK, "done": MUTED, "paused": WARN,
                        "queued": ACCENT, "error": BAD, "failed": BAD,
                        "sharing": WARN, "stopped": MUTED}.get(
                            badge, MUTED)
        self.job_badge.configure(text=f"● {badge}", fg=badge_colour)
        if not self.job_badge.winfo_ismapped():
            self.job_badge.pack(side="left", padx=(10, 0))
        if kind == "watch":
            text = ("watching for .torrent/.magnet files — drop a file into "
                    "the download folder" if status == "running"
                    else f"watcher {status}")
            for _frame, value in (self.card_speed, self.card_peers,
                                  self.card_downloaded, self.card_eta):
                value.configure(text="—")
            percent = 0.0
        elif kind == "verify":
            verified = int(job.get("verified_files", 0) or 0)
            total_files = int(job.get("total_files", 0) or 0)
            missing = int(job.get("missing_pieces", 0) or 0)
            skipped = int(job.get("skipped_pieces", 0) or 0)
            if status == "running":
                text = (f"verifying — {job.get('percent', 0):.1f}% "
                        f"({job.get('pieces', '')})")
            elif status == "done":
                if missing:
                    detail = f"{missing} piece(s) missing or corrupt"
                elif skipped:
                    detail = (f"selected hashes match; {skipped} shared "
                              "piece(s) cannot be re-hashed")
                else:
                    detail = "all hashes match"
                text = f"verified {verified}/{total_files} file(s) — {detail}"
                if job.get("report"):
                    text += " · report saved"
            elif status == "error":
                text = f"verify failed: {job.get('error') or 'see the job log'}"
            else:
                text = f"verify {status}"
            for _frame, value in (self.card_speed, self.card_peers,
                                  self.card_eta):
                value.configure(text="—")
            self.card_downloaded[1].configure(
                text=(f"{verified}/{total_files} files" if total_files else "—"))
            percent = float(job.get("percent", 0) or 0) if status != "done" else 100.0
        elif kind == "scan":
            dangerous = int(job.get("dangerous", 0) or 0)
            caution = int(job.get("caution", 0) or 0)
            done, total = job.get("files_done"), job.get("files_total")
            type_warnings = int(job.get("type_warnings", 0) or 0)
            advisories = int(job.get("advisories", 0) or 0)
            not_scanned = int(job.get("not_scanned", 0) or 0)
            content_scanned = int(job.get("content_scanned", 0) or 0)
            chunked = int(job.get("chunked_files", 0) or 0)
            if status == "running":
                text = "scanning"
                if total:
                    text += f" — {done or 0}/{total} files"
                if job.get("current"):
                    text += f" · {job['current'].split('/')[-1][:60]}"
                text += f" · {dangerous} dangerous, {caution} caution so far"
            elif status == "done":
                text = f"scan finished — {dangerous} malware"
                if advisories:
                    text += f" · {advisories} advisory (kept)"
                if type_warnings:
                    text += f" · {type_warnings} type warning(s)"
                if caution:
                    text += f" · {caution} caution"
                if content_scanned:
                    text += f" · content-scanned {content_scanned}"
                if chunked:
                    text += f" ({chunked} chunked)"
                if not_scanned:
                    text += f" · {not_scanned} NOT scanned (too large)"
                if job.get("clamav_used") is False:
                    text += " · ClamAV unavailable (type rules only)"
                elif job.get("clamav_verified"):
                    text += " · ClamAV self-test ok"
                if job.get("scan_errors"):
                    text += f" · {job['scan_errors']} problem(s)"
                if job.get("report"):
                    text += " · report saved"
            elif status == "error":
                text = f"scan failed: {job.get('error') or 'see the job log'}"
            else:
                text = {"paused": "scan paused",
                        "stopped": "scan stopped — Restart or run Scan selected"
                        }.get(status, f"scan {status}")
            self.card_speed[1].configure(text="—")
            self.card_peers[1].configure(text="—")
            self.card_downloaded[1].configure(
                text=(f"{done or 0}/{total} files" if total else "—"))
            self.card_eta[1].configure(text="—")
            percent = float(job.get("percent", 0) or 0) if status != "done" else 100.0
        elif kind not in ("download", "seed"):
            text = ({"paused": "paused — press Resume (or double-click) "
                               "to continue",
                     "stopped": "stopped — Resume continues, Restart runs it "
                                "again",
                     "done": "finished"}.get(status, status))
            for _frame, value in (self.card_speed, self.card_peers,
                                  self.card_downloaded, self.card_eta):
                value.configure(text="—")
            percent = 0.0
        elif kind == "download":
            if status == "running":
                text = f"{job.get('percent', 0):.1f}%"
                if peers == 0:
                    text += ("   ·   waiting for peers — it keeps retrying "
                             "until you stop it")
                else:
                    text += f"   ·   {peers} peer(s) connected"
                if job.get("files"):
                    text += f"   ·   {job['files']} file(s)"
                if job.get("live_scan"):
                    text += "   ·   live scanning finished files"
                kicked = int(job.get("peers_kicked", 0) or 0)
                if kicked:
                    text += f"   ·   replaced {kicked} slow/dead peer(s)"
            elif status == "done":
                text = (f"complete — {human(downloaded)} downloaded"
                        + (f"   ·   {job['files']} file(s)"
                           if job.get("files") else ""))
            elif status == "paused":
                text = "paused — press Resume (or double-click) to continue"
            elif status == "queued":
                reason = job.get("queue_reason") or ""
                text = "queued — " + (f"{reason}; " if reason else "")
                text += "starts automatically (Settings → Downloads)"
            elif status == "stopped":
                text = ("stopped — press Resume to continue from the last "
                        "saved pieces, or Restart to run it again")
            else:
                text = f"{status}: {job.get('error') or 'see the job log'}"
            eta = ("--:--" if not (total and rate)
                   else human_time(max(0, total - downloaded) / rate))
            self.card_speed[1].configure(
                text=f"{human(rate)}/s" if live else "—",
                fg=ACCENT if live and rate else FG)
            self.card_peers[1].configure(
                text=f"{peers}" if live else ("0" if status == "done" else "—"))
            self.card_downloaded[1].configure(
                text=human(downloaded) + (f" / {human(total)}" if total else ""))
            self.card_eta[1].configure(
                text=eta if live else "—")
            percent = float(job.get("percent", 0) or 0)
            if status == "done":
                percent = 100.0
        else:
            text = (f"sharing · {human(job.get('uploaded', 0))} uploaded · "
                    f"{peers} peer(s) · {job.get('slots', 0)} slot(s)")
            self.card_speed[1].configure(text="—")
            self.card_peers[1].configure(text=f"{peers}")
            self.card_downloaded[1].configure(text="—")
            self.card_eta[1].configure(text="—")
            percent = 0.0
        colour = (BAD if status in ("error", "failed") else
                  BAD if kind == "scan" and status == "done"
                  and int(job.get("dangerous", 0) or 0) else
                  WARN if kind == "scan" and status == "done"
                  and (job.get("clamav_used") is False
                       or int(job.get("scan_errors", 0) or 0)
                       or int(job.get("not_scanned", 0) or 0)) else
                  BAD if kind == "verify" and status == "done"
                  and int(job.get("missing_pieces", 0) or 0) else
                  OK if status == "done" else
                  WARN if status in ("paused",) else
                  WARN if (kind == "download" and peers == 0
                           and status == "running") else MUTED)
        self.job_status.configure(text=text, fg=colour)
        if status in ("error", "failed"):
            bar_style = "Bad.Horizontal.TProgressbar"
        elif (kind == "scan" and status == "done"
              and int(job.get("dangerous", 0) or 0)):
            bar_style = "Bad.Horizontal.TProgressbar"
        elif (kind == "scan" and status == "done"
              and (job.get("clamav_used") is False
                   or int(job.get("scan_errors", 0) or 0)
                   or int(job.get("not_scanned", 0) or 0))):
            bar_style = "Wait.Horizontal.TProgressbar"
        elif (kind == "verify" and status == "done"
              and int(job.get("missing_pieces", 0) or 0)):
            bar_style = "Bad.Horizontal.TProgressbar"
        elif status in ("paused", "stopped", "queued"):
            bar_style = "Wait.Horizontal.TProgressbar"
        elif status == "running" and peers == 0 and kind == "download":
            bar_style = "Wait.Horizontal.TProgressbar"
        elif status == "running" and kind == "download":
            bar_style = "Accent.Horizontal.TProgressbar"
        else:
            bar_style = "Gov.Horizontal.TProgressbar"
        self.progress.configure(value=percent, style=bar_style)
        self._draw_sparkline(job.get("rate_history") or [])

    def _draw_sparkline(self, history: list) -> None:
        self.spark.delete("all")
        width = max(10, self.spark.winfo_width())
        height = max(10, self.spark.winfo_height())
        for step in (1, 2, 3):
            y = height * step / 4
            self.spark.create_line(0, y, width, y, fill=_mix(FIELD, BORDER, 0.7))
        if not history:
            self.spark.create_text(10, 9, anchor="w", text="Live speed",
                                   fill=MUTED, font=(UI_FONT, 9, "bold"))
            self.spark.create_text(width - 8, 9, anchor="e",
                                   text="waiting for samples", fill=MUTED,
                                   font=(UI_FONT, 9))
            self.spark.create_line(10, height - 8, width - 8, height - 8,
                                   fill=_mix(PANEL, BORDER, 0.7))
            return
        peak = max(max(history), 1)
        step = width / max(1, len(history) - 1)
        points = []
        for index, value in enumerate(history):
            points.append(index * step)
            points.append(height - 4 - (value / peak) * (height - 12))
        if len(points) >= 4:
            area = [0, height, *points, width, height]
            self.spark.create_polygon(*area, fill=_mix(FIELD, OK, 0.22),
                                      outline="")
            self.spark.create_line(*points, fill=OK, width=2, smooth=True)
        self.spark.create_text(width - 8, 10, anchor="e",
                               text=f"peak {human(peak)}/s", fill=MUTED,
                               font=(UI_FONT, 9))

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
        """In-window magnet modal.

        A Toplevel here hit a Tk/X11 stacking hole (parts of the main window
        showed through); an overlay inside the main window is opaque, keeps the
        action row visible and lets us use the same card styling everywhere.
        """
        ToolTip.hide_all()
        existing = getattr(self, "_magnet_overlay", None)
        if existing is not None:
            try:
                existing.destroy()
            except tk.TclError:
                pass
            self._magnet_overlay = None

        overlay = tk.Frame(self.root, bg=BG)
        overlay.place(relx=0, rely=0, relwidth=1, relheight=1)
        overlay.lift()
        self._magnet_overlay = overlay
        width = max(600, min(760, max(640, self.root.winfo_width()) - 48))
        card = tk.Frame(overlay, bg=PANEL, highlightthickness=1,
                        highlightbackground=BORDER)
        card.place(relx=0.5, rely=0.5, anchor="center", width=width, height=340)
        card.columnconfigure(0, weight=1)
        card.rowconfigure(1, weight=1)

        header = tk.Frame(card, bg=PANEL, padx=18, pady=13)
        header.grid(row=0, column=0, sticky="ew")
        try:
            self._magnet_icon = self.icon_img.subsample(2, 2) \
                if self.icon_img is not None else None
        except tk.TclError:
            self._magnet_icon = None
        if self._magnet_icon is not None:
            tk.Label(header, image=self._magnet_icon, bg=PANEL).pack(
                side="left", padx=(0, 12))
        titles = tk.Frame(header, bg=PANEL)
        titles.pack(side="left", fill="x", expand=True)
        tk.Label(titles, text="Add from a magnet link", bg=PANEL, fg=FG,
                 font=(UI_FONT, 16, "bold"), anchor="w").pack(fill="x")
        tk.Label(titles,
                 text="Paste a magnet link or use Paste. "
                      "Right-click for Paste/Copy.",
                 wraplength=520,
                 bg=PANEL, fg=MUTED, font=(UI_FONT, 9),
                 anchor="w").pack(fill="x", pady=(2, 0))
        close = tk.Label(header, text="×", bg=PANEL, fg=MUTED,
                         font=(UI_FONT, 18), cursor="hand2")
        close.pack(side="right", padx=(10, 0))
        close.bind("<Button-1>", lambda _e: overlay.destroy())
        tk.Frame(card, bg=ACCENT, height=2).grid(row=0, column=0, sticky="sew")

        body = tk.Frame(card, bg=PANEL, padx=18, pady=14)
        body.grid(row=1, column=0, sticky="nsew")
        body.columnconfigure(0, weight=1)
        body.rowconfigure(1, weight=1)
        tk.Label(body, text="Magnet link", bg=PANEL, fg=MUTED,
                 font=(UI_FONT, 9), anchor="w").grid(
            row=0, column=0, sticky="w")
        field = tk.Frame(body, bg=BORDER, padx=1, pady=1)
        field.grid(row=1, column=0, sticky="nsew", pady=(5, 6))
        field.columnconfigure(0, weight=1)
        field.rowconfigure(0, weight=1)
        text = tk.Text(field, height=4, wrap="word", bg=FIELD, fg=FG,
                       insertbackground=FG, relief="flat", font=(
                           MONO_FONT, 10), borderwidth=0,
                       highlightthickness=0, padx=9, pady=8)
        text.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(field, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        scroll.grid(row=0, column=1, sticky="ns")

        status = tk.Label(body, text="", bg=PANEL, fg=MUTED, anchor="w",
                          font=(UI_FONT, 9))
        status.grid(row=2, column=0, sticky="sw")

        footer = tk.Frame(card, bg=PANEL, padx=18, pady=12)
        footer.grid(row=2, column=0, sticky="ew")
        paste_btn = ttk.Button(footer, text="Paste from clipboard")
        paste_btn.pack(side="left")
        ttk.Button(footer, text="Cancel",
                   command=overlay.destroy).pack(side="right", padx=(6, 0))
        add = ttk.Button(footer, text="Add magnet",
                         style="Accent.TButton")
        add.pack(side="right", padx=6)

        def paste_clipboard() -> None:
            try:
                data = self.root.clipboard_get()
            except tk.TclError:
                status.configure(text="The clipboard is empty.", fg=WARN)
                return
            data = data.strip()
            if not data:
                status.configure(text="The clipboard is empty.", fg=WARN)
                return
            text.delete("1.0", "end")
            text.insert("1.0", data)
            text.see("end")
            text.focus_set()
            status.configure(text="Pasted — press Add magnet.", fg=OK)

        def submit() -> None:
            raw = text.get("1.0", "end").strip()
            value = "".join(raw.split())
            if not value:
                status.configure(text="Paste a magnet link first.", fg=BAD)
                text.focus_set()
                return
            overlay.destroy()
            self._magnet_overlay = None
            self._begin(value)

        def popup(event) -> None:
            menu = tk.Menu(text, tearoff=0, bg=PANEL, fg=FG,
                           activebackground=SELECTION, activeforeground=FG,
                           bd=0)
            menu.add_command(label="Paste", command=paste_clipboard)
            menu.add_command(label="Cut",
                             command=lambda: text.event_generate("<<Cut>>"))
            menu.add_command(label="Copy",
                             command=lambda: text.event_generate("<<Copy>>"))
            menu.add_command(label="Select all",
                             command=lambda: (text.tag_add("sel", "1.0", "end"),
                                              text.mark_set("insert", "end")))
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()

        text.bind("<Button-3>", popup)
        text.bind("<Escape>", lambda _e: overlay.destroy())
        text.bind("<Control-Return>", lambda _e: (submit(), "break")[1])
        add.configure(command=submit)
        paste_btn.configure(command=paste_clipboard)
        ToolTip(paste_btn, "Read the clipboard without using Ctrl+V")
        for widget in (overlay, card, header, body, footer, text, close,
                       add, paste_btn):
            try:
                widget.bind("<Escape>", lambda _e: overlay.destroy())
            except tk.TclError:
                pass
        text.focus_set()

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
        if self._selection_opening:
            return                  # two pollers must not open two dialogs
        if self.state.phase == Phase.SELECTING:
            self._selection_opening = True
            try:
                self._open_file_dialog()
            finally:
                self._selection_opening = False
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
    def _resume_selected(self) -> None:
        job = self._selected_job()
        if job and job.get("status") in ("paused", "stopped", "error",
                                          "failed"):
            if self.state.resume_job(job["id"]):
                self._job_sig = ()
                self._refresh_jobs()
                chosen = self.state.selected_job
                if chosen in self._jobs:
                    self.tree.selection_set(chosen)

    def _pause_selected(self) -> None:
        job = self._selected_job()
        if job and job.get("status") == "running":
            self.state.pause_job(job["id"])
            self._job_sig = ()
            self._refresh_jobs()

    def _restart_selected(self) -> None:
        job = self._selected_job()
        if job:
            self.state.restart_job(job["id"])
            self._job_sig = ()
            self._refresh_jobs()
            if job["id"] in self._jobs:
                self.tree.selection_set(job["id"])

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

    def _scan_selected(self) -> None:
        job = self._selected_job()
        if not job:
            return
        if job.get("kind") == "scan":
            self.state.scan_folder()
        else:
            self.state.scan_job(job)
        self._refresh_jobs()

    def _show_toast(self, job: dict) -> None:
        self._toast_job = job
        kind = job.get("kind")
        if kind == "scan":
            detail = (f"{job.get('dangerous', 0)} dangerous, "
                      f"{job.get('caution', 0)} caution")
        elif kind == "verify":
            detail = (f"{job.get('verified_files', 0)}/"
                      f"{job.get('total_files', 0)} files verified")
        else:
            detail = human(job.get("downloaded", 0))
        self.toast_label.configure(
            text=f"{job.get('label', 'job')[:60]} finished — {detail}")
        self.toast.pack(fill="x", pady=(0, 6), after=self.toolbar)

    def _hide_toast(self) -> None:
        self._toast_job = None
        self.toast.pack_forget()

    def _open_toast(self) -> None:
        if self._toast_job is not None:
            self.state.open_folder(self._toast_job)
        self._hide_toast()

    def _open_report_selected(self) -> None:
        self.state.open_report(self._selected_job())

    def _open_help(self) -> None:
        HelpDialog(self.root)

    def _watch_folder(self) -> None:
        job_id = self.state.watch_folder()
        self._refresh_jobs()
        if job_id in self._jobs:
            self.tree.selection_set(job_id)

    def _pause_all(self) -> None:
        for job in self.state.jobs():
            if job.get("status") == "running":
                self.state.pause_job(job["id"])
        self._job_sig = ()
        self._refresh_jobs()

    def _resume_all(self) -> None:
        for job in self.state.jobs():
            if job.get("status") == "paused":
                self.state.resume_job(job["id"])
        self.state.process_queue()
        self._job_sig = ()
        self._refresh_jobs()

    def _verify_selected(self) -> None:
        job = self._selected_job()
        if job:
            job_id = self.state.verify_job(job)
            if job_id:
                self._refresh_jobs()
                if job_id in self._jobs:
                    self.tree.selection_set(job_id)

    def _open_log_selected(self) -> None:
        job = self._selected_job()
        if job:
            LogDialog(self.root, job)

    def _delete_data_selected(self) -> None:
        job = self._selected_job()
        if not job:
            return
        path = self.state.data_path_for(job)
        if not messagebox.askyesno(
                "Delete data and record",
                f"Permanently delete this download and its record?\n\n{path}"):
            return
        ok, message = self.state.delete_data(job["id"])
        if ok:
            self._job_sig = ()
            self._refresh_jobs()
        else:
            messagebox.showerror("TorrentGuard", message)

    def _open_quarantine(self) -> None:
        QuarantineDialog(self.root, self.state)

    def _open_settings(self) -> None:
        SettingsWindow(self.root, self.state, self)

    def _open_vpn_settings(self) -> None:
        VpnWindow(self.root, self.state, self)

    def _apply_theme(self, name: str) -> None:
        name = _use_theme(name)
        self._theme = name
        self.state.settings.theme = name
        self.state.settings.theme_chosen = True
        self.state.save_settings()
        for child in list(self.root.winfo_children()):
            child.destroy()
        self._job_sig = ()
        self._log_len = 0
        self._build()
        self.state.log(f"theme: {THEME_LABELS.get(name, name)}")

    def start_background_updates(self) -> None:
        if self._clam_updater is None:
            self._clam_updater = clamupdate.Updater(self.state.log)
            self._clam_updater.start()

    def _on_close(self) -> None:
        try:
            if self.root.state() == "normal":
                self.state.settings.window_geometry = self.root.geometry()
        except tk.TclError:
            pass
        self.state.save_settings()
        if self._clam_updater is not None:
            self._clam_updater.stop()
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


class VpnWindow(tk.Toplevel):
    """Focused VPN setup: pick the VPN interface and explain Nord on SteamOS."""

    def __init__(self, parent: tk.Misc, state: AppState,
                 app: TorrentGuardGUI) -> None:
        super().__init__(parent)
        self.state = state
        self.app = app
        self.title("TorrentGuard — VPN configuration")
        self.configure(bg=BG)
        self.geometry(_dialog_geometry(parent, 900, 780))
        self.minsize(650, 480)
        self.transient(parent)

        actions = ttk.Frame(self, style="Panel.TFrame", padding=(16, 10))
        actions.pack(fill="x", side="bottom")
        ttk.Button(actions, text="Open network settings",
                   command=self._open_network).pack(side="left")
        ttk.Button(actions, text="Close", command=self.destroy).pack(
            side="right")
        ttk.Button(actions, text="Save", style="Accent.TButton",
                   command=self._save).pack(side="right", padx=(0, 8))

        body = ttk.Frame(self, style="Panel.TFrame")
        body.pack(fill="both", expand=True)
        canvas = tk.Canvas(body, bg=PANEL, highlightthickness=0,
                           borderwidth=0)
        scroll = tk.Scrollbar(body, orient="vertical", width=12,
                              command=canvas.yview, bg=BORDER,
                              troughcolor=PANEL_ALT, activebackground=ACCENT,
                              highlightthickness=0, bd=0)
        canvas.configure(yscrollcommand=scroll.set)
        canvas.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        panel = ttk.Frame(canvas, style="Panel.TFrame", padding=16)
        window = canvas.create_window((0, 0), window=panel, anchor="nw")
        panel.bind("<Configure>", lambda _e: canvas.configure(
            scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", self._on_vpn_body_configure)
        self._canvas = canvas
        self._scroll = scroll
        self._vpn_panel = panel
        self._vpn_window = window

        ttk.Label(panel, text="VPN configuration", style="Panel.TLabel",
                  font=(UI_FONT, 15, "bold")).pack(anchor="w")
        ttk.Label(panel,
                  text="TorrentGuard binds outbound traffic to the VPN "
                       "interface; it does not log in to a VPN provider.",
                  style="PanelMuted.TLabel", wraplength=560,
                  justify="left").pack(anchor="w", pady=(4, 12))

        row = ttk.Frame(panel, style="Panel.TFrame")
        row.pack(fill="x")
        ttk.Label(row, text="VPN interface", style="Panel.TLabel").pack(
            side="left")
        self.iface_var = tk.StringVar(value=state.settings.vpn_iface or "")
        self.combo = ttk.Combobox(row, textvariable=self.iface_var,
                                  width=18)
        self.combo.pack(side="left", padx=8)
        ttk.Button(row, text="Refresh", command=self._refresh).pack(
            side="left")
        self.status = ttk.Label(panel, text="", style="PanelMuted.TLabel",
                                wraplength=560, justify="left")
        self.status.pack(anchor="w", pady=(8, 0))
        self.mesh_status = ttk.Label(
            panel, text="", style="PanelMuted.TLabel", wraplength=560,
            justify="left")
        self.mesh_status.pack(anchor="w", pady=(4, 0))

        self.require_var = tk.BooleanVar(value=state.settings.require_vpn)
        ttk.Checkbutton(panel,
                        text="Refuse to start downloads unless this VPN is up",
                        variable=self.require_var,
                        style="Panel.TCheckbutton").pack(anchor="w",
                                                         pady=(10, 0))
        ttk.Label(panel,
                  text="Empty interface means no VPN binding. A configured "
                       "interface that is down fails closed.",
                  style="PanelMuted.TLabel", wraplength=560).pack(
            anchor="w", pady=(4, 12))

        ttk.Label(panel, text="NordVPN on SteamOS", style="Panel.TLabel",
                  font=(UI_FONT, 12, "bold")).pack(anchor="w")
        nord = (
            "SteamOS ships NetworkManager, but not NordVPN's Linux app. "
            "Use Nord's manual OpenVPN profile:\n"
            "1. Sign in at my.nordaccount.com → VPN → Set up NordVPN "
            "manually.\n"
            "2. Copy the service username/password shown there — not your "
            "normal account password.\n"
            "3. Open the OpenVPN config files tab at the top, choose "
            "OpenVPN UDP or TCP and a server, then download the .ovpn file.\n"
            "4. Open the desktop network applet → Configure Network "
            "Connections → + → VPN → OpenVPN → Import, select the .ovpn, "
            "enter the service credentials, save and connect.\n"
            "5. Return here, press Refresh, select tun0 (or nordlynx if "
            "using Nord's app), tick the fail-closed box, and Save."
        )
        ttk.Label(panel, text=nord, style="PanelMuted.TLabel",
                  wraplength=560, justify="left").pack(anchor="w",
                                                       pady=(4, 0))
        ttk.Label(panel,
                  text="If the VPN section is missing, open Network Settings "
                       "and install/import the OpenVPN plugin first. "
                       "TorrentGuard never stores your Nord credentials.",
                  style="PanelMuted.TLabel", wraplength=560,
                  justify="left").pack(anchor="w", pady=(8, 12))
        self._refresh()

    def _on_vpn_body_configure(self, event) -> None:
        self._canvas.itemconfigure(self._vpn_window,
                                   width=max(1, event.width))
        wrap = max(360, event.width - 40)
        for widget in self._vpn_panel.winfo_children():
            if not isinstance(widget, ttk.Label):
                continue
            try:
                current = int(float(widget.cget("wraplength")))
            except (tk.TclError, ValueError):
                continue
            if current > 0:
                widget.configure(wraplength=wrap)

    def _refresh(self) -> None:
        try:
            all_vpns = netshield.vpn_candidates(include_mesh=True)
        except Exception as exc:                    # noqa: BLE001
            all_vpns = []
            error = str(exc)
        else:
            error = ""
        candidates = [iface for iface in all_vpns if iface.is_vpn]
        meshes = [iface for iface in all_vpns if iface.is_mesh]
        names = [iface.name for iface in candidates]
        current = self.iface_var.get().strip()
        values = [""] + names
        if current and current not in values:
            values.append(current)
        self.combo.configure(values=values)
        up = ", ".join(f"{i.name} ({', '.join(i.ipv4)})"
                       for i in candidates if i.ipv4)
        if up:
            self.status.configure(
                text=f"Detected VPN interface(s): {up}. Select one, then Save.",
                foreground=OK)
        elif error:
            self.status.configure(text=f"Could not inspect interfaces: {error}",
                                  foreground=BAD)
        else:
            self.status.configure(
                text="No VPN interface is up yet. Configure and connect the "
                     "VPN, then press Refresh.", foreground=WARN)
        if meshes:
            mesh = ", ".join(f"{i.name} ({', '.join(i.ipv4)})"
                             for i in meshes if i.ipv4)
            self.mesh_status.configure(
                text=f"Local mesh: {mesh} up. This stays available for your "
                     "devices; TorrentGuard binds torrent traffic only to the "
                     "exit VPN above.", foreground=MUTED)
        else:
            self.mesh_status.configure(
                text="Local mesh: no Tailscale/mesh interface is up. "
                     "TorrentGuard only needs the exit VPN above.",
                foreground=MUTED)

    def _save(self) -> None:
        iface = self.iface_var.get().strip()
        require = bool(self.require_var.get())
        if require and not iface:
            self.status.configure(
                text="Select a VPN interface before requiring one.",
                foreground=BAD)
            return
        s = self.state.settings
        s.vpn_iface = iface or None
        s.require_vpn = require
        self.state.save_settings()
        self.state.log(f"VPN: interface {iface or 'off'}, "
                       f"require={'on' if require else 'off'}")
        try:
            self.app._dirty = True
            self.app._refresh_badges()
        except Exception:                           # noqa: BLE001
            pass
        self.destroy()

    def _open_network(self) -> None:
        if os.name == "nt":
            try:
                os.startfile("ms-settings:network-vpn")  # type: ignore[attr-defined]
                self.status.configure(
                    text="Opened Windows VPN settings. Add or connect the "
                         "VPN there, then press Refresh.", foreground=OK)
                return
            except OSError:
                pass
            try:
                subprocess.Popen(["control.exe", "/name",
                                  "Microsoft.NetworkAndSharingCenter"],
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
                self.status.configure(
                    text="Opened Windows network settings. Create/connect "
                         "the VPN, then press Refresh.", foreground=OK)
            except OSError as exc:
                self.status.configure(
                    text=f"Could not open Windows network settings: {exc}",
                    foreground=WARN)
            return
        candidates = (
            ("kcmshell6", ["kcm_networkmanagement"]),
            ("systemsettings", ["kcm_networkmanagement"]),
            ("nm-connection-editor", []),
        )
        for name, args in candidates:
            path = shutil.which(name)
            if not path:
                continue
            try:
                subprocess.Popen([path, *args], start_new_session=True,
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
            except OSError:
                continue
            self.status.configure(
                text=f"Opened {name}. Create/import the VPN connection there, "
                     "then press Refresh.", foreground=OK)
            return
        self.status.configure(
            text="No KDE network-settings command was found. Use the desktop "
                 "network applet → Configure Network Connections.",
            foreground=WARN)


def _dialog_geometry(parent: tk.Misc, width: int, height: int) -> str:
    screen_w = max(640, parent.winfo_screenwidth())
    screen_h = max(480, parent.winfo_screenheight())
    try:
        scale = max(1.0, parent.winfo_fpixels("1i") / 96.0)
    except tk.TclError:
        scale = 1.0
    return dialog_geometry(
        parent.winfo_width() or screen_w, parent.winfo_height() or screen_h,
        parent.winfo_rootx(), parent.winfo_rooty(),
        int(width * scale), int(height * scale), screen_w, screen_h)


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
        self.geometry(_dialog_geometry(parent, 980, 620))
        self.minsize(980, 560)
        self.transient(parent)
        self.grab_set()

        head = ttk.Frame(self, style="Panel.TFrame", padding=(16, 12))
        head.pack(fill="x")
        name = meta.name if meta else "?"
        total = human(meta.total_length) if meta else "?"
        title_row = ttk.Frame(head, style="Panel.TFrame")
        title_row.pack(fill="x")
        accent = tk.Frame(title_row, bg=ACCENT, width=3, height=22)
        accent.pack(side="left", padx=(0, 9))
        accent.pack_propagate(False)
        self.header = ttk.Label(title_row, text=name,
                                style="JobTitle.TLabel")
        self.header.pack(side="left")
        if meta:
            counts = meta.risk_summary()["counts"]
            ttk.Label(head,
                      text=f"{total} · {len(meta.files)} files · "
                           f"{counts['safe']} safe · {counts['caution']} caution "
                           f"· {counts['danger']} blocked by type — executable/"
                           f"script files start unticked",
                      style="PanelMuted.TLabel", wraplength=760,
                      justify="left").pack(anchor="w", pady=(3, 0))
        ttk.Separator(self).pack(fill="x")

        table = ttk.Frame(self, style="Panel.TFrame", padding=(12, 8))
        table.pack(fill="both", expand=True)
        bar = ttk.Frame(table, style="Panel.TFrame")
        bar.pack(fill="x")
        select = ttk.Menubutton(bar, text="Select ▾", style="TButton")
        menu = tk.Menu(select, tearoff=0, bg=PANEL, fg=FG,
                       activebackground=SELECTION, activeforeground=FG, bd=0)
        menu.add_command(label="Safe files only",
                         command=lambda: self._bulk("safe"))
        menu.add_command(label="Select all",
                         command=lambda: self._bulk("all"))
        menu.add_command(label="Select none",
                         command=lambda: self._bulk("none"))
        select.configure(menu=menu)
        select.pack(side="left")
        ttk.Label(bar, text="Click a row to include or exclude",
                  style="PanelMuted.TLabel").pack(side="left", padx=10)
        self.totals = ttk.Label(bar, text="", style="PanelMuted.TLabel")
        self.totals.pack(side="right")

        wrap = ttk.Frame(table, style="Panel.TFrame")
        wrap.pack(fill="both", expand=True, pady=(10, 0))
        self.tree = ttk.Treeview(wrap, columns=("take", "risk", "file", "size"),
                                 show="headings", selectmode="browse")
        for col, label, width in (("take", "Take", 60), ("risk", "Risk", 80),
                                  ("file", "File", 700), ("size", "Size", 100)):
            self.tree.heading(col, text=label)
            self.tree.column(col, width=width,
                             anchor="center" if col != "file" else "w")
        scroll = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview,
                           style="Vertical.TScrollbar")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree_scroll = scroll
        scroll.pack(side="right", fill="y")
        xscroll = ttk.Scrollbar(wrap, orient="horizontal",
                                command=self.tree.xview,
                                style="Horizontal.TScrollbar")
        self.tree.configure(xscrollcommand=xscroll.set)
        xscroll.pack(side="bottom", fill="x")
        self.tree.tag_configure("danger", foreground=BAD)
        self.tree.tag_configure("caution", foreground=WARN)
        self.tree.tag_configure("safe", foreground=FG)
        self.tree.tag_configure("off", foreground=MUTED)
        self.tree.bind("<ButtonRelease-1>", self._clicked)

        scanrow = ttk.Frame(self, style="Panel.TFrame", padding=(12, 0, 12, 8))
        scanrow.pack(fill="x")
        self.scan_var = tk.BooleanVar(value=self.state.settings.scan_after)
        ttk.Checkbutton(scanrow, text="Scan this download when it finishes",
                        variable=self.scan_var,
                        style="Panel.TCheckbutton").pack(side="left")

        foot = ttk.Frame(self, style="Panel.TFrame", padding=12)
        foot.pack(fill="x")
        self.start_btn = ttk.Button(foot, text="Download selected",
                                    style="Accent.TButton", command=self._start)
        self.start_btn.pack(side="right")
        ttk.Button(foot, text="Cancel", command=self.destroy).pack(
            side="right", padx=8)
        self.note = ttk.Label(foot, text="", style="PanelMuted.TLabel")
        self.note.pack(side="left")
        foot.pack_forget()
        scanrow.pack_forget()
        foot.pack(side="bottom", fill="x", before=table)
        scanrow.pack(side="bottom", fill="x", before=table)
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
        duplicates = self.state.duplicate_jobs()
        if duplicates and not messagebox.askyesno(
                "Already in the list",
                f"This torrent is already in the downloads list "
                f"({len(duplicates)} job(s)). Download it again anyway?"):
            return
        self.job_id = self.state.start_download(scan_after=self.scan_var.get())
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
        self.geometry(_dialog_geometry(parent, 760, 420))
        self.minsize(700, 360)
        peers = (job.get("peers_detail") or []
                 if job.get("status") == "running" else [])
        ttk.Label(self, text=(f"{len(peers)} peer(s) connected"
                              if job.get("status") == "running"
                              else "no peers — this job is not running"),
                  style="TLabel").pack(anchor="w", padx=12, pady=(12, 6))
        wrap = ttk.Frame(self, style="Panel.TFrame", padding=8)
        wrap.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        tree = ttk.Treeview(
            wrap, columns=("addr", "down", "speed", "idle", "choked", "pending"),
            show="headings")
        for col, label, width in (("addr", "Peer", 200), ("down", "Received", 100),
                                  ("speed", "Speed", 100),
                                  ("idle", "Idle", 70),
                                  ("choked", "Choking us", 90),
                                  ("pending", "Requests", 80)):
            tree.heading(col, text=label)
            tree.column(col, width=width, anchor="w")
        for peer in peers:
            tree.insert("", "end", values=(
                peer.get("addr", "?"), human(peer.get("downloaded", 0)),
                f"{human(peer.get('rate', 0))}/s",
                f"{peer.get('idle', 0):g}s",
                "yes" if peer.get("choked") else "no",
                peer.get("pending", 0)))
        xscroll = ttk.Scrollbar(wrap, orient="horizontal", command=tree.xview,
                                style="Horizontal.TScrollbar")
        tree.configure(xscrollcommand=xscroll.set)
        xscroll.pack(side="bottom", fill="x")
        tree.pack(fill="both", expand=True)


class ToolTip:
    """Small hover hint; no layout changes and no extra dependencies."""

    _active: set["ToolTip"] = set()

    def __init__(self, widget: tk.Widget, text: str, delay: int = 500) -> None:
        self.widget = widget
        self.text = text
        self.delay = delay
        self._after = None
        self._tip = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")
        type(self)._active.add(self)

    def _schedule(self, _event=None) -> None:
        self._cancel()
        self._after = self.widget.after(self.delay, self._show)

    def _cancel(self) -> None:
        if self._after is not None:
            try:
                self.widget.after_cancel(self._after)
            except tk.TclError:
                pass
            self._after = None

    def _show(self) -> None:
        if self._tip is not None:
            return
        try:
            x = self.widget.winfo_rootx() + 8
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        except tk.TclError:
            return
        self._tip = tk.Toplevel(self.widget)
        self._tip.wm_overrideredirect(True)
        self._tip.wm_geometry(f"+{x}+{y}")
        label = tk.Label(self._tip, text=self.text, bg=PANEL_ALT, fg=FG,
                         padx=8, pady=5, justify="left",
                         font=(UI_FONT, 9))
        label.pack()

    @classmethod
    def hide_all(cls) -> None:
        for tip in list(cls._active):
            tip._hide()

    def _hide(self, _event=None) -> None:
        self._cancel()
        if self._tip is not None:
            try:
                self._tip.destroy()
            except tk.TclError:
                pass
            self._tip = None


class HelpDialog(tk.Toplevel):
    def __init__(self, parent: tk.Misc) -> None:
        super().__init__(parent)
        self.title("Keyboard shortcuts")
        self.configure(bg=BG)
        self.geometry(_dialog_geometry(parent, 640, 420))
        self.minsize(620, 400)
        self.transient(parent)
        body = ttk.Frame(self, style="Panel.TFrame", padding=16)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="Keyboard shortcuts", style="JobTitle.TLabel").pack(
            anchor="w")
        close = ttk.Button(body, text="Close", command=self.destroy)
        close.pack(side="bottom", anchor="e", pady=(14, 0))
        rows = (
            ("Ctrl+O", "Add a .torrent"),
            ("Ctrl+N", "Paste a magnet link"),
            ("Ctrl+,", "Open Settings"),
            ("F5", "Refresh jobs"),
            ("Double-click a job", "Resume / continue it"),
            ("Tab / Shift+Tab", "Move between controls"),
            ("Esc", "Close a dialog"),
        )
        for keys, action in rows:
            row = ttk.Frame(body, style="Panel.TFrame")
            row.pack(fill="x", pady=(6, 0))
            tk.Label(row, text=keys, bg=PANEL, fg=ACCENT, width=20,
                     anchor="w", font=(MONO_FONT, 10, "bold")).pack(
                side="left")
            tk.Label(row, text=action, bg=PANEL, fg=FG, anchor="w").pack(
                side="left")


class LogDialog(tk.Toplevel):
    def __init__(self, parent: tk.Misc, job: dict) -> None:
        super().__init__(parent)
        self.job = job
        self.title(f"Log — {job.get('label', '')[:60]}")
        self.configure(bg=BG)
        self.geometry(_dialog_geometry(parent, 860, 540))
        self.minsize(560, 320)
        head = ttk.Frame(self, style="Panel.TFrame", padding=12)
        head.pack(fill="x")
        ttk.Label(head, text=str(job.get("log") or "no log"),
                  style="PanelMuted.TLabel").pack(anchor="w")
        wrap = ttk.Frame(self, style="Panel.TFrame", padding=(12, 8))
        wrap.pack(fill="both", expand=True)
        self.text = tk.Text(wrap, bg=FIELD, fg=FG, relief="flat",
                            font=(MONO_FONT, 9), wrap="word",
                            insertbackground=FG, borderwidth=0)
        scroll = ttk.Scrollbar(wrap, orient="vertical",
                               command=self.text.yview)
        self.text.configure(yscrollcommand=scroll.set, state="disabled")
        self.text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        foot = ttk.Frame(self, style="Panel.TFrame", padding=12)
        foot.pack(fill="x")
        ttk.Button(foot, text="Close", command=self.destroy).pack(side="right")
        self._mtime = None
        self._load()
        self._auto()

    def _load(self) -> None:
        path = str(self.job.get("log") or "")
        lines = []
        try:
            self._mtime = os.path.getmtime(path)
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()[-500:]
        except OSError as exc:
            self._mtime = None
            lines = [f"cannot read log: {exc}\n"]
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", "".join(lines))
        self.text.configure(state="disabled")
        self.text.see("end")

    def _auto(self) -> None:
        try:
            path = str(self.job.get("log") or "")
            stamp = os.path.getmtime(path)
            if stamp != self._mtime:
                self._load()
            self.after(2000, self._auto)
        except tk.TclError:
            pass
        except OSError:
            self.after(2000, self._auto)


class QuarantineDialog(tk.Toplevel):
    """Review quarantined files and restore or delete them."""

    def __init__(self, parent: tk.Misc, state: AppState) -> None:
        super().__init__(parent)
        self.state = state
        self.root_dir = state.settings.download_dir
        self.entries = []
        self.title("Quarantine")
        self.configure(bg=BG)
        self.geometry(_dialog_geometry(parent, 1000, 560))
        self.minsize(960, 520)
        self.transient(parent)

        head = ttk.Frame(self, style="Panel.TFrame", padding=12)
        head.pack(fill="x")
        ttk.Label(head, text="Quarantined files", style="JobTitle.TLabel").pack(
            anchor="w")
        ttk.Label(head, text="Restored files come back without execute "
                            "permission.",
                  style="PanelMuted.TLabel").pack(anchor="w", pady=(2, 0))

        wrap = ttk.Frame(self, style="Panel.TFrame", padding=(12, 8))
        wrap.pack(fill="both", expand=True)
        columns = ("risk", "file", "scan", "reason", "size")
        self.tree = ttk.Treeview(wrap, columns=columns, show="headings")
        for col, label, width in (("risk", "Risk", 68),
                                  ("file", "Original file", 360),
                                  ("scan", "ClamAV", 120),
                                  ("reason", "Why", 200),
                                  ("size", "Size", 72)):
            self.tree.heading(col, text=label)
            self.tree.column(col, width=width, anchor="w")
        scroll = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview,
                           style="Vertical.TScrollbar")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree_scroll = scroll
        scroll.pack(side="right", fill="y")
        xscroll = ttk.Scrollbar(wrap, orient="horizontal",
                                command=self.tree.xview,
                                style="Horizontal.TScrollbar")
        self.tree.configure(xscrollcommand=xscroll.set)
        xscroll.pack(side="bottom", fill="x")
        self.tree.tag_configure("danger", foreground=BAD)
        self.tree.tag_configure("caution", foreground=WARN)
        self.tree.tag_configure("gone", foreground=MUTED)
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._describe())

        foot = ttk.Frame(self, style="Panel.TFrame", padding=12)
        foot.pack(fill="x")
        self.status = ttk.Label(foot, text="", style="PanelMuted.TLabel")
        ttk.Button(foot, text="Close", command=self.destroy).pack(side="right")
        more = ttk.Menubutton(foot, text="More ▾")
        menu = tk.Menu(more, tearoff=0, bg=PANEL, fg=FG,
                       activebackground=SELECTION, activeforeground=FG, bd=0)
        menu.add_command(label="Refresh", command=self._refresh)
        menu.add_command(label="Restore clean", command=self._restore_clean)
        more.configure(menu=menu)
        more.pack(side="right", padx=6)
        ttk.Button(foot, text="Delete", command=self._delete).pack(
            side="right", padx=6)
        ttk.Button(foot, text="Restore", style="Accent.TButton",
                   command=self._restore).pack(side="right", padx=6)
        self.status.pack(side="left", fill="x", expand=True)
        foot.pack_forget()
        foot.pack(side="bottom", fill="x", before=wrap)
        self._refresh()

    def _refresh(self) -> None:
        try:
            self.entries = guard.list_quarantine(self.root_dir, recursive=True)
        except Exception as exc:                     # noqa: BLE001
            self.entries = []
            self.status.configure(text=f"cannot read quarantine: {exc}")
        self.tree.delete(*self.tree.get_children())
        for index, entry in enumerate(self.entries):
            clean = entry.clamav == "clean"
            label = "clean" if clean else entry.risk_label
            tag = ("caution" if clean else
                   "danger" if entry.risk >= 2 else
                   "caution" if entry.risk == 1 else "gone")
            self.tree.insert("", "end", iid=str(index), tags=(tag,),
                             values=(label, entry.relpath,
                                     entry.clamav or "not scanned",
                                     "; ".join(entry.reasons)[:120],
                                     human(entry.size) if entry.has_file else "—"))
        self.status.configure(
            text=f"{len(self.entries)} file(s) in "
                 f"{os.path.basename(self.root_dir)}")

    def _describe(self) -> None:
        entry = self._selected()
        if entry is not None:
            reasons = "; ".join(entry.reasons)[:160]
            self.status.configure(text=f"{entry.relpath} — {reasons}")

    def _selected(self):
        selection = self.tree.selection()
        if not selection:
            return None
        index = int(selection[0])
        return self.entries[index] if 0 <= index < len(self.entries) else None

    def _restore_clean(self) -> None:
        clean = [e for e in self.entries if e.clamav == "clean"
                 and e.has_file]
        if not clean:
            messagebox.showinfo("Quarantine",
                                "No ClamAV-clean files are quarantined.")
            return
        if not messagebox.askyesno(
                "Restore ClamAV-clean files",
                f"Restore {len(clean)} file(s) that ClamAV explicitly "
                f"reported clean?\n\nStructural findings stay quarantined; "
                f"restored files have no execute permission."):
            return
        restored, failures = guard.restore_clean_quarantine(
            self.root_dir, recursive=True)
        message = f"Restored {restored} file(s)."
        if failures:
            message += f"\n\nKept: {len(failures)}"
        messagebox.showinfo("Quarantine", message)
        self.state.log(f"restored {restored} ClamAV-clean file(s)")
        self._refresh()

    def _restore(self) -> None:
        entry = self._selected()
        if entry is None:
            return
        if not messagebox.askyesno(
                "Restore file",
                f"Restore {entry.relpath}?\n\nIt will have no execute "
                f"permission. Only do this if you trust it."):
            return
        ok, message = guard.restore_quarantine(entry.root, entry.name)
        if ok:
            self.state.log(f"restored from quarantine: {message}")
        else:
            messagebox.showerror("Quarantine", message)
        self._refresh()

    def _delete(self) -> None:
        entry = self._selected()
        if entry is None:
            return
        if not messagebox.askyesno(
                "Delete permanently",
                f"Delete {entry.relpath} from quarantine permanently?"):
            return
        ok, message = guard.delete_quarantine(entry.root, entry.name)
        if ok:
            self.state.log(f"deleted from quarantine: {entry.relpath}")
        else:
            messagebox.showerror("Quarantine", message)
        self._refresh()


class SettingsWindow(tk.Toplevel):
    def __init__(self, parent: tk.Misc, state: AppState, app: TorrentGuardGUI) -> None:
        super().__init__(parent)
        self.state = state
        self.app = app
        self.title("TorrentGuard — settings")
        self.configure(bg=BG)
        self.geometry(_dialog_geometry(parent, 900, 700))
        self.minsize(1000, 620)
        nb = ttk.Notebook(self)
        self.nb = nb
        nb.pack(fill="both", expand=True, padx=12, pady=12)
        self._build_limits(nb)
        self._build_download(nb)
        self._build_network(nb)
        self._build_sharing(nb)
        self._build_appearance(nb)
        self._build_background(nb)

    # limits -------------------------------------------------------------
    def _build_limits(self, nb: ttk.Notebook) -> None:
        tab = ttk.Frame(nb, style="Panel.TFrame", padding=16)
        nb.add(tab, text="Speed")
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
        self.sandbox_dl_cb = ttk.Checkbutton(
            tab, text="Sandbox downloads (bubblewrap; Linux only: "
                      "only the download folder is writable)",
            variable=self.sandbox_dl, style="Panel.TCheckbutton")
        self.sandbox_dl_cb.grid(row=2, column=0, columnspan=3, sticky="w",
                                pady=(14, 0))
        self.sandbox_ul = tk.BooleanVar(value=s.sandbox_uploads)
        self.sandbox_ul_cb = ttk.Checkbutton(
            tab, text="Sandbox uploads (bubblewrap; Linux only: only "
                      "the shared folder is visible, read-only)",
            variable=self.sandbox_ul, style="Panel.TCheckbutton")
        self.sandbox_ul_cb.grid(row=3, column=0, columnspan=3, sticky="w",
                                pady=(6, 0))
        if os.name == "nt":
            sandbox_ok = win_sandbox.available()
            if sandbox_ok:
                self.sandbox_dl_cb.configure(
                    text="Sandbox downloads (Windows AppContainer: only the "
                         "download folder is writable)")
                self.sandbox_ul_cb.configure(
                    text="Sandbox uploads (Windows AppContainer: only the "
                         "shared folder is visible, read-only)")
            else:
                self.sandbox_dl_cb.configure(state="disabled")
                self.sandbox_ul_cb.configure(state="disabled")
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
        s.safe_mode = self.safe_var.get()
        s.scan_after = self.scan_var.get()
        s.incremental_scan = self.incremental_var.get()
        s.quarantine_caution = self.quarantine_var.get()
        try:
            s.magnet_timeout = max(5.0, float(self.magnet_timeout_var.get() or 40))
        except ValueError:
            s.magnet_timeout = 40.0
        try:
            s.max_active_downloads = max(0, min(20, int(self.max_active_var.get() or 0)))
        except ValueError:
            s.max_active_downloads = 0
        s.only_on_ac = self.ac_var.get()
        night = self.night_var.get().strip()
        if night:
            parts = night.split("-", 1)
            if (len(parts) != 2 or not all(p.strip().isdigit() for p in parts)
                    or not all(0 <= int(p) <= 23 for p in parts)):
                night = ""
        s.night = night
        try:
            s.scan_workers = max(0, min(32, int(
                self.scan_workers_var.get() or 0)))
        except ValueError:
            s.scan_workers = 0
        s.scan_adaptive = self.scan_adaptive_var.get()
        iface = self.vpn_var.get().strip()
        s.vpn_iface = iface or None
        s.require_vpn = self.require_vpn_var.get()
        folder = self.download_dir_var.get().strip()
        if folder:
            s.download_dir = os.path.abspath(os.path.expanduser(folder))
        self.state.save_settings()
        self.state.log(f"settings saved: download {s.max_download_kbps:g} KiB/s, "
                       f"upload {s.max_upload_kbps:g} KiB/s, "
                       f"sandbox downloads={'on' if s.sandbox_downloads else 'off'}")
        try:
            self.status_label.configure(text="saved")
        except AttributeError:
            pass

    # download behaviour -------------------------------------------------
    def _build_download(self, nb: ttk.Notebook) -> None:
        tab = ttk.Frame(nb, style="Panel.TFrame", padding=16)
        nb.add(tab, text="Downloads")
        s = self.state.settings
        self.safe_var = tk.BooleanVar(value=s.safe_mode)
        ttk.Checkbutton(tab, text="Safe mode: leave executables/scripts "
                                  "unticked in the file picker",
                        variable=self.safe_var,
                        style="Panel.TCheckbutton").grid(row=0, column=0,
                                                         columnspan=2, sticky="w")
        self.scan_var = tk.BooleanVar(value=s.scan_after)
        ttk.Checkbutton(tab, text="Scan files as they finish (and at the "
                                  "end) with ClamAV", variable=self.scan_var,
                        style="Panel.TCheckbutton").grid(row=1, column=0,
                                                         columnspan=2, sticky="w",
                                                         pady=(4, 0))
        self.quarantine_var = tk.BooleanVar(value=s.quarantine_caution)
        ttk.Checkbutton(tab, text="Quarantine caution files as well as "
                                  "dangerous ones", variable=self.quarantine_var,
                        style="Panel.TCheckbutton").grid(row=2, column=0,
                                                         columnspan=2, sticky="w",
                                                         pady=(4, 0))
        self.incremental_var = tk.BooleanVar(value=s.incremental_scan)
        ttk.Checkbutton(tab, text="Incremental scans: skip files unchanged "
                                  "since the last scan", variable=self.incremental_var,
                        style="Panel.TCheckbutton").grid(
            row=3, column=0, columnspan=3, sticky="w", pady=(8, 0))
        ttk.Label(tab, text="Magnet metadata timeout", style="Panel.TLabel").grid(
            row=4, column=0, sticky="w", pady=(14, 0))
        self.magnet_timeout_var = tk.StringVar(value=f"{s.magnet_timeout:g}")
        ttk.Entry(tab, textvariable=self.magnet_timeout_var, width=10).grid(
            row=4, column=1, sticky="w", padx=8, pady=(14, 0))
        ttk.Label(tab, text="seconds", style="PanelMuted.TLabel").grid(
            row=4, column=2, sticky="w", pady=(14, 0))
        ttk.Label(tab, text="Max active downloads", style="Panel.TLabel").grid(
            row=5, column=0, sticky="w", pady=(14, 0))
        self.max_active_var = tk.StringVar(value=str(s.max_active_downloads))
        ttk.Entry(tab, textvariable=self.max_active_var, width=10).grid(
            row=5, column=1, sticky="w", padx=8, pady=(14, 0))
        ttk.Label(tab, text="0 = unlimited; queued",
                  style="PanelMuted.TLabel").grid(row=5, column=2, sticky="w",
                                                  pady=(14, 0))
        self.ac_var = tk.BooleanVar(value=s.only_on_ac)
        ttk.Checkbutton(tab, text="Only start downloads on AC power",
                        variable=self.ac_var,
                        style="Panel.TCheckbutton").grid(
            row=6, column=0, columnspan=3, sticky="w", pady=(8, 0))
        ttk.Label(tab, text="Only download between", style="Panel.TLabel").grid(
            row=7, column=0, sticky="w", pady=(10, 0))
        self.night_var = tk.StringVar(value=s.night)
        ttk.Entry(tab, textvariable=self.night_var, width=10).grid(
            row=7, column=1, sticky="w", padx=8, pady=(10, 0))
        ttk.Label(tab, text="23-7; empty = any",
                  style="PanelMuted.TLabel").grid(row=7, column=2, sticky="w",
                                                  pady=(10, 0))
        ttk.Label(tab, text="Scan threads", style="Panel.TLabel").grid(
            row=8, column=0, sticky="w", pady=(14, 0))
        self.scan_workers_var = tk.StringVar(value=str(s.scan_workers))
        ttk.Spinbox(tab, from_=0, to=32, width=8,
                    textvariable=self.scan_workers_var).grid(
            row=8, column=1, sticky="w", padx=8, pady=(14, 0))
        ttk.Label(tab, text="0 = auto",
                  style="PanelMuted.TLabel").grid(row=8, column=2,
                                                  sticky="w", pady=(14, 0))
        self.scan_adaptive_var = tk.BooleanVar(value=s.scan_adaptive)
        ttk.Checkbutton(tab, text="Adaptive: use 1 scan thread while the "
                                  "CPU is under heavy load",
                        variable=self.scan_adaptive_var,
                        style="Panel.TCheckbutton").grid(
            row=9, column=0, columnspan=3, sticky="w", pady=(6, 0))
        ttk.Button(tab, text="Save", command=self._save).grid(
            row=10, column=0, sticky="w", pady=(16, 0))
        self.status_label = ttk.Label(tab, text="", style="PanelMuted.TLabel")
        self.status_label.grid(row=11, column=0, columnspan=2, sticky="w",
                               pady=(8, 0))

    # network / VPN -------------------------------------------------------
    def _build_network(self, nb: ttk.Notebook) -> None:
        tab = ttk.Frame(nb, style="Panel.TFrame", padding=16)
        nb.add(tab, text="Network")
        s = self.state.settings
        ttk.Label(tab, text="VPN interface", style="Panel.TLabel").grid(
            row=0, column=0, sticky="w")
        self.vpn_var = tk.StringVar(value=s.vpn_iface or "")
        ttk.Entry(tab, textvariable=self.vpn_var, width=18).grid(
            row=0, column=1, sticky="w", padx=8)
        ttk.Label(tab, text="e.g. wg0, tun0",
                  style="PanelMuted.TLabel").grid(row=0, column=2, sticky="w")
        self.require_vpn_var = tk.BooleanVar(value=s.require_vpn)
        ttk.Checkbutton(tab, text="Refuse to start unless that VPN is up",
                        variable=self.require_vpn_var,
                        style="Panel.TCheckbutton").grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(10, 0))
        ttk.Label(tab, text="A VPN is the only thing that hides your IP from "
                            "peers. Mesh VPNs (Tailscale, ZeroTier) are for "
                            "reaching your own devices and are never selected "
                            "here as anonymity VPNs.",
                  style="PanelMuted.TLabel", wraplength=680,
                  justify="left").grid(row=2, column=0, columnspan=3,
                                       sticky="w", pady=(16, 0))
        ttk.Button(tab, text="Save", command=self._save).grid(
            row=3, column=0, sticky="w", pady=(18, 0))

    # sharing ------------------------------------------------------------
    def _build_sharing(self, nb: ttk.Notebook) -> None:
        tab = ttk.Frame(nb, style="Panel.TFrame", padding=16)
        nb.add(tab, text="Sharing")
        ttk.Label(tab, text="Share one finished torrent",
                  style="Panel.TLabel",
                  font=(UI_FONT, 12, "bold")).grid(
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
        share_actions = ttk.Frame(tab, style="Panel.TFrame")
        share_actions.grid(row=7, column=0, columnspan=3, sticky="w",
                           pady=(16, 0))
        ttk.Button(share_actions, text="Save",
                   command=self._save).pack(side="left")
        ttk.Button(share_actions, text="Start sharing",
                   style="Accent.TButton",
                   command=self._start_sharing).pack(side="left", padx=8)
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

    # appearance ---------------------------------------------------------
    def _build_appearance(self, nb: ttk.Notebook) -> None:
        host = ttk.Frame(nb, style="Panel.TFrame")
        nb.add(host, text="Appearance")
        canvas = tk.Canvas(host, bg=PANEL, highlightthickness=0,
                           borderwidth=0)
        scroll = tk.Scrollbar(host, orient="vertical", width=12,
                              command=canvas.yview, bg=BORDER,
                              troughcolor=PANEL_ALT, activebackground=ACCENT,
                              highlightthickness=0, bd=0)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        tab = ttk.Frame(canvas, style="Panel.TFrame", padding=16)
        window = canvas.create_window((0, 0), window=tab, anchor="nw")

        def _body(_event=None):
            box = canvas.bbox("all")
            if box:
                canvas.configure(scrollregion=box)

        def _width(event):
            canvas.itemconfigure(window, width=max(1, event.width))

        tab.bind("<Configure>", _body)
        canvas.bind("<Configure>", _width)
        ttk.Label(tab, text="Theme", style="Panel.TLabel",
                  font=(UI_FONT, 12, "bold")).grid(row=0, column=0,
                                                         sticky="w")
        ttk.Label(tab, text="Applies immediately and is remembered.",
                  style="PanelMuted.TLabel").grid(row=1, column=0, columnspan=2,
                                                  sticky="w", pady=(2, 12))
        labels = list(THEME_LABELS.values())
        current = THEME_LABELS.get(self.state.settings.theme, labels[0])
        self.theme_var = tk.StringVar(value=current)
        combo = ttk.Combobox(tab, textvariable=self.theme_var, values=labels,
                             state="readonly", width=26)
        combo.grid(row=2, column=0, sticky="w")
        ttk.Button(tab, text="Apply theme", style="Accent.TButton",
                   command=self._apply_theme).grid(row=2, column=1, sticky="w",
                                                   padx=10)
        self.theme_note = ttk.Label(tab, text="", style="PanelMuted.TLabel")
        self.theme_note.grid(row=3, column=0, columnspan=2, sticky="w",
                             pady=(10, 0))

        tiles = ttk.Frame(tab, style="Panel.TFrame")
        tiles.grid(row=4, column=0, columnspan=2, sticky="w", pady=(14, 0))
        current_key = self.state.settings.theme
        for index, (key, colours) in enumerate(PALETTES.items()):
            selected = key == current_key
            card = tk.Frame(tiles, bg=colours["panel"],
                            highlightthickness=2,
                            highlightbackground=(colours["accent"] if selected
                                                 else colours["border"]),
                            cursor="hand2")
            card.grid(row=index // 4, column=index % 4, padx=(0, 8),
                      pady=(0, 8), sticky="w")
            swatch = tk.Frame(card, bg=colours["bg"], width=112, height=30)
            swatch.pack(fill="x")
            swatch.pack_propagate(False)
            tk.Frame(swatch, bg=colours["bg"], height=10).pack(fill="x")
            tk.Frame(swatch, bg=colours["panel_alt"],
                     height=10).pack(fill="x")
            tk.Frame(swatch, bg=colours["accent"],
                     height=10).pack(fill="x")
            name = THEME_LABELS[key].split(" (")[0]
            tk.Label(card, text=name, bg=colours["panel"],
                     fg=colours["fg"], font=(UI_FONT, 9, "bold"),
                     cursor="hand2").pack(fill="x", padx=8, pady=(5, 6))
            label = THEME_LABELS[key]
            for widget in (card, swatch, *swatch.winfo_children(),
                           *[w for w in card.winfo_children()
                             if isinstance(w, tk.Label)]):
                widget.bind("<Button-1>",
                            lambda _e, theme_label=label: self._pick_theme(theme_label))
            ToolTip(card, f"Apply {label}")

        ttk.Label(tab, text="Twenty colour-only palettes: nine light, eleven "
                            "dark. No character art is bundled. Themes apply "
                            "immediately.",
                  style="PanelMuted.TLabel", wraplength=640).grid(
            row=5, column=0, columnspan=2, sticky="w", pady=(12, 0))
        ttk.Button(tab, text="Export settings…",
                   command=self._export_settings).grid(row=6, column=0,
                                                       sticky="w", pady=(12, 0))
        ttk.Button(tab, text="Import settings…",
                   command=self._import_settings).grid(row=6, column=1,
                                                       sticky="w", pady=(12, 0),
                                                       padx=8)
        self.status_label = ttk.Label(tab, text="", style="PanelMuted.TLabel")
        self.status_label.grid(row=7, column=0, columnspan=2, sticky="w",
                               pady=(8, 0))

    def _pick_theme(self, label: str) -> None:
        self.theme_var.set(label)
        self._apply_theme()

    def _export_settings(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Export TorrentGuard settings",
            defaultextension=".json",
            filetypes=[("JSON settings", "*.json")])
        if path and self.state.export_settings(path):
            self.status_label.configure(text="exported")

    def _import_settings(self) -> None:
        path = filedialog.askopenfilename(
            title="Import TorrentGuard settings",
            filetypes=[("JSON settings", "*.json"), ("All files", "*.*")])
        if not path:
            return
        if not messagebox.askyesno(
                "Import settings",
                "Replace the current settings with the imported file?"):
            return
        if self.state.import_settings(path):
            theme = self.state.settings.theme
            self.app._apply_theme(theme)

    def _apply_theme(self) -> None:
        label = self.theme_var.get()
        key = next((k for k, v in THEME_LABELS.items() if v == label), None)
        if not key:
            return
        self.state.settings.theme = key
        self.state.save_settings()
        self.app._apply_theme(key)   # rebuilds the main window (and this dialog)

    # background ---------------------------------------------------------
    def _build_background(self, nb: ttk.Notebook) -> None:
        tab = ttk.Frame(nb, style="Panel.TFrame", padding=16)
        nb.add(tab, text="Background")
        ttk.Label(tab, text="Closing this window does not stop downloads",
                  style="Panel.TLabel",
                  font=(UI_FONT, 12, "bold")).pack(anchor="w")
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
    root = tk.Tk(className="Torrentguard")
    app = TorrentGuardGUI(root)
    app.start_background_updates()
    if argv:
        app._begin(argv[0])
    root.mainloop()
    return 0


def selftest() -> int:
    root = tk.Tk(className="Torrentguard")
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
