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
import tempfile
import threading
import tkinter as tk
import webbrowser
from dataclasses import dataclass
from tkinter import filedialog, messagebox, ttk
from typing import Callable, Dict, List, Optional

import customtkinter as ctk
from PIL import Image

try:
    import windnd
except ImportError:
    windnd = None

from analyzer import (
    compute_dsd_spectrum_and_waveform,
    compute_file_analysis,
    compute_sdm_comparison_curves,
    render_analysis_image,
)
from audio_player import QuickAuditionPlayer, list_audio_devices
from dsd_reader import (
    DsdTrack,
    load_sdm_profile,
    probe_cue_tracks,
    probe_dsd_track,
    probe_iso_tracks,
    transcode_high_dsd_to_file,
)
from metadata_lookup import (
    download_cover_art_archive,
    fetch_musicbrainz_release_details,
    search_musicbrainz_releases,
)
from sacd_builder import BuildCancelledError, GENRE_CHOICES, build_sacd_iso
from sacd_editor import convert_2064_to_2048_iso, patch_sacd_iso_metadata
from sacd_extractor import (
    DEFAULT_FILENAME_TEMPLATE,
    FILENAME_TEMPLATE_PRESETS,
    ExtractCancelledError,
    SacdAreaInfo,
    SacdDiscInfo,
    SacdVerifyReport,
    _extract_raw_frames,
    _format_extension,
    _produce_dsf_from_frames,
    extract_sacd_tracks,
    find_cover_art_near,
    format_iso_info_report,
    inspect_sacd_iso,
    scan_sacd_area_loudness,
    verify_sacd_iso,
)
from sacd_reauthor import reauthor_sacd_iso
from tools_manager import (
    APP_VERSION,
    apply_windows_self_update,
    check_for_github_update,
    check_tools_status,
    download_and_verify_update,
    download_ffmpeg_windows,
    get_parallel_workers,
    load_settings,
    save_settings,
)
from watch_folder import WatchFolderService

SUPPORTED_INPUT_EXTS = (".dsf", ".dff", ".wv", ".flac", ".wav", ".aiff", ".aif", ".m4a", ".cue")
SUPPORTED_AUDIO_EXTS = (".dsf", ".dff", ".wv", ".flac", ".wav", ".aiff", ".aif", ".m4a")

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

PCM_GAIN_MAP = {"+0 dB": 0.0, "+3 dB": 3.0, "+6 dB": 6.0}
PCM_LPF_MAP = {"24 kHz": 24000, "30 kHz": 30000, "40 kHz": 40000, "Off": None}
PCM_RATE_MAP = {
    "44.1 kHz": 44100,
    "88.2 kHz": 88200,
    "96 kHz": 96000,
    "176.4 kHz": 176400,
    "352.8 kHz (DXD)": 352800,
}
BASIC_EXT_FMTS = ["DSF (.dsf)", "DFF (.dff)", "WV (.wv)", "FLAC (24-bit)", "WAV (24-bit)"]
EXPERT_EXT_FMTS = BASIC_EXT_FMTS + [
    "WAV (32-bit float)",
    "DXD (352.8k/24)",
    "ALAC (.m4a)",
    "AIFF (24-bit)",
]
EXT_FMT_MAP = {
    "DSF (.dsf)": "dsf",
    "DFF (.dff)": "dff",
    "WV (.wv)": "wv",
    "FLAC (24-bit)": "flac",
    "WAV (24-bit)": "wav",
    "WAV (32-bit float)": "wav32f",
    "DXD (352.8k/24)": "dxd",
    "ALAC (.m4a)": "alac",
    "AIFF (24-bit)": "aiff",
}
PCM_EXT_LABELS = {"FLAC (24-bit)", "WAV (24-bit)", "WAV (32-bit float)", "DXD (352.8k/24)", "ALAC (.m4a)", "AIFF (24-bit)"}
PCM_LIMITER_MAP = {"Off": "off", "-0.1 dBFS Limiter": "limiter", "Auto-Safe Gain": "auto_safe"}
DOWNMIX_GUI_MAP = {"Off (Native Ch)": "off", "ITU BS.775 -> 2.0": "bs775"}
CH_MAP_GUI_MAP = {"Default Layout": "default", "Swap L/R": "swap_lr", "ITU -> SMPTE (5.1)": "itu_to_smpte"}
SDM_ORDER_GUI_MAP = {
    "5th-Order CRFB": "5th",
    "5th-Order Gentle": "5th_gentle",
    "7th-Order CRFB": "7th",
    "8th-Order CLANS": "8th",
    "Custom JSON...": "custom",
}
SDM_DITHER_GUI_MAP = {"TPDF": "tpdf", "RPDF": "rpdf", "Shaped TPDF": "shaped", "None": "none"}
DSD_PRESET_GUI_MAP = {"Balanced (SoXR)": "balanced", "Archival (Max)": "archival", "Fast": "fast"}
WORKERS_GUI_MAP = {"Auto (Multi-Core)": 0, "1 Worker": 1, "2 Workers": 2, "4 Workers": 4, "8 Workers": 8}
AUDIO_MODE_GUI_MAP = {
    "WASAPI Shared": "wasapi_shared",
    "WASAPI Exclusive": "wasapi_exclusive",
    "WASAPI DoP (DSD)": "wasapi_dop",
    "ASIO (Native/DoP)": "asio",
}
AUDIO_MODE_INV_MAP = {v: k for k, v in AUDIO_MODE_GUI_MAP.items()}


@dataclass
class TrackEntry:
    path: str
    track: DsdTrack


@dataclass
class BatchJob:
    job_type: str  # "author", "extract", "shrink", "clean2048", "transcode"
    source: str
    output: str
    options: dict
    status: str = "Pending"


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
        if hasattr(os, "startfile"):
            os.startfile(folder)


class EditTrackDialog(ctk.CTkToplevel):
    def __init__(self, parent, entry: TrackEntry):
        super().__init__(parent)
        self.title("Edit Track Metadata")
        self.geometry("490x440")
        self.resizable(False, False)
        self.configure(fg_color=BG_APP)
        self.transient(parent)
        self.grab_set()
        self.result: Optional[tuple] = None

        card = ctk.CTkFrame(self, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        card.pack(fill="both", expand=True, padx=16, pady=16)
        card.columnconfigure(0, weight=1)

        ctk.CTkLabel(
            card, text="Track Metadata (Scarlet Book)", font=ctk.CTkFont(family="Segoe UI", size=15, weight="bold"), text_color=TEXT_MAIN
        ).grid(row=0, column=0, sticky="w", padx=16, pady=(14, 10))

        self.var_title = tk.StringVar(value=entry.track.title)
        self.var_artist = tk.StringVar(value=entry.track.artist)
        self.var_composer = tk.StringVar(value=entry.track.composer)
        self.var_songwriter = tk.StringVar(value=entry.track.songwriter)
        self.var_arranger = tk.StringVar(value=entry.track.arranger)
        self.var_isrc = tk.StringVar(value=entry.track.isrc)
        pg_val = float(getattr(entry.track, "pregap_sec", 0.0) or 0.0)
        pg_str = f"{pg_val:.2f}".rstrip("0").rstrip(".") if pg_val > 0 else "0"
        self.var_pregap = tk.StringVar(value=pg_str)

        for idx, (label, var, placeholder) in enumerate([
            ("Track Title", self.var_title, ""),
            ("Performer / Artist", self.var_artist, ""),
            ("Composer", self.var_composer, ""),
            ("Songwriter", self.var_songwriter, "SACDTTxt (0x03)"),
            ("Arranger", self.var_arranger, "SACDTTxt (0x05)"),
            ("ISRC Code", self.var_isrc, "12 chars, e.g. USRC17607839"),
            ("Pre-Gap (s)", self.var_pregap, "Silence before INDEX 01, e.g. 2.0"),
        ], start=1):
            row_f = ctk.CTkFrame(card, fg_color="transparent")
            row_f.grid(row=idx, column=0, sticky="ew", padx=16, pady=4)
            row_f.columnconfigure(1, weight=1)
            ctk.CTkLabel(
                row_f, text=label, width=118, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED
            ).grid(row=0, column=0, sticky="w")
            ctk.CTkEntry(
                row_f, textvariable=var, placeholder_text=placeholder, height=32, corner_radius=8,
                fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN,
            ).grid(row=0, column=1, sticky="ew")

        btns = ctk.CTkFrame(card, fg_color="transparent")
        btns.grid(row=8, column=0, sticky="e", padx=16, pady=(14, 14))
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
        isrc_clean = "".join(c for c in self.var_isrc.get().strip().upper() if c.isalnum())[:12]
        try:
            pregap = max(0.0, float(self.var_pregap.get().strip() or "0"))
        except ValueError:
            pregap = 0.0
        self.result = (
            self.var_title.get().strip(),
            self.var_artist.get().strip(),
            self.var_composer.get().strip(),
            self.var_songwriter.get().strip(),
            self.var_arranger.get().strip(),
            isrc_clean,
            pregap,
        )
        self.destroy()


class SpectrumAnalyzerDialog(ctk.CTkToplevel):
    def __init__(self, parent, title: str, loader_fn: Callable[[], dict], lpf_cutoff_hz: Optional[int] = 30000):
        super().__init__(parent)
        self.loader_fn = loader_fn
        self.lpf_cutoff_hz = lpf_cutoff_hz
        self.analysis: Optional[dict] = None
        self.sdm_curves: Optional[dict] = None
        self.rendered_pil: Optional[Image.Image] = None
        self.chart_ctk_img = None

        self.title(f"Spectrum, Waveform & DR14 Analyzer — {title}")
        self.geometry("920x600")
        self.minsize(780, 520)
        self.configure(fg_color=BG_APP)
        self.transient(parent)

        root = ctk.CTkFrame(self, fg_color="transparent")
        root.pack(fill="both", expand=True, padx=16, pady=16)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)

        top = ctk.CTkFrame(root, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=10)
        top.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        top.columnconfigure(0, weight=1)

        self.var_info = tk.StringVar(value=f"Analyzing audio spectrum & DR14 for '{title}'...")
        ctk.CTkLabel(
            top, textvariable=self.var_info, font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            text_color=BADGE_FG, anchor="w",
        ).grid(row=0, column=0, sticky="ew", padx=12, pady=8)

        self.var_overlay_sdm = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(
            top, text="Overlay SDM Curves", variable=self.var_overlay_sdm,
            command=self._toggle_overlay, font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=TEXT_MUTED, fg_color=ACCENT, hover_color=ACCENT_HOVER,
        ).grid(row=0, column=1, padx=(8, 8), pady=8)

        self.btn_save_png = ctk.CTkButton(
            top, text="Save PNG...", width=98, height=28, corner_radius=8, state="disabled",
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, command=self._save_png,
        )
        self.btn_save_png.grid(row=0, column=2, padx=(0, 8), pady=8)

        ctk.CTkButton(
            top, text="Close", width=72, height=28, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, command=self.destroy,
        ).grid(row=0, column=3, padx=(0, 10), pady=8)

        chart_card = ctk.CTkFrame(root, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        chart_card.grid(row=1, column=0, sticky="nsew")
        chart_card.columnconfigure(0, weight=1)
        chart_card.rowconfigure(0, weight=1)

        self.lbl_chart = ctk.CTkLabel(
            chart_card, text="Computing Welch FFT (0-120 kHz) & TT-DR / Crest Factor...",
            font=ctk.CTkFont(family="Segoe UI", size=13), text_color=TEXT_MUTED,
        )
        self.lbl_chart.grid(row=0, column=0, sticky="nsew", padx=10, pady=10)

        self.bind("<Escape>", lambda _e: self.destroy())
        self.after(50, self._start_analysis)

    def _start_analysis(self):
        def worker():
            try:
                res = self.loader_fn()
                self.after(0, lambda r=res: self._on_loaded(r, None))
            except Exception as exc:
                self.after(0, lambda e=exc: self._on_loaded(None, e))

        threading.Thread(target=worker, daemon=True).start()

    def _on_loaded(self, analysis: Optional[dict], error: Optional[Exception]):
        if not self.winfo_exists():
            return
        if error or not analysis:
            self.var_info.set(f"Analysis failed: {error}")
            self.lbl_chart.configure(text=f"Error: {error}")
            return
        self.analysis = analysis
        self.var_info.set(
            f"{analysis.get('title', 'Track')}  •  {analysis.get('lufs', -70.0):.2f} LUFS  •  "
            f"Peak {analysis.get('true_peak_dbfs', -120.0):+.2f} dBTP  •  "
            f"DR{analysis.get('dr_score', 0.0):.1f}  •  Crest {analysis.get('crest_db', 0.0):.2f} dB"
        )
        self.btn_save_png.configure(state="normal")
        self._render_chart()

    def _toggle_overlay(self):
        if not self.analysis:
            return
        if self.var_overlay_sdm.get() and self.sdm_curves is None:
            self.var_info.set("Computing 5th / 5th Gentle / 7th / 8th CLANS noise-shaping curves...")

            def worker():
                try:
                    curves = compute_sdm_comparison_curves(("5th", "5th_gentle", "7th", "8th_clans"))
                    self.after(0, lambda c=curves: self._on_curves_ready(c, None))
                except Exception as exc:
                    self.after(0, lambda e=exc: self._on_curves_ready(None, e))

            threading.Thread(target=worker, daemon=True).start()
        else:
            self._render_chart()

    def _on_curves_ready(self, curves: Optional[dict], error: Optional[Exception]):
        if not self.winfo_exists():
            return
        if error or not curves:
            self.var_overlay_sdm.set(False)
            messagebox.showerror("SDM Curve Overlay Error", str(error), parent=self)
            return
        self.sdm_curves = curves
        a = self.analysis or {}
        self.var_info.set(
            f"{a.get('title', 'Track')}  •  {a.get('lufs', -70.0):.2f} LUFS  •  "
            f"DR{a.get('dr_score', 0.0):.1f}  •  SDM Curves Overlaid"
        )
        self._render_chart()

    def _render_chart(self):
        if not self.analysis or not self.winfo_exists():
            return
        curves = self.sdm_curves if self.var_overlay_sdm.get() else None
        pil = render_analysis_image(
            self.analysis,
            width=860,
            height=450,
            lpf_cutoff_hz=self.lpf_cutoff_hz,
            overlay_curves=curves,
        )
        self.rendered_pil = pil
        self.chart_ctk_img = ctk.CTkImage(light_image=pil, dark_image=pil, size=(860, 450))
        self.lbl_chart.configure(image=self.chart_ctk_img, text="")

    def _save_png(self):
        if not self.rendered_pil:
            return
        p = filedialog.asksaveasfilename(
            title="Save Spectrum & Waveform PNG",
            defaultextension=".png",
            filetypes=[("PNG Image (*.png)", "*.png"), ("All Files", "*.*")],
            parent=self,
        )
        if p:
            self.rendered_pil.save(p, "PNG")
            messagebox.showinfo("Saved", f"Saved analysis chart:\n{p}", parent=self)


class OnlineLookupDialog(ctk.CTkToplevel):
    def __init__(
        self,
        parent,
        album: str = "",
        artist: str = "",
        catalog: str = "",
        isrc: str = "",
        on_apply: Optional[Callable[[dict], None]] = None,
    ):
        super().__init__(parent)
        self.on_apply = on_apply
        self.releases: List[dict] = []
        self.title("Online Metadata & Cover Art Lookup (MusicBrainz)")
        self.geometry("780x540")
        self.minsize(660, 460)
        self.configure(fg_color=BG_APP)
        self.transient(parent)
        self.grab_set()

        root = ctk.CTkFrame(self, fg_color="transparent")
        root.pack(fill="both", expand=True, padx=16, pady=16)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)

        qcard = ctk.CTkFrame(root, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        qcard.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        qcard.columnconfigure((1, 3), weight=1)

        self.var_q_album = tk.StringVar(value=album)
        self.var_q_artist = tk.StringVar(value=artist)
        self.var_q_cat = tk.StringVar(value=catalog)
        self.var_q_isrc = tk.StringVar(value=isrc)

        ctk.CTkLabel(qcard, text="Album", width=56, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).grid(row=0, column=0, padx=(12, 4), pady=(10, 4), sticky="w")
        ctk.CTkEntry(qcard, textvariable=self.var_q_album, height=30, corner_radius=8, fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN).grid(row=0, column=1, sticky="ew", padx=(0, 8), pady=(10, 4))
        ctk.CTkLabel(qcard, text="Artist", width=56, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).grid(row=0, column=2, padx=(4, 4), pady=(10, 4), sticky="w")
        ctk.CTkEntry(qcard, textvariable=self.var_q_artist, height=30, corner_radius=8, fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN).grid(row=0, column=3, sticky="ew", padx=(0, 12), pady=(10, 4))

        ctk.CTkLabel(qcard, text="Catalog", width=56, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).grid(row=1, column=0, padx=(12, 4), pady=(4, 10), sticky="w")
        ctk.CTkEntry(qcard, textvariable=self.var_q_cat, height=30, corner_radius=8, fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN).grid(row=1, column=1, sticky="ew", padx=(0, 8), pady=(4, 10))
        ctk.CTkLabel(qcard, text="ISRC", width=56, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).grid(row=1, column=2, padx=(4, 4), pady=(4, 10), sticky="w")
        ir = ctk.CTkFrame(qcard, fg_color="transparent")
        ir.grid(row=1, column=3, sticky="ew", padx=(0, 12), pady=(4, 10))
        ir.columnconfigure(0, weight=1)
        ctk.CTkEntry(ir, textvariable=self.var_q_isrc, height=30, corner_radius=8, fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN).grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self.btn_search = ctk.CTkButton(
            ir, text="Search MusicBrainz", width=136, height=30, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._do_search,
        )
        self.btn_search.grid(row=0, column=1)

        tcard = ctk.CTkFrame(root, fg_color=BG_TABLE, border_color=BORDER, border_width=1, corner_radius=12)
        tcard.grid(row=1, column=0, sticky="nsew", pady=(0, 10))
        tcard.columnconfigure(0, weight=1)
        tcard.rowconfigure(0, weight=1)

        cols = ("title", "artist", "year", "country", "tracks", "catalog")
        self.mb_tree = ttk.Treeview(tcard, columns=cols, show="headings", selectmode="browse", style="Studio.Treeview")
        for cid, heading, w, anc, st in [
            ("title", "Release Title", 220, "w", True),
            ("artist", "Artist", 170, "w", True),
            ("year", "Year", 56, "center", False),
            ("country", "Region", 58, "center", False),
            ("tracks", "Tracks", 58, "center", False),
            ("catalog", "Label / Catalog", 145, "w", True),
        ]:
            self.mb_tree.heading(cid, text=heading)
            self.mb_tree.column(cid, width=w, anchor=anc, stretch=st)
        self.mb_tree.tag_configure("odd", background=BG_TABLE)
        self.mb_tree.tag_configure("even", background=BG_TABLE_ALT)
        self.mb_tree.grid(row=0, column=0, sticky="nsew", padx=2, pady=2)
        self.mb_tree.bind("<Double-1>", lambda _e: self._apply_selected())

        btm = ctk.CTkFrame(root, fg_color="transparent")
        btm.grid(row=2, column=0, sticky="ew")
        btm.columnconfigure(1, weight=1)

        self.var_fetch_cover = tk.BooleanVar(value=True)
        ctk.CTkCheckBox(
            btm, text="Fetch Cover Art Archive front cover", variable=self.var_fetch_cover,
            font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED, fg_color=ACCENT, hover_color=ACCENT_HOVER,
        ).grid(row=0, column=0, sticky="w", padx=(0, 12))

        self.var_mb_status = tk.StringVar(value="Enter search criteria and click Search MusicBrainz.")
        ctk.CTkLabel(
            btm, textvariable=self.var_mb_status, font=ctk.CTkFont(family="Segoe UI", size=11), text_color=TEXT_MUTED, anchor="w",
        ).grid(row=0, column=1, sticky="ew")

        ctk.CTkButton(
            btm, text="Cancel", width=78, height=32, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, command=self.destroy,
        ).grid(row=0, column=2, padx=(8, 8))
        self.btn_apply = ctk.CTkButton(
            btm, text="Apply Release Metadata", width=165, height=32, corner_radius=8, state="disabled",
            fg_color=ACCENT, hover_color=ACCENT_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._apply_selected,
        )
        self.btn_apply.grid(row=0, column=3)

        self.bind("<Escape>", lambda _e: self.destroy())
        if any((album.strip(), artist.strip(), catalog.strip(), isrc.strip())):
            self.after(80, self._do_search)

    def _do_search(self):
        self.btn_search.configure(state="disabled")
        self.btn_apply.configure(state="disabled")
        self.var_mb_status.set("Searching MusicBrainz...")
        args = (
            self.var_q_album.get().strip(),
            self.var_q_artist.get().strip(),
            self.var_q_cat.get().strip(),
            self.var_q_isrc.get().strip(),
        )

        def worker():
            try:
                res = search_musicbrainz_releases(album=args[0], artist=args[1], catalog=args[2], isrc=args[3])
                self.after(0, lambda r=res: self._on_search_ok(r))
            except Exception as exc:
                self.after(0, lambda m=str(exc): self._on_err(m))

        threading.Thread(target=worker, daemon=True).start()

    def _on_search_ok(self, releases: List[dict]):
        if not self.winfo_exists():
            return
        self.btn_search.configure(state="normal")
        self.releases = releases
        self.mb_tree.delete(*self.mb_tree.get_children())
        for i, rel in enumerate(releases):
            tag = "even" if i % 2 else "odd"
            cat_lbl = f"{rel.get('label', '')} {rel.get('catalog', '')}".strip() or "—"
            self.mb_tree.insert(
                "", "end", iid=str(i), tags=(tag,),
                values=(
                    rel.get("title", ""),
                    rel.get("artist", ""),
                    str(rel.get("year") or "—"),
                    rel.get("country") or "—",
                    str(rel.get("track_count") or "—"),
                    cat_lbl,
                ),
            )
        if releases:
            self.mb_tree.selection_set("0")
            self.btn_apply.configure(state="normal")
            self.var_mb_status.set(f"Found {len(releases)} release(s). Select one and click Apply.")
        else:
            self.var_mb_status.set("No matching releases found on MusicBrainz.")

    def _on_err(self, msg: str):
        if not self.winfo_exists():
            return
        self.btn_search.configure(state="normal")
        self.btn_apply.configure(state="normal" if self.releases else "disabled")
        self.var_mb_status.set(f"Lookup error: {msg}")
        messagebox.showerror("MusicBrainz Lookup Error", msg, parent=self)

    def _apply_selected(self):
        sel = self.mb_tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        if idx < 0 or idx >= len(self.releases):
            return
        mbid = self.releases[idx]["mbid"]
        want_cover = bool(self.var_fetch_cover.get())
        self.btn_search.configure(state="disabled")
        self.btn_apply.configure(state="disabled")
        self.var_mb_status.set("Fetching full release tracks & cover art...")

        def worker():
            try:
                details = fetch_musicbrainz_release_details(mbid)
                if want_cover:
                    cov_dir = tempfile.mkdtemp(prefix="sacd_mb_cov_")
                    details["cover_path"] = download_cover_art_archive(mbid, cov_dir) or ""
                else:
                    details["cover_path"] = ""
                self.after(0, lambda d=details: self._finish_apply(d))
            except Exception as exc:
                self.after(0, lambda m=str(exc): self._on_err(m))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_apply(self, details: dict):
        if not self.winfo_exists():
            return
        if self.on_apply:
            self.on_apply(details)
        self.destroy()


class PickIsoTracksDialog(ctk.CTkToplevel):
    def __init__(self, parent, iso_path: str):
        super().__init__(parent)
        self.iso_path = iso_path
        self.disc: Optional[SacdDiscInfo] = None
        self.selected_area_idx = 0
        self.selected_tracks: List[DsdTrack] = []

        self.title(f"Import Tracks from SACD ISO — {os.path.basename(iso_path)}")
        self.geometry("760x500")
        self.minsize(640, 420)
        self.configure(fg_color=BG_APP)
        self.transient(parent)
        self.grab_set()

        root = ctk.CTkFrame(self, fg_color="transparent")
        root.pack(fill="both", expand=True, padx=16, pady=16)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)

        top = ctk.CTkFrame(root, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        top.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        top.columnconfigure(1, weight=1)

        self.seg_area = ctk.CTkSegmentedButton(
            top, values=["Loading..."], command=self._on_area, height=30, corner_radius=8,
            fg_color=BG_INPUT, selected_color=ACCENT, selected_hover_color=ACCENT_HOVER,
            unselected_color=BG_INPUT, unselected_hover_color=BTN_SEC,
        )
        self.seg_area.grid(row=0, column=0, padx=12, pady=10, sticky="w")
        ctk.CTkButton(
            top, text="Select All", width=86, height=30, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER,
            command=lambda: self.iso_tree.selection_set(self.iso_tree.get_children()),
        ).grid(row=0, column=2, padx=(0, 12), pady=10)

        tcard = ctk.CTkFrame(root, fg_color=BG_TABLE, border_color=BORDER, border_width=1, corner_radius=12)
        tcard.grid(row=1, column=0, sticky="nsew", pady=(0, 10))
        tcard.columnconfigure(0, weight=1)
        tcard.rowconfigure(0, weight=1)

        cols = ("num", "title", "artist", "duration", "codec", "isrc")
        self.iso_tree = ttk.Treeview(tcard, columns=cols, show="headings", selectmode="extended", style="Studio.Treeview")
        for cid, heading, w, anc, st in [
            ("num", "#", 40, "center", False),
            ("title", "Track Title", 220, "w", True),
            ("artist", "Performer", 160, "w", True),
            ("duration", "Length", 70, "center", False),
            ("codec", "Stream", 90, "center", False),
            ("isrc", "ISRC", 110, "center", False),
        ]:
            self.iso_tree.heading(cid, text=heading)
            self.iso_tree.column(cid, width=w, anchor=anc, stretch=st)
        self.iso_tree.tag_configure("odd", background=BG_TABLE)
        self.iso_tree.tag_configure("even", background=BG_TABLE_ALT)
        self.iso_tree.grid(row=0, column=0, sticky="nsew", padx=2, pady=2)

        btm = ctk.CTkFrame(root, fg_color="transparent")
        btm.grid(row=2, column=0, sticky="ew")
        btm.columnconfigure(0, weight=1)
        self.var_stat = tk.StringVar(value="Inspecting ISO...")
        ctk.CTkLabel(btm, textvariable=self.var_stat, font=ctk.CTkFont(family="Segoe UI", size=11), text_color=TEXT_MUTED, anchor="w").grid(row=0, column=0, sticky="ew")
        ctk.CTkButton(btm, text="Cancel", width=78, height=32, corner_radius=8, fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, command=self.destroy).grid(row=0, column=1, padx=(0, 8))
        ctk.CTkButton(
            btm, text="Add Selected Tracks", width=155, height=32, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._confirm,
        ).grid(row=0, column=2)

        self.bind("<Escape>", lambda _e: self.destroy())
        self.after(40, self._load)

    def _load(self):
        try:
            self.disc = inspect_sacd_iso(self.iso_path)
            if not self.disc.areas:
                raise ValueError("No audio areas found in ISO.")
            labels = [f"{a.name} ({'DST' if a.is_dst else 'DSD'})" for a in self.disc.areas]
            self.seg_area.configure(values=labels)
            self.seg_area.set(labels[0])
            self.selected_area_idx = 0
            self._populate()
            self.var_stat.set(f"Loaded {self.disc.album_title} — select tracks to import losslessly.")
        except Exception as exc:
            messagebox.showerror("ISO Read Failed", str(exc), parent=self)
            self.destroy()

    def _on_area(self, val: str):
        if not self.disc:
            return
        for idx, a in enumerate(self.disc.areas):
            if val.startswith(a.name):
                self.selected_area_idx = idx
                break
        self._populate()

    def _populate(self):
        self.iso_tree.delete(*self.iso_tree.get_children())
        if not self.disc or not self.disc.areas:
            return
        area = self.disc.areas[self.selected_area_idx]
        codec = "DST" if area.is_dst else "Plain DSD64"
        for i, t in enumerate(area.tracks):
            tag = "even" if i % 2 else "odd"
            self.iso_tree.insert(
                "", "end", iid=str(i), tags=(tag,),
                values=(f"{t.index:02d}", t.title, t.performer or self.disc.album_artist, _fmt_duration(t.duration_sec), codec, t.isrc or "—"),
            )
        self.iso_tree.selection_set(self.iso_tree.get_children())

    def _confirm(self):
        sel = [int(i) for i in self.iso_tree.selection()]
        if not sel:
            messagebox.showinfo("No Selection", "Select one or more tracks to add.", parent=self)
            return
        all_tracks = probe_iso_tracks(self.iso_path, area_index=self.selected_area_idx)
        self.selected_tracks = [all_tracks[i] for i in sel if 0 <= i < len(all_tracks)]
        self.destroy()


class TranscodeDsdDialog(ctk.CTkToplevel):
    def __init__(self, parent, app_ref):
        super().__init__(parent)
        self.app_ref = app_ref
        self.src_files: List[str] = []
        self.running = False
        self.cancel_evt = threading.Event()

        self.title("Direct High-Rate DSD -> DSD64 Transcoder")
        self.geometry("680x440")
        self.minsize(600, 400)
        self.configure(fg_color=BG_APP)
        self.transient(parent)

        root = ctk.CTkFrame(self, fg_color="transparent")
        root.pack(fill="both", expand=True, padx=16, pady=16)
        root.columnconfigure(0, weight=1)

        card = ctk.CTkFrame(root, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        card.grid(row=0, column=0, sticky="nsew", pady=(0, 12))
        card.columnconfigure(1, weight=1)

        ctk.CTkLabel(
            card, text="Direct DSD128 / 256 / 512 / PCM -> DSD64 (.dsf or .wv)",
            font=ctk.CTkFont(family="Segoe UI", size=14, weight="bold"), text_color=TEXT_MAIN,
        ).grid(row=0, column=0, columnspan=3, sticky="w", padx=14, pady=(12, 8))

        self.var_files = tk.StringVar(value="")
        self.var_outdir = tk.StringVar(value="")
        self.var_fmt = tk.StringVar(value="DSF (.dsf)")
        self.var_sdm = tk.StringVar(value="7th-Order CRFB")
        self.var_dither = tk.StringVar(value="TPDF")
        self.var_preset = tk.StringVar(value="Archival (Max)")

        ctk.CTkLabel(card, text="Source Files", width=110, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).grid(row=1, column=0, sticky="w", padx=14, pady=6)
        ctk.CTkEntry(card, textvariable=self.var_files, placeholder_text="Select DSD128/256/512 or PCM files...", height=30, corner_radius=8, fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN).grid(row=1, column=1, sticky="ew", pady=6)
        ctk.CTkButton(card, text="Select...", width=84, height=30, corner_radius=8, fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, command=self._pick_files).grid(row=1, column=2, padx=(8, 14), pady=6)

        ctk.CTkLabel(card, text="Output Folder", width=110, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).grid(row=2, column=0, sticky="w", padx=14, pady=6)
        ctk.CTkEntry(card, textvariable=self.var_outdir, placeholder_text="Choose output folder...", height=30, corner_radius=8, fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN).grid(row=2, column=1, sticky="ew", pady=6)
        ctk.CTkButton(card, text="Browse...", width=84, height=30, corner_radius=8, fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, command=self._pick_outdir).grid(row=2, column=2, padx=(8, 14), pady=6)

        opts = ctk.CTkFrame(card, fg_color="transparent")
        opts.grid(row=3, column=0, columnspan=3, sticky="ew", padx=14, pady=(10, 12))
        ctk.CTkLabel(opts, text="Target:", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).pack(side="left", padx=(0, 6))
        ctk.CTkOptionMenu(opts, values=["DSF (.dsf)", "WV (.wv)"], variable=self.var_fmt, width=110, height=28, corner_radius=6, fg_color=BTN_SEC, button_color=BTN_SEC_HOVER).pack(side="left", padx=(0, 10))
        ctk.CTkOptionMenu(opts, values=[k for k in SDM_ORDER_GUI_MAP if k != "Custom JSON..."], variable=self.var_sdm, width=148, height=28, corner_radius=6, fg_color=BTN_SEC, button_color=BTN_SEC_HOVER).pack(side="left", padx=(0, 10))
        ctk.CTkOptionMenu(opts, values=list(SDM_DITHER_GUI_MAP.keys()), variable=self.var_dither, width=110, height=28, corner_radius=6, fg_color=BTN_SEC, button_color=BTN_SEC_HOVER).pack(side="left", padx=(0, 10))
        ctk.CTkOptionMenu(opts, values=list(DSD_PRESET_GUI_MAP.keys()), variable=self.var_preset, width=130, height=28, corner_radius=6, fg_color=BTN_SEC, button_color=BTN_SEC_HOVER).pack(side="left")

        pcard = ctk.CTkFrame(root, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        pcard.grid(row=1, column=0, sticky="ew")
        pcard.columnconfigure(0, weight=1)

        prow = ctk.CTkFrame(pcard, fg_color="transparent")
        prow.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 6))
        prow.columnconfigure(0, weight=1)
        self.prog = ctk.CTkProgressBar(prow, height=10, corner_radius=5, fg_color=BG_INPUT, progress_color=ACCENT)
        self.prog.set(0)
        self.prog.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        ctk.CTkButton(prow, text="Cancel", width=76, height=32, corner_radius=8, fg_color=BTN_DANGER, hover_color=BTN_DANGER_HOVER, text_color=TEXT_DANGER, command=self._cancel).grid(row=0, column=1, padx=(0, 6))
        self.btn_go = ctk.CTkButton(prow, text="Transcode to DSD64", width=155, height=32, corner_radius=8, fg_color=ACCENT, hover_color=ACCENT_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"), command=self._start)
        self.btn_go.grid(row=0, column=2)

        self.var_stat = tk.StringVar(value="Ready.")
        ctk.CTkLabel(pcard, textvariable=self.var_stat, font=ctk.CTkFont(family="Segoe UI", size=11), text_color=TEXT_MUTED, anchor="w").grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 12))
        self.bind("<Escape>", lambda _e: self.destroy())

    def _pick_files(self):
        paths = filedialog.askopenfilenames(
            title="Select High-Rate DSD or PCM Files",
            filetypes=[("Audio Files", "*.dsf *.dff *.wv *.flac *.wav *.aiff *.aif *.m4a"), ("All Files", "*.*")],
            parent=self,
        )
        if paths:
            self.src_files = list(paths)
            self.var_files.set(f"{len(paths)} file(s): " + ", ".join(os.path.basename(p) for p in paths[:3]))
            if not self.var_outdir.get().strip():
                self.var_outdir.set(os.path.join(os.path.dirname(paths[0]), "DSD64_Transcoded"))

    def _pick_outdir(self):
        d = filedialog.askdirectory(title="Select Output Folder", parent=self)
        if d:
            self.var_outdir.set(d)

    def _cancel(self):
        if self.running:
            self.cancel_evt.set()
        else:
            self.destroy()

    def _start(self):
        if self.running or not self.src_files:
            return
        outdir = self.var_outdir.get().strip()
        if not outdir:
            messagebox.showerror("Missing Output Folder", "Please select an output folder.", parent=self)
            return
        os.makedirs(outdir, exist_ok=True)
        fmt = "wv" if self.var_fmt.get().startswith("WV") else "dsf"
        sdm = SDM_ORDER_GUI_MAP.get(self.var_sdm.get(), "7th")
        dit = SDM_DITHER_GUI_MAP.get(self.var_dither.get(), "tpdf")
        pre = DSD_PRESET_GUI_MAP.get(self.var_preset.get(), "archival")
        workers = self.app_ref._workers()

        self.running = True
        self.cancel_evt.clear()
        self.btn_go.configure(state="disabled")
        files = list(self.src_files)

        def worker():
            ok = 0
            try:
                for i, fp in enumerate(files):
                    if self.cancel_evt.is_set():
                        break
                    stem = os.path.splitext(os.path.basename(fp))[0]
                    out_p = os.path.join(outdir, f"{stem}_dsd64.{fmt}")
                    self.after(0, lambda idx=i, fn=os.path.basename(fp): (self.prog.set(idx / len(files)), self.var_stat.set(f"Transcoding {idx + 1}/{len(files)}: {fn}...")))
                    transcode_high_dsd_to_file(fp, out_p, fmt=fmt, sdm_order=sdm, sdm_dither=dit, dsd_preset=pre, workers=workers)
                    ok += 1
                self.after(0, lambda n=ok: self._done(n, outdir, None))
            except Exception as exc:
                self.after(0, lambda e=exc: self._done(ok, outdir, e))

        threading.Thread(target=worker, daemon=True).start()

    def _done(self, count: int, outdir: str, error: Optional[Exception]):
        if not self.winfo_exists():
            return
        self.running = False
        self.btn_go.configure(state="normal")
        if error:
            self.var_stat.set(f"Error: {error}")
            messagebox.showerror("Transcode Failed", str(error), parent=self)
        else:
            self.prog.set(1.0)
            self.var_stat.set(f"Transcoded {count} file(s) -> {outdir}")
            messagebox.showinfo("Done", f"Transcoded {count} file(s) to DSD64 in:\n{outdir}", parent=self)


