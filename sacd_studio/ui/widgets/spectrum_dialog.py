"""Ultrasonic 0-120 kHz Spectrum, Waveform & TT-DR14 Analyzer modal dialog."""

import threading
import tkinter as tk
from tkinter import filedialog, messagebox
from typing import Callable, Optional

import customtkinter as ctk
from PIL import Image

from sacd_studio.dsp.analyzer import compute_sdm_comparison_curves, render_analysis_image
from sacd_studio.ui.theme import (
    ACCENT,
    ACCENT_HOVER,
    BADGE_FG,
    BG_APP,
    BG_CARD,
    BORDER,
    BTN_SEC,
    BTN_SEC_HOVER,
    TEXT_MUTED,
)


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
        self.geometry("1040x680")
        self.minsize(840, 560)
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
            width=1960,
            height=1030,
            lpf_cutoff_hz=self.lpf_cutoff_hz,
            overlay_curves=curves,
        )
        self.rendered_pil = pil
        self.chart_ctk_img = ctk.CTkImage(light_image=pil, dark_image=pil, size=(980, 515))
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
