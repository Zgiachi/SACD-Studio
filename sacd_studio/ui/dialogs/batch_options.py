"""Categorized Batch Job & Watch Folder Settings modal dialog with hover tooltips."""

import customtkinter as ctk

from sacd_studio.ui.dialogs.authoring_dsp import attach_tooltip
from sacd_studio.ui.theme import (
    ACCENT,
    ACCENT_HOVER,
    BADGE_FG,
    BG_APP,
    BG_CARD,
    BORDER,
    BTN_SEC,
    BTN_SEC_HOVER,
    DSD_PRESET_GUI_MAP,
    EXPERT_EXT_FMTS,
    PCM_LIMITER_MAP,
    SDM_ORDER_GUI_MAP,
    TEXT_DIM,
    TEXT_MAIN,
    TEXT_MUTED,
)


class BatchOptionsDialog(ctk.CTkToplevel):
    """Categorized Batch Queue & Watch Folder Settings window."""

    def __init__(self, parent, app_ref):
        super().__init__(parent)
        self.app_ref = app_ref
        self.title("Batch Queue & Watch Folder Settings")
        self.geometry("680x620")
        self.minsize(620, 540)
        self.configure(fg_color=BG_APP)
        self.transient(parent)
        self.grab_set()

        root = ctk.CTkFrame(self, fg_color="transparent")
        root.pack(fill="both", expand=True, padx=18, pady=16)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)

        hdr = ctk.CTkFrame(root, fg_color="transparent")
        hdr.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        hdr.columnconfigure(0, weight=1)
        ctk.CTkLabel(
            hdr,
            text="Batch Queue & Watch Folder Settings",
            font=ctk.CTkFont(family="Segoe UI", size=18, weight="bold"),
            text_color=TEXT_MAIN,
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            hdr,
            text="Hover over any setting to see what it does. Used for newly added Batch jobs and Watch Folder runs.",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=TEXT_MUTED,
        ).grid(row=1, column=0, sticky="w", pady=(2, 0))

        scroll = ctk.CTkScrollableFrame(root, fg_color="transparent")
        scroll.grid(row=1, column=0, sticky="nsew")
        scroll.columnconfigure(0, weight=1)

        # --- Category 1: Authoring & Shrink Defaults ---
        cat_auth = self._make_category(scroll, 0, "1. Authoring & Shrink Defaults")
        r_dst = ctk.CTkFrame(cat_auth, fg_color="transparent")
        r_dst.grid(row=1, column=0, sticky="ew", padx=14, pady=(2, 8))
        sw_dst = ctk.CTkSwitch(
            r_dst, text="Author DST Lossless", variable=app_ref.var_batch_dst,
            progress_color=ACCENT, button_color=TEXT_MAIN,
            font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MAIN,
        )
        sw_dst.pack(side="left")
        attach_tooltip(
            sw_dst,
            "Enables lossless DST compression (~50% smaller ISOs) when batch-authoring album folders.",
        )

        r_sdm = self._make_row(
            cat_auth, 1, "SDM Order:",
            "Noise-shaping modulator order used for batch PCM/DSD128+ → DSD64 authoring and transcoding jobs.",
        )
        ctk.CTkOptionMenu(
            r_sdm, values=[k for k in SDM_ORDER_GUI_MAP if k != "Custom JSON..."],
            variable=app_ref.var_batch_sdm, width=180, height=28, corner_radius=6,
            fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        ).pack(side="left")

        r_dsd = self._make_row(
            cat_auth, 2, "Resampler Preset:",
            "Precision preset for FFmpeg SoXR + 8× polyphase FIR upsampling during batch authoring/transcoding.",
        )
        ctk.CTkOptionMenu(
            r_dsd, values=list(DSD_PRESET_GUI_MAP.keys()), variable=app_ref.var_batch_preset,
            width=180, height=28, corner_radius=6,
            fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        ).pack(side="left")

        r_sh = self._make_row(
            cat_auth, 3, "Shrink Mode:",
            "Default operation for '+ Shrink ISOs' batch jobs:\n"
            "• DST Compress: Re-pack Plain DSD losslessly with DST.\n"
            "• Stereo Only / MCH Only: Strip the unwanted layer while preserving all metadata.",
        )
        ctk.CTkOptionMenu(
            r_sh, values=["DST Compress", "Stereo Only", "MCH Only"], variable=app_ref.var_batch_shrink,
            width=180, height=28, corner_radius=6,
            fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        ).pack(side="left")

        # --- Category 2: Extraction Output ---
        cat_ext = self._make_category(scroll, 1, "2. Extraction Output")
        r_fmt = self._make_row(
            cat_ext, 0, "Extract Format:",
            "Target container/codec for batch ISO extraction and Watch Folder auto-extraction.",
        )
        ctk.CTkOptionMenu(
            r_fmt, values=EXPERT_EXT_FMTS, variable=app_ref.var_batch_fmt,
            width=180, height=28, corner_radius=6,
            fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        ).pack(side="left")

        r_area = self._make_row(
            cat_ext, 1, "Target Area:",
            "Which Scarlet Book area to extract on dual-layer ISOs (Auto picks Stereo first, or force Stereo / Multichannel).",
        )
        ctk.CTkOptionMenu(
            r_area, values=["Auto", "Stereo", "Multichannel"], variable=app_ref.var_batch_area,
            width=180, height=28, corner_radius=6,
            fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        ).pack(side="left")

        r_rate = self._make_row(
            cat_ext, 2, "PCM Sample Rate:",
            "Target sample rate when batch-extracting ISOs to PCM formats (FLAC, WAV, DXD, ALAC, AIFF).",
        )
        ctk.CTkOptionMenu(
            r_rate, values=["44.1 kHz", "88.2 kHz", "96 kHz", "176.4 kHz", "352.8 kHz (DXD)"],
            variable=app_ref.var_batch_rate, width=180, height=28, corner_radius=6,
            fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        ).pack(side="left")

        # --- Category 3: PCM Mastering & Tags ---
        cat_pcm = self._make_category(scroll, 2, "3. PCM Mastering & Metadata")
        r_gain = self._make_row(
            cat_pcm, 0, "PCM Gain:",
            "Gain boost applied during batch DSD → PCM extraction (+6 dB restores standard 0 dBFS PCM level).",
        )
        ctk.CTkOptionMenu(
            r_gain, values=["+0 dB", "+3 dB", "+6 dB"], variable=app_ref.var_batch_gain,
            width=180, height=28, corner_radius=6,
            fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        ).pack(side="left")

        r_lpf = self._make_row(
            cat_pcm, 1, "Ultrasonic LPF:",
            "24 dB/oct low-pass cutoff applied before resampling to remove ultrasonic DSD noise.",
        )
        ctk.CTkOptionMenu(
            r_lpf, values=["24 kHz", "30 kHz", "40 kHz", "Off"], variable=app_ref.var_batch_lpf,
            width=180, height=28, corner_radius=6,
            fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        ).pack(side="left")

        r_lim = self._make_row(
            cat_pcm, 2, "Clip Guard:",
            "True-peak protection for batch PCM extraction (-0.1 dBFS Limiter, Soft-Clip, or Auto-Safe Gain).",
        )
        ctk.CTkOptionMenu(
            r_lim, values=list(PCM_LIMITER_MAP.keys()), variable=app_ref.var_batch_limiter,
            width=180, height=28, corner_radius=6,
            fg_color=BTN_SEC, button_color=BTN_SEC_HOVER, button_hover_color=ACCENT,
        ).pack(side="left")

        r_chk = ctk.CTkFrame(cat_pcm, fg_color="transparent")
        r_chk.grid(row=4, column=0, sticky="ew", padx=14, pady=(2, 8))
        chk_rg = ctk.CTkCheckBox(
            r_chk, text="Write ReplayGain 2.0 + DR14", variable=app_ref.var_batch_rg,
            font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MAIN,
            fg_color=ACCENT, hover_color=ACCENT_HOVER,
        )
        chk_rg.pack(side="left", padx=(0, 16))
        attach_tooltip(chk_rg, "Writes ReplayGain 2.0 track/album tags and DYNAMIC_RANGE (TT-DR14) tags to extracted .flac / .wv files.")

        chk_cue = ctk.CTkCheckBox(
            r_chk, text="Generate CUE Sheet", variable=app_ref.var_batch_cue,
            font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MAIN,
            fg_color=ACCENT, hover_color=ACCENT_HOVER,
        )
        chk_cue.pack(side="left")
        attach_tooltip(chk_cue, "Generates a .cue sheet alongside extracted tracks for archival playback or re-authoring.")

        # Bottom bar
        foot = ctk.CTkFrame(root, fg_color="transparent")
        foot.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        foot.columnconfigure(0, weight=1)
        ctk.CTkLabel(
            foot, text="Active summary updates automatically in Batch Queue.",
            font=ctk.CTkFont(family="Segoe UI", size=11), text_color=TEXT_DIM,
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkButton(
            foot, text="Reset Defaults", width=116, height=32, corner_radius=8,
            fg_color=BTN_SEC, hover_color=BTN_SEC_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12),
            command=self._reset_defaults,
        ).grid(row=0, column=1, padx=(0, 8))
        ctk.CTkButton(
            foot, text="Done", width=96, height=32, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._on_close,
        ).grid(row=0, column=2)

        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _make_category(self, parent, grid_row: int, title: str) -> ctk.CTkFrame:
        card = ctk.CTkFrame(parent, fg_color=BG_CARD, border_color=BORDER, border_width=1, corner_radius=10)
        card.grid(row=grid_row, column=0, sticky="ew", pady=(0, 10))
        card.columnconfigure(0, weight=1)
        ctk.CTkLabel(
            card, text=title, font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            text_color=BADGE_FG, anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=14, pady=(10, 6))
        return card

    def _make_row(self, card: ctk.CTkFrame, offset: int, label_text: str, tooltip_text: str) -> ctk.CTkFrame:
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.grid(row=offset + 1, column=0, sticky="ew", padx=14, pady=(2, 8))
        lbl = ctk.CTkLabel(
            row, text=label_text, width=142, anchor="w",
            font=ctk.CTkFont(family="Segoe UI", size=12), text_color=TEXT_MUTED,
        )
        lbl.pack(side="left", padx=(0, 8))
        ctrl_wrap = ctk.CTkFrame(row, fg_color="transparent")
        ctrl_wrap.pack(side="left", fill="x", expand=True)
        attach_tooltip([row, lbl], tooltip_text)
        return ctrl_wrap

    def _reset_defaults(self):
        self.app_ref.var_batch_dst.set(False)
        self.app_ref.var_batch_sdm.set("5th-Order CRFB")
        self.app_ref.var_batch_preset.set("Balanced (SoXR)")
        self.app_ref.var_batch_shrink.set("DST Compress")
        self.app_ref.var_batch_fmt.set("DSF (.dsf)")
        self.app_ref.var_batch_area.set("Auto")
        self.app_ref.var_batch_rate.set("88.2 kHz")
        self.app_ref.var_batch_gain.set("+6 dB")
        self.app_ref.var_batch_lpf.set("30 kHz")
        self.app_ref.var_batch_limiter.set("-0.1 dBFS Limiter")
        self.app_ref.var_batch_rg.set(False)
        self.app_ref.var_batch_cue.set(True)

    def _on_close(self):
        try:
            self.app_ref._update_batch_pill()
        except Exception:
            pass
        self.destroy()