class ToolsSettingsDialog(ctk.CTkToplevel):
    def __init__(self, parent, app_ref):
        super().__init__(parent)
        self.app_ref = app_ref
        self.title(f"Tools, Settings & Updates — SACD Studio v{APP_VERSION}")
        self.geometry("790x710")
        self.minsize(700, 640)
        self.configure(fg_color=BG_APP)
        self.transient(parent)
        self.grab_set()
        self.dl_cancel = threading.Event()
        self.downloading = False
        self._release_url = ""
        self._download_url = ""
        self._sha256_url = ""
        self._latest_ver = ""

        root = ctk.CTkFrame(self, fg_color="transparent")
        root.pack(fill="both", expand=True, padx=16, pady=16)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)

        # Header
        hdr = ctk.CTkFrame(root, fg_color="transparent")
        hdr.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        hdr.columnconfigure(0, weight=1)
        ctk.CTkLabel(
            hdr, text=f"SACD Studio v{APP_VERSION} — Portable Toolchain & Preferences",
            font=ctk.CTkFont(family="Segoe UI", size=16, weight="bold"), text_color=TEXT_MAIN,
        ).grid(row=0, column=0, sticky="w")

        # Tool Diagnostics Card
        tools_card = ctk.CTkFrame(root, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        tools_card.grid(row=1, column=0, sticky="nsew", pady=(0, 10))
        tools_card.columnconfigure(0, weight=1)
        tools_card.rowconfigure(1, weight=1)

        t_top = ctk.CTkFrame(tools_card, fg_color="transparent")
        t_top.grid(row=0, column=0, sticky="ew", padx=14, pady=(10, 6))
        t_top.columnconfigure(0, weight=1)
        ctk.CTkLabel(
            t_top, text="External Binaries & Native Libraries",
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"), text_color=TEXT_MAIN,
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkButton(
            t_top, text="Refresh", width=78, height=28, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, command=self._refresh_tools,
        ).grid(row=0, column=1, padx=(0, 6))
        self.btn_dl_ffmpeg = ctk.CTkButton(
            t_top, text="Download FFmpeg (Win)", width=155, height=28, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, command=self._start_ffmpeg_download,
        )
        self.btn_dl_ffmpeg.grid(row=0, column=2)

        tcols = ("tool", "desc", "status", "path")
        self.tools_tree = ttk.Treeview(tools_card, columns=tcols, show="headings", height=6, selectmode="browse", style="Studio.Treeview")
        self.tools_tree.heading("tool", text="Tool")
        self.tools_tree.heading("desc", text="Role")
        self.tools_tree.heading("status", text="Status")
        self.tools_tree.heading("path", text="Resolved Path")
        self.tools_tree.column("tool", width=80, minwidth=70, stretch=False)
        self.tools_tree.column("desc", width=215, minwidth=150)
        self.tools_tree.column("status", width=185, minwidth=120, stretch=False)
        self.tools_tree.column("path", width=230, minwidth=140)
        self.tools_tree.tag_configure("odd", background=BG_TABLE)
        self.tools_tree.tag_configure("even", background=BG_TABLE_ALT)
        self.tools_tree.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 6))

        dl_row = ctk.CTkFrame(tools_card, fg_color="transparent")
        dl_row.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 10))
        dl_row.columnconfigure(0, weight=1)
        self.var_dl_status = tk.StringVar(value="Ready.")
        self.dl_prog = ctk.CTkProgressBar(dl_row, height=8, corner_radius=4, fg_color=BG_INPUT, progress_color=ACCENT)
        self.dl_prog.set(0)
        self.dl_prog.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        ctk.CTkLabel(
            dl_row, textvariable=self.var_dl_status, font=ctk.CTkFont(family="Segoe UI", size=11), text_color=TEXT_MUTED,
        ).grid(row=0, column=1, sticky="e")

        # Portable Settings Card
        cfg_card = ctk.CTkFrame(root, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        cfg_card.grid(row=2, column=0, sticky="ew", pady=(0, 10))
        cfg_card.columnconfigure(1, weight=1)

        ctk.CTkLabel(
            cfg_card, text="Portable Preferences (settings.json)",
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"), text_color=TEXT_MAIN,
        ).grid(row=0, column=0, columnspan=3, sticky="w", padx=14, pady=(10, 6))

        s = load_settings()
        self.var_ui_mode = tk.StringVar(value="Expert" if str(s.get("ui_mode", "basic")).lower() == "expert" else "Basic")
        cur_w = int(s.get("parallel_workers", 0) or 0)
        inv_workers = {v: k for k, v in WORKERS_GUI_MAP.items()}
        self.var_workers = tk.StringVar(value=inv_workers.get(cur_w, "Auto (Multi-Core)"))
        self.var_custom_ffmpeg = tk.StringVar(value=s.get("custom_ffmpeg_dir", ""))
        self.var_def_limiter = tk.StringVar(value=s.get("default_limiter", "-0.1 dBFS Limiter"))
        self.var_def_template = tk.StringVar(value=s.get("default_filename_template", DEFAULT_FILENAME_TEMPLATE))
        self.var_def_rg = tk.BooleanVar(value=bool(s.get("default_replaygain", False)))
        self.var_startup_upd = tk.BooleanVar(value=bool(s.get("check_updates_on_start", False)))
        self.var_audio_mode = tk.StringVar(
            value=AUDIO_MODE_INV_MAP.get(str(s.get("audio_output_mode", "wasapi_shared")), "WASAPI Shared")
        )
        self._saved_audio_dev_id = str(s.get("audio_device_id", "") or "")
        self._audio_dev_map: Dict[str, str] = {}
        self.var_audio_dev = tk.StringVar(value=str(s.get("audio_device_name", "System Default") or "System Default"))

        ctk.CTkLabel(cfg_card, text="Interface Mode", width=155, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).grid(row=1, column=0, sticky="w", padx=14, pady=4)
        mode_w = ctk.CTkFrame(cfg_card, fg_color="transparent")
        mode_w.grid(row=1, column=1, columnspan=2, sticky="ew", padx=(0, 14), pady=4)
        ctk.CTkSegmentedButton(
            mode_w, values=["Basic", "Expert"], variable=self.var_ui_mode, height=28, corner_radius=8,
            fg_color=BG_INPUT, selected_color=ACCENT, selected_hover_color=ACCENT_HOVER,
            unselected_color=BG_INPUT, unselected_hover_color=BTN_SEC,
        ).pack(side="left", padx=(0, 16))
        ctk.CTkLabel(mode_w, text="Parallel Workers:", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).pack(side="left", padx=(0, 6))
        ctk.CTkOptionMenu(
            mode_w, variable=self.var_workers, values=list(WORKERS_GUI_MAP.keys()), width=148, height=28,
            corner_radius=8, fg_color=BG_INPUT, button_color=BTN_SEC, button_hover_color=BTN_SEC_HOVER,
        ).pack(side="left")

        ctk.CTkLabel(cfg_card, text="FFmpeg Folder (optional)", width=155, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).grid(row=2, column=0, sticky="w", padx=14, pady=4)
        ctk.CTkEntry(
            cfg_card, textvariable=self.var_custom_ffmpeg, placeholder_text="Leave empty to use bin/ or system PATH",
            height=30, corner_radius=8, fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN,
        ).grid(row=2, column=1, sticky="ew", pady=4)
        ctk.CTkButton(
            cfg_card, text="Browse", width=72, height=30, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, command=self._browse_ffmpeg_dir,
        ).grid(row=2, column=2, padx=(6, 14), pady=4)

        ctk.CTkLabel(cfg_card, text="Default Clip Guard", width=155, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).grid(row=3, column=0, sticky="w", padx=14, pady=4)
        ctk.CTkOptionMenu(
            cfg_card, variable=self.var_def_limiter, values=list(PCM_LIMITER_MAP.keys()),
            width=185, height=30, corner_radius=8, fg_color=BG_INPUT, button_color=BTN_SEC, button_hover_color=BTN_SEC_HOVER,
        ).grid(row=3, column=1, sticky="w", pady=4)

        ctk.CTkLabel(cfg_card, text="Filename Template", width=155, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).grid(row=4, column=0, sticky="w", padx=14, pady=4)
        ctk.CTkComboBox(
            cfg_card, variable=self.var_def_template, values=FILENAME_TEMPLATE_PRESETS,
            height=30, corner_radius=8, fg_color=BG_INPUT, border_color=BORDER, button_color=BTN_SEC, button_hover_color=BTN_SEC_HOVER,
        ).grid(row=4, column=1, columnspan=2, sticky="ew", padx=(0, 14), pady=4)

        ctk.CTkLabel(cfg_card, text="Audition Output", width=155, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).grid(row=5, column=0, sticky="w", padx=14, pady=4)
        aud_w = ctk.CTkFrame(cfg_card, fg_color="transparent")
        aud_w.grid(row=5, column=1, columnspan=2, sticky="ew", padx=(0, 14), pady=4)
        ctk.CTkOptionMenu(
            aud_w, variable=self.var_audio_mode, values=list(AUDIO_MODE_GUI_MAP.keys()), width=156, height=28,
            corner_radius=8, fg_color=BG_INPUT, button_color=BTN_SEC, button_hover_color=BTN_SEC_HOVER,
            command=self._on_audio_mode_change,
        ).pack(side="left", padx=(0, 8))
        self.opt_audio_dev = ctk.CTkOptionMenu(
            aud_w, variable=self.var_audio_dev, values=["System Default"], height=28,
            corner_radius=8, fg_color=BG_INPUT, button_color=BTN_SEC, button_hover_color=BTN_SEC_HOVER,
        )
        self.opt_audio_dev.pack(side="left", fill="x", expand=True, padx=(0, 6))
        ctk.CTkButton(
            aud_w, text="↻", width=32, height=28, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER,
            command=lambda: self._refresh_audio_devices(preserve=False),
        ).pack(side="left")
        self._refresh_audio_devices(preserve=True)

        chk_row = ctk.CTkFrame(cfg_card, fg_color="transparent")
        chk_row.grid(row=6, column=0, columnspan=3, sticky="ew", padx=14, pady=(4, 10))
        ctk.CTkCheckBox(
            chk_row, text="Tag ReplayGain 2.0 by default", variable=self.var_def_rg,
            font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED, fg_color=ACCENT, hover_color=ACCENT_HOVER,
        ).pack(side="left", padx=(0, 16))
        ctk.CTkCheckBox(
            chk_row, text="Check GitHub for updates on startup", variable=self.var_startup_upd,
            font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED, fg_color=ACCENT, hover_color=ACCENT_HOVER,
        ).pack(side="left")

        # Bottom Updates & Save bar
        btm = ctk.CTkFrame(root, fg_color="transparent")
        btm.grid(row=3, column=0, sticky="ew")
        btm.columnconfigure(1, weight=1)
        self.btn_check_upd = ctk.CTkButton(
            btm, text="Check Updates", width=116, height=32, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, command=self._check_updates,
        )
        self.btn_check_upd.grid(row=0, column=0, padx=(0, 8))
        self.var_upd_status = tk.StringVar(value=f"Installed: v{APP_VERSION}")
        ctk.CTkLabel(
            btm, textvariable=self.var_upd_status, font=ctk.CTkFont(family="Segoe UI", size=11), text_color=TEXT_MUTED, anchor="w",
        ).grid(row=0, column=1, sticky="ew")
        self.btn_install_upd = ctk.CTkButton(
            btm, text="Install Update...", width=124, height=32, corner_radius=8, state="disabled",
            fg_color=OK_GREEN, hover_color="#10b981", text_color="#052e16",
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            command=self._install_update,
        )
        self.btn_install_upd.grid(row=0, column=2, padx=(0, 6))
        self.btn_open_rel = ctk.CTkButton(
            btm, text="Release", width=78, height=32, corner_radius=8, state="disabled",
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, command=lambda: self._release_url and webbrowser.open(self._release_url),
        )
        self.btn_open_rel.grid(row=0, column=3, padx=(0, 6))
        ctk.CTkButton(
            btm, text="Close", width=72, height=32, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, command=self._on_dialog_close,
        ).grid(row=0, column=4, padx=(0, 6))
        ctk.CTkButton(
            btm, text="Save Settings", width=110, height=32, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._save_and_close,
        ).grid(row=0, column=5)

        self.protocol("WM_DELETE_WINDOW", self._on_dialog_close)
        self.bind("<Escape>", lambda _e: self._on_dialog_close())
        self._refresh_tools()

    def _on_dialog_close(self):
        self.dl_cancel.set()
        self.destroy()

    def _refresh_tools(self):
        for iid in self.tools_tree.get_children():
            self.tools_tree.delete(iid)
        for i, item in enumerate(check_tools_status()):
            tag = "even" if i % 2 == 0 else "odd"
            self.tools_tree.insert(
                "", "end",
                values=(item["name"], item["description"], item["status"], item["path"]),
                tags=(tag,),
            )

    def _browse_ffmpeg_dir(self):
        d = filedialog.askdirectory(title="Select folder containing ffmpeg / ffprobe / ffplay")
        if d:
            self.var_custom_ffmpeg.set(d)

    def _on_audio_mode_change(self, _val=None):
        self._refresh_audio_devices(preserve=False)

    def _refresh_audio_devices(self, preserve: bool = True):
        mode = AUDIO_MODE_GUI_MAP.get(self.var_audio_mode.get(), "wasapi_shared")
        devs = list_audio_devices(mode)
        if not devs:
            devs = [{"id": "", "name": "System Default" if mode != "asio" else "(No ASIO drivers found)", "default": True}]
        names: List[str] = []
        self._audio_dev_map = {}
        for d in devs:
            nm = str(d.get("name", "System Default"))
            if nm in self._audio_dev_map:
                nm = f"{nm} [{len(self._audio_dev_map) + 1}]"
            names.append(nm)
            self._audio_dev_map[nm] = str(d.get("id", ""))
        self.opt_audio_dev.configure(values=names)
        chosen = names[0]
        if preserve and self._saved_audio_dev_id:
            for nm, did in self._audio_dev_map.items():
                if did == self._saved_audio_dev_id:
                    chosen = nm
                    break
        elif preserve and self.var_audio_dev.get() in self._audio_dev_map:
            chosen = self.var_audio_dev.get()
        self.var_audio_dev.set(chosen)

    def _start_ffmpeg_download(self):
        if self.downloading:
            return
        self.downloading = True
        self.dl_cancel.clear()
        self.btn_dl_ffmpeg.configure(state="disabled")
        self.dl_prog.set(0)
        self.var_dl_status.set("Starting FFmpeg download...")

        def worker():
            try:
                extracted = download_ffmpeg_windows(
                    progress_cb=lambda cur, tot, msg: self.after(
                        0, lambda c=cur, t=tot, m=msg: self._on_dl_prog(c, t, m)
                    ),
                    cancel_event=self.dl_cancel,
                )
                self.after(0, lambda e=extracted: self._on_dl_done(e))
            except Exception as exc:
                self.after(0, lambda m=str(exc): self._on_dl_err(m))

        threading.Thread(target=worker, daemon=True).start()

    def _on_dl_prog(self, cur, tot, msg):
        if not self.winfo_exists():
            return
        self.dl_prog.set(min(1.0, max(0.0, cur / max(1, tot))))
        self.var_dl_status.set(msg)

    def _on_dl_done(self, extracted):
        if not self.winfo_exists():
            return
        self.downloading = False
        self.btn_dl_ffmpeg.configure(state="normal")
        self.dl_prog.set(1.0)
        self.var_dl_status.set(f"Installed {len(extracted)} binaries in bin/")
        self._refresh_tools()

    def _on_dl_err(self, msg):
        if not self.winfo_exists():
            return
        self.downloading = False
        self.btn_dl_ffmpeg.configure(state="normal")
        self.var_dl_status.set("Download failed.")
        if not self.dl_cancel.is_set():
            messagebox.showerror("FFmpeg Download Failed", msg, parent=self)

    def _check_updates(self):
        self.btn_check_upd.configure(state="disabled")
        self.var_upd_status.set("Checking GitHub Releases...")

        def worker():
            try:
                info = check_for_github_update(APP_VERSION)
                self.after(0, lambda res=info: self._on_upd_done(res))
            except Exception as exc:
                self.after(0, lambda m=str(exc): self._on_upd_err(m))

        threading.Thread(target=worker, daemon=True).start()

    def _on_upd_done(self, info: dict):
        if not self.winfo_exists():
            return
        self.btn_check_upd.configure(state="normal")
        self._release_url = str(info.get("release_url") or "")
        self._download_url = str(info.get("download_url") or "")
        self._sha256_url = str(info.get("sha256_url") or "")
        self._latest_ver = str(info.get("latest_version") or "")
        if info.get("update_available"):
            self.var_upd_status.set(f"Update available: {self._latest_ver} (current v{APP_VERSION})")
            self.btn_open_rel.configure(state="normal")
            if self._download_url:
                self.btn_install_upd.configure(state="normal")
        else:
            self.var_upd_status.set(f"Up to date — {self._latest_ver} (current v{APP_VERSION})")
            if self._release_url:
                self.btn_open_rel.configure(state="normal")

    def _install_update(self):
        if not self._download_url or self.downloading:
            return
        if not messagebox.askyesno(
            "Install Verified Update",
            f"Download {self._latest_ver} and verify its SHA-256 checksum?",
            parent=self,
        ):
            return
        self.downloading = True
        self.dl_cancel.clear()
        self.btn_install_upd.configure(state="disabled")
        self.dl_prog.set(0)
        self.var_upd_status.set("Downloading & verifying SHA-256...")

        base_dir = os.path.dirname(os.path.abspath(sys.executable)) if getattr(sys, "frozen", False) else tempfile.gettempdir()
        dest_exe = os.path.join(base_dir, f"SACD Studio {self._latest_ver}.exe")

        def worker():
            try:
                path = download_and_verify_update(
                    self._download_url,
                    self._sha256_url or None,
                    dest_exe,
                    progress_cb=lambda cur, tot, msg: self.after(0, lambda c=cur, t=tot, m=msg: self._on_dl_prog(c, t, m)),
                    cancel_event=self.dl_cancel,
                )
                self.after(0, lambda p=path: self._on_upd_downloaded(p))
            except Exception as exc:
                self.after(0, lambda m=str(exc): self._on_upd_install_err(m))

        threading.Thread(target=worker, daemon=True).start()

    def _on_upd_downloaded(self, path: str):
        if not self.winfo_exists():
            return
        self.downloading = False
        self.dl_prog.set(1.0)
        self.var_upd_status.set(f"SHA-256 verified: {os.path.basename(path)}")
        if sys.platform == "win32" and getattr(sys, "frozen", False):
            try:
                apply_windows_self_update(path)
                messagebox.showinfo("Updating...", "SHA-256 verified! SACD Studio will now close and relaunch updated.", parent=self)
                self.app_ref._on_close()
                return
            except Exception as exc:
                messagebox.showwarning("Update Downloaded", f"Saved verified executable at:\n{path}\n\nAuto-replace failed: {exc}", parent=self)
        else:
            messagebox.showinfo("Update Verified", f"SHA-256 verified executable saved to:\n{path}", parent=self)
            _open_folder_in_explorer(path)
        self.btn_install_upd.configure(state="normal")

    def _on_upd_install_err(self, msg: str):
        if not self.winfo_exists():
            return
        self.downloading = False
        self.btn_install_upd.configure(state="normal")
        self.var_upd_status.set(f"Update error: {msg}")
        messagebox.showerror("Update Failed", msg, parent=self)

    def _on_upd_err(self, msg: str):
        if not self.winfo_exists():
            return
        self.btn_check_upd.configure(state="normal")
        self.var_upd_status.set(msg)

    def _save_and_close(self):
        s = load_settings()
        new_mode = "expert" if self.var_ui_mode.get().lower().startswith("expert") else "basic"
        new_workers = WORKERS_GUI_MAP.get(self.var_workers.get(), 0)
        audio_mode = AUDIO_MODE_GUI_MAP.get(self.var_audio_mode.get(), "wasapi_shared")
        audio_dev_name = self.var_audio_dev.get().strip() or "System Default"
        audio_dev_id = self._audio_dev_map.get(audio_dev_name, "")
        s.update(
            {
                "ui_mode": new_mode,
                "parallel_workers": new_workers,
                "custom_ffmpeg_dir": self.var_custom_ffmpeg.get().strip(),
                "default_limiter": self.var_def_limiter.get().strip(),
                "default_filename_template": self.var_def_template.get().strip() or DEFAULT_FILENAME_TEMPLATE,
                "default_replaygain": bool(self.var_def_rg.get()),
                "check_updates_on_start": bool(self.var_startup_upd.get()),
                "audio_output_mode": audio_mode,
                "audio_device_id": audio_dev_id,
                "audio_device_name": audio_dev_name,
            }
        )
        save_settings(s)
        self.app_ref.settings = s
        self.app_ref.var_ext_limiter.set(s["default_limiter"])
        self.app_ref.var_ext_template.set(s["default_filename_template"])
        self.app_ref.var_ext_rg.set(s["default_replaygain"])
        self.app_ref.var_audio_mode.set(AUDIO_MODE_INV_MAP.get(audio_mode, "WASAPI Shared"))
        self.app_ref._apply_audio_output_settings()
        self.app_ref._set_ui_mode(new_mode, persist=False)
        self._refresh_tools()
        self.destroy()


class EditIsoMetadataDialog(ctk.CTkToplevel):
    def __init__(self, parent, disc: SacdDiscInfo):
        super().__init__(parent)
        self.disc = disc
        self.result: Optional[SacdDiscInfo] = None
        self.title(f"Edit ISO Metadata In-Place — {os.path.basename(disc.iso_path)}")
        self.geometry("820x660")
        self.minsize(720, 580)
        self.configure(fg_color=BG_APP)
        self.transient(parent)
        self.grab_set()

        # Deep copy editable per-area track metadata dicts
        self.track_buffers: Dict[int, List[dict]] = {}
        for a_idx, area in enumerate(disc.areas):
            self.track_buffers[a_idx] = [
                {
                    "title": t.title,
                    "performer": t.performer,
                    "composer": t.composer,
                    "songwriter": t.songwriter,
                    "arranger": t.arranger,
                    "isrc": t.isrc,
                }
                for t in area.tracks
            ]
        self.cur_area_idx = 0
        self.cur_trk_idx = 0 if (disc.areas and disc.areas[0].tracks) else -1

        root = ctk.CTkFrame(self, fg_color="transparent")
        root.pack(fill="both", expand=True, padx=16, pady=16)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)

        # Disc Info Card
        disc_card = ctk.CTkFrame(root, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        disc_card.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        disc_card.columnconfigure((1, 3), weight=1)

        dhdr = ctk.CTkFrame(disc_card, fg_color="transparent")
        dhdr.grid(row=0, column=0, columnspan=4, sticky="ew", padx=14, pady=(10, 6))
        dhdr.columnconfigure(0, weight=1)
        ctk.CTkLabel(
            dhdr, text="Disc Metadata (SACDMTOC & SACDText)",
            font=ctk.CTkFont(family="Segoe UI", size=14, weight="bold"), text_color=TEXT_MAIN,
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkButton(
            dhdr, text="Lookup Online...", width=124, height=26, corner_radius=6,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, text_color=BADGE_FG,
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            command=self._open_lookup,
        ).grid(row=0, column=1, sticky="e")

        self.var_title = tk.StringVar(value=disc.album_title)
        self.var_artist = tk.StringVar(value=disc.album_artist)
        self.var_catalog = tk.StringVar(value=disc.catalog)
        self.var_year = tk.StringVar(value=str(disc.year or 2026))
        self.var_genre = tk.StringVar(value=disc.genre if disc.genre in GENRE_CHOICES else GENRE_CHOICES[0])
        self.var_publisher = tk.StringVar(value=disc.publisher)
        self.var_copyright = tk.StringVar(value=disc.copyright_str)
        self.var_cover = tk.StringVar(value="")

        def _lbl(r, c, txt):
            ctk.CTkLabel(disc_card, text=txt, width=76, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).grid(row=r, column=c, sticky="w", padx=(14 if c == 0 else 8, 4), pady=4)

        _lbl(1, 0, "Album Title")
        ctk.CTkEntry(disc_card, textvariable=self.var_title, height=30, corner_radius=8, fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN).grid(row=1, column=1, sticky="ew", padx=(0, 8), pady=4)
        _lbl(1, 2, "Artist")
        ctk.CTkEntry(disc_card, textvariable=self.var_artist, height=30, corner_radius=8, fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN).grid(row=1, column=3, sticky="ew", padx=(0, 14), pady=4)

        _lbl(2, 0, "Catalog No.")
        ctk.CTkEntry(disc_card, textvariable=self.var_catalog, height=30, corner_radius=8, fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN).grid(row=2, column=1, sticky="ew", padx=(0, 8), pady=4)
        _lbl(2, 2, "Publisher")
        ctk.CTkEntry(disc_card, textvariable=self.var_publisher, height=30, corner_radius=8, fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN).grid(row=2, column=3, sticky="ew", padx=(0, 14), pady=4)

        _lbl(3, 0, "Year / Genre")
        yg = ctk.CTkFrame(disc_card, fg_color="transparent")
        yg.grid(row=3, column=1, sticky="ew", padx=(0, 8), pady=4)
        yg.columnconfigure(1, weight=1)
        ctk.CTkEntry(yg, textvariable=self.var_year, width=68, height=30, corner_radius=8, fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN).grid(row=0, column=0, padx=(0, 6))
        ctk.CTkOptionMenu(yg, variable=self.var_genre, values=GENRE_CHOICES, height=30, corner_radius=8, fg_color=BG_INPUT, button_color=BTN_SEC, button_hover_color=BTN_SEC_HOVER).grid(row=0, column=1, sticky="ew")

        _lbl(3, 2, "Copyright")
        ctk.CTkEntry(disc_card, textvariable=self.var_copyright, height=30, corner_radius=8, fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN).grid(row=3, column=3, sticky="ew", padx=(0, 14), pady=4)

        _lbl(4, 0, "Cover Art")
        cov_row = ctk.CTkFrame(disc_card, fg_color="transparent")
        cov_row.grid(row=4, column=1, columnspan=3, sticky="ew", padx=(0, 14), pady=(4, 10))
        cov_row.columnconfigure(0, weight=1)
        ctk.CTkEntry(cov_row, textvariable=self.var_cover, placeholder_text="Optional new Cover.jpg/.png saved beside ISO...", height=30, corner_radius=8, fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN).grid(row=0, column=0, sticky="ew", padx=(0, 6))
        ctk.CTkButton(cov_row, text="Browse", width=76, height=30, corner_radius=8, fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, command=self._browse_cover).grid(row=0, column=1)

        # Area & Track Card
        trk_card = ctk.CTkFrame(root, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        trk_card.grid(row=1, column=0, sticky="nsew", pady=(0, 10))
        trk_card.columnconfigure(0, weight=1)
        trk_card.columnconfigure(1, weight=1)
        trk_card.rowconfigure(1, weight=1)

        t_hdr = ctk.CTkFrame(trk_card, fg_color="transparent")
        t_hdr.grid(row=0, column=0, columnspan=2, sticky="ew", padx=14, pady=(10, 6))
        t_hdr.columnconfigure(0, weight=1)
        ctk.CTkLabel(
            t_hdr, text="Track Metadata (SACD_IGL & SACDTTxt)",
            font=ctk.CTkFont(family="Segoe UI", size=14, weight="bold"), text_color=TEXT_MAIN,
        ).grid(row=0, column=0, sticky="w")
        if len(disc.areas) > 1:
            area_labels = [f"{i + 1}: {a.name} ({len(a.tracks)}t)" for i, a in enumerate(disc.areas)]
            self.var_area_sel = tk.StringVar(value=area_labels[0])
            ctk.CTkOptionMenu(
                t_hdr, variable=self.var_area_sel, values=area_labels, width=180, height=28,
                corner_radius=8, fg_color=BG_INPUT, button_color=BTN_SEC, button_hover_color=BTN_SEC_HOVER,
                command=self._on_area_change,
            ).grid(row=0, column=1, sticky="e")

        cols = ("num", "title", "artist", "isrc")
        self.meta_tree = ttk.Treeview(trk_card, columns=cols, show="headings", height=7, selectmode="browse", style="Studio.Treeview")
        self.meta_tree.heading("num", text="#")
        self.meta_tree.heading("title", text="Title")
        self.meta_tree.heading("artist", text="Performer")
        self.meta_tree.heading("isrc", text="ISRC")
        self.meta_tree.column("num", width=34, anchor="center", stretch=False)
        self.meta_tree.column("title", width=165, minwidth=110)
        self.meta_tree.column("artist", width=110, minwidth=80)
        self.meta_tree.column("isrc", width=105, anchor="center", stretch=False)
        self.meta_tree.grid(row=1, column=0, sticky="nsew", padx=(14, 8), pady=(0, 12))
        self.meta_tree.bind("<<TreeviewSelect>>", self._on_track_select)

        edit_pane = ctk.CTkFrame(trk_card, fg_color="transparent")
        edit_pane.grid(row=1, column=1, sticky="nsew", padx=(4, 14), pady=(0, 12))
        edit_pane.columnconfigure(1, weight=1)

        self.var_t_title = tk.StringVar()
        self.var_t_artist = tk.StringVar()
        self.var_t_composer = tk.StringVar()
        self.var_t_songwriter = tk.StringVar()
        self.var_t_arranger = tk.StringVar()
        self.var_t_isrc = tk.StringVar()

        for r, (lbl, v) in enumerate([
            ("Title", self.var_t_title),
            ("Performer", self.var_t_artist),
            ("Composer", self.var_t_composer),
            ("Songwriter", self.var_t_songwriter),
            ("Arranger", self.var_t_arranger),
            ("ISRC", self.var_t_isrc),
        ]):
            ctk.CTkLabel(edit_pane, text=lbl, width=80, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).grid(row=r, column=0, sticky="w", pady=3)
            ctk.CTkEntry(edit_pane, textvariable=v, height=28, corner_radius=8, fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN).grid(row=r, column=1, sticky="ew", pady=3)

        ctk.CTkButton(
            edit_pane, text="Apply Row Edits", width=120, height=28, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, command=self._commit_current_track,
        ).grid(row=6, column=1, sticky="e", pady=(6, 0))

        # Bottom Save / Cancel bar
        btm = ctk.CTkFrame(root, fg_color="transparent")
        btm.grid(row=2, column=0, sticky="ew")
        btm.columnconfigure(0, weight=1)
        ctk.CTkLabel(
            btm,
            text=f"In-place edit ({disc.sector_size}B/sector; preserves audio & updates 2064B EDC automatically).",
            font=ctk.CTkFont(family="Segoe UI", size=11), text_color=TEXT_DIM, anchor="w",
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkButton(
            btm, text="Cancel", width=88, height=32, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, command=self.destroy,
        ).grid(row=0, column=1, padx=(0, 8))
        self.btn_save = ctk.CTkButton(
            btm, text="Save Changes In-Place", width=165, height=32, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._save_inplace,
        )
        self.btn_save.grid(row=0, column=2)

        self._refresh_track_table()
        if self.cur_trk_idx >= 0:
            self.meta_tree.selection_set("0")
            self._load_track_fields(0)

    def _open_lookup(self):
        rows = self.track_buffers.get(self.cur_area_idx, [])
        first_isrc = next((r.get("isrc", "") for r in rows if r.get("isrc")), "")
        OnlineLookupDialog(
            self,
            album=self.var_title.get(),
            artist=self.var_artist.get(),
            catalog=self.var_catalog.get(),
            isrc=first_isrc,
            on_apply=self._apply_online_lookup,
        )

    def _apply_online_lookup(self, details: dict):
        if details.get("title"):
            self.var_title.set(details["title"])
        if details.get("artist"):
            self.var_artist.set(details["artist"])
        if details.get("year"):
            self.var_year.set(str(details["year"]))
        if details.get("catalog"):
            self.var_catalog.set(details["catalog"])
        if details.get("publisher"):
            self.var_publisher.set(details["publisher"])
        if details.get("genre") in GENRE_CHOICES:
            self.var_genre.set(details["genre"])
        if details.get("cover_path"):
            self.var_cover.set(details["cover_path"])
        mb_tracks = details.get("tracks") or []
        for _a_idx, rows in self.track_buffers.items():
            for i, row in enumerate(rows):
                if i < len(mb_tracks):
                    if mb_tracks[i].get("title"):
                        row["title"] = mb_tracks[i]["title"]
                    if mb_tracks[i].get("performer"):
                        row["performer"] = mb_tracks[i]["performer"]
                    if mb_tracks[i].get("isrc"):
                        row["isrc"] = mb_tracks[i]["isrc"]
        self._refresh_track_table()
        if self.cur_trk_idx >= 0:
            self._load_track_fields(self.cur_trk_idx)

    def _browse_cover(self):
        p = filedialog.askopenfilename(title="Select Cover Art", filetypes=[("Images", "*.jpg *.jpeg *.png *.webp *.bmp"), ("All", "*.*")])
        if p:
            self.var_cover.set(p)

    def _commit_current_track(self):
        if self.cur_trk_idx < 0 or self.cur_area_idx not in self.track_buffers:
            return
        rows = self.track_buffers[self.cur_area_idx]
        if self.cur_trk_idx >= len(rows):
            return
        isrc_clean = "".join(c for c in self.var_t_isrc.get().strip().upper() if c.isalnum())[:12]
        rows[self.cur_trk_idx] = {
            "title": self.var_t_title.get().strip(),
            "performer": self.var_t_artist.get().strip(),
            "composer": self.var_t_composer.get().strip(),
            "songwriter": self.var_t_songwriter.get().strip(),
            "arranger": self.var_t_arranger.get().strip(),
            "isrc": isrc_clean,
        }
        iid = str(self.cur_trk_idx)
        if self.meta_tree.exists(iid):
            d = rows[self.cur_trk_idx]
            self.meta_tree.item(iid, values=(self.cur_trk_idx + 1, d["title"], d["performer"], d["isrc"]))

    def _load_track_fields(self, trk_idx: int):
        rows = self.track_buffers.get(self.cur_area_idx, [])
        if trk_idx < 0 or trk_idx >= len(rows):
            return
        self.cur_trk_idx = trk_idx
        d = rows[trk_idx]
        self.var_t_title.set(d["title"])
        self.var_t_artist.set(d["performer"])
        self.var_t_composer.set(d["composer"])
        self.var_t_songwriter.set(d["songwriter"])
        self.var_t_arranger.set(d["arranger"])
        self.var_t_isrc.set(d["isrc"])

    def _refresh_track_table(self):
        for iid in self.meta_tree.get_children():
            self.meta_tree.delete(iid)
        for i, d in enumerate(self.track_buffers.get(self.cur_area_idx, [])):
            self.meta_tree.insert("", "end", iid=str(i), values=(i + 1, d["title"], d["performer"], d["isrc"]))

    def _on_track_select(self, _evt=None):
        sel = self.meta_tree.selection()
        if not sel:
            return
        new_idx = int(sel[0])
        if new_idx != self.cur_trk_idx:
            self._commit_current_track()
            self._load_track_fields(new_idx)

    def _on_area_change(self, choice: str):
        self._commit_current_track()
        try:
            self.cur_area_idx = max(0, int(choice.split(":")[0]) - 1)
        except Exception:
            self.cur_area_idx = 0
        self.cur_trk_idx = -1
        self._refresh_track_table()
        if self.track_buffers.get(self.cur_area_idx):
            self.meta_tree.selection_set("0")
            self._load_track_fields(0)

    def _save_inplace(self):
        self._commit_current_track()
        try:
            year_val = int(self.var_year.get().strip() or "2026")
        except ValueError:
            messagebox.showerror("Invalid Year", "Please enter a valid numeric year.", parent=self)
            return

        if not messagebox.askyesno(
            "Confirm In-Place ISO Edit",
            f"Patch Scarlet Book metadata in-place in:\n{os.path.basename(self.disc.iso_path)}?\n\n"
            "Audio sectors are untouched, and 2,064B sector EDC checksums will be updated automatically.",
            parent=self,
        ):
            return

        self.btn_save.configure(state="disabled")
        kwargs = {
            "iso_path": self.disc.iso_path,
            "album_title": self.var_title.get().strip(),
            "album_artist": self.var_artist.get().strip(),
            "catalog": self.var_catalog.get().strip(),
            "year": year_val,
            "genre": self.var_genre.get().strip(),
            "publisher": self.var_publisher.get().strip(),
            "copyright_str": self.var_copyright.get().strip(),
            "area_track_updates": self.track_buffers,
            "cover_path": self.var_cover.get().strip() or None,
        }

        def worker():
            try:
                updated = patch_sacd_iso_metadata(**kwargs)
                self.after(0, lambda d=updated: self._on_save_ok(d))
            except Exception as exc:
                self.after(0, lambda m=str(exc): self._on_save_err(m))

        threading.Thread(target=worker, daemon=True).start()

    def _on_save_ok(self, updated: SacdDiscInfo):
        if not self.winfo_exists():
            return
        self.result = updated
        self.destroy()

    def _on_save_err(self, msg: str):
        if not self.winfo_exists():
            return
        self.btn_save.configure(state="normal")
        messagebox.showerror("ISO Metadata Patch Error", msg, parent=self)


class SacdBuilderApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self.settings = load_settings()
        self.ui_mode = "expert" if str(self.settings.get("ui_mode", "basic")).strip().lower() == "expert" else "basic"
        self.var_ui_mode = tk.StringVar(value="Expert Mode" if self.ui_mode == "expert" else "Basic Mode")

        self.title(f"SACD Studio v{APP_VERSION} — Mastering & Archival Suite")
        self.geometry("1280x880")
        self.minsize(1100, 760)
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
        self._drag_src_idx: Optional[int] = None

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
        self.var_sdm_order = tk.StringVar(value=self.settings.get("default_sdm_order", "5th-Order CRFB"))
        self.var_sdm_dither = tk.StringVar(value=self.settings.get("default_sdm_dither", "TPDF"))
        self.var_dsd_preset = tk.StringVar(value=self.settings.get("default_dsd_preset", "Balanced (SoXR)"))
        self.custom_sdm_profile: Optional[dict] = None
        self.var_custom_sdm_path = tk.StringVar(value=self.settings.get("custom_sdm_profile", ""))
        if self.var_custom_sdm_path.get() and os.path.isfile(self.var_custom_sdm_path.get()):
            try:
                self.custom_sdm_profile = load_sdm_profile(self.var_custom_sdm_path.get())
            except Exception:
                self.custom_sdm_profile = None
        self.var_auto_downmix = tk.BooleanVar(value=False)
        self.var_dc_block = tk.BooleanVar(value=False)
        self.var_phase_invert = tk.BooleanVar(value=False)
        self.var_ch_map = tk.StringVar(value="Default Layout")
        self.var_gapless = tk.BooleanVar(value=True)
        self.var_crossfade = tk.StringVar(value="0.0")
        self.var_status = tk.StringVar(value="Ready — Drop files/folders/.cue/.sacdproj here, or click + Add Files.")
        self.var_summary = tk.StringVar(value="No areas  •  0 track(s)  •  00:00")

        # Extractor state
        self.ext_disc: Optional[SacdDiscInfo] = None
        self.ext_area_idx: int = 0
        self.extracting = False
        self.ext_cancel = threading.Event()
        self.last_ext_dir = ""
        self.ext_loudness_map: dict = {}
        self.ext_album_rg_info = ""

        self.var_ext_iso = tk.StringVar(value="")
        self.var_ext_outdir = tk.StringVar(value="")
        self.var_ext_cover = tk.StringVar(value="")
        self.var_ext_fmt = tk.StringVar(value="DSF (.dsf)")
        self.var_ext_rate = tk.StringVar(value="88.2 kHz")
        self.var_ext_gain = tk.StringVar(value="+6 dB")
        self.var_ext_lpf = tk.StringVar(value="30 kHz")
        self.var_ext_limiter = tk.StringVar(value=self.settings.get("default_limiter", "-0.1 dBFS Limiter"))
        self.var_ext_template = tk.StringVar(value=self.settings.get("default_filename_template", DEFAULT_FILENAME_TEMPLATE))
        self.var_ext_rg = tk.BooleanVar(value=bool(self.settings.get("default_replaygain", False)))
        self.var_ext_cue = tk.BooleanVar(value=True)
        self.var_ext_embed_cue = tk.BooleanVar(value=False)
        self.var_ext_single_file = tk.BooleanVar(value=False)
        self.var_ext_downmix = tk.StringVar(value="Off (Native Ch)")
        self.var_ext_dc_block = tk.BooleanVar(value=False)
        self.var_ext_phase_invert = tk.BooleanVar(value=False)
        self.var_ext_ch_map = tk.StringVar(value="Default Layout")
        self.var_ext_info = tk.StringVar(value="Drop an SACD .iso file here or click Open SACD ISO...")
        self.var_ext_status = tk.StringVar(value="Ready.")

        # Inspector & Shrink state
        self.insp_disc: Optional[SacdDiscInfo] = None
        self.insp_area_idx: int = 0
        self.insp_report: Optional[SacdVerifyReport] = None
        self.insp_busy = False
        self.insp_cancel = threading.Event()
        self.last_reauth_iso = ""

        self.var_insp_iso = tk.StringVar(value="")
        self.var_insp_summary = tk.StringVar(value="Open an SACD .iso to inspect Scarlet Book layout, bitrate, LSN map, verify integrity, or shrink.")
        self.var_insp_details = tk.StringVar(value="")
        self.var_insp_status = tk.StringVar(value="Ready.")
        self.var_shrink_mode = tk.StringVar(value="DST Compress (~50%)")
        self.var_shrink_dst = tk.BooleanVar(value=True)
        self.var_insp_fingerprints = tk.BooleanVar(value=True)

        # Batch Queue & Watch Folder state
        self.batch_jobs: List[BatchJob] = []
        self.batch_running = False
        self.batch_cancel = threading.Event()
        self.watch_service: Optional[WatchFolderService] = None
        self.var_batch_dst = tk.BooleanVar(value=False)
        self.var_batch_sdm = tk.StringVar(value="5th-Order CRFB")
        self.var_batch_preset = tk.StringVar(value="Balanced (SoXR)")
        self.var_batch_fmt = tk.StringVar(value="DSF (.dsf)")
        self.var_batch_area = tk.StringVar(value="Auto")
        self.var_batch_rate = tk.StringVar(value="88.2 kHz")
        self.var_batch_gain = tk.StringVar(value="+6 dB")
        self.var_batch_lpf = tk.StringVar(value="30 kHz")
        self.var_batch_limiter = tk.StringVar(value="-0.1 dBFS Limiter")
        self.var_batch_rg = tk.BooleanVar(value=False)
        self.var_batch_cue = tk.BooleanVar(value=True)
        self.var_batch_shrink = tk.StringVar(value="DST Compress")
        self.var_watch_dir = tk.StringVar(value=self.settings.get("watch_folder", ""))
        self.var_watch_active = tk.BooleanVar(value=False)
        self.var_batch_status = tk.StringVar(value="Ready — Queue album folders, ISOs, or DSD128+ transcodes.")

        # Quick Audition Player state
        self.audition_player = QuickAuditionPlayer()
        self.var_play_status = tk.StringVar(value="Audition: Idle (select a track and click Play)")
        self.var_play_time = tk.StringVar(value="00:00 / 00:00")
        self.var_play_vol = tk.IntVar(value=85)
        self.var_ab_label = tk.StringVar(value="A/B: Master")
        self.var_audio_mode = tk.StringVar(
            value=AUDIO_MODE_INV_MAP.get(str(self.settings.get("audio_output_mode", "wasapi_shared")), "WASAPI Shared")
        )
        self._audition_seek_dragging = False
        self._apply_audio_output_settings()

        self.current_view = "create"

        self._configure_treeview_style()
        self._build_layout()
        self._apply_ui_mode()
        self._show_view("create")
        self._bind_shortcuts()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(250, self._poll_audition_ui)
        if self.settings.get("check_updates_on_start", False):
            self.after(2500, self._bg_startup_update_check)

        if windnd is not None:
            try:
                windnd.hook_dropfiles(self, func=self._on_drop_files)
            except Exception:
                pass

    def _workers(self) -> int:
        return get_parallel_workers(int(self.settings.get("parallel_workers", 0) or 0))

    def _bind_shortcuts(self):
        def _is_text_focus() -> bool:
            fw = self.focus_get()
            if fw is None:
                return False
            return fw.winfo_class() in ("Entry", "TEntry", "Text", "TCombobox")

        def _on_space(_evt):
            if _is_text_focus():
                return None
            self._audition_play_pause()
            return "break"

        def _on_delete(_evt):
            if _is_text_focus():
                return None
            if self.current_view == "create" and self.tree.selection():
                self._remove_selected()
                return "break"
            if self.current_view == "batch" and self.batch_tree.selection():
                self._batch_remove_selected()
                return "break"
            return None

        def _on_open(_evt):
            if self.current_view == "create" and self.ui_mode == "expert":
                self._open_project()
            elif self.current_view == "inspect":
                self._open_iso_for_inspect()
            elif self.current_view == "extract":
                self._open_iso_for_extract()
            else:
                self._add_files()
            return "break"

        def _on_save(_evt):
            if self.current_view == "create" and self.ui_mode == "expert":
                self._save_project()
            elif self.current_view == "inspect" and self.insp_disc:
                self._export_info_txt()
            elif self.current_view == "batch":
                self._save_batch_queue()
            return "break"

        self.bind("<space>", _on_space)
        self.bind("<Delete>", _on_delete)
        self.bind("<Control-o>", _on_open)
        self.bind("<Control-s>", _on_save)

    def _on_drop_files(self, raw_files):
        paths = []
        for item in raw_files:
            p = item.decode("mbcs", errors="replace") if isinstance(item, bytes) else str(item)
            if os.path.exists(p):
                paths.append(p)
        if not paths:
            return

        # If a single .sacdbatch is dropped, switch to Expert Batch view & load it
        if len(paths) == 1 and os.path.isfile(paths[0]) and paths[0].lower().endswith(".sacdbatch"):
            self._set_ui_mode("expert", persist=True)
            self._show_view("batch")
            self._load_batch_queue_from(paths[0])
            return

        # If currently on Batch Queue tab, enqueue dropped folders/ISOs directly
        if self.current_view == "batch":
            added = 0
            for p in paths:
                if os.path.isdir(p):
                    self._enqueue_author_folder(p)
                    added += 1
                elif os.path.isfile(p) and p.lower().endswith(".iso"):
                    self._enqueue_extract_iso(p)
                    added += 1
            if added:
                self._refresh_batch_tree()
                self.var_batch_status.set(f"Queued {added} item(s) via drag & drop.")
                return

        # If a single .sacdproj is dropped, load project
        if len(paths) == 1 and os.path.isfile(paths[0]) and paths[0].lower().endswith(".sacdproj"):
            self._set_ui_mode("expert", persist=True)
            self._show_view("create")
            self._load_project_from(paths[0])
            return

        # If a single .iso is dropped, route to Inspector if active, else Extractor
        if len(paths) == 1 and os.path.isfile(paths[0]) and paths[0].lower().endswith(".iso"):
            if self.current_view == "inspect":
                self._load_iso_for_inspect(paths[0])
            else:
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
        sidebar = ctk.CTkFrame(self, width=222, fg_color=BG_SIDEBAR, corner_radius=0, border_width=0)
        sidebar.grid(row=0, column=0, sticky="nsew")
        sidebar.grid_propagate(False)
        sidebar.rowconfigure(7, weight=1)

        div = ctk.CTkFrame(sidebar, width=1, fg_color=BORDER, corner_radius=0)
        div.place(relx=1.0, rely=0, relheight=1.0, anchor="ne")

        brand = ctk.CTkFrame(sidebar, fg_color="transparent")
        brand.grid(row=0, column=0, sticky="ew", padx=16, pady=(18, 12))
        ctk.CTkLabel(
            brand, text="SACD Studio", font=ctk.CTkFont(family="Segoe UI", size=20, weight="bold"), text_color=TEXT_MAIN
        ).pack(anchor="w")
        self.lbl_brand_sub = ctk.CTkLabel(
            brand,
            text=f"v{APP_VERSION} • {'Expert Mastering' if self.ui_mode == 'expert' else 'Basic Mode'}",
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            text_color=BADGE_FG,
        )
        self.lbl_brand_sub.pack(anchor="w", pady=(2, 0))

        self.seg_ui_mode = ctk.CTkSegmentedButton(
            sidebar,
            values=["Basic Mode", "Expert Mode"],
            variable=self.var_ui_mode,
            command=self._on_ui_mode_change,
            height=28,
            corner_radius=8,
            fg_color=BG_INPUT,
            selected_color=ACCENT,
            selected_hover_color=ACCENT_HOVER,
            unselected_color=BG_INPUT,
            unselected_hover_color=BTN_SEC,
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
        )
        self.seg_ui_mode.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 14))

        ctk.CTkLabel(
            sidebar, text="WORKSPACE", font=ctk.CTkFont(family="Segoe UI", size=10, weight="bold"), text_color=TEXT_DIM
        ).grid(row=2, column=0, sticky="w", padx=18, pady=(0, 6))

        self.nav_create = ctk.CTkButton(
            sidebar, text="  ⊕   Create SACD ISO", anchor="w", height=38, corner_radius=8,
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            command=lambda: self._show_view("create"),
        )
        self.nav_create.grid(row=3, column=0, sticky="ew", padx=12, pady=3)

        self.nav_extract = ctk.CTkButton(
            sidebar, text="  ⇩   Extract SACD ISO", anchor="w", height=38, corner_radius=8,
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            command=lambda: self._show_view("extract"),
        )
        self.nav_extract.grid(row=4, column=0, sticky="ew", padx=12, pady=3)

        self.nav_inspect = ctk.CTkButton(
            sidebar, text="  ◎   Inspect & Shrink", anchor="w", height=38, corner_radius=8,
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            command=lambda: self._show_view("inspect"),
        )
        self.nav_inspect.grid(row=5, column=0, sticky="ew", padx=12, pady=3)

        self.nav_batch = ctk.CTkButton(
            sidebar, text="  ☰   Batch Queue", anchor="w", height=38, corner_radius=8,
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            command=lambda: self._show_view("batch"),
        )
        self.nav_batch.grid(row=6, column=0, sticky="ew", padx=12, pady=3)

        # Bottom Project, Transcoder & Settings section
        proj_box = ctk.CTkFrame(sidebar, fg_color="transparent")
        proj_box.grid(row=8, column=0, sticky="ew", padx=12, pady=(0, 18))
        self.lbl_proj_hdr = ctk.CTkLabel(
            proj_box, text="PROJECT & TOOLS", font=ctk.CTkFont(family="Segoe UI", size=10, weight="bold"), text_color=TEXT_DIM
        )
        self.lbl_proj_hdr.pack(anchor="w", padx=6, pady=(0, 6))
        self.btn_proj_open = ctk.CTkButton(
            proj_box, text="  Open Project...", anchor="w", height=30, corner_radius=8,
            fg_color="transparent", hover_color=BTN_SEC, text_color=TEXT_MUTED,
            font=ctk.CTkFont(family="Segoe UI", size=12), command=self._open_project,
        )
        self.btn_proj_open.pack(fill="x", pady=2)
        self.btn_proj_save = ctk.CTkButton(
            proj_box, text="  Save Project...", anchor="w", height=30, corner_radius=8,
            fg_color="transparent", hover_color=BTN_SEC, text_color=TEXT_MUTED,
            font=ctk.CTkFont(family="Segoe UI", size=12), command=self._save_project,
        )
        self.btn_proj_save.pack(fill="x", pady=2)
        self.btn_transcode_dsd = ctk.CTkButton(
            proj_box, text="  ⇄   DSD128+ -> DSD64", anchor="w", height=30, corner_radius=8,
            fg_color="transparent", hover_color=BTN_SEC, text_color=TEXT_MUTED,
            font=ctk.CTkFont(family="Segoe UI", size=12), command=self._open_transcoder,
        )
        self.btn_transcode_dsd.pack(fill="x", pady=2)
        ctk.CTkButton(
            proj_box, text="  ⚙  Tools & Settings...", anchor="w", height=32, corner_radius=8,
            fg_color="transparent", hover_color=BTN_SEC, text_color=BADGE_FG,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"), command=self._open_tools_settings,
        ).pack(fill="x", pady=(6, 0))

        # --- Content Container ---
        self._audition_ui_refs: List[dict] = []
        self.content = ctk.CTkFrame(self, fg_color=BG_APP, corner_radius=0)
        self.content.grid(row=0, column=1, sticky="nsew")
        self.content.columnconfigure(0, weight=1)
        self.content.rowconfigure(0, weight=1)

        self.view_create = self._build_create_view(self.content)
        self.view_extract = self._build_extract_view(self.content)
        self.view_inspect = self._build_inspect_view(self.content)
        self.view_batch = self._build_batch_view(self.content)

    def _on_ui_mode_change(self, val: str):
        mode = "expert" if val.lower().startswith("expert") else "basic"
        self._set_ui_mode(mode, persist=True)

    def _set_ui_mode(self, mode: str, persist: bool = True):
        mode_clean = "expert" if str(mode).strip().lower() == "expert" else "basic"
        self.ui_mode = mode_clean
        self.var_ui_mode.set("Expert Mode" if mode_clean == "expert" else "Basic Mode")
        if hasattr(self, "lbl_brand_sub"):
            self.lbl_brand_sub.configure(
                text=f"v{APP_VERSION} • {'Expert Mastering' if mode_clean == 'expert' else 'Basic Mode'}"
            )
        if persist:
            s = load_settings()
            s["ui_mode"] = mode_clean
            save_settings(s)
            self.settings = s
        self._apply_ui_mode()

    def _apply_ui_mode(self):
        is_exp = (self.ui_mode == "expert")
        # Sidebar
        if is_exp:
            self.nav_inspect.grid(row=5, column=0, sticky="ew", padx=12, pady=3)
            self.nav_batch.grid(row=6, column=0, sticky="ew", padx=12, pady=3)
            self.lbl_proj_hdr.pack(anchor="w", padx=6, pady=(0, 6))
            self.btn_proj_open.pack(fill="x", pady=2)
            self.btn_proj_save.pack(fill="x", pady=2)
            self.btn_transcode_dsd.pack(fill="x", pady=2)
        else:
            self.nav_inspect.grid_remove()
            self.nav_batch.grid_remove()
            self.btn_proj_open.pack_forget()
            self.btn_proj_save.pack_forget()
            self.btn_transcode_dsd.pack_forget()
            self.lbl_proj_hdr.pack_forget()
            if self.current_view in ("inspect", "batch"):
                self._show_view("create")

        # Audition bar A/B & audio output mode controls
        for ref in getattr(self, "_audition_ui_refs", []):
            for key in ("ab_btn", "mode_opt"):
                w = ref.get(key)
                if w is not None:
                    if is_exp:
                        w.grid()
                    else:
                        w.grid_remove()

        # View 1: Create SACD ISO
        if hasattr(self, "btn_add_iso"):
            for b in (self.btn_add_iso, self.btn_lookup_online, self.btn_create_spec):
                b.pack_forget()
            if is_exp:
                self.btn_add_iso.pack(side="left", padx=(0, 6), after=self.btn_add_folder)
                self.btn_lookup_online.pack(side="left", padx=(0, 6), after=self.btn_add_iso)
                self.btn_create_spec.pack(side="left", padx=(0, 8), after=self.btn_lookup_online)

        if hasattr(self, "meta_pub_cat_row"):
            if is_exp:
                self.meta_pub_cat_row.grid()
                self.create_cp_row.grid()
                self.sw_gapless.pack(side="left", padx=(0, 14))
                self.xfade_wrap.pack(side="left")
                self.create_dsp_row1.grid()
                self.create_dsp_row2.grid()
            else:
                self.meta_pub_cat_row.grid_remove()
                self.create_cp_row.grid_remove()
                self.sw_gapless.pack_forget()
                self.xfade_wrap.pack_forget()
                self.create_dsp_row1.grid_remove()
                self.create_dsp_row2.grid_remove()

        # View 2: Extract SACD ISO
        if hasattr(self, "btn_ext_scan"):
            if is_exp:
                self.btn_ext_scan.pack(side="left", padx=(0, 6), before=self.btn_ext_sel_all)
                self.btn_ext_spectrum.pack(side="left", padx=(0, 6), after=self.btn_ext_scan)
                self.ext_tpl_row.grid()
                self.seg_ext_fmt.pack_forget()
                self.opt_ext_fmt_expert.pack(side="left")
                self.sw_ext_embed_cue.pack(side="left", padx=(0, 10))
                self.sw_ext_single.pack(side="left")
                self.ext_limiter_wrap.pack(side="left")
                self.ext_dsp_row.grid()
                self.opt_pcm_rate.configure(values=["44.1 kHz", "88.2 kHz", "96 kHz", "176.4 kHz", "352.8 kHz (DXD)"])
            else:
                self.btn_ext_scan.pack_forget()
                self.btn_ext_spectrum.pack_forget()
                self.ext_tpl_row.grid_remove()
                self.opt_ext_fmt_expert.pack_forget()
                self.seg_ext_fmt.pack(side="left")
                if self.var_ext_fmt.get() not in BASIC_EXT_FMTS:
                    self.var_ext_fmt.set("FLAC (24-bit)")
                self.sw_ext_embed_cue.pack_forget()
                self.sw_ext_single.pack_forget()
                self.ext_limiter_wrap.pack_forget()
                self.ext_dsp_row.grid_remove()
                self.opt_pcm_rate.configure(values=["44.1 kHz", "88.2 kHz", "96 kHz", "176.4 kHz"])
                if self.var_ext_rate.get() == "352.8 kHz (DXD)":
                    self.var_ext_rate.set("88.2 kHz")
            self._on_ext_fmt_change(self.var_ext_fmt.get())

    def _open_transcoder(self):
        TranscodeDsdDialog(self, self)

    def _on_close(self):
        try:
            self.build_cancel.set()
            self.ext_cancel.set()
            self.insp_cancel.set()
            self.batch_cancel.set()
            if self.watch_service is not None:
                self.watch_service.stop()
            self.audition_player.cleanup()
        except Exception:
            pass
        self.destroy()

    def _open_tools_settings(self):
        ToolsSettingsDialog(self, self)

    def _bg_startup_update_check(self):
        def worker():
            try:
                info = check_for_github_update(APP_VERSION)
                if info.get("update_available") and self.winfo_exists():
                    self.after(
                        0,
                        lambda ver=info.get("latest_version"), url=info.get("release_url"): self._notify_update_available(ver, url),
                    )
            except Exception:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _notify_update_available(self, ver, url):
        if not self.winfo_exists():
            return
        msg = f"Update {ver} is available (installed v{APP_VERSION})."
        self.var_status.set(msg)
        if url and messagebox.askyesno("SACD Studio Update Available", f"{msg}\n\nOpen GitHub Releases page now?"):
            webbrowser.open(url)

    def _build_audition_bar(self, parent) -> ctk.CTkFrame:
        bar = ctk.CTkFrame(parent, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=10)
        bar.columnconfigure(4, weight=1)

        btn_prev = ctk.CTkButton(
            bar, text="⏮", width=30, height=28, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=11),
            command=self._audition_prev_track,
        )
        btn_prev.grid(row=0, column=0, padx=(10, 3), pady=6)

        btn_play = ctk.CTkButton(
            bar, text="▶", width=36, height=28, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._audition_play_pause,
        )
        btn_play.grid(row=0, column=1, padx=(0, 3), pady=6)

        btn_stop = ctk.CTkButton(
            bar, text="■", width=30, height=28, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=11),
            command=self._audition_stop,
        )
        btn_stop.grid(row=0, column=2, padx=(0, 3), pady=6)

        btn_next = ctk.CTkButton(
            bar, text="⏭", width=30, height=28, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=11),
            command=self._audition_next_track,
        )
        btn_next.grid(row=0, column=3, padx=(0, 8), pady=6)

        slider = ctk.CTkSlider(
            bar, from_=0.0, to=1.0, height=14, progress_color=ACCENT, fg_color=BG_INPUT,
            button_color=TEXT_MAIN, button_hover_color=BADGE_FG,
        )
        slider.set(0.0)
        slider.grid(row=0, column=4, sticky="ew", padx=(0, 8), pady=6)
        slider.bind("<ButtonPress-1>", lambda _e: self._on_audition_drag_start())
        slider.bind("<ButtonRelease-1>", lambda _e, s=slider: self._on_audition_seek(s))

        ctk.CTkLabel(
            bar, textvariable=self.var_play_time, width=88, anchor="e",
            font=ctk.CTkFont(family="Consolas", size=11), text_color=TEXT_MUTED,
        ).grid(row=0, column=5, padx=(0, 8), pady=6)

        btn_ab = ctk.CTkButton(
            bar, textvariable=self.var_ab_label, width=92, height=26, corner_radius=6,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, text_color=BADGE_FG,
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            command=self._audition_toggle_ab,
        )
        btn_ab.grid(row=0, column=6, padx=(0, 8), pady=6)

        vol_slider = ctk.CTkSlider(
            bar, from_=0, to=100, width=78, height=14, progress_color=OK_GREEN, fg_color=BG_INPUT,
            button_color=TEXT_MAIN, button_hover_color=OK_GREEN,
            command=self._on_audition_volume,
        )
        vol_slider.set(self.var_play_vol.get())
        vol_slider.grid(row=0, column=7, padx=(0, 8), pady=6)

        mode_opt = ctk.CTkOptionMenu(
            bar, variable=self.var_audio_mode, values=list(AUDIO_MODE_GUI_MAP.keys()),
            width=136, height=26, corner_radius=6, fg_color=BG_INPUT, button_color=BTN_SEC, button_hover_color=BTN_SEC_HOVER,
            font=ctk.CTkFont(family="Segoe UI", size=11),
            command=self._on_audition_mode_change,
        )
        mode_opt.grid(row=0, column=8, padx=(0, 8), pady=6)

        ctk.CTkLabel(
            bar, textvariable=self.var_play_status, width=210, anchor="e",
            font=ctk.CTkFont(family="Segoe UI", size=11), text_color=TEXT_DIM,
        ).grid(row=0, column=9, padx=(0, 10), pady=6)

        self._audition_ui_refs.append({
            "play_btn": btn_play,
            "slider": slider,
            "ab_btn": btn_ab,
            "vol_slider": vol_slider,
            "mode_opt": mode_opt,
        })
        return bar

    def _apply_audio_output_settings(self):
        s = self.settings or {}
        mode = AUDIO_MODE_GUI_MAP.get(self.var_audio_mode.get(), s.get("audio_output_mode", "wasapi_shared"))
        dev_id = str(s.get("audio_device_id", "") or "")
        excl_rate = int(s.get("audio_exclusive_rate", 88200) or 88200)
        self.audition_player.configure_output(mode=mode, device_id=dev_id, exclusive_rate=excl_rate)

    def _on_audition_mode_change(self, val: str):
        mode = AUDIO_MODE_GUI_MAP.get(val, "wasapi_shared")
        self.settings["audio_output_mode"] = mode
        devs = list_audio_devices(mode)
        valid_ids = {str(d.get("id", "")) for d in devs}
        if str(self.settings.get("audio_device_id", "") or "") not in valid_ids:
            if devs:
                self.settings["audio_device_id"] = str(devs[0].get("id", ""))
                self.settings["audio_device_name"] = str(devs[0].get("name", "System Default"))
            else:
                self.settings["audio_device_id"] = ""
                self.settings["audio_device_name"] = "System Default"
        save_settings(self.settings)
        self._apply_audio_output_settings()

    def _on_audition_drag_start(self):
        self._audition_seek_dragging = True

    def _on_audition_seek(self, slider: ctk.CTkSlider):
        self._audition_seek_dragging = False
        _pos, dur, _state, _lbl = self.audition_player.get_status()
        if dur > 0:
            self.audition_player.seek(float(slider.get()) * dur)

    def _on_audition_volume(self, val: float):
        if self.audition_player.is_dop_active:
            return
        v = self.audition_player.set_volume(int(round(val)))
        self.var_play_vol.set(v)
        for ref in self._audition_ui_refs:
            vs = ref.get("vol_slider")
            if vs is not None and abs(vs.get() - v) > 1.0:
                vs.set(v)

    def _audition_toggle_ab(self):
        new_mode = self.audition_player.toggle_ab_mode()
        self.var_ab_label.set("A/B: Master" if new_mode == "mastered" else "A/B: Raw")

    def _play_selected_create_track(self):
        entries = self._active_entries()
        if not entries:
            messagebox.showinfo("No Tracks", "Add a track in Create view first.")
            return
        sel = self.tree.selection()
        idx = int(sel[0]) if sel and str(sel[0]).isdigit() else 0
        idx = max(0, min(idx, len(entries) - 1))
        entry = entries[idx]
        trk = entry.track
        lbl = f"{idx + 1:02d} - {trk.title}"
        downmix = "bs775" if self.var_auto_downmix.get() else "off"
        dc_blk = bool(self.var_dc_block.get())
        ph_inv = bool(self.var_phase_invert.get())
        ch_map = CH_MAP_GUI_MAP.get(self.var_ch_map.get(), "default")
        err_cb = lambda m: self.after(0, lambda msg=m: messagebox.showerror("Audition Playback Error", msg))
        if getattr(trk, "iso_source_path", ""):
            try:
                disc = inspect_sacd_iso(trk.iso_source_path)
                area = disc.areas[trk.iso_area_index]
                iso_trk = area.tracks[trk.iso_track_index]
            except Exception as exc:
                messagebox.showerror("Audition Playback Error", str(exc))
                return
            self.audition_player.play_iso_track_ab(
                disc,
                area,
                iso_trk,
                label=lbl,
                on_error=err_cb,
                pcm_gain_db=6.0,
                pcm_lpf_hz=30000,
                limiter_mode="limiter",
                downmix_mode=downmix,
                dc_block=dc_blk,
                phase_invert=ph_inv,
                channel_map=ch_map,
            )
        else:
            self.audition_player.play_file_ab(
                entry.path,
                label=lbl,
                on_error=err_cb,
                pcm_gain_db=6.0,
                pcm_lpf_hz=30000,
                limiter_mode="limiter",
                downmix_mode=downmix,
                dc_block=dc_blk,
                phase_invert=ph_inv,
                channel_map=ch_map,
                start_sec=float(getattr(trk, "start_sec", 0.0) or 0.0),
                end_sec=getattr(trk, "end_sec", None),
            )

    def _audition_step_track(self, delta: int):
        if self.current_view == "inspect":
            tree = self.insp_tree
        elif self.current_view == "create":
            tree = self.tree
        else:
            tree = self.ext_tree
        children = list(tree.get_children())
        if not children:
            return
        sel = tree.selection()
        cur = int(sel[0]) if sel and str(sel[0]).isdigit() else 0
        nxt = max(0, min(len(children) - 1, cur + delta))
        tree.selection_set(str(nxt))
        tree.see(str(nxt))
        if self.current_view == "inspect":
            self._play_selected_insp_track()
        elif self.current_view == "create":
            self._play_selected_create_track()
        else:
            self._play_selected_ext_track()

    def _audition_prev_track(self):
        self._audition_step_track(-1)

    def _audition_next_track(self):
        self._audition_step_track(1)

    def _audition_play_pause(self):
        _pos, _dur, state, _lbl = self.audition_player.get_status()
        if state == "loading":
            self.audition_player.stop()
            self.var_play_status.set("Audition: Cancelled")
            return
        if state in ("playing", "paused"):
            self.audition_player.pause_or_resume()
            return
        if self.current_view == "inspect":
            self._play_selected_insp_track()
        elif self.current_view == "create":
            self._play_selected_create_track()
        else:
            self._play_selected_ext_track()

    def _audition_stop(self):
        self.audition_player.stop()
        self.var_play_status.set("Audition: Stopped")

    def _poll_audition_ui(self):
        if not self.winfo_exists():
            return
        try:
            pos, dur, state, lbl = self.audition_player.get_status()
            is_dop = self.audition_player.is_dop_active
            if state == "loading":
                self.var_play_status.set(f"Rendering audition: {lbl}...")
                self.var_play_time.set("--:-- / --:--")
            elif state in ("playing", "paused"):
                if is_dop:
                    tag = "Playing (DoP Bit-Exact)" if state == "playing" else "Paused (DoP Bit-Exact)"
                else:
                    tag = "Playing" if state == "playing" else "Paused"
                self.var_play_status.set(f"{tag}: {lbl}")
                self.var_play_time.set(f"{_fmt_duration(pos)} / {_fmt_duration(dur)}")
                if not self._audition_seek_dragging and dur > 0:
                    frac = max(0.0, min(1.0, pos / dur))
                    for ref in self._audition_ui_refs:
                        ref["slider"].set(frac)
            else:
                if dur > 0 and self.var_play_status.get().startswith(("Playing", "Paused", "Rendering")):
                    self.var_play_status.set("Audition: Idle")
                    self.var_play_time.set(f"00:00 / {_fmt_duration(dur)}")
                    for ref in self._audition_ui_refs:
                        ref["slider"].set(0.0)
            btn_txt = "❚❚" if state == "playing" else "▶"
            for ref in self._audition_ui_refs:
                ref["play_btn"].configure(text=btn_txt)
                vs = ref.get("vol_slider")
                if vs is not None and ref.get("_dop_locked") != is_dop:
                    ref["_dop_locked"] = is_dop
                    if is_dop:
                        vs.set(100)
                        vs.configure(state="disabled")
                    else:
                        vs.configure(state="normal")
                        vs.set(self.var_play_vol.get())
        except Exception:
            pass
        self.after(250, self._poll_audition_ui)

    def _show_view(self, name: str):
        self.current_view = name
        views = {
            "create": (self.view_create, self.nav_create),
            "extract": (self.view_extract, self.nav_extract),
            "inspect": (self.view_inspect, self.nav_inspect),
            "batch": (self.view_batch, self.nav_batch),
        }
        for key, (view, btn) in views.items():
            if key == name:
                view.grid(row=0, column=0, sticky="nsew")
                btn.configure(fg_color=ACCENT_SOFT, hover_color=ACCENT_SOFT, text_color=BADGE_FG)
            else:
                view.grid_forget()
                btn.configure(fg_color="transparent", hover_color=BTN_SEC, text_color=TEXT_MUTED)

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
            actions, text="+ Add Files", width=90, height=32, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._add_files,
        ).pack(side="left", padx=(0, 6))
        self.btn_add_folder = ctk.CTkButton(
            actions, text="+ Folder", width=76, height=32, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12),
            command=self._add_folder,
        )
        self.btn_add_folder.pack(side="left", padx=(0, 6))
        self.btn_add_iso = ctk.CTkButton(
            actions, text="+ From ISO", width=84, height=32, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12),
            command=self._add_from_iso,
        )
        self.btn_lookup_online = ctk.CTkButton(
            actions, text="Lookup Online", width=98, height=32, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, text_color=BADGE_FG,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._open_create_lookup,
        )
        self.btn_create_spec = ctk.CTkButton(
            actions, text="Spectrum / DR", width=100, height=32, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12),
            command=self._open_create_spectrum,
        )
        ctk.CTkButton(
            actions, text="↑", width=30, height=32, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, command=lambda: self._move_selected(-1),
        ).pack(side="left", padx=(4, 4))
        ctk.CTkButton(
            actions, text="↓", width=30, height=32, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, command=lambda: self._move_selected(1),
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            actions, text="Edit", width=52, height=32, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12),
            command=self._edit_selected,
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            actions, text="Remove", width=66, height=32, corner_radius=8,
            fg_color=BTN_DANGER, hover_color=BTN_DANGER_HOVER, text_color=TEXT_DANGER,
            font=ctk.CTkFont(family="Segoe UI", size=12), command=self._remove_selected,
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            actions, text="Clear", width=52, height=32, corner_radius=8,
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
        self.tree.bind("<ButtonPress-1>", self._on_tree_drag_start)
        self.tree.bind("<B1-Motion>", self._on_tree_drag_motion)
        self.tree.bind("<ButtonRelease-1>", self._on_tree_drag_end)

        # Bottom Two-Column Cards
        bottom_grid = ctk.CTkFrame(page, fg_color="transparent")
        bottom_grid.grid(row=2, column=0, sticky="ew", padx=20, pady=(0, 18))
        bottom_grid.columnconfigure(0, weight=1)
        bottom_grid.columnconfigure(1, weight=1)

        # Left Card: Album Metadata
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

        self.meta_pub_cat_row = ctk.CTkFrame(fields_col, fg_color="transparent")
        self.meta_pub_cat_row.grid(row=3, column=0, columnspan=2, sticky="ew", pady=3)
        self.meta_pub_cat_row.columnconfigure(1, weight=1)
        self.meta_pub_cat_row.columnconfigure(3, weight=1)
        ctk.CTkLabel(self.meta_pub_cat_row, text="Publisher", width=78, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).grid(row=0, column=0, sticky="w")
        ctk.CTkEntry(
            self.meta_pub_cat_row, textvariable=self.var_publisher, placeholder_text="Label", height=30, corner_radius=8,
            fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN,
        ).grid(row=0, column=1, sticky="ew", padx=(0, 8))
        ctk.CTkLabel(self.meta_pub_cat_row, text="Catalog", anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).grid(row=0, column=2, sticky="w", padx=(0, 6))
        ctk.CTkEntry(
            self.meta_pub_cat_row, textvariable=self.var_catalog, width=96, height=30, corner_radius=8,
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

        self.create_cp_row = ctk.CTkFrame(out_card, fg_color="transparent")
        self.create_cp_row.grid(row=2, column=0, sticky="ew", padx=16, pady=3)
        self.create_cp_row.columnconfigure(1, weight=1)
        ctk.CTkLabel(self.create_cp_row, text="Copyright", width=74, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).grid(row=0, column=0, sticky="w")
        ctk.CTkEntry(
            self.create_cp_row, textvariable=self.var_copyright, placeholder_text="Optional copyright notice",
            height=30, corner_radius=8, fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN,
        ).grid(row=0, column=1, sticky="ew")

        opts_top = ctk.CTkFrame(out_card, fg_color="transparent")
        opts_top.grid(row=3, column=0, sticky="ew", padx=16, pady=(5, 3))
        ctk.CTkSwitch(
            opts_top, text="DST Lossless", variable=self.var_use_dst,
            progress_color=ACCENT, button_color=TEXT_MAIN,
            font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED,
        ).pack(side="left", padx=(0, 14))
        self.sw_gapless = ctk.CTkSwitch(
            opts_top, text="Gapless", variable=self.var_gapless,
            progress_color=ACCENT, button_color=TEXT_MAIN,
            font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED,
        )
        self.xfade_wrap = ctk.CTkFrame(opts_top, fg_color="transparent")
        ctk.CTkLabel(
            self.xfade_wrap, text="Xfade(s):", font=ctk.CTkFont(family="Segoe UI", size=11), text_color=TEXT_MUTED,
        ).pack(side="left", padx=(0, 4))
        ctk.CTkEntry(
            self.xfade_wrap, textvariable=self.var_crossfade, width=48, height=26, corner_radius=6,
            fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN,
        ).pack(side="left")

        self.create_dsp_row1 = ctk.CTkFrame(out_card, fg_color="transparent")
        self.create_dsp_row1.grid(row=4, column=0, sticky="ew", padx=16, pady=(2, 3))
        ctk.CTkOptionMenu(
            self.create_dsp_row1, values=list(SDM_ORDER_GUI_MAP.keys()), variable=self.var_sdm_order,
            command=self._on_sdm_order_change,
            width=144, height=26, corner_radius=6, fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        ).pack(side="left", padx=(0, 6))
        ctk.CTkOptionMenu(
            self.create_dsp_row1, values=list(SDM_DITHER_GUI_MAP.keys()), variable=self.var_sdm_dither,
            width=102, height=26, corner_radius=6, fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        ).pack(side="left", padx=(0, 6))
        ctk.CTkOptionMenu(
            self.create_dsp_row1, values=list(DSD_PRESET_GUI_MAP.keys()), variable=self.var_dsd_preset,
            width=128, height=26, corner_radius=6, fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        ).pack(side="left", padx=(0, 6))

        self.create_dsp_row2 = ctk.CTkFrame(out_card, fg_color="transparent")
        self.create_dsp_row2.grid(row=5, column=0, sticky="ew", padx=16, pady=(1, 6))
        ctk.CTkCheckBox(
            self.create_dsp_row2, text="Auto BS.775 2.0", variable=self.var_auto_downmix, width=116,
            font=ctk.CTkFont(family="Segoe UI", size=11), text_color=TEXT_MUTED, fg_color=ACCENT, hover_color=ACCENT_HOVER,
        ).pack(side="left", padx=(0, 8))
        ctk.CTkCheckBox(
            self.create_dsp_row2, text="DC Block", variable=self.var_dc_block, width=82,
            font=ctk.CTkFont(family="Segoe UI", size=11), text_color=TEXT_MUTED, fg_color=ACCENT, hover_color=ACCENT_HOVER,
        ).pack(side="left", padx=(0, 8))
        ctk.CTkCheckBox(
            self.create_dsp_row2, text="Invert Ø", variable=self.var_phase_invert, width=78,
            font=ctk.CTkFont(family="Segoe UI", size=11), text_color=TEXT_MUTED, fg_color=ACCENT, hover_color=ACCENT_HOVER,
        ).pack(side="left", padx=(0, 8))
        ctk.CTkOptionMenu(
            self.create_dsp_row2, values=list(CH_MAP_GUI_MAP.keys()), variable=self.var_ch_map,
            width=136, height=24, corner_radius=6, fg_color=BTN_SEC, button_color=BTN_SEC_HOVER,
        ).pack(side="left")

        build_row = ctk.CTkFrame(out_card, fg_color="transparent")
        build_row.grid(row=6, column=0, sticky="ew", padx=16, pady=(2, 4))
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
        ).grid(row=7, column=0, sticky="ew", padx=16, pady=(0, 10))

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
            sel_btns, text="▶ Play Track", width=92, height=30, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12),
            command=self._play_selected_ext_track,
        ).pack(side="left", padx=(0, 6))
        self.btn_ext_scan = ctk.CTkButton(
            sel_btns, text="Scan LUFS / DR", width=116, height=30, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12),
            command=self._start_ext_loudness_scan,
        )
        self.btn_ext_spectrum = ctk.CTkButton(
            sel_btns, text="Spectrum / DR", width=104, height=30, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, text_color=BADGE_FG,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._open_ext_spectrum,
        )
        self.btn_ext_sel_all = ctk.CTkButton(
            sel_btns, text="Select All", width=78, height=30, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12),
            command=lambda: self.ext_tree.selection_set(self.ext_tree.get_children()),
        )
        self.btn_ext_sel_all.pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            sel_btns, text="Deselect", width=72, height=30, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, text_color=TEXT_MUTED,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            command=lambda: self.ext_tree.selection_remove(self.ext_tree.selection()),
        ).pack(side="left")

        ext_wrap = ctk.CTkFrame(tr_card, fg_color=BG_TABLE, corner_radius=8, border_width=1, border_color=BORDER)
        ext_wrap.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 8))
        ext_wrap.columnconfigure(0, weight=1)
        ext_wrap.rowconfigure(0, weight=1)

        ecols = ("num", "title", "artist", "duration", "codec", "lsn", "loudness")
        self.ext_tree = ttk.Treeview(ext_wrap, columns=ecols, show="headings", selectmode="extended", style="Studio.Treeview")
        for cid, heading, w, anc, st in [
            ("num", "#", 40, "center", False),
            ("title", "Track Title", 240, "w", True),
            ("artist", "Performer", 160, "w", True),
            ("duration", "Length", 68, "center", False),
            ("codec", "Stream", 92, "center", False),
            ("lsn", "Sectors", 76, "center", False),
            ("loudness", "LUFS / Peak / DR", 170, "center", False),
        ]:
            self.ext_tree.heading(cid, text=heading)
            self.ext_tree.column(cid, width=w, anchor=anc, stretch=st)
        self.ext_tree.tag_configure("odd", background=BG_TABLE)
        self.ext_tree.tag_configure("even", background=BG_TABLE_ALT)

        evsb = ttk.Scrollbar(ext_wrap, orient="vertical", command=self.ext_tree.yview, style="Studio.Vertical.TScrollbar")
        self.ext_tree.configure(yscrollcommand=evsb.set)
        self.ext_tree.grid(row=0, column=0, sticky="nsew", padx=(2, 0), pady=2)
        evsb.grid(row=0, column=1, sticky="ns", pady=2, padx=(0, 2))

        self._build_audition_bar(tr_card).grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 12))

        # Bottom Extraction Controls Card
        out_card = ctk.CTkFrame(page, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        out_card.grid(row=3, column=0, sticky="ew", padx=20, pady=(0, 18))
        out_card.columnconfigure(0, weight=1)

        row1 = ctk.CTkFrame(out_card, fg_color="transparent")
        row1.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 6))
        row1.columnconfigure(1, weight=1)

        ctk.CTkLabel(row1, text="Output Folder", width=96, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).grid(row=0, column=0, sticky="w")
        ctk.CTkEntry(
            row1, textvariable=self.var_ext_outdir, placeholder_text="Choose destination folder...",
            height=30, corner_radius=8, fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN,
        ).grid(row=0, column=1, sticky="ew", padx=(0, 8))
        ctk.CTkButton(
            row1, text="Browse", width=80, height=30, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12),
            command=self._browse_ext_outdir,
        ).grid(row=0, column=2)

        self.ext_tpl_row = ctk.CTkFrame(out_card, fg_color="transparent")
        self.ext_tpl_row.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 6))
        self.ext_tpl_row.columnconfigure(1, weight=1)
        ctk.CTkLabel(self.ext_tpl_row, text="Name Template", width=96, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).grid(row=0, column=0, sticky="w")
        self.cbo_ext_tpl = ctk.CTkComboBox(
            self.ext_tpl_row, values=FILENAME_TEMPLATE_PRESETS, variable=self.var_ext_template,
            height=28, corner_radius=8, fg_color=BG_INPUT, border_color=BORDER,
            button_color=BTN_SEC, button_hover_color=ACCENT,
        )
        self.cbo_ext_tpl.grid(row=0, column=1, sticky="ew", padx=(0, 14))
        self.sw_ext_rg = ctk.CTkSwitch(
            self.ext_tpl_row, text="ReplayGain + DR14", variable=self.var_ext_rg,
            progress_color=ACCENT, button_color=TEXT_MAIN,
            font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED,
        )
        self.sw_ext_rg.configure(state="disabled")
        self.sw_ext_rg.grid(row=0, column=2, sticky="e")

        row2 = ctk.CTkFrame(out_card, fg_color="transparent")
        row2.grid(row=2, column=0, sticky="ew", padx=16, pady=(0, 6))
        ctk.CTkLabel(row2, text="Output Format", width=96, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).pack(side="left")

        self.ext_fmt_slot = ctk.CTkFrame(row2, fg_color="transparent")
        self.ext_fmt_slot.pack(side="left", padx=(0, 12))
        self.seg_ext_fmt = ctk.CTkSegmentedButton(
            self.ext_fmt_slot, values=BASIC_EXT_FMTS,
            variable=self.var_ext_fmt, command=self._on_ext_fmt_change,
            height=28, corner_radius=8, fg_color=BG_INPUT,
            selected_color=ACCENT, selected_hover_color=ACCENT_HOVER,
            unselected_color=BG_INPUT, unselected_hover_color=BTN_SEC,
            font=ctk.CTkFont(family="Segoe UI", size=11),
        )
        self.opt_ext_fmt_expert = ctk.CTkOptionMenu(
            self.ext_fmt_slot, values=EXPERT_EXT_FMTS,
            variable=self.var_ext_fmt, command=self._on_ext_fmt_change,
            width=182, height=28, corner_radius=8, fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        )

        self.sw_ext_cue = ctk.CTkSwitch(
            row2, text=".cue", variable=self.var_ext_cue, width=68,
            progress_color=ACCENT, button_color=TEXT_MAIN,
            font=ctk.CTkFont(family="Segoe UI", size=11), text_color=TEXT_MUTED,
        )
        self.sw_ext_cue.pack(side="left", padx=(0, 10))
        self.sw_ext_embed_cue = ctk.CTkSwitch(
            row2, text="Embed CUE", variable=self.var_ext_embed_cue, width=104,
            progress_color=ACCENT, button_color=TEXT_MAIN,
            font=ctk.CTkFont(family="Segoe UI", size=11), text_color=TEXT_MUTED,
        )
        self.sw_ext_embed_cue.configure(state="disabled")
        self.sw_ext_single = ctk.CTkSwitch(
            row2, text="Single Gapless Album", variable=self.var_ext_single_file,
            progress_color=ACCENT, button_color=TEXT_MAIN,
            font=ctk.CTkFont(family="Segoe UI", size=11), text_color=TEXT_MUTED,
        )

        row2b = ctk.CTkFrame(out_card, fg_color="transparent")
        row2b.grid(row=3, column=0, sticky="ew", padx=16, pady=(0, 6))
        ctk.CTkLabel(row2b, text="PCM Options", width=96, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).pack(side="left")

        ctk.CTkLabel(row2b, text="Rate:", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).pack(side="left", padx=(0, 4))
        self.opt_pcm_rate = ctk.CTkOptionMenu(
            row2b, values=["44.1 kHz", "88.2 kHz", "96 kHz", "176.4 kHz", "352.8 kHz (DXD)"],
            variable=self.var_ext_rate, width=124, height=28, corner_radius=8,
            fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        )
        self.opt_pcm_rate.configure(state="disabled")
        self.opt_pcm_rate.pack(side="left", padx=(0, 10))

        ctk.CTkLabel(row2b, text="Gain:", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).pack(side="left", padx=(0, 4))
        self.opt_pcm_gain = ctk.CTkOptionMenu(
            row2b, values=["+0 dB", "+3 dB", "+6 dB"],
            variable=self.var_ext_gain, width=78, height=28, corner_radius=8,
            fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        )
        self.opt_pcm_gain.configure(state="disabled")
        self.opt_pcm_gain.pack(side="left", padx=(0, 10))

        ctk.CTkLabel(row2b, text="LPF:", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).pack(side="left", padx=(0, 4))
        self.opt_pcm_lpf = ctk.CTkOptionMenu(
            row2b, values=["24 kHz", "30 kHz", "40 kHz", "Off"],
            variable=self.var_ext_lpf, width=82, height=28, corner_radius=8,
            fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        )
        self.opt_pcm_lpf.configure(state="disabled")
        self.opt_pcm_lpf.pack(side="left", padx=(0, 10))

        self.ext_limiter_wrap = ctk.CTkFrame(row2b, fg_color="transparent")
        ctk.CTkLabel(self.ext_limiter_wrap, text="Clip Guard:", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).pack(side="left", padx=(0, 4))
        self.opt_pcm_limiter = ctk.CTkOptionMenu(
            self.ext_limiter_wrap, values=list(PCM_LIMITER_MAP.keys()),
            variable=self.var_ext_limiter, width=136, height=28, corner_radius=8,
            fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        )
        self.opt_pcm_limiter.configure(state="disabled")
        self.opt_pcm_limiter.pack(side="left")

        self.ext_dsp_row = ctk.CTkFrame(out_card, fg_color="transparent")
        self.ext_dsp_row.grid(row=4, column=0, sticky="ew", padx=16, pady=(0, 8))
        ctk.CTkLabel(self.ext_dsp_row, text="Mastering DSP", width=96, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED).pack(side="left")
        self.opt_ext_downmix = ctk.CTkOptionMenu(
            self.ext_dsp_row, values=list(DOWNMIX_GUI_MAP.keys()), variable=self.var_ext_downmix,
            width=152, height=26, corner_radius=6, fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        )
        self.opt_ext_downmix.configure(state="disabled")
        self.opt_ext_downmix.pack(side="left", padx=(0, 10))
        self.chk_ext_dc = ctk.CTkCheckBox(
            self.ext_dsp_row, text="DC Block", variable=self.var_ext_dc_block, width=82,
            font=ctk.CTkFont(family="Segoe UI", size=11), text_color=TEXT_MUTED, fg_color=ACCENT, hover_color=ACCENT_HOVER,
        )
        self.chk_ext_dc.configure(state="disabled")
        self.chk_ext_dc.pack(side="left", padx=(0, 8))
        self.chk_ext_phase = ctk.CTkCheckBox(
            self.ext_dsp_row, text="Invert Ø", variable=self.var_ext_phase_invert, width=78,
            font=ctk.CTkFont(family="Segoe UI", size=11), text_color=TEXT_MUTED, fg_color=ACCENT, hover_color=ACCENT_HOVER,
        )
        self.chk_ext_phase.configure(state="disabled")
        self.chk_ext_phase.pack(side="left", padx=(0, 8))
        self.opt_ext_chmap = ctk.CTkOptionMenu(
            self.ext_dsp_row, values=list(CH_MAP_GUI_MAP.keys()), variable=self.var_ext_ch_map,
            width=136, height=26, corner_radius=6, fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        )
        self.opt_ext_chmap.configure(state="disabled")
        self.opt_ext_chmap.pack(side="left")

        row3 = ctk.CTkFrame(out_card, fg_color="transparent")
        row3.grid(row=5, column=0, sticky="ew", padx=16, pady=(2, 6))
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
        ).grid(row=6, column=0, sticky="ew", padx=16, pady=(0, 12))

        return page

    # =========================================================================
    # VIEW 3: ISO INSPECTOR, INTEGRITY VERIFIER & SHRINK / RE-AUTHOR
    # =========================================================================
    def _build_inspect_view(self, parent) -> ctk.CTkFrame:
        page = ctk.CTkFrame(parent, fg_color="transparent")
        page.columnconfigure(0, weight=1)
        page.rowconfigure(2, weight=1)

        header = ctk.CTkFrame(page, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=20, pady=(16, 10))
        ctk.CTkLabel(
            header, text="ISO Inspector, Verifier & Shrink", font=ctk.CTkFont(family="Segoe UI", size=20, weight="bold"), text_color=TEXT_MAIN
        ).pack(side="left")

        # ISO Source & Scarlet Book Summary Card
        src_card = ctk.CTkFrame(page, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        src_card.grid(row=1, column=0, sticky="ew", padx=20, pady=(0, 12))
        src_card.columnconfigure(0, weight=1)

        iso_row = ctk.CTkFrame(src_card, fg_color="transparent")
        iso_row.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 6))
        iso_row.columnconfigure(0, weight=1)

        ctk.CTkEntry(
            iso_row, textvariable=self.var_insp_iso, placeholder_text="Drop or select an SACD .iso image to inspect...",
            height=34, corner_radius=8, fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN,
        ).grid(row=0, column=0, sticky="ew", padx=(0, 8))
        ctk.CTkButton(
            iso_row, text="Open SACD ISO...", width=136, height=34, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._open_iso_for_inspect,
        ).grid(row=0, column=1)

        ctk.CTkLabel(
            src_card, textvariable=self.var_insp_summary, font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            text_color=BADGE_FG, anchor="w",
        ).grid(row=1, column=0, sticky="ew", padx=14, pady=(2, 2))
        ctk.CTkLabel(
            src_card, textvariable=self.var_insp_details, font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=TEXT_MUTED, anchor="w",
        ).grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 10))

        # Track LSN Map Card
        map_card = ctk.CTkFrame(page, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        map_card.grid(row=2, column=0, sticky="nsew", padx=20, pady=(0, 12))
        map_card.columnconfigure(0, weight=1)
        map_card.rowconfigure(1, weight=1)

        mbar = ctk.CTkFrame(map_card, fg_color="transparent")
        mbar.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 10))
        mbar.columnconfigure(1, weight=1)

        self.seg_insp_area = ctk.CTkSegmentedButton(
            mbar, values=["No Area Loaded"], command=self._on_insp_area_change,
            height=30, corner_radius=8, fg_color=BG_INPUT,
            selected_color=ACCENT, selected_hover_color=ACCENT_HOVER,
            unselected_color=BG_INPUT, unselected_hover_color=BTN_SEC,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
        )
        self.seg_insp_area.set("No Area Loaded")
        self.seg_insp_area.grid(row=0, column=0, sticky="w")

        vbtns = ctk.CTkFrame(mbar, fg_color="transparent")
        vbtns.grid(row=0, column=2, sticky="e")
        ctk.CTkButton(
            vbtns, text="▶ Play", width=62, height=30, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12),
            command=self._play_selected_insp_track,
        ).pack(side="left", padx=(0, 5))
        self.btn_insp_spec = ctk.CTkButton(
            vbtns, text="Spectrum / DR", width=98, height=30, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, text_color=BADGE_FG,
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            command=self._open_insp_spectrum,
        )
        self.btn_insp_spec.pack(side="left", padx=(0, 5))
        self.btn_edit_meta = ctk.CTkButton(
            vbtns, text="Edit Meta...", width=90, height=30, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=11),
            command=self._open_edit_iso_metadata,
        )
        self.btn_edit_meta.pack(side="left", padx=(0, 5))
        self.btn_to_2048 = ctk.CTkButton(
            vbtns, text="2064→2048", width=86, height=30, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=11),
            command=self._convert_iso_2064_to_2048,
        )
        self.btn_to_2048.pack(side="left", padx=(0, 6))
        ctk.CTkCheckBox(
            vbtns, text="SHA-256", variable=self.var_insp_fingerprints, width=78,
            font=ctk.CTkFont(family="Segoe UI", size=11), text_color=TEXT_MUTED, fg_color=ACCENT, hover_color=ACCENT_HOVER,
        ).pack(side="left", padx=(0, 5))
        self.btn_verify = ctk.CTkButton(
            vbtns, text="✓ Verify Integrity", width=112, height=30, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._start_verify_iso,
        )
        self.btn_verify.pack(side="left", padx=(0, 5))
        self.btn_export_info = ctk.CTkButton(
            vbtns, text="info.txt...", width=82, height=30, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=11),
            command=self._export_info_txt,
        )
        self.btn_export_info.pack(side="left")

        insp_wrap = ctk.CTkFrame(map_card, fg_color=BG_TABLE, corner_radius=8, border_width=1, border_color=BORDER)
        insp_wrap.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 8))
        insp_wrap.columnconfigure(0, weight=1)
        insp_wrap.rowconfigure(0, weight=1)

        icols = ("num", "title", "isrc", "start_lsn", "sectors", "duration", "credits", "verify")
        self.insp_tree = ttk.Treeview(insp_wrap, columns=icols, show="headings", selectmode="browse", style="Studio.Treeview")
        for cid, heading, w, anc, st in [
            ("num", "#", 40, "center", False),
            ("title", "Track Title", 200, "w", True),
            ("isrc", "ISRC", 104, "center", False),
            ("start_lsn", "Start LSN", 84, "center", False),
            ("sectors", "Sectors", 76, "center", False),
            ("duration", "Length", 64, "center", False),
            ("credits", "Credits (Perf / Comp / Song / Arr)", 190, "w", True),
            ("verify", "Integrity / SHA-256", 150, "center", False),
        ]:
            self.insp_tree.heading(cid, text=heading)
            self.insp_tree.column(cid, width=w, anchor=anc, stretch=st)
        self.insp_tree.tag_configure("odd", background=BG_TABLE)
        self.insp_tree.tag_configure("even", background=BG_TABLE_ALT)

        ivsb = ttk.Scrollbar(insp_wrap, orient="vertical", command=self.insp_tree.yview, style="Studio.Vertical.TScrollbar")
        self.insp_tree.configure(yscrollcommand=ivsb.set)
        self.insp_tree.grid(row=0, column=0, sticky="nsew", padx=(2, 0), pady=2)
        ivsb.grid(row=0, column=1, sticky="ns", pady=2, padx=(0, 2))

        self._build_audition_bar(map_card).grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 12))

        # Bottom Card: 1-Click ISO Shrink / Re-authoring & Progress
        shrink_card = ctk.CTkFrame(page, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        shrink_card.grid(row=3, column=0, sticky="ew", padx=20, pady=(0, 18))
        shrink_card.columnconfigure(0, weight=1)

        srow1 = ctk.CTkFrame(shrink_card, fg_color="transparent")
        srow1.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 8))
        ctk.CTkLabel(
            srow1, text="ISO Shrink / Re-author", font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"), text_color=TEXT_MAIN
        ).pack(side="left", padx=(0, 12))

        self.seg_shrink_mode = ctk.CTkSegmentedButton(
            srow1, values=["DST Compress (~50%)", "Strip to Stereo 2.0", "Strip to Multichannel"],
            variable=self.var_shrink_mode, command=self._on_shrink_mode_change,
            height=30, corner_radius=8, fg_color=BG_INPUT,
            selected_color=ACCENT, selected_hover_color=ACCENT_HOVER,
            unselected_color=BG_INPUT, unselected_hover_color=BTN_SEC,
            font=ctk.CTkFont(family="Segoe UI", size=12),
        )
        self.seg_shrink_mode.pack(side="left", padx=(0, 12))

        self.sw_shrink_dst = ctk.CTkSwitch(
            srow1, text="DST Lossless", variable=self.var_shrink_dst,
            progress_color=ACCENT, button_color=TEXT_MAIN,
            font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED,
        )
        self.sw_shrink_dst.pack(side="left")

        srow2 = ctk.CTkFrame(shrink_card, fg_color="transparent")
        srow2.grid(row=1, column=0, sticky="ew", padx=16, pady=(2, 6))
        srow2.columnconfigure(0, weight=1)

        self.insp_progress = ctk.CTkProgressBar(srow2, height=10, corner_radius=5, fg_color=BG_INPUT, progress_color=ACCENT)
        self.insp_progress.set(0)
        self.insp_progress.grid(row=0, column=0, sticky="ew", padx=(0, 10))

        self.btn_reauth_open = ctk.CTkButton(
            srow2, text="Open Folder", width=92, height=34, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=11),
            command=lambda: _open_folder_in_explorer(self.last_reauth_iso or self.var_insp_iso.get()),
        )
        self.btn_reauth_open.grid(row=0, column=1, padx=(0, 6))

        self.btn_insp_cancel = ctk.CTkButton(
            srow2, text="Cancel", width=70, height=34, corner_radius=8, state="disabled",
            fg_color=BTN_DANGER, hover_color=BTN_DANGER_HOVER, text_color=TEXT_DANGER,
            font=ctk.CTkFont(family="Segoe UI", size=12), command=self._cancel_inspect_job,
        )
        self.btn_insp_cancel.grid(row=0, column=2, padx=(0, 6))

        self.btn_reauthor = ctk.CTkButton(
            srow2, text="Re-author ISO...", width=142, height=34, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            command=self._start_reauthor_iso,
        )
        self.btn_reauthor.grid(row=0, column=3)

        ctk.CTkLabel(
            shrink_card, textvariable=self.var_insp_status, font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=TEXT_MUTED, anchor="w",
        ).grid(row=2, column=0, sticky="ew", padx=16, pady=(0, 12))

        return page

    # =========================================================================
    # VIEW 4: BATCH QUEUE & WATCH FOLDER
    # =========================================================================
    def _build_batch_view(self, parent) -> ctk.CTkFrame:
        page = ctk.CTkFrame(parent, fg_color="transparent")
        page.columnconfigure(0, weight=1)
        page.rowconfigure(2, weight=1)

        header = ctk.CTkFrame(page, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=20, pady=(16, 10))
        header.columnconfigure(0, weight=1)
        ctk.CTkLabel(
            header, text="Batch Queue & Watch Folder", font=ctk.CTkFont(family="Segoe UI", size=20, weight="bold"), text_color=TEXT_MAIN
        ).grid(row=0, column=0, sticky="w")
        q_io = ctk.CTkFrame(header, fg_color="transparent")
        q_io.grid(row=0, column=1, sticky="e")
        ctk.CTkButton(
            q_io, text="Load Queue...", width=104, height=30, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=11),
            command=self._load_batch_queue,
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            q_io, text="Save Queue...", width=104, height=30, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=11),
            command=self._save_batch_queue,
        ).pack(side="left")

        # Options Card
        opt_card = ctk.CTkFrame(page, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        opt_card.grid(row=1, column=0, sticky="ew", padx=20, pady=(0, 12))
        opt_card.columnconfigure(0, weight=1)

        orow1 = ctk.CTkFrame(opt_card, fg_color="transparent")
        orow1.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 6))
        ctk.CTkButton(
            orow1, text="+ Album", width=92, height=30, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._batch_add_author_folder,
        ).pack(side="left", padx=(0, 5))
        ctk.CTkButton(
            orow1, text="+ Multi-Album", width=102, height=30, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=11),
            command=self._batch_add_parent_folder,
        ).pack(side="left", padx=(0, 5))
        ctk.CTkButton(
            orow1, text="+ Extract ISOs", width=102, height=30, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=11),
            command=self._batch_add_extract_isos,
        ).pack(side="left", padx=(0, 5))
        ctk.CTkButton(
            orow1, text="+ Shrink ISOs", width=98, height=30, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=11),
            command=self._batch_add_shrink_isos,
        ).pack(side="left", padx=(0, 5))
        ctk.CTkButton(
            orow1, text="+ 2064→2048", width=96, height=30, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=11),
            command=self._batch_add_2064_isos,
        ).pack(side="left", padx=(0, 5))
        ctk.CTkButton(
            orow1, text="+ DSD128+", width=86, height=30, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, text_color=BADGE_FG,
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            command=self._batch_add_transcode_files,
        ).pack(side="left", padx=(0, 6))

        ctk.CTkButton(
            orow1, text="Remove", width=62, height=30, corner_radius=8,
            fg_color=BTN_DANGER, hover_color=BTN_DANGER_HOVER, text_color=TEXT_DANGER,
            font=ctk.CTkFont(family="Segoe UI", size=11), command=self._batch_remove_selected,
        ).pack(side="right")
        ctk.CTkButton(
            orow1, text="Clear All", width=64, height=30, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, text_color=TEXT_MUTED,
            font=ctk.CTkFont(family="Segoe UI", size=11), command=self._batch_clear_all,
        ).pack(side="right", padx=(0, 5))
        ctk.CTkButton(
            orow1, text="Clear Done", width=72, height=30, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, text_color=TEXT_MUTED,
            font=ctk.CTkFont(family="Segoe UI", size=11), command=self._batch_clear_done,
        ).pack(side="right", padx=(0, 5))

        orow2 = ctk.CTkFrame(opt_card, fg_color="transparent")
        orow2.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 5))
        ctk.CTkSwitch(
            orow2, text="Author DST", variable=self.var_batch_dst,
            progress_color=ACCENT, button_color=TEXT_MAIN,
            font=ctk.CTkFont(family="Segoe UI", size=11), text_color=TEXT_MUTED,
        ).pack(side="left", padx=(0, 12))
        ctk.CTkLabel(orow2, text="SDM:", font=ctk.CTkFont(family="Segoe UI", size=11), text_color=TEXT_MUTED).pack(side="left", padx=(0, 4))
        ctk.CTkOptionMenu(
            orow2, values=[k for k in SDM_ORDER_GUI_MAP if k != "Custom JSON..."], variable=self.var_batch_sdm, width=140, height=26, corner_radius=6,
            fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        ).pack(side="left", padx=(0, 10))
        ctk.CTkLabel(orow2, text="DSD:", font=ctk.CTkFont(family="Segoe UI", size=11), text_color=TEXT_MUTED).pack(side="left", padx=(0, 4))
        ctk.CTkOptionMenu(
            orow2, values=list(DSD_PRESET_GUI_MAP.keys()), variable=self.var_batch_preset, width=128, height=26, corner_radius=6,
            fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        ).pack(side="left", padx=(0, 14))
        ctk.CTkLabel(orow2, text="Shrink:", font=ctk.CTkFont(family="Segoe UI", size=11), text_color=TEXT_MUTED).pack(side="left", padx=(0, 4))
        ctk.CTkOptionMenu(
            orow2, values=["DST Compress", "Stereo Only", "MCH Only"],
            variable=self.var_batch_shrink, width=116, height=26, corner_radius=6,
            fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        ).pack(side="left")

        orow2b = ctk.CTkFrame(opt_card, fg_color="transparent")
        orow2b.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 6))
        ctk.CTkLabel(orow2b, text="Extract:", font=ctk.CTkFont(family="Segoe UI", size=11), text_color=TEXT_MUTED).pack(side="left", padx=(0, 4))
        ctk.CTkOptionMenu(
            orow2b, values=EXPERT_EXT_FMTS,
            variable=self.var_batch_fmt, width=138, height=26, corner_radius=6,
            fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        ).pack(side="left", padx=(0, 5))
        ctk.CTkOptionMenu(
            orow2b, values=["Auto", "Stereo", "Multichannel"],
            variable=self.var_batch_area, width=100, height=26, corner_radius=6,
            fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        ).pack(side="left", padx=(0, 5))
        ctk.CTkOptionMenu(
            orow2b, values=["44.1 kHz", "88.2 kHz", "96 kHz", "176.4 kHz", "352.8 kHz (DXD)"],
            variable=self.var_batch_rate, width=116, height=26, corner_radius=6,
            fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        ).pack(side="left", padx=(0, 5))
        ctk.CTkOptionMenu(
            orow2b, values=["+0 dB", "+3 dB", "+6 dB"],
            variable=self.var_batch_gain, width=72, height=26, corner_radius=6,
            fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        ).pack(side="left", padx=(0, 5))
        ctk.CTkOptionMenu(
            orow2b, values=["24 kHz", "30 kHz", "40 kHz", "Off"],
            variable=self.var_batch_lpf, width=76, height=26, corner_radius=6,
            fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        ).pack(side="left", padx=(0, 5))
        ctk.CTkOptionMenu(
            orow2b, values=list(PCM_LIMITER_MAP.keys()),
            variable=self.var_batch_limiter, width=124, height=26, corner_radius=6,
            fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        ).pack(side="left", padx=(0, 8))
        ctk.CTkCheckBox(
            orow2b, text="RG+DR", variable=self.var_batch_rg, width=66,
            font=ctk.CTkFont(family="Segoe UI", size=11), text_color=TEXT_MUTED, fg_color=ACCENT, hover_color=ACCENT_HOVER,
        ).pack(side="left", padx=(0, 4))
        ctk.CTkCheckBox(
            orow2b, text="CUE", variable=self.var_batch_cue, width=52,
            font=ctk.CTkFont(family="Segoe UI", size=11), text_color=TEXT_MUTED, fg_color=ACCENT, hover_color=ACCENT_HOVER,
        ).pack(side="left")

        orow3 = ctk.CTkFrame(opt_card, fg_color="transparent")
        orow3.grid(row=3, column=0, sticky="ew", padx=14, pady=(0, 10))
        orow3.columnconfigure(1, weight=1)
        ctk.CTkLabel(orow3, text="Watch Folder:", font=ctk.CTkFont(family="Segoe UI", size=11), text_color=TEXT_MUTED).grid(row=0, column=0, padx=(0, 6))
        ctk.CTkEntry(
            orow3, textvariable=self.var_watch_dir, placeholder_text="Optional auto-ingest folder for new ISOs / albums...",
            height=26, corner_radius=6, fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN,
        ).grid(row=0, column=1, sticky="ew", padx=(0, 6))
        ctk.CTkButton(
            orow3, text="Browse", width=68, height=26, corner_radius=6,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=11),
            command=self._browse_watch_dir,
        ).grid(row=0, column=2, padx=(0, 10))
        self.sw_watch_active = ctk.CTkSwitch(
            orow3, text="Watch Active", variable=self.var_watch_active,
            command=self._toggle_watch_folder, progress_color=OK_GREEN, button_color=TEXT_MAIN,
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"), text_color=TEXT_MUTED,
        )
        self.sw_watch_active.grid(row=0, column=3)

        # Queue Table Card
        q_card = ctk.CTkFrame(page, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        q_card.grid(row=2, column=0, sticky="nsew", padx=20, pady=(0, 12))
        q_card.columnconfigure(0, weight=1)
        q_card.rowconfigure(0, weight=1)

        qwrap = ctk.CTkFrame(q_card, fg_color=BG_TABLE, corner_radius=8, border_width=1, border_color=BORDER)
        qwrap.grid(row=0, column=0, sticky="nsew", padx=14, pady=14)
        qwrap.columnconfigure(0, weight=1)
        qwrap.rowconfigure(0, weight=1)

        qcols = ("num", "type", "source", "output", "opts", "status")
        self.batch_tree = ttk.Treeview(qwrap, columns=qcols, show="headings", selectmode="extended", style="Studio.Treeview")
        for cid, heading, w, anc, st in [
            ("num", "#", 38, "center", False),
            ("type", "Job", 84, "center", False),
            ("source", "Source", 240, "w", True),
            ("output", "Output Target", 240, "w", True),
            ("opts", "Options", 190, "w", False),
            ("status", "Status", 140, "w", False),
        ]:
            self.batch_tree.heading(cid, text=heading)
            self.batch_tree.column(cid, width=w, anchor=anc, stretch=st)
        self.batch_tree.tag_configure("odd", background=BG_TABLE)
        self.batch_tree.tag_configure("even", background=BG_TABLE_ALT)

        qvsb = ttk.Scrollbar(qwrap, orient="vertical", command=self.batch_tree.yview, style="Studio.Vertical.TScrollbar")
        self.batch_tree.configure(yscrollcommand=qvsb.set)
        self.batch_tree.grid(row=0, column=0, sticky="nsew", padx=(2, 0), pady=2)
        qvsb.grid(row=0, column=1, sticky="ns", pady=2, padx=(0, 2))

        # Bottom Controls Card
        bfoot = ctk.CTkFrame(page, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        bfoot.grid(row=3, column=0, sticky="ew", padx=20, pady=(0, 18))
        bfoot.columnconfigure(0, weight=1)

        brow = ctk.CTkFrame(bfoot, fg_color="transparent")
        brow.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 6))
        brow.columnconfigure(0, weight=1)

        self.batch_progress = ctk.CTkProgressBar(brow, height=10, corner_radius=5, fg_color=BG_INPUT, progress_color=ACCENT)
        self.batch_progress.set(0)
        self.batch_progress.grid(row=0, column=0, sticky="ew", padx=(0, 10))

        self.btn_batch_cancel = ctk.CTkButton(
            brow, text="Cancel", width=76, height=34, corner_radius=8, state="disabled",
            fg_color=BTN_DANGER, hover_color=BTN_DANGER_HOVER, text_color=TEXT_DANGER,
            font=ctk.CTkFont(family="Segoe UI", size=12), command=self._cancel_batch_queue,
        )
        self.btn_batch_cancel.grid(row=0, column=1, padx=(0, 6))

        self.btn_batch_start = ctk.CTkButton(
            brow, text="Start Batch Queue", width=152, height=34, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            command=self._start_batch_queue,
        )
        self.btn_batch_start.grid(row=0, column=2)

        ctk.CTkLabel(
            bfoot, textvariable=self.var_batch_status, font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=TEXT_MUTED, anchor="w",
        ).grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 12))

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
                    "songwriter": e.track.songwriter,
                    "arranger": e.track.arranger,
                    "isrc": e.track.isrc,
                    "channels": e.track.channels,
                    "sample_rate": e.track.sample_rate,
                    "sample_count": e.track.sample_count,
                    "start_sec": e.track.start_sec,
                    "end_sec": e.track.end_sec,
                    "pregap_sec": float(getattr(e.track, "pregap_sec", 0.0) or 0.0),
                    "iso_source_path": getattr(e.track, "iso_source_path", ""),
                    "iso_area_index": int(getattr(e.track, "iso_area_index", 0) or 0),
                    "iso_track_index": int(getattr(e.track, "iso_track_index", 0) or 0),
                    "iso_start_lsn": int(getattr(e.track, "iso_start_lsn", 0) or 0),
                    "iso_length_lsn": int(getattr(e.track, "iso_length_lsn", 0) or 0),
                    "iso_is_dst": bool(getattr(e.track, "iso_is_dst", False)),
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
            "sdm_order": self.var_sdm_order.get(),
            "sdm_dither": self.var_sdm_dither.get(),
            "dsd_preset": self.var_dsd_preset.get(),
            "custom_sdm_path": self.var_custom_sdm_path.get(),
            "auto_downmix": bool(self.var_auto_downmix.get()),
            "dc_block": bool(self.var_dc_block.get()),
            "phase_invert": bool(self.var_phase_invert.get()),
            "ch_map": self.var_ch_map.get(),
            "gapless": self.var_gapless.get(),
            "crossfade": self.var_crossfade.get(),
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
            if data.get("custom_sdm_path"):
                csp = data["custom_sdm_path"]
                self.var_custom_sdm_path.set(csp)
                if os.path.isfile(csp):
                    try:
                        self.custom_sdm_profile = load_sdm_profile(csp)
                    except Exception:
                        self.custom_sdm_profile = None
            if data.get("sdm_order") in SDM_ORDER_GUI_MAP:
                self.var_sdm_order.set(data["sdm_order"])
            if data.get("sdm_dither") in SDM_DITHER_GUI_MAP:
                self.var_sdm_dither.set(data["sdm_dither"])
            if data.get("dsd_preset") in DSD_PRESET_GUI_MAP:
                self.var_dsd_preset.set(data["dsd_preset"])
            if "auto_downmix" in data:
                self.var_auto_downmix.set(bool(data["auto_downmix"]))
            if "dc_block" in data:
                self.var_dc_block.set(bool(data["dc_block"]))
            if "phase_invert" in data:
                self.var_phase_invert.set(bool(data["phase_invert"]))
            if data.get("ch_map") in CH_MAP_GUI_MAP:
                self.var_ch_map.set(data["ch_map"])
            if "gapless" in data:
                self.var_gapless.set(bool(data["gapless"]))
            if "crossfade" in data:
                self.var_crossfade.set(str(data["crossfade"]))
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
                        songwriter=it.get("songwriter", ""),
                        arranger=it.get("arranger", ""),
                        isrc=it.get("isrc", ""),
                        source_path=it["path"],
                        start_sec=float(it.get("start_sec", 0.0)),
                        end_sec=it.get("end_sec"),
                        pregap_sec=float(it.get("pregap_sec", 0.0) or 0.0),
                        iso_source_path=it.get("iso_source_path", ""),
                        iso_area_index=int(it.get("iso_area_index", 0) or 0),
                        iso_track_index=int(it.get("iso_track_index", 0) or 0),
                        iso_start_lsn=int(it.get("iso_start_lsn", 0) or 0),
                        iso_length_lsn=int(it.get("iso_length_lsn", 0) or 0),
                        iso_is_dst=bool(it.get("iso_is_dst", False)),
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

    def _on_sdm_order_change(self, val: str):
        if val == "Custom JSON...":
            p = filedialog.askopenfilename(
                title="Load Custom SDM JSON Coefficients Profile",
                filetypes=[("SDM JSON Profile (*.json)", "*.json"), ("All Files", "*.*")],
            )
            if p:
                try:
                    prof = load_sdm_profile(p)
                    self.custom_sdm_profile = prof
                    self.var_custom_sdm_path.set(p)
                    self.settings["custom_sdm_profile"] = p
                    save_settings(self.settings)
                    self.var_status.set(f"Loaded custom {prof['order']}-order SDM profile: {prof['name']}")
                except Exception as exc:
                    messagebox.showerror("Invalid SDM Profile", str(exc))
                    self.var_sdm_order.set("5th-Order CRFB")
            elif self.custom_sdm_profile is None:
                self.var_sdm_order.set("5th-Order CRFB")

    def _on_tree_drag_start(self, evt):
        row = self.tree.identify_row(evt.y)
        self._drag_src_idx = int(row) if row and row.isdigit() else None

    def _on_tree_drag_motion(self, evt):
        if self._drag_src_idx is None:
            return
        row = self.tree.identify_row(evt.y)
        if not row or not row.isdigit():
            return
        dst = int(row)
        entries = self._active_entries()
        if 0 <= self._drag_src_idx < len(entries) and 0 <= dst < len(entries) and dst != self._drag_src_idx:
            item = entries.pop(self._drag_src_idx)
            entries.insert(dst, item)
            self._drag_src_idx = dst
            self._refresh_tree()
            self.tree.selection_set(str(dst))

    def _on_tree_drag_end(self, _evt):
        self._drag_src_idx = None

    def _refresh_tree(self):
        s_label = f"Stereo 2.0 ({len(self.stereo_entries)})"
        m_label = f"Multichannel 5.0 / 5.1 ({len(self.mch_entries)})"
        self.seg_area.configure(values=[s_label, m_label])
        self.seg_area.set(s_label if self.active_tab == "stereo" else m_label)

        entries = self._active_entries()
        self.tree.delete(*self.tree.get_children())
        for idx, entry in enumerate(entries):
            t = entry.track
            if getattr(t, "iso_source_path", ""):
                ext = "ISO-DST" if getattr(t, "iso_is_dst", False) else "ISO-DSD"
                src_name = os.path.basename(t.iso_source_path)
            else:
                ext = os.path.splitext(entry.path)[1].lstrip(".").upper()
                src_name = os.path.basename(entry.path)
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
                    src_name,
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

    def _add_from_iso(self):
        if self.building:
            return
        iso_path = filedialog.askopenfilename(
            title="Select Source SACD ISO to Import Tracks From",
            filetypes=[("SACD ISO Image (*.iso)", "*.iso"), ("All Files", "*.*")],
        )
        if not iso_path:
            return
        dlg = PickIsoTracksDialog(self, iso_path)
        self.wait_window(dlg)
        if not dlg.selected_tracks:
            return
        added_mch = False
        added_stereo = False
        for trk in dlg.selected_tracks:
            ent = TrackEntry(path=trk.iso_source_path or iso_path, track=trk)
            if trk.channels == 2:
                self.stereo_entries.append(ent)
                added_stereo = True
            else:
                self.mch_entries.append(ent)
                added_mch = True
        if dlg.disc:
            if not self.var_album.get() and dlg.disc.album_title:
                self.var_album.set(dlg.disc.album_title)
            if not self.var_artist.get() and dlg.disc.album_artist:
                self.var_artist.set(dlg.disc.album_artist)
            if dlg.disc.year and self.var_year.get() == "2026":
                self.var_year.set(str(dlg.disc.year))
            if not self.var_catalog.get() or self.var_catalog.get() == "SACD-0001":
                if dlg.disc.catalog:
                    self.var_catalog.set(dlg.disc.catalog)
        if added_mch and not added_stereo:
            self.active_tab = "mch"
        elif added_stereo and not added_mch:
            self.active_tab = "stereo"
        if not self.var_output.get():
            folder = os.path.dirname(iso_path)
            name = (self.var_album.get() or "sacd_compilation").strip()
            safe_name = "".join(c if c not in r'\/:*?"<>|' else "_" for c in name)
            self.var_output.set(os.path.join(folder, f"{safe_name}.iso"))
        self._refresh_tree()
        self.var_status.set(f"Imported {len(dlg.selected_tracks)} track(s) losslessly from {os.path.basename(iso_path)}.")

    def _open_create_lookup(self):
        first_isrc = next((e.track.isrc for e in self._active_entries() if getattr(e.track, "isrc", "")), "")
        OnlineLookupDialog(
            self,
            album=self.var_album.get(),
            artist=self.var_artist.get(),
            catalog=self.var_catalog.get(),
            isrc=first_isrc,
            on_apply=self._apply_create_lookup,
        )

    def _apply_create_lookup(self, details: dict):
        if details.get("title"):
            self.var_album.set(details["title"])
        if details.get("artist"):
            self.var_artist.set(details["artist"])
        if details.get("year"):
            self.var_year.set(str(details["year"]))
        if details.get("catalog"):
            self.var_catalog.set(details["catalog"])
        if details.get("publisher"):
            self.var_publisher.set(details["publisher"])
        if details.get("genre"):
            g = str(details["genre"])
            for choice in GENRE_CHOICES:
                if choice.lower() == g.lower() or g.lower() in choice.lower():
                    self.var_genre.set(choice)
                    break
        if details.get("cover_path"):
            self._set_cover_preview(details["cover_path"])
        mb_tracks = details.get("tracks") or []
        for entries in (self.stereo_entries, self.mch_entries):
            for idx, ent in enumerate(entries):
                if idx < len(mb_tracks):
                    mt = mb_tracks[idx]
                    if mt.get("title"):
                        ent.track.title = mt["title"]
                    if mt.get("performer"):
                        ent.track.artist = mt["performer"]
                    if mt.get("isrc"):
                        ent.track.isrc = mt["isrc"]
        self._refresh_tree()
        self.var_status.set("Applied online metadata & cover art from MusicBrainz.")

    def _open_create_spectrum(self):
        entries = self._active_entries()
        if not entries:
            messagebox.showinfo("No Tracks", "Add a track first to analyze its spectrum & DR14.")
            return
        sel = self.tree.selection()
        idx = int(sel[0]) if sel else 0
        if idx < 0 or idx >= len(entries):
            return
        entry = entries[idx]
        trk = entry.track
        if getattr(trk, "iso_source_path", ""):
            iso_p = trk.iso_source_path
            a_idx = trk.iso_area_index
            t_idx = trk.iso_track_index
            title = trk.title
            def _loader():
                disc = inspect_sacd_iso(iso_p)
                area = disc.areas[a_idx]
                iso_trk = area.tracks[t_idx]
                tmp_dir = tempfile.mkdtemp(prefix="sacd_spec_")
                try:
                    dsf_path = os.path.join(tmp_dir, "track.dsf")
                    frames, is_dst = _extract_raw_frames(disc, iso_trk.start_lsn, iso_trk.length_lsn)
                    _produce_dsf_from_frames(frames, is_dst, area.channels, area.sample_rate, dsf_path, b"")
                    return compute_dsd_spectrum_and_waveform(dsf_path, title=title, pcm_lpf_hz=30000)
                finally:
                    shutil.rmtree(tmp_dir, ignore_errors=True)
            SpectrumAnalyzerDialog(self, title, _loader, lpf_cutoff_hz=30000)
        else:
            p = entry.path
            title = trk.title
            SpectrumAnalyzerDialog(self, title, lambda fp=p, nm=title: compute_file_analysis(fp, title=nm))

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
            src_ref = first_entry.track.iso_source_path or first_entry.path
            if not self.var_cover.get():
                found_cov = find_cover_art_near(src_ref)
                if found_cov:
                    self._set_cover_preview(found_cov)
            if not self.var_output.get():
                folder = os.path.dirname(src_ref)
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
                ("All Supported (*.dsf, *.dff, *.wv, *.flac, *.wav, *.aiff, *.m4a, *.cue)", "*.dsf *.dff *.wv *.flac *.wav *.aiff *.aif *.m4a *.cue"),
                ("DSD Audio (*.dsf, *.dff, *.wv)", "*.dsf *.dff *.wv"),
                ("PCM Audio (*.flac, *.wav, *.aiff, *.m4a)", "*.flac *.wav *.aiff *.aif *.m4a"),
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
            if os.path.splitext(f)[1].lower() in SUPPORTED_AUDIO_EXTS
        )
        if not files:
            messagebox.showinfo("No Supported Files", "No .dsf, .dff, .wv, .flac, .wav, .aiff, or .m4a files found.")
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
            title, artist, composer, songwriter, arranger, isrc, pregap = dlg.result
            if title:
                entry.track.title = title
            entry.track.artist = artist
            entry.track.composer = composer
            entry.track.songwriter = songwriter
            entry.track.arranger = arranger
            entry.track.isrc = isrc
            entry.track.pregap_sec = pregap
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
        try:
            crossfade_sec = max(0.0, float(self.var_crossfade.get().strip() or "0"))
        except ValueError:
            messagebox.showerror("Invalid Crossfade", "Crossfade duration must be a number (seconds, e.g. 0.0).")
            return

        sdm_order = SDM_ORDER_GUI_MAP.get(self.var_sdm_order.get(), "5th")
        if sdm_order == "custom" and self.custom_sdm_profile is None:
            messagebox.showerror("Custom SDM Profile Missing", "Select a valid Custom SDM JSON coefficients profile.")
            return

        album_title = self.var_album.get().strip() or "SACD Album"
        album_artist = self.var_artist.get().strip() or "Unknown Artist"
        catalog = self.var_catalog.get().strip() or "SACD-0001"
        genre = self.var_genre.get().strip()
        publisher = self.var_publisher.get().strip()
        copyright_str = self.var_copyright.get().strip()
        use_dst = self.var_use_dst.get()
        gapless = bool(self.var_gapless.get())
        sdm_dither = SDM_DITHER_GUI_MAP.get(self.var_sdm_dither.get(), "tpdf")
        dsd_preset = DSD_PRESET_GUI_MAP.get(self.var_dsd_preset.get(), "balanced")
        auto_downmix = bool(self.var_auto_downmix.get())
        dc_block = bool(self.var_dc_block.get())
        phase_invert = bool(self.var_phase_invert.get())
        channel_map = CH_MAP_GUI_MAP.get(self.var_ch_map.get(), "default")
        workers = self._workers()
        custom_profile = self.custom_sdm_profile if sdm_order == "custom" else None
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
                    gapless=gapless,
                    crossfade_sec=crossfade_sec,
                    sdm_order=sdm_order,
                    sdm_dither=sdm_dither,
                    dsd_preset=dsd_preset,
                    custom_profile=custom_profile,
                    auto_stereo_downmix=auto_downmix,
                    dc_block=dc_block,
                    phase_invert=phase_invert,
                    channel_map=channel_map,
                    workers=workers,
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
        self.ext_loudness_map = {}
        self.ext_album_rg_info = ""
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
        self.var_ext_status.set("ISO loaded. Select tracks and click Extract (or Scan LUFS / Peak).")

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
            li = self.ext_loudness_map.get((self.ext_area_idx, trk.index))
            if li and getattr(li, "dr_score", 0.0) > 0:
                loud_str = f"{li.integrated_lufs:.1f} LUFS / DR{li.dr_score:.0f}"
            elif li:
                loud_str = f"{li.integrated_lufs:.1f} LUFS / {li.true_peak_dbfs:+.1f} dBTP"
            else:
                loud_str = "—"
            self.ext_tree.insert(
                "", "end", iid=str(idx), tags=(tag,),
                values=(
                    f"{trk.index:02d}",
                    trk.title,
                    trk.performer or self.ext_disc.album_artist,
                    _fmt_duration(trk.duration_sec),
                    codec_str,
                    f"{trk.length_lsn:,}",
                    loud_str,
                ),
            )

    def _browse_ext_outdir(self):
        folder = filedialog.askdirectory(title="Select Output Folder")
        if folder:
            self.var_ext_outdir.set(folder)

    def _on_ext_fmt_change(self, val: str):
        is_pcm = val in PCM_EXT_LABELS
        is_dxd = (val == "DXD (352.8k/24)")
        is_flac = (val == "FLAC (24-bit)")
        supports_rg = val in ("FLAC (24-bit)", "WV (.wv)")
        st_pcm = "normal" if is_pcm else "disabled"
        self.opt_pcm_rate.configure(state="normal" if (is_pcm and not is_dxd) else "disabled")
        self.opt_pcm_gain.configure(state=st_pcm)
        self.opt_pcm_lpf.configure(state=st_pcm)
        self.opt_pcm_limiter.configure(state=st_pcm)
        self.opt_ext_downmix.configure(state=st_pcm)
        self.chk_ext_dc.configure(state=st_pcm)
        self.chk_ext_phase.configure(state=st_pcm)
        self.opt_ext_chmap.configure(state=st_pcm)
        self.sw_ext_embed_cue.configure(state="normal" if is_flac else "disabled")
        self.sw_ext_rg.configure(state="normal" if supports_rg else "disabled")

    def _play_selected_ext_track(self):
        if not self.ext_disc or not self.ext_disc.areas:
            messagebox.showinfo("No ISO Loaded", "Please open an SACD ISO file first.")
            return
        area = self.ext_disc.areas[self.ext_area_idx]
        if not area.tracks:
            return
        sel = self.ext_tree.selection()
        idx = int(sel[0]) if sel else 0
        idx = max(0, min(idx, len(area.tracks) - 1))
        trk = area.tracks[idx]
        self.audition_player.play_iso_track_ab(
            self.ext_disc,
            area,
            trk,
            label=f"{trk.index:02d} - {trk.title}",
            on_error=lambda m: self.after(0, lambda msg=m: messagebox.showerror("Audition Playback Error", msg)),
            pcm_gain_db=PCM_GAIN_MAP.get(self.var_ext_gain.get(), 6.0),
            pcm_lpf_hz=PCM_LPF_MAP.get(self.var_ext_lpf.get(), 30000),
            limiter_mode=PCM_LIMITER_MAP.get(self.var_ext_limiter.get(), "limiter"),
            downmix_mode=DOWNMIX_GUI_MAP.get(self.var_ext_downmix.get(), "off"),
            dc_block=bool(self.var_ext_dc_block.get()),
            phase_invert=bool(self.var_ext_phase_invert.get()),
            channel_map=CH_MAP_GUI_MAP.get(self.var_ext_ch_map.get(), "default"),
        )

    def _open_iso_track_spectrum(self, disc: SacdDiscInfo, area: SacdAreaInfo, trk, lpf_hz: Optional[int] = 30000):
        title = f"{trk.index:02d} - {trk.title}"
        eff_lpf = lpf_hz if lpf_hz else 30000

        def _loader():
            tmp_dir = tempfile.mkdtemp(prefix="sacd_spec_")
            try:
                dsf_path = os.path.join(tmp_dir, "track.dsf")
                frames, is_dst = _extract_raw_frames(disc, trk.start_lsn, trk.length_lsn)
                _produce_dsf_from_frames(frames, is_dst, area.channels, area.sample_rate, dsf_path, b"")
                return compute_dsd_spectrum_and_waveform(dsf_path, title=title, pcm_lpf_hz=eff_lpf)
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)

        SpectrumAnalyzerDialog(self, trk.title, _loader, lpf_cutoff_hz=eff_lpf)

    def _open_ext_spectrum(self):
        if not self.ext_disc or not self.ext_disc.areas:
            messagebox.showinfo("No ISO Loaded", "Please open an SACD ISO file first.")
            return
        area = self.ext_disc.areas[self.ext_area_idx]
        if not area.tracks:
            return
        sel = self.ext_tree.selection()
        idx = int(sel[0]) if sel else 0
        idx = max(0, min(idx, len(area.tracks) - 1))
        trk = area.tracks[idx]
        lpf_hz = PCM_LPF_MAP.get(self.var_ext_lpf.get(), 30000) or 30000
        self._open_iso_track_spectrum(self.ext_disc, area, trk, lpf_hz=lpf_hz)

    def _start_ext_loudness_scan(self):
        if self.extracting:
            return
        if not self.ext_disc or not self.ext_disc.areas:
            messagebox.showerror("No ISO Loaded", "Please open an SACD ISO file first.")
            return
        disc = self.ext_disc
        area_idx = self.ext_area_idx
        area = disc.areas[area_idx]
        lpf_hz = PCM_LPF_MAP.get(self.var_ext_lpf.get(), 30000)
        downmix_mode = DOWNMIX_GUI_MAP.get(self.var_ext_downmix.get(), "off")
        dc_block = bool(self.var_ext_dc_block.get())
        phase_invert = bool(self.var_ext_phase_invert.get())
        channel_map = CH_MAP_GUI_MAP.get(self.var_ext_ch_map.get(), "default")
        workers = self._workers()

        self.extracting = True
        self.ext_cancel.clear()
        self.btn_ext_scan.configure(state="disabled")
        self.btn_ext_spectrum.configure(state="disabled")
        self.btn_ext_sel.configure(state="disabled")
        self.btn_ext_all.configure(state="disabled")
        self.btn_ext_cancel.configure(state="normal")
        self.ext_progress.set(0)

        def on_prog(step, total, msg):
            self.after(0, lambda: (self.ext_progress.set(step / max(1, total)), self.var_ext_status.set(msg)))

        def worker():
            try:
                res = scan_sacd_area_loudness(
                    disc=disc,
                    area=area,
                    tracks=area.tracks,
                    pcm_lpf_hz=lpf_hz,
                    progress_cb=on_prog,
                    cancel_event=self.ext_cancel,
                    downmix_mode=downmix_mode,
                    dc_block=dc_block,
                    phase_invert=phase_invert,
                    channel_map=channel_map,
                    workers=workers,
                )
                self.after(0, lambda r=res: self._on_ext_scan_done(area_idx, area, r, None))
            except Exception as exc:
                self.after(0, lambda e=exc: self._on_ext_scan_done(area_idx, area, None, e))

        threading.Thread(target=worker, daemon=True).start()

    def _on_ext_scan_done(self, area_idx: int, area: SacdAreaInfo, res, error: Optional[Exception]):
        self.extracting = False
        self.btn_ext_scan.configure(state="normal")
        self.btn_ext_spectrum.configure(state="normal")
        self.btn_ext_sel.configure(state="normal")
        self.btn_ext_all.configure(state="normal")
        self.btn_ext_cancel.configure(state="disabled")
        if isinstance(error, ExtractCancelledError):
            self.ext_progress.set(0)
            self.var_ext_status.set("LUFS / True-Peak scan cancelled.")
        elif error or not res:
            self.var_ext_status.set(f"Scan failed: {error}")
            messagebox.showerror("Loudness Scan Failed", str(error))
        else:
            stats, alb_gain, alb_peak = res
            for trk, li in zip(area.tracks, stats):
                self.ext_loudness_map[(area_idx, trk.index)] = li
            self.ext_album_rg_info = f"Album Gain: {alb_gain:+.2f} dB  •  Max Peak: {alb_peak:.4f}"
            self._refresh_ext_tree()
            self.ext_progress.set(1.0)
            self.var_ext_status.set(f"Scan complete ({area.name}): {self.ext_album_rg_info}")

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

        fmt = EXT_FMT_MAP.get(self.var_ext_fmt.get(), "dsf")
        pcm_rate = 352800 if fmt == "dxd" else PCM_RATE_MAP.get(self.var_ext_rate.get(), 88200)
        pcm_gain_db = PCM_GAIN_MAP.get(self.var_ext_gain.get(), 0.0)
        pcm_lpf_hz = PCM_LPF_MAP.get(self.var_ext_lpf.get(), None)
        limiter_mode = PCM_LIMITER_MAP.get(self.var_ext_limiter.get(), "off")
        filename_template = self.var_ext_template.get().strip() or DEFAULT_FILENAME_TEMPLATE
        write_replaygain = bool(self.var_ext_rg.get())
        gen_cue = self.var_ext_cue.get()
        embed_cue = bool(self.var_ext_embed_cue.get())
        single_file_album = bool(self.var_ext_single_file.get())
        downmix_mode = DOWNMIX_GUI_MAP.get(self.var_ext_downmix.get(), "off")
        dc_block = bool(self.var_ext_dc_block.get())
        phase_invert = bool(self.var_ext_phase_invert.get())
        channel_map = CH_MAP_GUI_MAP.get(self.var_ext_ch_map.get(), "default")
        workers = self._workers()
        disc = self.ext_disc

        self.extracting = True
        self.ext_cancel.clear()
        self.btn_ext_scan.configure(state="disabled")
        self.btn_ext_spectrum.configure(state="disabled")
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
                    pcm_gain_db=pcm_gain_db,
                    pcm_lpf_hz=pcm_lpf_hz,
                    limiter_mode=limiter_mode,
                    filename_template=filename_template,
                    write_replaygain=write_replaygain,
                    embed_cue=embed_cue,
                    single_file_album=single_file_album,
                    downmix_mode=downmix_mode,
                    dc_block=dc_block,
                    phase_invert=phase_invert,
                    channel_map=channel_map,
                    workers=workers,
                )
                self.after(0, lambda: self._on_extract_done(out_dir, len(files), fmt, None))
            except Exception as exc:
                self.after(0, lambda: self._on_extract_done(out_dir, 0, fmt, exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_extract_done(self, out_dir: str, count: int, fmt: str, error: Optional[Exception]):
        self.extracting = False
        self.btn_ext_scan.configure(state="normal")
        self.btn_ext_spectrum.configure(state="normal")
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
            ext_lbl = _format_extension(fmt)
            self.var_ext_status.set(f"Extracted {count} track(s) as .{ext_lbl} to {out_dir}")
            messagebox.showinfo("Extraction Complete", f"Successfully extracted {count} track(s) (.{ext_lbl}) to:\n{out_dir}")

    # =========================================================================
    # ISO INSPECTOR, INTEGRITY VERIFIER & SHRINK / RE-AUTHOR LOGIC
    # =========================================================================
    def _open_iso_for_inspect(self):
        path = filedialog.askopenfilename(
            title="Open SACD ISO Image to Inspect",
            filetypes=[("SACD ISO Image (*.iso)", "*.iso"), ("All Files", "*.*")],
        )
        if path:
            self._load_iso_for_inspect(path)

    def _load_iso_for_inspect(self, path: str):
        self.var_insp_iso.set(path)
        self.var_insp_status.set("Inspecting Scarlet Book headers...")
        self.insp_report = None

        def worker():
            try:
                disc = inspect_sacd_iso(path)
                self.after(0, lambda: self._on_insp_iso_loaded(disc, None))
            except Exception as exc:
                self.after(0, lambda: self._on_insp_iso_loaded(None, exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_insp_iso_loaded(self, disc: Optional[SacdDiscInfo], error: Optional[Exception]):
        if error or not disc:
            self.var_insp_status.set(f"Error: {error}")
            messagebox.showerror("Invalid SACD ISO", str(error))
            return

        self.insp_disc = disc
        self.insp_area_idx = 0
        self.insp_report = None

        sz_mb = disc.file_size / (1024 * 1024)
        yr_str = f" ({disc.year})" if disc.year else ""
        self.var_insp_summary.set(
            f"{disc.album_title} — {disc.album_artist}{yr_str}  •  Scarlet Book v{disc.scarletbook_version}  •  "
            f"{disc.sector_size}B/sector (+{disc.data_offset}B)  •  {sz_mb:.1f} MB ({disc.total_sectors:,} sectors)"
        )
        meta_parts = []
        if disc.catalog:
            meta_parts.append(f"Catalog: {disc.catalog}")
        if disc.genre:
            meta_parts.append(f"Genre: {disc.genre}")
        if disc.publisher:
            meta_parts.append(f"Publisher: {disc.publisher}")
        if disc.copyright_str:
            meta_parts.append(f"Copyright: {disc.copyright_str}")
        self.var_insp_details.set("  •  ".join(meta_parts) if meta_parts else "No additional disc text fields.")

        area_labels = [
            f"{a.name} ({'DST' if a.is_dst else 'DSD'} • {a.avg_bitrate_kbps:,.0f} kbps)"
            for a in disc.areas
        ]
        if area_labels:
            self.seg_insp_area.configure(values=area_labels)
            self.seg_insp_area.set(area_labels[0])
        self._refresh_insp_tree()
        self.insp_progress.set(0)
        self.var_insp_status.set("ISO loaded. Click 'Verify Integrity' to scan all sectors, 'Export info.txt', or 'Re-author ISO'.")

    def _on_insp_area_change(self, value: str):
        if not self.insp_disc:
            return
        for idx, a in enumerate(self.insp_disc.areas):
            if value.startswith(a.name):
                self.insp_area_idx = idx
                break
        self._refresh_insp_tree()

    def _refresh_insp_tree(self):
        self.insp_tree.delete(*self.insp_tree.get_children())
        if not self.insp_disc or not self.insp_disc.areas:
            return
        area = self.insp_disc.areas[self.insp_area_idx]
        verify_area = None
        if self.insp_report and self.insp_area_idx < len(self.insp_report.areas):
            verify_area = self.insp_report.areas[self.insp_area_idx]

        for idx, trk in enumerate(area.tracks):
            tag = "even" if idx % 2 else "odd"
            cred_parts = []
            if trk.performer and trk.performer != self.insp_disc.album_artist:
                cred_parts.append(f"Perf: {trk.performer}")
            if trk.composer:
                cred_parts.append(f"Comp: {trk.composer}")
            if trk.songwriter:
                cred_parts.append(f"Song: {trk.songwriter}")
            if trk.arranger:
                cred_parts.append(f"Arr: {trk.arranger}")
            credits_str = " | ".join(cred_parts) if cred_parts else (trk.performer or "—")

            v_str = "—"
            if verify_area and idx < len(verify_area.tracks):
                vt = verify_area.tracks[idx]
                if vt.errors:
                    v_str = f"ERR ({len(vt.errors)})"
                elif vt.warnings:
                    v_str = f"WARN ({len(vt.warnings)})"
                else:
                    v_str = f"OK ({vt.frames_checked}f)"
                if getattr(vt, "sha256", ""):
                    v_str += f" • {vt.sha256[:8]}"

            self.insp_tree.insert(
                "", "end", iid=str(idx), tags=(tag,),
                values=(
                    f"{trk.index:02d}",
                    trk.title,
                    trk.isrc or "—",
                    f"{trk.start_lsn:,}",
                    f"{trk.length_lsn:,}",
                    _fmt_duration(trk.duration_sec),
                    credits_str,
                    v_str,
                ),
            )

    def _set_insp_busy(self, busy: bool):
        self.insp_busy = busy
        st = "disabled" if busy else "normal"
        self.btn_verify.configure(state=st)
        self.btn_reauthor.configure(state=st)
        self.btn_edit_meta.configure(state=st)
        self.btn_to_2048.configure(state=st)
        self.btn_insp_spec.configure(state=st)
        self.btn_export_info.configure(state=st)
        self.btn_insp_cancel.configure(state="normal" if busy else "disabled")

    def _cancel_inspect_job(self):
        if self.insp_busy:
            self.insp_cancel.set()
            self.var_insp_status.set("Cancelling...")

    def _play_selected_insp_track(self):
        if not self.insp_disc or not self.insp_disc.areas:
            messagebox.showinfo("No ISO Loaded", "Please open an SACD ISO file first.")
            return
        area = self.insp_disc.areas[self.insp_area_idx]
        if not area.tracks:
            return
        sel = self.insp_tree.selection()
        idx = int(sel[0]) if sel else 0
        idx = max(0, min(idx, len(area.tracks) - 1))
        trk = area.tracks[idx]
        self.audition_player.play_iso_track_ab(
            self.insp_disc,
            area,
            trk,
            label=f"{trk.index:02d} - {trk.title}",
            on_error=lambda m: self.after(0, lambda msg=m: messagebox.showerror("Audition Playback Error", msg)),
        )

    def _open_insp_spectrum(self):
        if not self.insp_disc or not self.insp_disc.areas:
            messagebox.showinfo("No ISO Loaded", "Please open an SACD ISO file first.")
            return
        area = self.insp_disc.areas[self.insp_area_idx]
        if not area.tracks:
            return
        sel = self.insp_tree.selection()
        idx = int(sel[0]) if sel else 0
        idx = max(0, min(idx, len(area.tracks) - 1))
        self._open_iso_track_spectrum(self.insp_disc, area, area.tracks[idx], lpf_hz=30000)

    def _open_edit_iso_metadata(self):
        if self.insp_busy:
            return
        if not self.insp_disc or not self.insp_disc.areas:
            messagebox.showinfo("No ISO Loaded", "Please open an SACD ISO file first.")
            return
        dlg = EditIsoMetadataDialog(self, self.insp_disc)
        self.wait_window(dlg)
        if dlg.result:
            updated = dlg.result
            self._on_insp_iso_loaded(updated, None)
            self.var_insp_status.set("In-place metadata updated.")
            if (
                self.ext_disc is not None
                and os.path.abspath(self.ext_disc.iso_path) == os.path.abspath(updated.iso_path)
            ):
                self._on_iso_loaded(updated, None)

    def _convert_iso_2064_to_2048(self):
        if self.insp_busy:
            return
        if not self.insp_disc:
            messagebox.showerror("No ISO Loaded", "Please open an SACD ISO file first.")
            return
        if self.insp_disc.sector_size != 2064:
            messagebox.showinfo(
                "Already Clean 2,048B ISO",
                f"'{os.path.basename(self.insp_disc.iso_path)}' already uses {self.insp_disc.sector_size}B/sector "
                "(only raw 2,064-byte/sector SACD ISOs need header/EDC stripping).",
            )
            return

        src_iso = self.insp_disc.iso_path
        stem = os.path.splitext(os.path.basename(src_iso))[0]
        out_iso = filedialog.asksaveasfilename(
            title="Save Clean 2,048B SACD ISO As",
            initialdir=os.path.dirname(src_iso),
            initialfile=f"{stem}_2048.iso",
            defaultextension=".iso",
            filetypes=[("SACD ISO Image (*.iso)", "*.iso"), ("All Files", "*.*")],
        )
        if not out_iso:
            return

        self._set_insp_busy(True)
        self.insp_cancel.clear()
        self.insp_progress.set(0)

        def on_prog(step, total, msg):
            self.after(0, lambda: (self.insp_progress.set(step / max(1, total)), self.var_insp_status.set(msg)))

        def worker():
            try:
                res = convert_2064_to_2048_iso(
                    src_iso_path=src_iso,
                    out_iso_path=out_iso,
                    progress_cb=on_prog,
                    cancel_event=self.insp_cancel,
                )
                self.after(0, lambda: self._on_2064_done(out_iso, res, None))
            except Exception as exc:
                self.after(0, lambda: self._on_2064_done(out_iso, None, exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_2064_done(self, out_iso: str, res: Optional[dict], error: Optional[Exception]):
        self._set_insp_busy(False)
        if isinstance(error, BuildCancelledError):
            self.insp_progress.set(0)
            self.var_insp_status.set("2064B -> 2048B conversion cancelled.")
        elif error or not res:
            self.var_insp_status.set(f"Error: {error}")
            messagebox.showerror("2064B -> 2048B Conversion Failed", str(error))
        else:
            self.last_reauth_iso = out_iso
            self.insp_progress.set(1.0)
            saved_mb = res["saved_bytes"] / (1024 * 1024)
            out_mb = res["out_size"] / (1024 * 1024)
            self.var_insp_status.set(
                f"Converted to clean 2,048B ISO: {os.path.basename(out_iso)} ({out_mb:.1f} MB, {saved_mb:.1f} MB stripped)"
            )
            messagebox.showinfo(
                "2064B -> 2048B Conversion Complete",
                f"Created clean 2,048B Scarlet Book ISO:\n{out_iso}\n\n"
                f"Sectors: {res['sectors_converted']:,}  •  Saved: {saved_mb:.2f} MB",
            )

    def _start_verify_iso(self):
        if self.insp_busy:
            return
        if not self.insp_disc:
            messagebox.showerror("No ISO Loaded", "Please open an SACD ISO file first.")
            return

        disc = self.insp_disc
        want_fp = bool(self.var_insp_fingerprints.get())
        self._set_insp_busy(True)
        self.insp_cancel.clear()
        self.insp_progress.set(0)

        def on_prog(step, total, msg):
            self.after(0, lambda: (self.insp_progress.set(step / max(1, total)), self.var_insp_status.set(msg)))

        def worker():
            try:
                report = verify_sacd_iso(
                    disc,
                    progress_cb=on_prog,
                    cancel_event=self.insp_cancel,
                    compute_fingerprints=want_fp,
                )
                self.after(0, lambda: self._on_verify_done(report, None))
            except Exception as exc:
                self.after(0, lambda: self._on_verify_done(None, exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_verify_done(self, report: Optional[SacdVerifyReport], error: Optional[Exception]):
        self._set_insp_busy(False)
        if isinstance(error, ExtractCancelledError):
            self.insp_progress.set(0)
            self.var_insp_status.set("Verification cancelled.")
        elif error or not report:
            self.var_insp_status.set(f"Verification error: {error}")
            messagebox.showerror("Verification Failed", str(error))
        else:
            self.insp_report = report
            self.insp_progress.set(1.0)
            self._refresh_insp_tree()
            edc_note = (
                f", EDC {report.edc_sectors_checked:,} sec ({report.edc_errors} err)"
                if getattr(report, "edc_sectors_checked", 0) > 0
                else ""
            )
            lint_cnt = len(getattr(report, "lint_warnings", []) or [])
            if report.passed:
                self.var_insp_status.set(
                    f"PASSED — {report.sectors_checked:,} sectors, {report.frames_checked:,} frames{edc_note} "
                    f"(0 errors, {len(report.warnings)} warning(s), {lint_cnt} lint)."
                )
                messagebox.showinfo(
                    "Integrity Check Passed",
                    f"All {report.sectors_checked:,} sectors and {report.frames_checked:,} audio frames passed integrity verification!\n"
                    f"EDC Checked: {getattr(report, 'edc_sectors_checked', 0):,} sectors ({getattr(report, 'edc_errors', 0)} errors)\n"
                    f"Warnings: {len(report.warnings)}  •  Lint Notices: {lint_cnt}",
                )
            else:
                self.var_insp_status.set(
                    f"FAILED — {len(report.errors)} error(s){edc_note}, {len(report.warnings)} warning(s)."
                )
                preview = "\n".join(report.errors[:8])
                messagebox.showwarning(
                    "Integrity Issues Found",
                    f"Found {len(report.errors)} error(s) across {report.sectors_checked:,} sectors:\n\n{preview}",
                )

    def _export_info_txt(self):
        if not self.insp_disc:
            messagebox.showerror("No ISO Loaded", "Please open an SACD ISO file first.")
            return
        default_name = os.path.splitext(os.path.basename(self.insp_disc.iso_path))[0] + "_info.txt"
        out_path = filedialog.asksaveasfilename(
            title="Export SACD ISO Info Report",
            initialdir=os.path.dirname(self.insp_disc.iso_path),
            initialfile=default_name,
            defaultextension=".txt",
            filetypes=[("Text Report (*.txt)", "*.txt"), ("All Files", "*.*")],
        )
        if not out_path:
            return
        text = format_iso_info_report(self.insp_disc, verify_report=self.insp_report)
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(text)
        self.var_insp_status.set(f"Exported report: {os.path.basename(out_path)}")
        messagebox.showinfo("Report Exported", f"Saved info report to:\n{out_path}")

    def _on_shrink_mode_change(self, val: str):
        if val.startswith("DST Compress"):
            self.var_shrink_dst.set(True)

    def _start_reauthor_iso(self):
        if self.insp_busy:
            return
        if not self.insp_disc:
            messagebox.showerror("No ISO Loaded", "Please open an SACD ISO file first.")
            return

        mode = self.var_shrink_mode.get()
        keep_stereo = True
        keep_mch = True
        suffix = "_dst"
        if mode.startswith("Strip to Stereo"):
            keep_mch = False
            suffix = "_stereo"
        elif mode.startswith("Strip to Multichannel"):
            keep_stereo = False
            suffix = "_mch"
        use_dst = True if mode.startswith("DST Compress") else self.var_shrink_dst.get()
        workers = self._workers()

        src_iso = self.insp_disc.iso_path
        stem = os.path.splitext(os.path.basename(src_iso))[0]
        out_iso = filedialog.asksaveasfilename(
            title="Save Re-authored SACD ISO As",
            initialdir=os.path.dirname(src_iso),
            initialfile=f"{stem}{suffix}.iso",
            defaultextension=".iso",
            filetypes=[("SACD ISO Image (*.iso)", "*.iso"), ("All Files", "*.*")],
        )
        if not out_iso:
            return

        self._set_insp_busy(True)
        self.insp_cancel.clear()
        self.insp_progress.set(0)

        def on_prog(step, total, msg):
            self.after(0, lambda: (self.insp_progress.set(step / max(1, total)), self.var_insp_status.set(msg)))

        def worker():
            try:
                res = reauthor_sacd_iso(
                    src_iso_path=src_iso,
                    out_iso_path=out_iso,
                    keep_stereo=keep_stereo,
                    keep_mch=keep_mch,
                    use_dst=use_dst,
                    progress_cb=on_prog,
                    cancel_event=self.insp_cancel,
                    workers=workers,
                )
                self.after(0, lambda: self._on_reauthor_done(out_iso, res, None))
            except Exception as exc:
                self.after(0, lambda: self._on_reauthor_done(out_iso, None, exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_reauthor_done(self, out_iso: str, summary: Optional[dict], error: Optional[Exception]):
        self._set_insp_busy(False)
        if isinstance(error, BuildCancelledError):
            self.insp_progress.set(0)
            self.var_insp_status.set("Re-authoring cancelled.")
        elif error or not summary:
            self.var_insp_status.set(f"Error: {error}")
            messagebox.showerror("Re-authoring Failed", str(error))
        else:
            self.last_reauth_iso = out_iso
            self.insp_progress.set(1.0)
            src_mb = summary["src_size"] / (1024 * 1024)
            out_mb = summary["out_size"] / (1024 * 1024)
            pct = summary["saved_pct"]
            self.var_insp_status.set(
                f"Re-authored {os.path.basename(out_iso)}: {src_mb:.1f} MB -> {out_mb:.1f} MB ({pct:+.1f}% saved)"
            )
            messagebox.showinfo(
                "Re-authoring Complete",
                f"Created: {out_iso}\n"
                f"Areas kept: {', '.join(summary['areas_kept'])}\n"
                f"Size: {src_mb:.2f} MB -> {out_mb:.2f} MB ({pct:.1f}% reduction)",
            )

    # =========================================================================
    # BATCH QUEUE LOGIC
    # =========================================================================
    def _enqueue_author_folder(self, folder: str):
        folder = os.path.normpath(folder)
        out_iso = os.path.join(os.path.dirname(folder), f"{os.path.basename(folder)}.iso")
        use_dst = self.var_batch_dst.get()
        sdm_order = SDM_ORDER_GUI_MAP.get(self.var_batch_sdm.get(), "5th")
        dsd_preset = DSD_PRESET_GUI_MAP.get(self.var_batch_preset.get(), "balanced")
        self.batch_jobs.append(
            BatchJob(
                job_type="author",
                source=folder,
                output=out_iso,
                options={
                    "use_dst": use_dst,
                    "sdm_order": sdm_order,
                    "dsd_preset": dsd_preset,
                    "gapless": True,
                },
            )
        )

    def _enqueue_extract_iso(self, iso_path: str):
        out_dir = os.path.splitext(iso_path)[0] + "_extracted"
        fmt = EXT_FMT_MAP.get(self.var_batch_fmt.get(), "dsf")
        area_pref = self.var_batch_area.get().lower()
        rate = 352800 if fmt == "dxd" else PCM_RATE_MAP.get(self.var_batch_rate.get(), 88200)
        gain_db = PCM_GAIN_MAP.get(self.var_batch_gain.get(), 0.0)
        lpf_hz = PCM_LPF_MAP.get(self.var_batch_lpf.get(), None)
        limiter_mode = PCM_LIMITER_MAP.get(self.var_batch_limiter.get(), "off")
        write_rg = bool(self.var_batch_rg.get())
        gen_cue = self.var_batch_cue.get()
        tpl = self.var_ext_template.get().strip() or DEFAULT_FILENAME_TEMPLATE
        downmix_mode = DOWNMIX_GUI_MAP.get(self.var_ext_downmix.get(), "off")
        dc_block = bool(self.var_ext_dc_block.get())
        phase_invert = bool(self.var_ext_phase_invert.get())
        channel_map = CH_MAP_GUI_MAP.get(self.var_ext_ch_map.get(), "default")
        self.batch_jobs.append(
            BatchJob(
                job_type="extract",
                source=iso_path,
                output=out_dir,
                options={
                    "fmt": fmt,
                    "area": area_pref,
                    "pcm_rate": rate,
                    "pcm_gain_db": gain_db,
                    "pcm_lpf_hz": lpf_hz,
                    "limiter_mode": limiter_mode,
                    "write_replaygain": write_rg,
                    "generate_cue": gen_cue,
                    "filename_template": tpl,
                    "downmix_mode": downmix_mode,
                    "dc_block": dc_block,
                    "phase_invert": phase_invert,
                    "channel_map": channel_map,
                },
            )
        )

    def _enqueue_shrink_iso(self, iso_path: str):
        mode = self.var_batch_shrink.get()
        keep_stereo = True
        keep_mch = True
        use_dst = True
        suffix = "_dst"
        if mode == "Stereo Only":
            keep_mch = False
            suffix = "_stereo"
        elif mode == "MCH Only":
            keep_stereo = False
            suffix = "_mch"
        out_iso = os.path.splitext(iso_path)[0] + f"{suffix}.iso"
        self.batch_jobs.append(
            BatchJob(
                job_type="shrink",
                source=iso_path,
                output=out_iso,
                options={"keep_stereo": keep_stereo, "keep_mch": keep_mch, "use_dst": use_dst, "mode": mode},
            )
        )

    def _enqueue_2064_iso(self, iso_path: str):
        out_iso = os.path.splitext(iso_path)[0] + "_2048.iso"
        self.batch_jobs.append(
            BatchJob(
                job_type="clean2048",
                source=iso_path,
                output=out_iso,
                options={"mode": "2064B -> 2048B"},
            )
        )

    def _save_batch_queue(self):
        path = filedialog.asksaveasfilename(
            title="Save Batch Queue As",
            defaultextension=".sacdbatch",
            filetypes=[("SACD Batch Queue (*.sacdbatch)", "*.sacdbatch"), ("JSON (*.json)", "*.json")],
        )
        if not path:
            return
        payload = [
            {
                "job_type": j.job_type,
                "source": j.source,
                "output": j.output,
                "options": j.options,
                "status": "Pending" if j.status == "Running..." else j.status,
            }
            for j in self.batch_jobs
        ]
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
        self.var_batch_status.set(f"Saved {len(payload)} batch job(s) to {os.path.basename(path)}.")

    def _load_batch_queue(self):
        if self.batch_running:
            return
        path = filedialog.askopenfilename(
            title="Load Saved Batch Queue",
            filetypes=[("SACD Batch Queue (*.sacdbatch)", "*.sacdbatch"), ("JSON (*.json)", "*.json")],
        )
        if path:
            self._load_batch_queue_from(path)

    def _load_batch_queue_from(self, path: str):
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, list):
                raise ValueError("Invalid .sacdbatch format (expected a JSON list).")
            jobs: List[BatchJob] = []
            for item in raw:
                jobs.append(
                    BatchJob(
                        job_type=str(item["job_type"]),
                        source=str(item["source"]),
                        output=str(item["output"]),
                        options=dict(item.get("options") or {}),
                        status=str(item.get("status", "Pending")),
                    )
                )
            self.batch_jobs = jobs
            self._refresh_batch_tree()
            self.var_batch_status.set(f"Loaded {len(jobs)} job(s) from {os.path.basename(path)}.")
        except Exception as exc:
            messagebox.showerror("Batch Queue Load Failed", str(exc))

    def _batch_add_author_folder(self):
        folder = filedialog.askdirectory(title="Select Album Folder to Author")
        if folder:
            self._enqueue_author_folder(folder)
            self._refresh_batch_tree()
            self.var_batch_status.set(f"Queued album folder: {os.path.basename(folder)}")

    def _batch_add_parent_folder(self):
        parent = filedialog.askdirectory(title="Select Parent Folder Containing Multiple Album Subfolders")
        if not parent:
            return
        added = 0
        for name in sorted(os.listdir(parent)):
            sub = os.path.join(parent, name)
            if os.path.isdir(sub):
                has_audio = any(
                    os.path.splitext(f)[1].lower() in SUPPORTED_INPUT_EXTS
                    for f in os.listdir(sub)
                    if os.path.isfile(os.path.join(sub, f))
                )
                if has_audio:
                    self._enqueue_author_folder(sub)
                    added += 1
        self._refresh_batch_tree()
        if added:
            self.var_batch_status.set(f"Queued {added} album folder(s) from {os.path.basename(parent)}.")
        else:
            messagebox.showinfo("No Album Subfolders", "No subfolders containing supported audio or .cue files were found.")

    def _batch_add_extract_isos(self):
        paths = filedialog.askopenfilenames(
            title="Select SACD ISOs to Extract",
            filetypes=[("SACD ISO Image (*.iso)", "*.iso"), ("All Files", "*.*")],
        )
        if paths:
            for p in paths:
                self._enqueue_extract_iso(p)
            self._refresh_batch_tree()
            self.var_batch_status.set(f"Queued {len(paths)} ISO(s) for extraction.")

    def _batch_add_shrink_isos(self):
        paths = filedialog.askopenfilenames(
            title="Select SACD ISOs to Shrink / Re-author",
            filetypes=[("SACD ISO Image (*.iso)", "*.iso"), ("All Files", "*.*")],
        )
        if paths:
            for p in paths:
                self._enqueue_shrink_iso(p)
            self._refresh_batch_tree()
            self.var_batch_status.set(f"Queued {len(paths)} ISO(s) for shrink/re-authoring.")

    def _batch_add_2064_isos(self):
        paths = filedialog.askopenfilenames(
            title="Select Raw 2,064B SACD ISOs to Strip to 2,048B",
            filetypes=[("SACD ISO Image (*.iso)", "*.iso"), ("All Files", "*.*")],
        )
        if paths:
            for p in paths:
                self._enqueue_2064_iso(p)
            self._refresh_batch_tree()
            self.var_batch_status.set(f"Queued {len(paths)} raw ISO(s) for 2064B -> 2048B conversion.")

    def _batch_add_transcode_files(self):
        paths = filedialog.askopenfilenames(
            title="Select DSD128/256/512 or PCM Files to Transcode to DSD64",
            filetypes=[
                ("Audio Files (*.dsf, *.dff, *.wv, *.flac, *.wav, *.aiff, *.m4a)", "*.dsf *.dff *.wv *.flac *.wav *.aiff *.aif *.m4a"),
                ("All Files", "*.*"),
            ],
        )
        if not paths:
            return
        use_dsf = messagebox.askyesno(
            "DSD64 Container Format",
            "Transcode directly to .dsf?\n\n(Choose 'Yes' for .dsf, or 'No' for compressed WavPack DSD .wv)",
        )
        fmt = "dsf" if use_dsf else "wv"
        sdm_order = SDM_ORDER_GUI_MAP.get(self.var_batch_sdm.get(), "5th")
        dsd_preset = DSD_PRESET_GUI_MAP.get(self.var_batch_preset.get(), "balanced")
        for fp in paths:
            out_file = os.path.splitext(fp)[0] + f"_dsd64.{fmt}"
            self.batch_jobs.append(
                BatchJob(
                    job_type="transcode",
                    source=fp,
                    output=out_file,
                    options={"fmt": fmt, "sdm_order": sdm_order, "dsd_preset": dsd_preset},
                )
            )
        self._refresh_batch_tree()
        self.var_batch_status.set(f"Queued {len(paths)} file(s) for DSD64 (.{fmt}) transcoding.")

    def _browse_watch_dir(self):
        folder = filedialog.askdirectory(title="Select Watch Folder for Auto-Ingest")
        if not folder:
            return
        self.var_watch_dir.set(folder)
        self.settings["watch_folder"] = folder
        save_settings(self.settings)
        if self.watch_service is not None:
            self._toggle_watch_folder()
            self.var_watch_active.set(True)
            self._toggle_watch_folder()

    def _toggle_watch_folder(self):
        active = bool(self.var_watch_active.get())
        if active:
            wdir = self.var_watch_dir.get().strip()
            if not wdir or not os.path.isdir(wdir):
                self.var_watch_active.set(False)
                messagebox.showerror("Invalid Watch Folder", "Please select an existing folder to watch.")
                return
            if self.watch_service is not None:
                self.watch_service.stop()
                self.watch_service = None
            self.settings["watch_folder"] = wdir
            save_settings(self.settings)
            self.watch_service = WatchFolderService(
                wdir,
                on_item_ready=lambda p, k: self.after(0, self._on_watch_item, p, k),
            )
            self.watch_service.start()
            self.var_batch_status.set(f"Watching '{os.path.basename(wdir)}' for new ISOs & album folders...")
        else:
            if self.watch_service is not None:
                self.watch_service.stop()
                self.watch_service = None
            self.var_batch_status.set("Watch folder paused.")

    def _on_watch_item(self, path: str, kind: str):
        if kind == "iso":
            self._enqueue_extract_iso(path)
        else:
            self._enqueue_author_folder(path)
        self._refresh_batch_tree()
        self.var_batch_status.set(f"Watch Folder auto-queued {kind}: {os.path.basename(path)}")
        if not self.batch_running:
            self._start_batch_queue()

    def _batch_remove_selected(self):
        if self.batch_running:
            return
        for idx in sorted((int(i) for i in self.batch_tree.selection()), reverse=True):
            self.batch_jobs.pop(idx)
        self._refresh_batch_tree()

    def _batch_clear_done(self):
        if self.batch_running:
            return
        self.batch_jobs = [j for j in self.batch_jobs if not j.status.startswith("Done")]
        self._refresh_batch_tree()

    def _batch_clear_all(self):
        if self.batch_running:
            return
        self.batch_jobs.clear()
        self._refresh_batch_tree()

    def _refresh_batch_tree(self):
        self.batch_tree.delete(*self.batch_tree.get_children())
        for idx, job in enumerate(self.batch_jobs):
            tag = "even" if idx % 2 else "odd"
            if job.job_type == "author":
                t_label = "AUTHOR"
                codec = "DST" if job.options.get("use_dst") else "DSD64"
                opt_str = f"{codec} ({job.options.get('sdm_order', '5th')}, {job.options.get('dsd_preset', 'balanced')})"
            elif job.job_type == "extract":
                t_label = "EXTRACT"
                fmt = job.options.get("fmt", "dsf").upper()
                extra = ""
                if fmt in ("FLAC", "WAV", "WAV32F", "DXD", "ALAC", "AIFF"):
                    g = job.options.get("pcm_gain_db", 0.0)
                    lpf = job.options.get("pcm_lpf_hz")
                    lim = job.options.get("limiter_mode", "off")
                    rk = job.options.get("pcm_rate", 88200) / 1000.0
                    extra = f" {rk:g}k +{g:g}dB" + (f" LPF {lpf//1000}k" if lpf else "") + (f" [{lim}]" if lim != "off" else "")
                if job.options.get("write_replaygain") and fmt in ("FLAC", "WV"):
                    extra += " +RG"
                opt_str = f"{fmt} ({job.options.get('area', 'auto')}){extra}"
            elif job.job_type == "transcode":
                t_label = "TRANSCODE"
                opt_str = (
                    f"DSD64 .{job.options.get('fmt', 'dsf').upper()} "
                    f"({job.options.get('sdm_order', '5th')}, {job.options.get('dsd_preset', 'balanced')})"
                )
            elif job.job_type == "clean2048":
                t_label = "2064→2048"
                opt_str = "Strip headers/EDC"
            else:
                t_label = "SHRINK"
                opt_str = job.options.get("mode", "DST Compress")

            self.batch_tree.insert(
                "", "end", iid=str(idx), tags=(tag,),
                values=(
                    f"{idx + 1:02d}",
                    t_label,
                    os.path.basename(job.source),
                    os.path.basename(job.output),
                    opt_str,
                    job.status,
                ),
            )

    def _cancel_batch_queue(self):
        if self.batch_running:
            self.batch_cancel.set()
            self.var_batch_status.set("Cancelling batch queue...")

    def _run_single_author_folder(self, job: BatchJob, prog_cb):
        folder = job.source
        cues = sorted(
            os.path.join(folder, f)
            for f in os.listdir(folder)
            if os.path.splitext(f)[1].lower() == ".cue"
        )
        tracks: List[DsdTrack] = []
        if cues:
            for c in cues:
                tracks.extend(probe_cue_tracks(c))
        else:
            files = sorted(
                os.path.join(folder, f)
                for f in os.listdir(folder)
                if os.path.splitext(f)[1].lower() in SUPPORTED_AUDIO_EXTS
            )
            for fp in files:
                tracks.append(probe_dsd_track(fp))

        stereo = [t for t in tracks if t.channels == 2]
        mch = [t for t in tracks if t.channels > 2]
        if not stereo and not mch:
            raise ValueError("No supported audio tracks found in folder.")

        all_t = stereo + mch
        album_title = next((t.album for t in all_t if t.album), os.path.basename(folder))
        album_artist = next((t.album_artist or t.artist for t in all_t if t.album_artist or t.artist), "Unknown Artist")
        year = next((t.year for t in all_t if t.year), 2026)
        genre = next((t.genre for t in all_t if t.genre), "")

        build_sacd_iso(
            tracks=stereo or None,
            mch_tracks=mch or None,
            output_iso_path=job.output,
            album_title=album_title,
            album_artist=album_artist,
            year=year,
            genre=genre,
            use_dst=bool(job.options.get("use_dst", False)),
            progress_cb=prog_cb,
            cancel_event=self.batch_cancel,
            gapless=bool(job.options.get("gapless", True)),
            sdm_order=job.options.get("sdm_order", "5th"),
            dsd_preset=job.options.get("dsd_preset", "balanced"),
            workers=self._workers(),
        )

    def _start_batch_queue(self):
        if self.batch_running:
            return
        pending = [j for j in self.batch_jobs if not j.status.startswith("Done")]
        if not pending:
            messagebox.showinfo("Queue Empty", "Add one or more Author, Extract, Shrink, 2064->2048, or Transcode jobs first.")
            return

        self.batch_running = True
        self.batch_cancel.clear()
        self.btn_batch_start.configure(state="disabled", text="Running Queue...")
        self.btn_batch_cancel.configure(state="normal")
        self.batch_progress.set(0)
        workers = self._workers()

        def worker():
            total_jobs = len(self.batch_jobs)
            ok_count = 0
            fail_count = 0
            cancelled = False

            for idx, job in enumerate(self.batch_jobs):
                if job.status.startswith("Done"):
                    ok_count += 1
                    continue
                if self.batch_cancel.is_set():
                    cancelled = True
                    break

                job.status = "Running..."
                self.after(0, self._refresh_batch_tree)

                def sub_prog(step, tot, msg, j_idx=idx):
                    frac = (j_idx + (step / max(1, tot))) / max(1, total_jobs)
                    self.after(0, lambda f=frac, m=msg: (
                        self.batch_progress.set(f),
                        self.var_batch_status.set(f"[Job {j_idx + 1}/{total_jobs}] {m}"),
                    ))

                try:
                    if job.job_type == "author":
                        self._run_single_author_folder(job, sub_prog)
                    elif job.job_type == "extract":
                        disc = inspect_sacd_iso(job.source)
                        if not disc.areas:
                            raise ValueError("No playable audio areas in ISO.")
                        pref = job.options.get("area", "auto")
                        area = disc.areas[0]
                        if pref == "stereo":
                            area = next((a for a in disc.areas if not a.is_multichannel), area)
                        elif pref == "multichannel":
                            area = next((a for a in disc.areas if a.is_multichannel), area)
                        extract_sacd_tracks(
                            disc=disc,
                            area=area,
                            tracks=area.tracks,
                            output_dir=job.output,
                            fmt=job.options.get("fmt", "dsf"),
                            pcm_rate=job.options.get("pcm_rate", 88200),
                            generate_cue=job.options.get("generate_cue", True),
                            progress_cb=sub_prog,
                            cancel_event=self.batch_cancel,
                            pcm_gain_db=job.options.get("pcm_gain_db", 0.0),
                            pcm_lpf_hz=job.options.get("pcm_lpf_hz", None),
                            limiter_mode=job.options.get("limiter_mode", "off"),
                            filename_template=job.options.get("filename_template", DEFAULT_FILENAME_TEMPLATE),
                            write_replaygain=bool(job.options.get("write_replaygain", False)),
                            downmix_mode=job.options.get("downmix_mode", "off"),
                            dc_block=bool(job.options.get("dc_block", False)),
                            phase_invert=bool(job.options.get("phase_invert", False)),
                            channel_map=job.options.get("channel_map", "default"),
                            workers=workers,
                        )
                    elif job.job_type == "transcode":
                        fmt_t = job.options.get("fmt", "dsf")
                        sub_prog(0, 1, f"Transcoding {os.path.basename(job.source)} -> DSD64 (.{fmt_t})...")
                        transcode_high_dsd_to_file(
                            src_path=job.source,
                            out_path=job.output,
                            fmt=fmt_t,
                            sdm_order=job.options.get("sdm_order", "5th"),
                            dsd_preset=job.options.get("dsd_preset", "balanced"),
                            workers=workers,
                        )
                        sub_prog(1, 1, f"Transcoded {os.path.basename(job.output)}")
                    elif job.job_type == "clean2048":
                        convert_2064_to_2048_iso(
                            src_iso_path=job.source,
                            out_iso_path=job.output,
                            progress_cb=sub_prog,
                            cancel_event=self.batch_cancel,
                        )
                    elif job.job_type == "shrink":
                        reauthor_sacd_iso(
                            src_iso_path=job.source,
                            out_iso_path=job.output,
                            keep_stereo=job.options.get("keep_stereo", True),
                            keep_mch=job.options.get("keep_mch", True),
                            use_dst=job.options.get("use_dst", True),
                            progress_cb=sub_prog,
                            cancel_event=self.batch_cancel,
                            workers=workers,
                        )
                    job.status = "Done"
                    ok_count += 1
                except (BuildCancelledError, ExtractCancelledError):
                    job.status = "Cancelled"
                    cancelled = True
                    self.after(0, self._refresh_batch_tree)
                    break
                except Exception as exc:
                    job.status = f"Error: {str(exc)[:48]}"
                    fail_count += 1
                self.after(0, self._refresh_batch_tree)

            self.after(0, lambda: self._on_batch_done(ok_count, fail_count, cancelled))

        threading.Thread(target=worker, daemon=True).start()

    def _on_batch_done(self, ok_count: int, fail_count: int, cancelled: bool):
        self.batch_running = False
        self.btn_batch_start.configure(state="normal", text="Start Batch Queue")
        self.btn_batch_cancel.configure(state="disabled")
        self._refresh_batch_tree()
        if cancelled:
            self.var_batch_status.set(f"Batch queue cancelled ({ok_count} completed, {fail_count} failed).")
        else:
            self.batch_progress.set(1.0)
            self.var_batch_status.set(f"Batch queue finished: {ok_count} completed, {fail_count} failed.")
            messagebox.showinfo(
                "Batch Queue Complete",
                f"Batch processing finished.\nCompleted: {ok_count}\nFailed: {fail_count}",
            )


if __name__ == "__main__":
    app = SacdBuilderApp()
    app.mainloop()
