"""Expert Workspace DSD128+ / High-Res PCM -> DSD64 Mastering Transcoder tab mixin."""

import os
import threading
from tkinter import filedialog, messagebox, ttk
from typing import List

import customtkinter as ctk

from sacd_studio.core.dsd_reader import (
    load_sdm_profile,
    probe_dsd_track,
    transcode_high_dsd_to_file,
)
from sacd_studio.services.tools_manager import save_settings
from sacd_studio.ui.theme import (
    ACCENT,
    ACCENT_HOVER,
    BADGE_FG,
    BG_CARD,
    BG_INPUT,
    BG_TABLE,
    BG_TABLE_ALT,
    BORDER,
    BTN_DANGER,
    BTN_DANGER_HOVER,
    BTN_SEC,
    BTN_SEC_HOVER,
    CH_MAP_GUI_MAP,
    DEEMPH_MODE_GUI_MAP,
    DSD_PRESET_GUI_MAP,
    HDCD_MODE_GUI_MAP,
    PRE_SDM_LIMITER_GUI_MAP,
    SDM_DITHER_GUI_MAP,
    SDM_ORDER_GUI_MAP,
    SUPPORTED_AUDIO_EXTS,
    TARGET_LUFS_GUI_MAP,
    TEXT_DANGER,
    TEXT_DIM,
    TEXT_MAIN,
    TEXT_MUTED,
    _fmt_channels,
    _fmt_duration,
    _open_folder_in_explorer,
)

TC_FMT_GUI_MAP = {"DSF (.dsf)": "dsf", "WavPack (.wv)": "wv"}
TC_GAIN_GUI_MAP = {
    "0 dB": 0.0,
    "-1 dB": -1.0,
    "-2 dB": -2.0,
    "-3 dB": -3.0,
    "-4 dB": -4.0,
    "-6 dB (SACD Ref)": -6.0,
    "-9 dB": -9.0,
    "-12 dB": -12.0,
    "+3 dB": 3.0,
    "+6 dB": 6.0,
}


