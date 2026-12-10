"""
SACD Studio — Modern Dark Audiophile Suite (CustomTkinter).
- Create SACD ISO: Stereo (2.0), Multichannel (4.0/5.0/5.1), or Dual-Area SACD from
  .dsf, .dff, .wv, .flac, .wav, or .cue sheets, with UTF-8 metadata & optional DST lossless compression.
- Extract SACD ISO: Inspect and extract any SACD ISO (2048B or 2064B, Plain DSD or DST-compressed)
  to .dsf, .dff, .wv (WavPack DSD), 24-bit .flac, or 24-bit .wav + optional .cue sheet.
- Native Windows Drag & Drop, Cancel support, and Open Output Folder.
"""

import json
import os
import shutil
import sys
import threading
import tkinter as tk
from dataclasses import dataclass
from tkinter import filedialog, messagebox, ttk
from typing import List, Optional

import customtkinter as ctk
from PIL import Image

try:
    import windnd
except ImportError:
    windnd = None

from dsd_reader import DsdTrack, probe_cue_tracks, probe_dsd_track
from sacd_builder import BuildCancelledError, GENRE_CHOICES, build_sacd_iso
from sacd_extractor import (
    ExtractCancelledError,
    SacdAreaInfo,
    SacdDiscInfo,
    extract_sacd_tracks,
    find_cover_art_near,
    inspect_sacd_iso,
)

SUPPORTED_INPUT_EXTS = (".dsf", ".dff", ".wv", ".flac", ".wav", ".cue")

# Dark Studio Palette
BG_APP = "#0d1016"
BG_SIDEBAR = "#111520"
BG_CARD = "#161b26"
BG_INPUT = "#0f131c"
BG_TABLE = "#11151f"
BG_TABLE_ALT = "#151a26"
BG_HEADER = "#1c2231"
BORDER = "#242b3d"
ACCENT = "#3b82f6"
ACCENT_HOVER = "#2563eb"
ACCENT_SOFT = "#17253d"
BTN_SEC = "#212838"
BTN_SEC_HOVER = "#2c354a"
BTN_DANGER = "#2b1a22"
BTN_DANGER_HOVER = "#412330"
TEXT_MAIN = "#f3f4f6"
TEXT_MUTED = "#94a3b8"
TEXT_DIM = "#64748b"
TEXT_DANGER = "#f87171"
BADGE_FG = "#38bdf8"
OK_GREEN = "#34d399"
WARN_AMBER = "#fbbf24"


@dataclass
class TrackEntry:
    path: str
    track: DsdTrack


def _fmt_duration(seconds: float) -> str:
    total = int(round(seconds))
    m, s = divmod(total, 60)
    return f"{m:02d}:{s:02d}"


def _fmt_channels(ch: int) -> str:
    return {2: "2.0", 4: "4.0", 5: "5.0", 6: "5.1"}.get(ch, f"{ch}ch")


def _find_icon_path() -> Optional[str]:
    candidates = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidates.append(os.path.join(sys._MEIPASS, "icon.ico"))
    candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "icon.ico"))
    for c in candidates:
        if os.path.isfile(c):
            return c
    return None


def _open_folder_in_explorer(path: str):
    if not path:
        return
    folder = path if os.path.isdir(path) else os.path.dirname(path)
    if folder and os.path.isdir(folder):
        os.startfile(folder)


