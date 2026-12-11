"""Toolchain diagnostics, Audition Output preferences, FFmpeg installer, and self-updater dialog."""

import os
import sys
import tempfile
import threading
import tkinter as tk
import webbrowser
from tkinter import filedialog, messagebox, ttk
from typing import Dict, List

import customtkinter as ctk

from sacd_studio.core.sacd_extractor import DEFAULT_FILENAME_TEMPLATE, FILENAME_TEMPLATE_PRESETS
from sacd_studio.services.audio_player import list_audio_devices
from sacd_studio.services.tools_manager import (
    APP_VERSION,
    apply_windows_self_update,
    check_for_github_update,
    check_tools_status,
    download_and_verify_update,
    download_ffmpeg_windows,
    load_settings,
    save_settings,
)
from sacd_studio.ui.theme import (
    ACCENT,
    ACCENT_HOVER,
    AUDIO_MODE_GUI_MAP,
    AUDIO_MODE_INV_MAP,
    BG_APP,
    BG_CARD,
    BG_INPUT,
    BG_TABLE,
    BG_TABLE_ALT,
    BORDER,
    BTN_SEC,
    BTN_SEC_HOVER,
    OK_GREEN,
    PCM_LIMITER_MAP,
    TEXT_MAIN,
    TEXT_MUTED,
    WORKERS_GUI_MAP,
    _open_folder_in_explorer,
)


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
