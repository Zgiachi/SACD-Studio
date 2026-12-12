"""Direct DSD128/256/512 to DSD64 (.dsf / .wv) transcoder modal dialog."""

import os
import threading
import tkinter as tk
from tkinter import filedialog, messagebox
from typing import List, Optional

import customtkinter as ctk

from sacd_studio.core.dsd_reader import transcode_high_dsd_to_file
from sacd_studio.ui.theme import (
    ACCENT,
    ACCENT_HOVER,
    BG_APP,
    BG_CARD,
    BG_INPUT,
    BORDER,
    BTN_DANGER,
    BTN_DANGER_HOVER,
    BTN_SEC,
    BTN_SEC_HOVER,
    DSD_PRESET_GUI_MAP,
    SDM_DITHER_GUI_MAP,
    SDM_ORDER_GUI_MAP,
    TEXT_DANGER,
    TEXT_MAIN,
    TEXT_MUTED,
)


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
