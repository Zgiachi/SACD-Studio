"""Quick Audition playback bar widget and controller mixin."""

from tkinter import messagebox

import customtkinter as ctk

from sacd_studio.core.sacd_extractor import inspect_sacd_iso
from sacd_studio.services.audio_player import list_audio_devices
from sacd_studio.services.tools_manager import save_settings
from sacd_studio.ui.theme import (
    ACCENT,
    ACCENT_HOVER,
    AUDIO_MODE_GUI_MAP,
    BADGE_FG,
    BG_CARD,
    BG_INPUT,
    BORDER,
    BTN_SEC,
    BTN_SEC_HOVER,
    CH_MAP_GUI_MAP,
    OK_GREEN,
    TEXT_DIM,
    TEXT_MAIN,
    TEXT_MUTED,
    _fmt_duration,
)


class AuditionBarMixin:
    """Bottom audition transport bar and playback/output controls."""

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

    def _selected_audition_key(self):
        if self.current_view == "inspect":
            if not self.insp_disc or not self.insp_disc.areas:
                return None
            area = self.insp_disc.areas[self.insp_area_idx]
            if not area.tracks:
                return None
            sel = self.insp_tree.selection()
            idx = max(0, min(int(sel[0]) if sel and str(sel[0]).isdigit() else 0, len(area.tracks) - 1))
            return ("inspect", self.insp_disc.iso_path, self.insp_area_idx, idx)
        if self.current_view == "extract":
            if not self.ext_disc or not self.ext_disc.areas:
                return None
            area = self.ext_disc.areas[self.ext_area_idx]
            if not area.tracks:
                return None
            sel = self.ext_tree.selection()
            idx = max(0, min(int(sel[0]) if sel and str(sel[0]).isdigit() else 0, len(area.tracks) - 1))
            return ("extract", self.ext_disc.iso_path, self.ext_area_idx, idx)
        if self.current_view == "create":
            entries = self._active_entries()
            if not entries:
                return None
            sel = self.tree.selection()
            idx = max(0, min(int(sel[0]) if sel and str(sel[0]).isdigit() else 0, len(entries) - 1))
            trk = entries[idx].track
            return ("create", self.active_tab, idx, getattr(trk, "iso_source_path", "") or entries[idx].path)
        return None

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
        self._audition_playing_key = self._selected_audition_key()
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
            self._audition_playing_key = None
            self.var_play_status.set("Audition: Cancelled")
            return
        if state in ("playing", "paused"):
            sel_key = self._selected_audition_key()
            cur_key = getattr(self, "_audition_playing_key", None)
            if sel_key is not None and cur_key is not None and sel_key != cur_key:
                if self.current_view == "inspect":
                    self._play_selected_insp_track()
                elif self.current_view == "create":
                    self._play_selected_create_track()
                else:
                    self._play_selected_ext_track()
                return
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
        self._audition_playing_key = None
        self.var_play_status.set("Audition: Stopped")
        self.var_play_time.set("00:00 / 00:00")
        for ref in self._audition_ui_refs:
            try:
                ref["slider"].set(0.0)
            except Exception:
                pass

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