class EditTrackDialog(ctk.CTkToplevel):
    def __init__(self, parent, entry: TrackEntry):
        super().__init__(parent)
        self.title("Edit Track Metadata")
        self.geometry("460x295")
        self.resizable(False, False)
        self.configure(fg_color=BG_APP)
        self.transient(parent)
        self.grab_set()
        self.result: Optional[tuple] = None

        card = ctk.CTkFrame(self, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        card.pack(fill="both", expand=True, padx=16, pady=16)
        card.columnconfigure(0, weight=1)

        ctk.CTkLabel(
            card, text="Track Metadata", font=ctk.CTkFont(family="Segoe UI", size=15, weight="bold"), text_color=TEXT_MAIN
        ).grid(row=0, column=0, sticky="w", padx=16, pady=(14, 10))

        self.var_title = tk.StringVar(value=entry.track.title)
        self.var_artist = tk.StringVar(value=entry.track.artist)
        self.var_composer = tk.StringVar(value=entry.track.composer)

        for idx, (label, var) in enumerate([
            ("Track Title", self.var_title),
            ("Performer / Artist", self.var_artist),
            ("Composer", self.var_composer),
        ], start=1):
            row_f = ctk.CTkFrame(card, fg_color="transparent")
            row_f.grid(row=idx, column=0, sticky="ew", padx=16, pady=4)
            row_f.columnconfigure(1, weight=1)
            ctk.CTkLabel(
                row_f, text=label, width=115, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED
            ).grid(row=0, column=0, sticky="w")
            ctk.CTkEntry(
                row_f, textvariable=var, height=32, corner_radius=8,
                fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN,
            ).grid(row=0, column=1, sticky="ew")

        btns = ctk.CTkFrame(card, fg_color="transparent")
        btns.grid(row=4, column=0, sticky="e", padx=16, pady=(14, 14))
        ctk.CTkButton(
            btns, text="Cancel", width=88, height=32, corner_radius=8, fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, command=self.destroy
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            btns, text="Save", width=88, height=32, corner_radius=8, fg_color=ACCENT, hover_color=ACCENT_HOVER, command=self._on_save
        ).pack(side="left")

        self.bind("<Return>", lambda _e: self._on_save())
        self.bind("<Escape>", lambda _e: self.destroy())
        self.after(50, self.focus_force)

    def _on_save(self):
        self.result = (self.var_title.get().strip(), self.var_artist.get().strip(), self.var_composer.get().strip())
        self.destroy()


class SacdBuilderApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self.title("SACD Studio — Authoring & Extraction")
        self.geometry("1220x800")
        self.minsize(1020, 690)
        self.configure(fg_color=BG_APP)

        ico = _find_icon_path()
        if ico:
            try:
                self.iconbitmap(ico)
            except Exception:
                pass

        # Authoring state
        self.stereo_entries: List[TrackEntry] = []
        self.mch_entries: List[TrackEntry] = []
        self.active_tab = "stereo"
        self.building = False
        self.build_cancel = threading.Event()
        self.last_built_iso = ""

        self.var_album = tk.StringVar(value="")
        self.var_artist = tk.StringVar(value="")
        self.var_year = tk.StringVar(value="2026")
        self.var_catalog = tk.StringVar(value="SACD-0001")
        self.var_genre = tk.StringVar(value="Not Specified")
        self.var_publisher = tk.StringVar(value="")
        self.var_copyright = tk.StringVar(value="")
        self.var_output = tk.StringVar(value="")
        self.var_cover = tk.StringVar(value="")
        self.cover_ctk_img = None
        self.var_use_dst = tk.BooleanVar(value=False)
        self.var_status = tk.StringVar(value="Ready — Drop files/folders/.cue/.sacdproj here, or click + Add Files.")
        self.var_summary = tk.StringVar(value="No areas  •  0 track(s)  •  00:00")

        # Extractor state
        self.ext_disc: Optional[SacdDiscInfo] = None
        self.ext_area_idx: int = 0
        self.extracting = False
        self.ext_cancel = threading.Event()
        self.last_ext_dir = ""

        self.var_ext_iso = tk.StringVar(value="")
        self.var_ext_outdir = tk.StringVar(value="")
        self.var_ext_cover = tk.StringVar(value="")
        self.var_ext_fmt = tk.StringVar(value="DSF (.dsf)")
        self.var_ext_rate = tk.StringVar(value="88.2 kHz")
        self.var_ext_cue = tk.BooleanVar(value=True)
        self.var_ext_info = tk.StringVar(value="Drop an SACD .iso file here or click Open SACD ISO...")
        self.var_ext_status = tk.StringVar(value="Ready.")

        self._configure_treeview_style()
        self._build_layout()
        self._show_view("create")

        if windnd is not None:
            try:
                windnd.hook_dropfiles(self, func=self._on_drop_files)
            except Exception:
                pass

    def _on_drop_files(self, raw_files):
        paths = []
        for item in raw_files:
            p = item.decode("mbcs", errors="replace") if isinstance(item, bytes) else str(item)
            if os.path.exists(p):
                paths.append(p)
        if not paths:
            return

        # If a single .sacdproj is dropped, load project
        if len(paths) == 1 and os.path.isfile(paths[0]) and paths[0].lower().endswith(".sacdproj"):
            self._show_view("create")
            self._load_project_from(paths[0])
            return

        # If a single .iso is dropped, route to Extractor
        if len(paths) == 1 and os.path.isfile(paths[0]) and paths[0].lower().endswith(".iso"):
            self._show_view("extract")
            self._inspect_iso_path(paths[0])
            return

        # Expand dropped folders into supported audio/cue files
        expanded: List[str] = []
        for p in paths:
            if os.path.isdir(p):
                for fn in sorted(os.listdir(p)):
                    if os.path.splitext(fn)[1].lower() in SUPPORTED_INPUT_EXTS:
                        expanded.append(os.path.join(p, fn))
            elif os.path.splitext(p)[1].lower() in SUPPORTED_INPUT_EXTS:
                expanded.append(p)
        if expanded:
            self._show_view("create")
            self._load_paths(expanded)

    def _configure_treeview_style(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(
            "Studio.Treeview",
            background=BG_TABLE,
            foreground=TEXT_MAIN,
            fieldbackground=BG_TABLE,
            borderwidth=0,
            relief="flat",
            rowheight=31,
            font=("Segoe UI", 10),
        )
        style.configure(
            "Studio.Treeview.Heading",
            background=BG_HEADER,
            foreground="#cbd5e1",
            borderwidth=0,
            relief="flat",
            padding=(8, 7),
            font=("Segoe UI", 9, "bold"),
        )
        style.map("Studio.Treeview", background=[("selected", "#1e3a5f")], foreground=[("selected", "#ffffff")])
        style.map("Studio.Treeview.Heading", background=[("active", "#262e42")])
        style.configure("Studio.Vertical.TScrollbar", background=BTN_SEC, troughcolor=BG_TABLE, borderwidth=0, arrowsize=0)

    def _build_layout(self):
        self.columnconfigure(1, weight=1)
        self.rowconfigure(0, weight=1)

        # --- Left Sidebar ---
        sidebar = ctk.CTkFrame(self, width=215, fg_color=BG_SIDEBAR, corner_radius=0, border_width=0)
        sidebar.grid(row=0, column=0, sticky="nsew")
        sidebar.grid_propagate(False)
        sidebar.rowconfigure(4, weight=1)

        div = ctk.CTkFrame(sidebar, width=1, fg_color=BORDER, corner_radius=0)
        div.place(relx=1.0, rely=0, relheight=1.0, anchor="ne")

        brand = ctk.CTkFrame(sidebar, fg_color="transparent")
        brand.grid(row=0, column=0, sticky="ew", padx=18, pady=(20, 22))
        ctk.CTkLabel(
            brand, text="SACD Studio", font=ctk.CTkFont(family="Segoe UI", size=20, weight="bold"), text_color=TEXT_MAIN
        ).pack(anchor="w")
        ctk.CTkLabel(
            brand, text="DSD64 • Scarlet Book", font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"), text_color=BADGE_FG
        ).pack(anchor="w", pady=(2, 0))

        ctk.CTkLabel(
            sidebar, text="WORKSPACE", font=ctk.CTkFont(family="Segoe UI", size=10, weight="bold"), text_color=TEXT_DIM
        ).grid(row=1, column=0, sticky="w", padx=18, pady=(0, 6))

        self.nav_create = ctk.CTkButton(
            sidebar, text="  ⊕   Create SACD ISO", anchor="w", height=38, corner_radius=8,
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            command=lambda: self._show_view("create"),
        )
        self.nav_create.grid(row=2, column=0, sticky="ew", padx=12, pady=3)

        self.nav_extract = ctk.CTkButton(
            sidebar, text="  ⇩   Extract SACD ISO", anchor="w", height=38, corner_radius=8,
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            command=lambda: self._show_view("extract"),
        )
        self.nav_extract.grid(row=3, column=0, sticky="ew", padx=12, pady=3)

        # Clean Project section at bottom of sidebar (no cluttered engine box)
        proj_box = ctk.CTkFrame(sidebar, fg_color="transparent")
        proj_box.grid(row=5, column=0, sticky="ew", padx=12, pady=(0, 18))
        ctk.CTkLabel(
            proj_box, text="PROJECT", font=ctk.CTkFont(family="Segoe UI", size=10, weight="bold"), text_color=TEXT_DIM
        ).pack(anchor="w", padx=6, pady=(0, 6))
        ctk.CTkButton(
            proj_box, text="  Open Project...", anchor="w", height=32, corner_radius=8,
            fg_color="transparent", hover_color=BTN_SEC, text_color=TEXT_MUTED,
            font=ctk.CTkFont(family="Segoe UI", size=12), command=self._open_project,
        ).pack(fill="x", pady=2)
        ctk.CTkButton(
            proj_box, text="  Save Project...", anchor="w", height=32, corner_radius=8,
            fg_color="transparent", hover_color=BTN_SEC, text_color=TEXT_MUTED,
            font=ctk.CTkFont(family="Segoe UI", size=12), command=self._save_project,
        ).pack(fill="x", pady=2)

        # --- Content Container ---
        self.content = ctk.CTkFrame(self, fg_color=BG_APP, corner_radius=0)
        self.content.grid(row=0, column=1, sticky="nsew")
        self.content.columnconfigure(0, weight=1)
        self.content.rowconfigure(0, weight=1)

        self.view_create = self._build_create_view(self.content)
        self.view_extract = self._build_extract_view(self.content)

    def _show_view(self, name: str):
        if name == "create":
            self.view_extract.grid_forget()
            self.view_create.grid(row=0, column=0, sticky="nsew")
            self.nav_create.configure(fg_color=ACCENT_SOFT, hover_color=ACCENT_SOFT, text_color=BADGE_FG)
            self.nav_extract.configure(fg_color="transparent", hover_color=BTN_SEC, text_color=TEXT_MUTED)
        else:
            self.view_create.grid_forget()
            self.view_extract.grid(row=0, column=0, sticky="nsew")
            self.nav_extract.configure(fg_color=ACCENT_SOFT, hover_color=ACCENT_SOFT, text_color=BADGE_FG)
            self.nav_create.configure(fg_color="transparent", hover_color=BTN_SEC, text_color=TEXT_MUTED)

    # =========================================================================
    # VIEW 1: CREATE SACD ISO
    # =========================================================================
    def _build_create_view(self, parent) -> ctk.CTkFrame:
        page = ctk.CTkFrame(parent, fg_color="transparent")
        page.columnconfigure(0, weight=1)
        page.rowconfigure(1, weight=1)

        header = ctk.CTkFrame(page, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=20, pady=(16, 10))
        header.columnconfigure(1, weight=1)

        ctk.CTkLabel(
            header, text="Create SACD ISO", font=ctk.CTkFont(family="Segoe UI", size=20, weight="bold"), text_color=TEXT_MAIN
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            header, textvariable=self.var_summary, font=ctk.CTkFont(family="Segoe UI", size=12),
            fg_color=BG_CARD, text_color=TEXT_MUTED, corner_radius=8, height=30, padx=12,
        ).grid(row=0, column=2, sticky="e")

        # Tracklist Card
        track_card = ctk.CTkFrame(page, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        track_card.grid(row=1, column=0, sticky="nsew", padx=20, pady=(0, 12))
        track_card.columnconfigure(0, weight=1)
        track_card.rowconfigure(1, weight=1)

        bar = ctk.CTkFrame(track_card, fg_color="transparent")
        bar.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 10))
        bar.columnconfigure(1, weight=1)

        self.seg_area = ctk.CTkSegmentedButton(
            bar, values=["Stereo 2.0 (0)", "Multichannel 5.0 / 5.1 (0)"], command=self._on_tab_change,
            height=32, corner_radius=8, fg_color=BG_INPUT,
            selected_color=ACCENT, selected_hover_color=ACCENT_HOVER,
            unselected_color=BG_INPUT, unselected_hover_color=BTN_SEC,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
        )
        self.seg_area.set("Stereo 2.0 (0)")
        self.seg_area.grid(row=0, column=0, sticky="w")

        actions = ctk.CTkFrame(bar, fg_color="transparent")
        actions.grid(row=0, column=2, sticky="e")

        ctk.CTkButton(
            actions, text="+ Add Files", width=96, height=32, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._add_files,
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            actions, text="+ Folder", width=80, height=32, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12),
            command=self._add_folder,
        ).pack(side="left", padx=(0, 10))
        ctk.CTkButton(
            actions, text="↑", width=32, height=32, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, command=lambda: self._move_selected(-1),
        ).pack(side="left", padx=(0, 4))
        ctk.CTkButton(
            actions, text="↓", width=32, height=32, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, command=lambda: self._move_selected(1),
        ).pack(side="left", padx=(0, 10))
        ctk.CTkButton(
            actions, text="Edit", width=56, height=32, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12),
            command=self._edit_selected,
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            actions, text="Remove", width=68, height=32, corner_radius=8,
            fg_color=BTN_DANGER, hover_color=BTN_DANGER_HOVER, text_color=TEXT_DANGER,
            font=ctk.CTkFont(family="Segoe UI", size=12), command=self._remove_selected,
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            actions, text="Clear", width=54, height=32, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, text_color=TEXT_MUTED,
            font=ctk.CTkFont(family="Segoe UI", size=12), command=self._clear_tab,
        ).pack(side="left")

        table_wrap = ctk.CTkFrame(track_card, fg_color=BG_TABLE, corner_radius=8, border_width=1, border_color=BORDER)
        table_wrap.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 14))
        table_wrap.columnconfigure(0, weight=1)
        table_wrap.rowconfigure(0, weight=1)

        cols = ("num", "title", "artist", "ch", "fmt", "duration", "file")
        self.tree = ttk.Treeview(table_wrap, columns=cols, show="headings", selectmode="extended", style="Studio.Treeview")
        for cid, heading, w, anc, st in [
            ("num", "#", 42, "center", False),
            ("title", "Track Title", 240, "w", True),
            ("artist", "Performer / Artist", 170, "w", True),
            ("ch", "Ch", 48, "center", False),
            ("fmt", "Src", 54, "center", False),
            ("duration", "Length", 68, "center", False),
            ("file", "Source File", 210, "w", True),
        ]:
            self.tree.heading(cid, text=heading)
            self.tree.column(cid, width=w, anchor=anc, stretch=st)

        self.tree.tag_configure("odd", background=BG_TABLE)
        self.tree.tag_configure("even", background=BG_TABLE_ALT)

        vsb = ttk.Scrollbar(table_wrap, orient="vertical", command=self.tree.yview, style="Studio.Vertical.TScrollbar")
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew", padx=(2, 0), pady=2)
        vsb.grid(row=0, column=1, sticky="ns", pady=2, padx=(0, 2))
        self.tree.bind("<Double-1>", lambda _e: self._edit_selected())

        # Bottom Two-Column Cards
        bottom_grid = ctk.CTkFrame(page, fg_color="transparent")
        bottom_grid.grid(row=2, column=0, sticky="ew", padx=20, pady=(0, 18))
        bottom_grid.columnconfigure(0, weight=1)
        bottom_grid.columnconfigure(1, weight=1)

        # Left Card: Album Metadata (with Cover Art thumbnail, Genre, Publisher, Catalog)
        meta_card = ctk.CTkFrame(bottom_grid, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        meta_card.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        meta_card.columnconfigure(1, weight=1)

        meta_hdr = ctk.CTkFrame(meta_card, fg_color="transparent")
        meta_hdr.grid(row=0, column=0, columnspan=2, sticky="ew", padx=16, pady=(12, 6))
        ctk.CTkLabel(
            meta_hdr, text="Album Metadata", font=ctk.CTkFont(family="Segoe UI", size=14, weight="bold"), text_color=TEXT_MAIN
        ).pack(side="left")
        ctk.CTkButton(
            meta_hdr, text="Set Cover...", width=86, height=24, corner_radius=6,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, text_color=TEXT_MUTED,
            font=ctk.CTkFont(family="Segoe UI", size=11), command=self._choose_cover,
        ).pack(side="right")

        meta_body = ctk.CTkFrame(meta_card, fg_color="transparent")
        meta_body.grid(row=1, column=0, columnspan=2, sticky="ew", padx=16, pady=(0, 12))
        meta_body.columnconfigure(1, weight=1)

        self.lbl_cover = ctk.CTkLabel(
            meta_body, text="No\nCover", width=96, height=96, corner_radius=8,
            fg_color=BG_INPUT, text_color=TEXT_DIM, font=ctk.CTkFont(family="Segoe UI", size=11),
        )
        self.lbl_cover.grid(row=0, column=0, rowspan=4, sticky="nw", padx=(0, 12), pady=3)

        fields_col = ctk.CTkFrame(meta_body, fg_color="transparent")
        fields_col.grid(row=0, column=1, rowspan=4, sticky="nsew")
        fields_col.columnconfigure(1, weight=1)

        self._add_meta_row(fields_col, 0, "Album Title", self.var_album, "Auto-filled from tags")
        self._add_meta_row(fields_col, 1, "Album Artist", self.var_artist, "Auto-filled from tags")

        sub_row1 = ctk.CTkFrame(fields_col, fg_color="transparent")
        sub_row1.grid(row=2, column=0, columnspan=2, sticky="ew", pady=3)
        sub_row1.columnconfigure(1, weight=1)
        ctk.CTkLabel(sub_row1, text="Genre", width=78, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).grid(row=0, column=0, sticky="w")
        ctk.CTkOptionMenu(
            sub_row1, values=GENRE_CHOICES, variable=self.var_genre, height=30, corner_radius=8,
            fg_color=BG_INPUT, button_color=BTN_SEC, button_hover_color=ACCENT,
        ).grid(row=0, column=1, sticky="ew", padx=(0, 8))
        ctk.CTkLabel(sub_row1, text="Year", anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).grid(row=0, column=2, sticky="w", padx=(0, 6))
        ctk.CTkEntry(
            sub_row1, textvariable=self.var_year, width=64, height=30, corner_radius=8,
            fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN,
        ).grid(row=0, column=3, sticky="e")

        sub_row2 = ctk.CTkFrame(fields_col, fg_color="transparent")
        sub_row2.grid(row=3, column=0, columnspan=2, sticky="ew", pady=3)
        sub_row2.columnconfigure(1, weight=1)
        sub_row2.columnconfigure(3, weight=1)
        ctk.CTkLabel(sub_row2, text="Publisher", width=78, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).grid(row=0, column=0, sticky="w")
        ctk.CTkEntry(
            sub_row2, textvariable=self.var_publisher, placeholder_text="Label", height=30, corner_radius=8,
            fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN,
        ).grid(row=0, column=1, sticky="ew", padx=(0, 8))
        ctk.CTkLabel(sub_row2, text="Catalog", anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).grid(row=0, column=2, sticky="w", padx=(0, 6))
        ctk.CTkEntry(
            sub_row2, textvariable=self.var_catalog, width=96, height=30, corner_radius=8,
            fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN,
        ).grid(row=0, column=3, sticky="e")

        # Right Card: Output & Authoring
        out_card = ctk.CTkFrame(bottom_grid, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        out_card.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        out_card.columnconfigure(0, weight=1)

        ctk.CTkLabel(
            out_card, text="Output & Authoring", font=ctk.CTkFont(family="Segoe UI", size=14, weight="bold"), text_color=TEXT_MAIN
        ).grid(row=0, column=0, sticky="w", padx=16, pady=(12, 6))

        out_row = ctk.CTkFrame(out_card, fg_color="transparent")
        out_row.grid(row=1, column=0, sticky="ew", padx=16, pady=4)
        out_row.columnconfigure(0, weight=1)
        ctk.CTkEntry(
            out_row, textvariable=self.var_output, placeholder_text="Select output .iso path...",
            height=32, corner_radius=8, fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN,
        ).grid(row=0, column=0, sticky="ew", padx=(0, 8))
        ctk.CTkButton(
            out_row, text="Browse", width=78, height=32, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12),
            command=self._browse_output,
        ).grid(row=0, column=1)

        cp_row = ctk.CTkFrame(out_card, fg_color="transparent")
        cp_row.grid(row=2, column=0, sticky="ew", padx=16, pady=3)
        cp_row.columnconfigure(1, weight=1)
        ctk.CTkLabel(cp_row, text="Copyright", width=74, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).grid(row=0, column=0, sticky="w")
        ctk.CTkEntry(
            cp_row, textvariable=self.var_copyright, placeholder_text="Optional copyright notice",
            height=30, corner_radius=8, fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN,
        ).grid(row=0, column=1, sticky="ew")

        ctk.CTkSwitch(
            out_card, text="DST Lossless Compression (smaller ISO, slower encode)",
            variable=self.var_use_dst, progress_color=ACCENT, button_color=TEXT_MAIN,
            font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED,
        ).grid(row=3, column=0, sticky="w", padx=16, pady=(6, 6))

        build_row = ctk.CTkFrame(out_card, fg_color="transparent")
        build_row.grid(row=4, column=0, sticky="ew", padx=16, pady=(2, 4))
        build_row.columnconfigure(0, weight=1)

        self.progress = ctk.CTkProgressBar(build_row, height=10, corner_radius=5, fg_color=BG_INPUT, progress_color=ACCENT)
        self.progress.set(0)
        self.progress.grid(row=0, column=0, sticky="ew", padx=(0, 10))

        self.btn_build_open = ctk.CTkButton(
            build_row, text="Open Folder", width=92, height=34, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=11),
            command=lambda: _open_folder_in_explorer(self.last_built_iso or self.var_output.get()),
        )
        self.btn_build_open.grid(row=0, column=1, padx=(0, 6))

        self.btn_build_cancel = ctk.CTkButton(
            build_row, text="Cancel", width=70, height=34, corner_radius=8, state="disabled",
            fg_color=BTN_DANGER, hover_color=BTN_DANGER_HOVER, text_color=TEXT_DANGER,
            font=ctk.CTkFont(family="Segoe UI", size=12), command=self._cancel_build,
        )
        self.btn_build_cancel.grid(row=0, column=2, padx=(0, 6))

        self.btn_build = ctk.CTkButton(
            build_row, text="Build SACD ISO", width=136, height=34, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            command=self._start_build,
        )
        self.btn_build.grid(row=0, column=3)

        ctk.CTkLabel(
            out_card, textvariable=self.var_status, font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=TEXT_MUTED, anchor="w",
        ).grid(row=5, column=0, sticky="ew", padx=16, pady=(0, 10))

        return page

    # =========================================================================
    # VIEW 2: EXTRACT SACD ISO
    # =========================================================================
    def _build_extract_view(self, parent) -> ctk.CTkFrame:
        page = ctk.CTkFrame(parent, fg_color="transparent")
        page.columnconfigure(0, weight=1)
        page.rowconfigure(2, weight=1)

        header = ctk.CTkFrame(page, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=20, pady=(16, 10))
        ctk.CTkLabel(
            header, text="Extract SACD ISO", font=ctk.CTkFont(family="Segoe UI", size=20, weight="bold"), text_color=TEXT_MAIN
        ).pack(side="left")

        # ISO Source Card
        src_card = ctk.CTkFrame(page, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        src_card.grid(row=1, column=0, sticky="ew", padx=20, pady=(0, 12))
        src_card.columnconfigure(0, weight=1)

        iso_row = ctk.CTkFrame(src_card, fg_color="transparent")
        iso_row.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 6))
        iso_row.columnconfigure(0, weight=1)

        ctk.CTkEntry(
            iso_row, textvariable=self.var_ext_iso, placeholder_text="Drop or select an SACD .iso image...",
            height=34, corner_radius=8, fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN,
        ).grid(row=0, column=0, sticky="ew", padx=(0, 8))
        ctk.CTkButton(
            iso_row, text="Open SACD ISO...", width=136, height=34, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._open_iso_for_extract,
        ).grid(row=0, column=1)

        ctk.CTkLabel(
            src_card, textvariable=self.var_ext_info, font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=BADGE_FG, anchor="w",
        ).grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 12))

        # Tracks Card
        tr_card = ctk.CTkFrame(page, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        tr_card.grid(row=2, column=0, sticky="nsew", padx=20, pady=(0, 12))
        tr_card.columnconfigure(0, weight=1)
        tr_card.rowconfigure(1, weight=1)

        tbar = ctk.CTkFrame(tr_card, fg_color="transparent")
        tbar.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 10))
        tbar.columnconfigure(1, weight=1)

        self.seg_ext_area = ctk.CTkSegmentedButton(
            tbar, values=["No Area Loaded"], command=self._on_ext_area_change,
            height=30, corner_radius=8, fg_color=BG_INPUT,
            selected_color=ACCENT, selected_hover_color=ACCENT_HOVER,
            unselected_color=BG_INPUT, unselected_hover_color=BTN_SEC,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
        )
        self.seg_ext_area.set("No Area Loaded")
        self.seg_ext_area.grid(row=0, column=0, sticky="w")

        sel_btns = ctk.CTkFrame(tbar, fg_color="transparent")
        sel_btns.grid(row=0, column=2, sticky="e")
        ctk.CTkButton(
            sel_btns, text="Select All", width=84, height=30, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12),
            command=lambda: self.ext_tree.selection_set(self.ext_tree.get_children()),
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            sel_btns, text="Deselect", width=78, height=30, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, text_color=TEXT_MUTED,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            command=lambda: self.ext_tree.selection_remove(self.ext_tree.selection()),
        ).pack(side="left")

        ext_wrap = ctk.CTkFrame(tr_card, fg_color=BG_TABLE, corner_radius=8, border_width=1, border_color=BORDER)
        ext_wrap.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 14))
        ext_wrap.columnconfigure(0, weight=1)
        ext_wrap.rowconfigure(0, weight=1)

        ecols = ("num", "title", "artist", "duration", "codec", "lsn")
        self.ext_tree = ttk.Treeview(ext_wrap, columns=ecols, show="headings", selectmode="extended", style="Studio.Treeview")
        for cid, heading, w, anc, st in [
            ("num", "#", 44, "center", False),
            ("title", "Track Title", 280, "w", True),
            ("artist", "Performer", 200, "w", True),
            ("duration", "Length", 74, "center", False),
            ("codec", "Stream", 96, "center", False),
            ("lsn", "Sectors", 90, "center", False),
        ]:
            self.ext_tree.heading(cid, text=heading)
            self.ext_tree.column(cid, width=w, anchor=anc, stretch=st)
        self.ext_tree.tag_configure("odd", background=BG_TABLE)
        self.ext_tree.tag_configure("even", background=BG_TABLE_ALT)

        evsb = ttk.Scrollbar(ext_wrap, orient="vertical", command=self.ext_tree.yview, style="Studio.Vertical.TScrollbar")
        self.ext_tree.configure(yscrollcommand=evsb.set)
        self.ext_tree.grid(row=0, column=0, sticky="nsew", padx=(2, 0), pady=2)
        evsb.grid(row=0, column=1, sticky="ns", pady=2, padx=(0, 2))

        # Bottom Extraction Controls Card
        out_card = ctk.CTkFrame(page, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        out_card.grid(row=3, column=0, sticky="ew", padx=20, pady=(0, 18))
        out_card.columnconfigure(0, weight=1)

        row1 = ctk.CTkFrame(out_card, fg_color="transparent")
        row1.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 8))
        row1.columnconfigure(1, weight=1)

        ctk.CTkLabel(row1, text="Output Folder", width=96, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).grid(row=0, column=0, sticky="w")
        ctk.CTkEntry(
            row1, textvariable=self.var_ext_outdir, placeholder_text="Choose destination folder...",
            height=32, corner_radius=8, fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN,
        ).grid(row=0, column=1, sticky="ew", padx=(0, 8))
        ctk.CTkButton(
            row1, text="Browse", width=80, height=32, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12),
            command=self._browse_ext_outdir,
        ).grid(row=0, column=2)

        row2 = ctk.CTkFrame(out_card, fg_color="transparent")
        row2.grid(row=1, column=0, sticky="ew", padx=16, pady=(2, 10))
        ctk.CTkLabel(row2, text="Output Format", width=96, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).pack(side="left")

        self.seg_ext_fmt = ctk.CTkSegmentedButton(
            row2, values=["DSF (.dsf)", "DFF (.dff)", "WV (.wv)", "FLAC (24-bit)", "WAV (24-bit)"],
            variable=self.var_ext_fmt, command=self._on_ext_fmt_change,
            height=30, corner_radius=8, fg_color=BG_INPUT,
            selected_color=ACCENT, selected_hover_color=ACCENT_HOVER,
            unselected_color=BG_INPUT, unselected_hover_color=BTN_SEC,
            font=ctk.CTkFont(family="Segoe UI", size=12),
        )
        self.seg_ext_fmt.pack(side="left", padx=(0, 12))

        ctk.CTkLabel(row2, text="Rate:", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).pack(side="left", padx=(0, 4))
        self.opt_pcm_rate = ctk.CTkOptionMenu(
            row2, values=["88.2 kHz", "176.4 kHz", "44.1 kHz", "96 kHz"],
            variable=self.var_ext_rate, width=96, height=30, corner_radius=8,
            fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        )
        self.opt_pcm_rate.configure(state="disabled")
        self.opt_pcm_rate.pack(side="left", padx=(0, 14))

        ctk.CTkSwitch(
            row2, text="Generate .cue", variable=self.var_ext_cue,
            progress_color=ACCENT, button_color=TEXT_MAIN,
            font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED,
        ).pack(side="left")

        row3 = ctk.CTkFrame(out_card, fg_color="transparent")
        row3.grid(row=2, column=0, sticky="ew", padx=16, pady=(2, 6))
        row3.columnconfigure(0, weight=1)

        self.ext_progress = ctk.CTkProgressBar(row3, height=10, corner_radius=5, fg_color=BG_INPUT, progress_color=ACCENT)
        self.ext_progress.set(0)
        self.ext_progress.grid(row=0, column=0, sticky="ew", padx=(0, 10))

        self.btn_ext_open = ctk.CTkButton(
            row3, text="Open Folder", width=92, height=34, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=11),
            command=lambda: _open_folder_in_explorer(self.last_ext_dir or self.var_ext_outdir.get()),
        )
        self.btn_ext_open.grid(row=0, column=1, padx=(0, 6))

        self.btn_ext_cancel = ctk.CTkButton(
            row3, text="Cancel", width=70, height=34, corner_radius=8, state="disabled",
            fg_color=BTN_DANGER, hover_color=BTN_DANGER_HOVER, text_color=TEXT_DANGER,
            font=ctk.CTkFont(family="Segoe UI", size=12), command=self._cancel_extract,
        )
        self.btn_ext_cancel.grid(row=0, column=2, padx=(0, 6))

        self.btn_ext_sel = ctk.CTkButton(
            row3, text="Extract Selected", width=124, height=34, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=lambda: self._start_extract(selected_only=True),
        )
        self.btn_ext_sel.grid(row=0, column=3, padx=(0, 6))

        self.btn_ext_all = ctk.CTkButton(
            row3, text="Extract All Tracks", width=142, height=34, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            command=lambda: self._start_extract(selected_only=False),
        )
        self.btn_ext_all.grid(row=0, column=4)

        ctk.CTkLabel(
            out_card, textvariable=self.var_ext_status, font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=TEXT_MUTED, anchor="w",
        ).grid(row=3, column=0, sticky="ew", padx=16, pady=(0, 12))

        return page

    # =========================================================================
    # AUTHORING LOGIC
    # =========================================================================
    def _add_meta_row(self, parent, row: int, label: str, var: tk.StringVar, placeholder: str):
        f = ctk.CTkFrame(parent, fg_color="transparent")
        f.grid(row=row, column=0, columnspan=2, sticky="ew", pady=3)
        f.columnconfigure(1, weight=1)
        ctk.CTkLabel(f, text=label, width=78, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).grid(row=0, column=0, sticky="w")
        ctk.CTkEntry(
            f, textvariable=var, placeholder_text=placeholder, height=30, corner_radius=8,
            fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN,
        ).grid(row=0, column=1, sticky="ew")

    def _set_cover_preview(self, path: Optional[str]):
        self.var_cover.set(path or "")
        if path and os.path.isfile(path):
            try:
                im = Image.open(path).convert("RGB")
                self.cover_ctk_img = ctk.CTkImage(light_image=im, dark_image=im, size=(92, 92))
                self.lbl_cover.configure(image=self.cover_ctk_img, text="")
                return
            except Exception:
                pass
        self.cover_ctk_img = None
        self.lbl_cover.configure(image=None, text="No\nCover")

    def _choose_cover(self):
        path = filedialog.askopenfilename(
            title="Select Album Cover Art",
            filetypes=[("Image Files (*.jpg, *.jpeg, *.png)", "*.jpg *.jpeg *.png"), ("All Files", "*.*")],
        )
        if path:
            self._set_cover_preview(path)

    def _save_project(self):
        path = filedialog.asksaveasfilename(
            title="Save SACD Project", defaultextension=".sacdproj",
            filetypes=[("SACD Studio Project (*.sacdproj)", "*.sacdproj"), ("JSON (*.json)", "*.json")],
        )
        if not path:
            return
        def _ser(entries: List[TrackEntry]):
            return [
                {
                    "path": e.path,
                    "title": e.track.title,
                    "artist": e.track.artist,
                    "composer": e.track.composer,
                    "channels": e.track.channels,
                    "sample_rate": e.track.sample_rate,
                    "sample_count": e.track.sample_count,
                    "start_sec": e.track.start_sec,
                    "end_sec": e.track.end_sec,
                }
                for e in entries
            ]
        data = {
            "album": self.var_album.get(),
            "artist": self.var_artist.get(),
            "year": self.var_year.get(),
            "catalog": self.var_catalog.get(),
            "genre": self.var_genre.get(),
            "publisher": self.var_publisher.get(),
            "copyright": self.var_copyright.get(),
            "output": self.var_output.get(),
            "cover": self.var_cover.get(),
            "use_dst": self.var_use_dst.get(),
            "stereo": _ser(self.stereo_entries),
            "mch": _ser(self.mch_entries),
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        self.var_status.set(f"Saved project: {os.path.basename(path)}")

    def _open_project(self):
        path = filedialog.askopenfilename(
            title="Open SACD Project",
            filetypes=[("SACD Studio Project (*.sacdproj)", "*.sacdproj"), ("JSON (*.json)", "*.json")],
        )
        if path:
            self._load_project_from(path)

    def _load_project_from(self, path: str):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.var_album.set(data.get("album", ""))
            self.var_artist.set(data.get("artist", ""))
            self.var_year.set(str(data.get("year", "2026")))
            self.var_catalog.set(data.get("catalog", "SACD-0001"))
            self.var_genre.set(data.get("genre", "Not Specified"))
            self.var_publisher.set(data.get("publisher", ""))
            self.var_copyright.set(data.get("copyright", ""))
            self.var_output.set(data.get("output", ""))
            self.var_use_dst.set(bool(data.get("use_dst", False)))
            self._set_cover_preview(data.get("cover", ""))

            def _deser(items):
                out = []
                for it in items or []:
                    trk = DsdTrack(
                        title=it["title"],
                        channels=int(it["channels"]),
                        sample_rate=int(it["sample_rate"]),
                        sample_count=int(it["sample_count"]),
                        channel_data=[],
                        artist=it.get("artist", ""),
                        composer=it.get("composer", ""),
                        source_path=it["path"],
                        start_sec=float(it.get("start_sec", 0.0)),
                        end_sec=it.get("end_sec"),
                    )
                    out.append(TrackEntry(path=it["path"], track=trk))
                return out

            self.stereo_entries = _deser(data.get("stereo"))
            self.mch_entries = _deser(data.get("mch"))
            self.active_tab = "mch" if (self.mch_entries and not self.stereo_entries) else "stereo"
            self._refresh_tree()
            self.var_status.set(f"Loaded project: {os.path.basename(path)}")
        except Exception as exc:
            messagebox.showerror("Project Load Failed", str(exc))

    def _active_entries(self) -> List[TrackEntry]:
        return self.stereo_entries if self.active_tab == "stereo" else self.mch_entries

    def _on_tab_change(self, value: str):
        self.active_tab = "stereo" if value.startswith("Stereo") else "mch"
        self._refresh_tree()

    def _refresh_tree(self):
        s_label = f"Stereo 2.0 ({len(self.stereo_entries)})"
        m_label = f"Multichannel 5.0 / 5.1 ({len(self.mch_entries)})"
        self.seg_area.configure(values=[s_label, m_label])
        self.seg_area.set(s_label if self.active_tab == "stereo" else m_label)

        entries = self._active_entries()
        self.tree.delete(*self.tree.get_children())
        for idx, entry in enumerate(entries):
            t = entry.track
            ext = os.path.splitext(entry.path)[1].lstrip(".").upper()
            tag = "even" if idx % 2 else "odd"
            self.tree.insert(
                "", "end", iid=str(idx), tags=(tag,),
                values=(
                    f"{idx + 1:02d}",
                    t.title,
                    t.artist or self.var_artist.get() or "—",
                    _fmt_channels(t.channels),
                    ext,
                    _fmt_duration(t.duration_seconds),
                    os.path.basename(entry.path),
                ),
            )

        total_tracks = len(self.stereo_entries) + len(self.mch_entries)
        total_dur = sum(e.track.duration_seconds for e in (self.stereo_entries or self.mch_entries))
        areas = []
        if self.stereo_entries:
            areas.append("2.0")
        if self.mch_entries:
            areas.append(_fmt_channels(self.mch_entries[0].track.channels))
        area_str = " + ".join(areas) if areas else "No areas"
        self.var_summary.set(f"{area_str}  •  {total_tracks} track(s)  •  {_fmt_duration(total_dur)}")

    def _load_paths(self, paths: List[str]):
        if not paths or self.building:
            return
        self.var_status.set(f"Scanning {len(paths)} file(s)...")
        self.progress.set(0)

        def worker():
            loaded: List[TrackEntry] = []
            errors: List[str] = []
            total = len(paths)
            for idx, p in enumerate(paths):
                fname = os.path.basename(p)
                self.after(0, lambda i=idx, fn=fname: (
                    self.progress.set(i / max(1, total)),
                    self.var_status.set(f"Scanning {i + 1}/{total}: {fn}"),
                ))
                try:
                    if os.path.splitext(p)[1].lower() == ".cue":
                        for trk in probe_cue_tracks(p):
                            if trk.channels not in (2, 4, 5, 6):
                                raise ValueError(f"Unsupported channel count: {trk.channels}ch")
                            loaded.append(TrackEntry(path=trk.source_path, track=trk))
                    else:
                        trk = probe_dsd_track(p)
                        if trk.channels not in (2, 4, 5, 6):
                            raise ValueError(f"Unsupported channel count: {trk.channels}ch (expected 2, 4, 5, or 6)")
                        loaded.append(TrackEntry(path=p, track=trk))
                except Exception as exc:
                    errors.append(f"{fname}: {exc}")
            self.after(0, lambda: self._finish_load_paths(loaded, errors))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_load_paths(self, loaded: List[TrackEntry], errors: List[str]):
        added_mch = False
        added_stereo = False
        for entry in loaded:
            trk = entry.track
            if trk.channels == 2:
                self.stereo_entries.append(entry)
                added_stereo = True
            else:
                self.mch_entries.append(entry)
                added_mch = True

            if not self.var_album.get() and trk.album:
                self.var_album.set(trk.album)
            if not self.var_artist.get() and (trk.album_artist or trk.artist):
                self.var_artist.set(trk.album_artist or trk.artist)
            if trk.year and self.var_year.get() == "2026":
                self.var_year.set(str(trk.year))
            if trk.genre and self.var_genre.get() == "Not Specified":
                for choice in GENRE_CHOICES:
                    if choice.lower() in trk.genre.lower() or trk.genre.lower() in choice.lower():
                        self.var_genre.set(choice)
                        break

        if added_mch and not added_stereo:
            self.active_tab = "mch"
        elif added_stereo and not added_mch:
            self.active_tab = "stereo"

        first_entry = (self.stereo_entries or self.mch_entries or [None])[0]
        if first_entry:
            if not self.var_cover.get():
                found_cov = find_cover_art_near(first_entry.path)
                if found_cov:
                    self._set_cover_preview(found_cov)
            if not self.var_output.get():
                folder = os.path.dirname(first_entry.path)
                name = (self.var_album.get() or "sacd_album").strip()
                safe_name = "".join(c if c not in r'\/:*?"<>|' else "_" for c in name)
                self.var_output.set(os.path.join(folder, f"{safe_name}.iso"))

        self.progress.set(0)
        self._refresh_tree()
        if loaded:
            self.var_status.set(f"Loaded {len(loaded)} track(s).")
        elif errors:
            self.var_status.set("No valid audio files loaded.")
        if errors:
            messagebox.showwarning("Some Files Skipped", "\n".join(errors))

    def _add_files(self):
        paths = filedialog.askopenfilenames(
            title="Select Audio Files or CUE Sheet",
            filetypes=[
                ("All Supported (*.dsf, *.dff, *.wv, *.flac, *.wav, *.cue)", "*.dsf *.dff *.wv *.flac *.wav *.cue"),
                ("DSD Audio (*.dsf, *.dff, *.wv)", "*.dsf *.dff *.wv"),
                ("PCM Audio (*.flac, *.wav)", "*.flac *.wav"),
                ("CUE Sheet (*.cue)", "*.cue"),
                ("All Files", "*.*"),
            ],
        )
        if paths:
            self._load_paths(list(paths))

    def _add_folder(self):
        folder = filedialog.askdirectory(title="Select Folder Containing Audio Files")
        if not folder:
            return
        files = sorted(
            os.path.join(folder, f)
            for f in os.listdir(folder)
            if os.path.splitext(f)[1].lower() in (".dsf", ".dff", ".wv", ".flac", ".wav")
        )
        if not files:
            messagebox.showinfo("No Supported Files", "No .dsf, .dff, .wv, .flac, or .wav files found.")
            return
        self._load_paths(files)

    def _move_selected(self, delta: int):
        entries = self._active_entries()
        sel = [int(i) for i in self.tree.selection()]
        if not sel:
            return
        if delta < 0:
            for idx in sel:
                if idx > 0:
                    entries[idx - 1], entries[idx] = entries[idx], entries[idx - 1]
            new_sel = [max(0, i - 1) for i in sel]
        else:
            for idx in reversed(sel):
                if idx < len(entries) - 1:
                    entries[idx + 1], entries[idx] = entries[idx], entries[idx + 1]
            new_sel = [min(len(entries) - 1, i + 1) for i in sel]
        self._refresh_tree()
        self.tree.selection_set([str(i) for i in new_sel])

    def _edit_selected(self):
        entries = self._active_entries()
        sel = self.tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        entry = entries[idx]
        dlg = EditTrackDialog(self, entry)
        self.wait_window(dlg)
        if dlg.result:
            title, artist, composer = dlg.result
            if title:
                entry.track.title = title
            entry.track.artist = artist
            entry.track.composer = composer
            self._refresh_tree()
            self.tree.selection_set(str(idx))

    def _remove_selected(self):
        entries = self._active_entries()
        for idx in sorted((int(i) for i in self.tree.selection()), reverse=True):
            entries.pop(idx)
        self._refresh_tree()

    def _clear_tab(self):
        self._active_entries().clear()
        self._refresh_tree()

    def _browse_output(self):
        path = filedialog.asksaveasfilename(
            title="Save SACD ISO As", defaultextension=".iso",
            filetypes=[("SACD ISO Image (*.iso)", "*.iso"), ("All Files", "*.*")],
        )
        if path:
            self.var_output.set(path)

    def _cancel_build(self):
        if self.building:
            self.build_cancel.set()
            self.var_status.set("Cancelling after current track...")

    def _start_build(self):
        if self.building:
            return
        if not self.stereo_entries and not self.mch_entries:
            messagebox.showerror("No Tracks", "Please add at least one Stereo or Multichannel track.")
            return
        out_path = self.var_output.get().strip()
        if not out_path:
            messagebox.showerror("No Output File", "Please choose an output .iso file path.")
            return
        try:
            year = int(self.var_year.get().strip() or "2026")
        except ValueError:
            messagebox.showerror("Invalid Year", "Release year must be a number (e.g. 2026).")
            return

        album_title = self.var_album.get().strip() or "SACD Album"
        album_artist = self.var_artist.get().strip() or "Unknown Artist"
        catalog = self.var_catalog.get().strip() or "SACD-0001"
        genre = self.var_genre.get().strip()
        publisher = self.var_publisher.get().strip()
        copyright_str = self.var_copyright.get().strip()
        use_dst = self.var_use_dst.get()
        stereo_tracks = [e.track for e in self.stereo_entries]
        mch_tracks = [e.track for e in self.mch_entries]

        self.building = True
        self.build_cancel.clear()
        self.btn_build.configure(state="disabled", text="Building...")
        self.btn_build_cancel.configure(state="normal")
        self.progress.set(0)

        def on_progress(step, total, msg):
            self.after(0, lambda: (self.progress.set(step / max(1, total)), self.var_status.set(msg)))

        def worker():
            try:
                build_sacd_iso(
                    tracks=stereo_tracks or None,
                    mch_tracks=mch_tracks or None,
                    output_iso_path=out_path,
                    album_title=album_title,
                    album_artist=album_artist,
                    catalog=catalog,
                    year=year,
                    genre=genre,
                    publisher=publisher,
                    copyright_str=copyright_str,
                    progress_cb=on_progress,
                    use_dst=use_dst,
                    cancel_event=self.build_cancel,
                )
                self.after(0, lambda: self._on_build_done(out_path, None))
            except Exception as exc:
                self.after(0, lambda: self._on_build_done(out_path, exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_build_done(self, out_path: str, error: Optional[Exception]):
        self.building = False
        self.btn_build.configure(state="normal", text="Build SACD ISO")
        self.btn_build_cancel.configure(state="disabled")
        if isinstance(error, BuildCancelledError):
            self.progress.set(0)
            self.var_status.set("Build cancelled.")
        elif error:
            self.var_status.set(f"Error: {error}")
            messagebox.showerror("Build Failed", str(error))
        else:
            self.last_built_iso = out_path
            # Also copy Cover.jpg alongside the authored ISO if a cover image is selected
            cov = self.var_cover.get().strip()
            if cov and os.path.isfile(cov):
                dst_cov = os.path.join(os.path.dirname(out_path), f"Cover{os.path.splitext(cov)[1].lower()}")
                if os.path.abspath(cov) != os.path.abspath(dst_cov):
                    try:
                        shutil.copy2(cov, dst_cov)
                    except OSError:
                        pass
            self.progress.set(1.0)
            sz_mb = os.path.getsize(out_path) / (1024 * 1024)
            self.var_status.set(f"Built {os.path.basename(out_path)} ({sz_mb:.2f} MB)")
            messagebox.showinfo("Success", f"SACD ISO created successfully:\n{out_path}")

    # =========================================================================
    # EXTRACTOR LOGIC
    # =========================================================================
    def _open_iso_for_extract(self):
        path = filedialog.askopenfilename(
            title="Open SACD ISO Image",
            filetypes=[("SACD ISO Image (*.iso)", "*.iso"), ("All Files", "*.*")],
        )
        if path:
            self._inspect_iso_path(path)

    def _inspect_iso_path(self, path: str):
        self.var_ext_iso.set(path)
        self.var_ext_status.set("Inspecting SACD ISO...")

        def worker():
            try:
                disc = inspect_sacd_iso(path)
                self.after(0, lambda: self._on_iso_loaded(disc, None))
            except Exception as exc:
                self.after(0, lambda: self._on_iso_loaded(None, exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_iso_loaded(self, disc: Optional[SacdDiscInfo], error: Optional[Exception]):
        if error or not disc:
            self.var_ext_status.set(f"Error: {error}")
            messagebox.showerror("Invalid SACD ISO", str(error))
            return

        self.ext_disc = disc
        self.ext_area_idx = 0
        self.var_ext_outdir.set(os.path.splitext(disc.iso_path)[0] + "_extracted")

        yr_str = f" ({disc.year})" if disc.year else ""
        self.var_ext_info.set(
            f"{disc.album_title} — {disc.album_artist}{yr_str}  •  {disc.sector_size}B/sector  •  {len(disc.areas)} area(s)"
        )

        area_labels = [f"{a.name} ({'DST' if a.is_dst else 'DSD'}, {len(a.tracks)} trk)" for a in disc.areas]
        if area_labels:
            self.seg_ext_area.configure(values=area_labels)
            self.seg_ext_area.set(area_labels[0])
        self._refresh_ext_tree()
        self.var_ext_status.set("ISO loaded. Select tracks and click Extract.")

    def _on_ext_area_change(self, value: str):
        if not self.ext_disc:
            return
        for idx, a in enumerate(self.ext_disc.areas):
            if value.startswith(a.name):
                self.ext_area_idx = idx
                break
        self._refresh_ext_tree()

    def _refresh_ext_tree(self):
        self.ext_tree.delete(*self.ext_tree.get_children())
        if not self.ext_disc or not self.ext_disc.areas:
            return
        area: SacdAreaInfo = self.ext_disc.areas[self.ext_area_idx]
        codec_str = "DST (Lossless)" if area.is_dst else "Plain DSD64"
        for idx, trk in enumerate(area.tracks):
            tag = "even" if idx % 2 else "odd"
            self.ext_tree.insert(
                "", "end", iid=str(idx), tags=(tag,),
                values=(
                    f"{trk.index:02d}",
                    trk.title,
                    trk.performer or self.ext_disc.album_artist,
                    _fmt_duration(trk.duration_sec),
                    codec_str,
                    f"{trk.length_lsn:,}",
                ),
            )

    def _browse_ext_outdir(self):
        folder = filedialog.askdirectory(title="Select Output Folder")
        if folder:
            self.var_ext_outdir.set(folder)

    def _on_ext_fmt_change(self, val: str):
        is_pcm = val.startswith("FLAC") or val.startswith("WAV")
        self.opt_pcm_rate.configure(state="normal" if is_pcm else "disabled")

    def _cancel_extract(self):
        if self.extracting:
            self.ext_cancel.set()
            self.var_ext_status.set("Cancelling after current track...")

    def _start_extract(self, selected_only: bool):
        if self.extracting:
            return
        if not self.ext_disc or not self.ext_disc.areas:
            messagebox.showerror("No ISO Loaded", "Please open an SACD ISO file first.")
            return
        out_dir = self.var_ext_outdir.get().strip()
        if not out_dir:
            messagebox.showerror("No Output Folder", "Please select an output folder.")
            return

        area = self.ext_disc.areas[self.ext_area_idx]
        if selected_only:
            sel = [int(i) for i in self.ext_tree.selection()]
            if not sel:
                messagebox.showinfo("No Tracks Selected", "Select one or more tracks, or click 'Extract All Tracks'.")
                return
            tracks = [area.tracks[i] for i in sel]
        else:
            tracks = list(area.tracks)

        fmt_map = {"DSF (.dsf)": "dsf", "DFF (.dff)": "dff", "WV (.wv)": "wv", "FLAC (24-bit)": "flac", "WAV (24-bit)": "wav"}
        rate_map = {"88.2 kHz": 88200, "176.4 kHz": 176400, "44.1 kHz": 44100, "96 kHz": 96000}
        fmt = fmt_map.get(self.var_ext_fmt.get(), "dsf")
        pcm_rate = rate_map.get(self.var_ext_rate.get(), 88200)
        gen_cue = self.var_ext_cue.get()
        disc = self.ext_disc

        self.extracting = True
        self.ext_cancel.clear()
        self.btn_ext_sel.configure(state="disabled")
        self.btn_ext_all.configure(state="disabled", text="Extracting...")
        self.btn_ext_cancel.configure(state="normal")
        self.ext_progress.set(0)

        def on_prog(step, total, msg):
            self.after(0, lambda: (self.ext_progress.set(step / max(1, total)), self.var_ext_status.set(msg)))

        def worker():
            try:
                files = extract_sacd_tracks(
                    disc=disc,
                    area=area,
                    tracks=tracks,
                    output_dir=out_dir,
                    fmt=fmt,
                    pcm_rate=pcm_rate,
                    generate_cue=gen_cue,
                    progress_cb=on_prog,
                    cancel_event=self.ext_cancel,
                )
                self.after(0, lambda: self._on_extract_done(out_dir, len(files), fmt, None))
            except Exception as exc:
                self.after(0, lambda: self._on_extract_done(out_dir, 0, fmt, exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_extract_done(self, out_dir: str, count: int, fmt: str, error: Optional[Exception]):
        self.extracting = False
        self.btn_ext_sel.configure(state="normal")
        self.btn_ext_all.configure(state="normal", text="Extract All Tracks")
        self.btn_ext_cancel.configure(state="disabled")
        if isinstance(error, ExtractCancelledError):
            self.ext_progress.set(0)
            self.var_ext_status.set("Extraction cancelled.")
        elif error:
            self.var_ext_status.set(f"Error: {error}")
            messagebox.showerror("Extraction Failed", str(error))
        else:
            self.last_ext_dir = out_dir
            self.ext_progress.set(1.0)
            self.var_ext_status.set(f"Extracted {count} track(s) as .{fmt} to {out_dir}")
            messagebox.showinfo("Extraction Complete", f"Successfully extracted {count} track(s) (.{fmt}) to:\n{out_dir}")


if __name__ == "__main__":
    app = SacdBuilderApp()
    app.mainloop()
