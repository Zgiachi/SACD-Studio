"""Lossless ISO track picker dialog for ISO-to-ISO compilation."""

import os
import tkinter as tk
from tkinter import messagebox, ttk
from typing import List, Optional

import customtkinter as ctk

from sacd_studio.core.dsd_reader import DsdTrack, probe_iso_tracks
from sacd_studio.core.sacd_extractor import SacdDiscInfo, inspect_sacd_iso
from sacd_studio.ui.theme import (
    ACCENT,
    ACCENT_HOVER,
    BG_APP,
    BG_CARD,
    BG_INPUT,
    BG_TABLE,
    BG_TABLE_ALT,
    BORDER,
    BTN_SEC,
    BTN_SEC_HOVER,
    TEXT_MUTED,
    _fmt_duration,
)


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