class TranscodeTabMixin:
    """Expert Workspace tab for batch transcoding DSD128+ / Hi-Res PCM to DSD64."""

    def _build_transcode_view(self, parent) -> ctk.CTkFrame:
        page = ctk.CTkFrame(parent, fg_color="transparent")
        page.columnconfigure(0, weight=1)
        page.rowconfigure(2, weight=1)

        # Header
        header = ctk.CTkFrame(page, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=20, pady=(16, 10))
        header.columnconfigure(0, weight=1)
        ctk.CTkLabel(
            header,
            text="DSD128+ → DSD64 Mastering Transcoder",
            font=ctk.CTkFont(family="Segoe UI", size=20, weight="bold"),
            text_color=TEXT_MAIN,
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            header,
            text="Convert high-rate DSD (DSD128–512) or hi-res PCM / HDCD / Pre-Emphasis audio to SACD-compliant DSD64",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=TEXT_MUTED,
        ).grid(row=1, column=0, sticky="w", pady=(2, 0))

        # Toolbar card
        tb_card = ctk.CTkFrame(page, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        tb_card.grid(row=1, column=0, sticky="ew", padx=20, pady=(0, 12))
        tb_card.columnconfigure(4, weight=1)

        ctk.CTkButton(
            tb_card, text="+ Add Files", width=102, height=32, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._tc_add_files,
        ).grid(row=0, column=0, padx=(14, 6), pady=10)
        ctk.CTkButton(
            tb_card, text="+ Folder", width=92, height=32, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            command=self._tc_add_folder,
        ).grid(row=0, column=1, padx=4, pady=10)
        ctk.CTkButton(
            tb_card, text="Remove", width=82, height=32, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            command=self._tc_remove_selected,
        ).grid(row=0, column=2, padx=4, pady=10)
        ctk.CTkButton(
            tb_card, text="Clear", width=74, height=32, corner_radius=8,
            fg_color=BTN_DANGER, hover_color=BTN_DANGER_HOVER, text_color=TEXT_DANGER,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            command=self._tc_clear_files,
        ).grid(row=0, column=3, padx=4, pady=10)

        self.var_tc_count = getattr(self, "var_tc_count", None) or ctk.StringVar(value="0 file(s) queued")
        ctk.CTkLabel(
            tb_card,
            textvariable=self.var_tc_count,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            text_color=BADGE_FG,
            anchor="e",
        ).grid(row=0, column=4, sticky="e", padx=(8, 16), pady=10)

        # Queued Files Treeview card
        tbl_card = ctk.CTkFrame(page, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        tbl_card.grid(row=2, column=0, sticky="nsew", padx=20, pady=(0, 12))
        tbl_card.columnconfigure(0, weight=1)
        tbl_card.rowconfigure(0, weight=1)

        tc_wrap = ctk.CTkFrame(tbl_card, fg_color=BG_TABLE, corner_radius=8, border_width=1, border_color=BORDER)
        tc_wrap.grid(row=0, column=0, sticky="nsew", padx=12, pady=12)
        tc_wrap.columnconfigure(0, weight=1)
        tc_wrap.rowconfigure(0, weight=1)

        cols = ("num", "file", "rate", "ch", "dur", "fmt")
        self.transcode_tree = ttk.Treeview(
            tc_wrap, columns=cols, show="headings", selectmode="extended", style="Studio.Treeview"
        )
        self.transcode_tree.heading("num", text="#")
        self.transcode_tree.heading("file", text="Source File")
        self.transcode_tree.heading("rate", text="Sample Rate")
        self.transcode_tree.heading("ch", text="Channels")
        self.transcode_tree.heading("dur", text="Duration")
        self.transcode_tree.heading("fmt", text="Codec / Path")

        self.transcode_tree.column("num", width=44, anchor="center", stretch=False)
        self.transcode_tree.column("file", width=260, anchor="w")
        self.transcode_tree.column("rate", width=110, anchor="center", stretch=False)
        self.transcode_tree.column("ch", width=95, anchor="center", stretch=False)
        self.transcode_tree.column("dur", width=80, anchor="e", stretch=False)
        self.transcode_tree.column("fmt", width=240, anchor="w")

        self.transcode_tree.tag_configure("odd", background=BG_TABLE)
        self.transcode_tree.tag_configure("even", background=BG_TABLE_ALT)

        tc_scroll = ttk.Scrollbar(tc_wrap, orient="vertical", command=self.transcode_tree.yview, style="Studio.Vertical.TScrollbar")
        self.transcode_tree.configure(yscrollcommand=tc_scroll.set)
        self.transcode_tree.grid(row=0, column=0, sticky="nsew", padx=(2, 0), pady=2)
        tc_scroll.grid(row=0, column=1, sticky="ns", pady=2, padx=(0, 2))

        # Output & Mastering DSP Settings Card
        out_card = ctk.CTkFrame(page, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=12)
        out_card.grid(row=3, column=0, sticky="ew", padx=20, pady=(0, 16))
        out_card.columnconfigure(0, weight=1)

        # Row 0: Output Folder
        r0 = ctk.CTkFrame(out_card, fg_color="transparent")
        r0.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 6))
        r0.columnconfigure(1, weight=1)
        ctk.CTkLabel(
            r0, text="Output Folder:", font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            text_color=TEXT_MAIN, width=102, anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=(0, 8))
        self.ent_tc_outdir = ctk.CTkEntry(
            r0, textvariable=self.var_tc_outdir, height=30,
            fg_color=BG_INPUT, border_color=BORDER, text_color=TEXT_MAIN,
            placeholder_text="Leave blank to save beside each source file (*_dsd64.dsf / .wv)...",
            font=ctk.CTkFont(family="Segoe UI", size=12),
        )
        self.ent_tc_outdir.grid(row=0, column=1, sticky="ew", padx=(0, 8))
        ctk.CTkButton(
            r0, text="Browse...", width=86, height=30, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            command=self._tc_browse_outdir,
        ).grid(row=0, column=2, sticky="e")

        # Row 1: Target Format + SDM Order + Dither + Resampler Preset
        r1 = ctk.CTkFrame(out_card, fg_color="transparent")
        r1.grid(row=1, column=0, sticky="ew", padx=16, pady=(2, 4))
        ctk.CTkLabel(r1, text="Target:", font=ctk.CTkFont(size=12), text_color=TEXT_MUTED).pack(side="left", padx=(0, 6))
        self.opt_tc_fmt = ctk.CTkOptionMenu(
            r1, variable=self.var_tc_fmt, values=list(TC_FMT_GUI_MAP.keys()), width=128, height=28,
            fg_color=BG_INPUT, button_color=BTN_SEC, button_hover_color=BTN_SEC_HOVER,
            font=ctk.CTkFont(size=12),
        )
        self.opt_tc_fmt.pack(side="left", padx=(0, 12))

        ctk.CTkLabel(r1, text="SDM Order:", font=ctk.CTkFont(size=12), text_color=TEXT_MUTED).pack(side="left", padx=(0, 6))
        self.opt_tc_sdm = ctk.CTkOptionMenu(
            r1, variable=self.var_tc_sdm_order, values=list(SDM_ORDER_GUI_MAP.keys()), width=148, height=28,
            fg_color=BG_INPUT, button_color=BTN_SEC, button_hover_color=BTN_SEC_HOVER,
            font=ctk.CTkFont(size=12), command=self._on_tc_sdm_order_change,
        )
        self.opt_tc_sdm.pack(side="left", padx=(0, 12))

        ctk.CTkLabel(r1, text="Dither:", font=ctk.CTkFont(size=12), text_color=TEXT_MUTED).pack(side="left", padx=(0, 6))
        self.opt_tc_dither = ctk.CTkOptionMenu(
            r1, variable=self.var_tc_sdm_dither, values=list(SDM_DITHER_GUI_MAP.keys()), width=116, height=28,
            fg_color=BG_INPUT, button_color=BTN_SEC, button_hover_color=BTN_SEC_HOVER,
            font=ctk.CTkFont(size=12),
        )
        self.opt_tc_dither.pack(side="left", padx=(0, 12))

        ctk.CTkLabel(r1, text="Resampler:", font=ctk.CTkFont(size=12), text_color=TEXT_MUTED).pack(side="left", padx=(0, 6))
        self.opt_tc_preset = ctk.CTkOptionMenu(
            r1, variable=self.var_tc_dsd_preset, values=list(DSD_PRESET_GUI_MAP.keys()), width=136, height=28,
            fg_color=BG_INPUT, button_color=BTN_SEC, button_hover_color=BTN_SEC_HOVER,
            font=ctk.CTkFont(size=12),
        )
        self.opt_tc_preset.pack(side="left")

        # Row 2: Mastering DSP (Pre-SDM Limiter, Target LUFS, HDCD, De-Emphasis, Gain, Signal Checks)
        r2 = ctk.CTkFrame(out_card, fg_color="transparent")
        r2.grid(row=2, column=0, sticky="ew", padx=16, pady=(2, 4))
        ctk.CTkLabel(r2, text="Pre-SDM:", font=ctk.CTkFont(size=12), text_color=TEXT_MUTED).pack(side="left", padx=(0, 5))
        self.opt_tc_limiter = ctk.CTkOptionMenu(
            r2, variable=self.var_tc_pre_sdm_limiter, values=list(PRE_SDM_LIMITER_GUI_MAP.keys()),
            width=142, height=28, fg_color=BG_INPUT, button_color=BTN_SEC, button_hover_color=BTN_SEC_HOVER,
            font=ctk.CTkFont(size=12),
        )
        self.opt_tc_limiter.pack(side="left", padx=(0, 10))

        ctk.CTkLabel(r2, text="Target LUFS:", font=ctk.CTkFont(size=12), text_color=TEXT_MUTED).pack(side="left", padx=(0, 5))
        self.opt_tc_lufs = ctk.CTkOptionMenu(
            r2, variable=self.var_tc_target_lufs, values=list(TARGET_LUFS_GUI_MAP.keys()),
            width=126, height=28, fg_color=BG_INPUT, button_color=BTN_SEC, button_hover_color=BTN_SEC_HOVER,
            font=ctk.CTkFont(size=12),
        )
        self.opt_tc_lufs.pack(side="left", padx=(0, 10))

        ctk.CTkLabel(r2, text="HDCD:", font=ctk.CTkFont(size=12), text_color=TEXT_MUTED).pack(side="left", padx=(0, 5))
        self.opt_tc_hdcd = ctk.CTkOptionMenu(
            r2, variable=self.var_tc_hdcd, values=list(HDCD_MODE_GUI_MAP.keys()),
            width=128, height=28, fg_color=BG_INPUT, button_color=BTN_SEC, button_hover_color=BTN_SEC_HOVER,
            font=ctk.CTkFont(size=12),
        )
        self.opt_tc_hdcd.pack(side="left", padx=(0, 10))

        ctk.CTkLabel(r2, text="De-Emph:", font=ctk.CTkFont(size=12), text_color=TEXT_MUTED).pack(side="left", padx=(0, 5))
        self.opt_tc_deemph = ctk.CTkOptionMenu(
            r2, variable=self.var_tc_deemph, values=list(DEEMPH_MODE_GUI_MAP.keys()),
            width=126, height=28, fg_color=BG_INPUT, button_color=BTN_SEC, button_hover_color=BTN_SEC_HOVER,
            font=ctk.CTkFont(size=12),
        )
        self.opt_tc_deemph.pack(side="left")

        # Row 3: Signal conditioning & Gain
        r3 = ctk.CTkFrame(out_card, fg_color="transparent")
        r3.grid(row=3, column=0, sticky="ew", padx=16, pady=(2, 6))
        self.chk_tc_dc = ctk.CTkCheckBox(
            r3, text="DC Block", variable=self.var_tc_dc_block, height=24, font=ctk.CTkFont(size=12),
        )
        self.chk_tc_dc.pack(side="left", padx=(0, 14))
        self.chk_tc_phase = ctk.CTkCheckBox(
            r3, text="Invert Phase", variable=self.var_tc_phase_invert, height=24, font=ctk.CTkFont(size=12),
        )
        self.chk_tc_phase.pack(side="left", padx=(0, 14))
        ctk.CTkLabel(r3, text="Ch Map:", font=ctk.CTkFont(size=12), text_color=TEXT_MUTED).pack(side="left", padx=(0, 5))
        self.opt_tc_chmap = ctk.CTkOptionMenu(
            r3, variable=self.var_tc_ch_map, values=list(CH_MAP_GUI_MAP.keys()),
            width=142, height=28, fg_color=BG_INPUT, button_color=BTN_SEC, button_hover_color=BTN_SEC_HOVER,
            font=ctk.CTkFont(size=12),
        )
        self.opt_tc_chmap.pack(side="left", padx=(0, 12))
        ctk.CTkLabel(r3, text="Gain:", font=ctk.CTkFont(size=12), text_color=TEXT_MUTED).pack(side="left", padx=(0, 5))
        self.opt_tc_gain = ctk.CTkOptionMenu(
            r3, variable=self.var_tc_gain, values=list(TC_GAIN_GUI_MAP.keys()),
            width=92, height=28, fg_color=BG_INPUT, button_color=BTN_SEC, button_hover_color=BTN_SEC_HOVER,
            font=ctk.CTkFont(size=12),
        )
        self.opt_tc_gain.pack(side="left")

        # Row 4: Progress bar + action buttons
        act_row = ctk.CTkFrame(out_card, fg_color="transparent")
        act_row.grid(row=4, column=0, sticky="ew", padx=16, pady=(2, 4))
        act_row.columnconfigure(0, weight=1)

        self.tc_progress = ctk.CTkProgressBar(act_row, height=12, progress_color=ACCENT)
        self.tc_progress.set(0.0)
        self.tc_progress.grid(row=0, column=0, sticky="ew", padx=(0, 12))

        self.btn_tc_open_out = ctk.CTkButton(
            act_row, text="Open Folder", width=98, height=34, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(size=12),
            command=self._tc_open_outdir,
        )
        self.btn_tc_open_out.grid(row=0, column=1, padx=(0, 8))

        self.btn_tc_cancel = ctk.CTkButton(
            act_row, text="Cancel", width=80, height=34, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(size=12),
            state="disabled", command=self._tc_cancel,
        )
        self.btn_tc_cancel.grid(row=0, column=2, padx=(0, 8))

        self.btn_tc_start = ctk.CTkButton(
            act_row, text="Transcode to DSD64", width=164, height=34, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            command=self._tc_start,
        )
        self.btn_tc_start.grid(row=0, column=3)

        # Row 5: Status line
        ctk.CTkLabel(
            out_card, textvariable=self.var_tc_status, font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=TEXT_MUTED, anchor="w",
        ).grid(row=5, column=0, sticky="ew", padx=16, pady=(0, 10))

        self._refresh_transcode_tree()
        return page

    def _on_tc_sdm_order_change(self, val: str):
        if val == "Custom JSON...":
            p = filedialog.askopenfilename(
                title="Load Custom SDM JSON Coefficients Profile",
                filetypes=[("SDM JSON Profile (*.json)", "*.json"), ("All Files", "*.*")],
            )
            if p:
                try:
                    prof = load_sdm_profile(p)
                    self.tc_custom_sdm_profile = prof
                    self.custom_sdm_profile = prof
                    self.var_custom_sdm_path.set(p)
                    self.settings["custom_sdm_profile"] = p
                    save_settings(self.settings)
                    self.var_tc_status.set(f"Loaded custom {prof['order']}-order SDM profile: {prof['name']}")
                except Exception as exc:
                    messagebox.showerror("Invalid SDM Profile", str(exc))
                    self.var_tc_sdm_order.set("7th-Order CRFB")
            elif getattr(self, "tc_custom_sdm_profile", None) is None and getattr(self, "custom_sdm_profile", None) is None:
                self.var_tc_sdm_order.set("7th-Order CRFB")

    def _tc_append_paths(self, paths: List[str]):
        if self.transcoding:
            return
        existing = {item["path"] for item in self.transcode_items}
        added = 0
        for raw_p in paths:
            p = os.path.abspath(raw_p)
            if os.path.isdir(p):
                for root, _dirs, files in os.walk(p):
                    for fn in sorted(files):
                        fp = os.path.abspath(os.path.join(root, fn))
                        ext = os.path.splitext(fp)[1].lower()
                        if ext in SUPPORTED_AUDIO_EXTS and fp not in existing:
                            try:
                                trk = probe_dsd_track(fp)
                                self.transcode_items.append({
                                    "path": fp,
                                    "title": trk.title or os.path.basename(fp),
                                    "rate": f"{trk.sample_rate:,} Hz",
                                    "channels": _fmt_channels(trk.channels),
                                    "duration": _fmt_duration(trk.duration_seconds),
                                    "fmt": f"{os.path.splitext(fp)[1].lstrip('.').upper()}  •  {os.path.dirname(fp)}",
                                })
                                existing.add(fp)
                                added += 1
                            except Exception:
                                pass
            elif os.path.isfile(p):
                ext = os.path.splitext(p)[1].lower()
                if ext in SUPPORTED_AUDIO_EXTS and p not in existing:
                    try:
                        trk = probe_dsd_track(p)
                        self.transcode_items.append({
                            "path": p,
                            "title": trk.title or os.path.basename(p),
                            "rate": f"{trk.sample_rate:,} Hz",
                            "channels": _fmt_channels(trk.channels),
                            "duration": _fmt_duration(trk.duration_seconds),
                            "fmt": f"{ext.lstrip('.').upper()}  •  {os.path.dirname(p)}",
                        })
                        existing.add(p)
                        added += 1
                    except Exception as exc:
                        messagebox.showwarning("Unsupported Audio File", f"Could not probe {os.path.basename(p)}:\n{exc}")
        if added:
            self._refresh_transcode_tree()
            self.var_tc_status.set(f"Queued {added} file(s) for DSD64 mastering transcode.")

    def _tc_add_files(self):
        if self.transcoding:
            return
        paths = filedialog.askopenfilenames(
            title="Select DSD128+ or Hi-Res PCM Files to Transcode",
            filetypes=[
                ("Audio Files", "*.dsf *.dff *.wv *.flac *.wav *.aiff *.aif *.m4a *.ape *.ofr"),
                ("All Files", "*.*"),
            ],
        )
        if paths:
            self._tc_append_paths(list(paths))

    def _tc_add_folder(self):
        if self.transcoding:
            return
        folder = filedialog.askdirectory(title="Select Folder Containing Audio Files")
        if folder:
            self._tc_append_paths([folder])

    def _tc_remove_selected(self):
        if self.transcoding:
            return
        sel = [int(i) for i in self.transcode_tree.selection() if i.isdigit()]
        if not sel:
            return
        for idx in sorted(sel, reverse=True):
            if 0 <= idx < len(self.transcode_items):
                self.transcode_items.pop(idx)
        self._refresh_transcode_tree()

    def _tc_clear_files(self):
        if self.transcoding:
            return
        self.transcode_items.clear()
        self._refresh_transcode_tree()
        self.tc_progress.set(0.0)
        self.var_tc_status.set("Queue cleared.")

    def _refresh_transcode_tree(self):
        self.transcode_tree.delete(*self.transcode_tree.get_children())
        for idx, item in enumerate(self.transcode_items):
            tag = "even" if idx % 2 else "odd"
            self.transcode_tree.insert(
                "",
                "end",
                iid=str(idx),
                tags=(tag,),
                values=(
                    f"{idx + 1:02d}",
                    item["title"],
                    item["rate"],
                    item["channels"],
                    item["duration"],
                    item["fmt"],
                ),
            )
        self.var_tc_count.set(f"{len(self.transcode_items)} file(s) queued")

    def _tc_browse_outdir(self):
        folder = filedialog.askdirectory(title="Select Output Folder for Transcoded DSD64 Files")
        if folder:
            self.var_tc_outdir.set(folder)

    def _tc_open_outdir(self):
        out_dir = self.var_tc_outdir.get().strip()
        if not out_dir and self.transcode_items:
            out_dir = os.path.dirname(self.transcode_items[0]["path"])
        if out_dir and os.path.isdir(out_dir):
            _open_folder_in_explorer(out_dir)

    def _tc_cancel(self):
        self.transcode_cancel.set()
        self.var_tc_status.set("Cancelling transcode after current file completes...")

    def _tc_start(self):
        if self.transcoding:
            return
        if not self.transcode_items:
            messagebox.showinfo("No Files Queued", "Add one or more DSD128+ or hi-res PCM files first.")
            return

        fmt = TC_FMT_GUI_MAP.get(self.var_tc_fmt.get(), "dsf")
        ext = f".{fmt}"
        out_dir = self.var_tc_outdir.get().strip()
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)

        sdm_order = SDM_ORDER_GUI_MAP.get(self.var_tc_sdm_order.get(), "7th")
        custom_prof = getattr(self, "tc_custom_sdm_profile", None) or getattr(self, "custom_sdm_profile", None)
        if sdm_order == "custom" and not custom_prof:
            messagebox.showwarning("Missing Custom Profile", "Please choose a custom SDM JSON profile first.")
            return
        sdm_dither = SDM_DITHER_GUI_MAP.get(self.var_tc_sdm_dither.get(), "tpdf")
        dsd_preset = DSD_PRESET_GUI_MAP.get(self.var_tc_dsd_preset.get(), "archival")
        pre_sdm_limiter = PRE_SDM_LIMITER_GUI_MAP.get(self.var_tc_pre_sdm_limiter.get(), "off")
        target_lufs = TARGET_LUFS_GUI_MAP.get(self.var_tc_target_lufs.get(), None)
        hdcd_mode = HDCD_MODE_GUI_MAP.get(self.var_tc_hdcd.get(), "off")
        deemph_mode = DEEMPH_MODE_GUI_MAP.get(self.var_tc_deemph.get(), "off")
        dc_block = bool(self.var_tc_dc_block.get())
        phase_invert = bool(self.var_tc_phase_invert.get())
        ch_map = CH_MAP_GUI_MAP.get(self.var_tc_ch_map.get(), "default")
        gain_db = TC_GAIN_GUI_MAP.get(self.var_tc_gain.get(), 0.0)
        workers = self._workers()

        items = [dict(x) for x in self.transcode_items]
        self.transcoding = True
        self.transcode_cancel.clear()
        self.btn_tc_start.configure(state="disabled")
        self.btn_tc_cancel.configure(state="normal")
        self.tc_progress.set(0.0)
        self.var_tc_status.set(f"Transcoding 0 / {len(items)} file(s) to DSD64 ({fmt.upper()})...")

        def worker():
            ok_count = 0
            try:
                total = len(items)
                for idx, item in enumerate(items):
                    if self.transcode_cancel.is_set():
                        self.after(0, lambda: self.var_tc_status.set(f"Transcode cancelled ({ok_count}/{total} completed)."))
                        return
                    src_p = item["path"]
                    base = os.path.splitext(os.path.basename(src_p))[0]
                    dst_dir = out_dir or os.path.dirname(src_p)
                    out_p = os.path.join(dst_dir, f"{base}_dsd64{ext}")
                    if os.path.abspath(out_p) == os.path.abspath(src_p):
                        out_p = os.path.join(dst_dir, f"{base}_dsd64_out{ext}")
                    self.after(
                        0,
                        lambda i=idx, tot=total, nm=os.path.basename(src_p): (
                            self.tc_progress.set(i / max(1, tot)),
                            self.var_tc_status.set(f"Transcoding ({i + 1}/{tot}): {nm}"),
                        ),
                    )
                    transcode_high_dsd_to_file(
                        src_p,
                        out_p,
                        fmt=fmt,
                        sdm_order=sdm_order,
                        sdm_dither=sdm_dither,
                        dsd_preset=dsd_preset,
                        custom_profile=custom_prof if sdm_order == "custom" else None,
                        workers=workers,
                        dc_block=dc_block,
                        phase_invert=phase_invert,
                        channel_map=ch_map,
                        pre_sdm_limiter=pre_sdm_limiter,
                        hdcd_mode=hdcd_mode,
                        deemphasis_mode=deemph_mode,
                        gain_db=gain_db,
                        target_lufs=target_lufs,
                    )
                    ok_count += 1
                    self.after(0, lambda done_c=ok_count, tot=total: self.tc_progress.set(done_c / max(1, tot)))
                self.after(
                    0,
                    lambda tot=total: self.var_tc_status.set(f"Completed {tot} / {tot} DSD64 file(s)!"),
                )
            except Exception as exc:
                self.after(
                    0,
                    lambda err=str(exc): (
                        self.var_tc_status.set(f"Transcode failed: {err}"),
                        messagebox.showerror("Transcode Failed", err),
                    ),
                )
            finally:
                def _done():
                    self.transcoding = False
                    self.btn_tc_start.configure(state="normal")
                    self.btn_tc_cancel.configure(state="disabled")
                self.after(0, _done)

        threading.Thread(target=worker, daemon=True).start()
