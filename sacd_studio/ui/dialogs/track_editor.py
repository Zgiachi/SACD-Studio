"""Track metadata editor modal dialog."""

import tkinter as tk
from typing import Optional

import customtkinter as ctk

from sacd_studio.ui.theme import (
    ACCENT,
    ACCENT_HOVER,
    BG_APP,
    BG_CARD,
    BG_INPUT,
    BORDER,
    BTN_SEC,
    BTN_SEC_HOVER,
    TEXT_MAIN,
    TEXT_MUTED,
    TrackEntry,
)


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
