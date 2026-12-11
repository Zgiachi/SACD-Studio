"""MusicBrainz & Cover Art Archive online metadata lookup dialog."""

import tempfile
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable, List, Optional

import customtkinter as ctk

from sacd_studio.services.metadata_lookup import (
    download_cover_art_archive,
    fetch_musicbrainz_release_details,
    search_musicbrainz_releases,
)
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
    TEXT_MAIN,
    TEXT_MUTED,
)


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
