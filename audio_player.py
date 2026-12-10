"""
Built-in Quick Audition Player for DSD/PCM files and SACD ISO tracks.
Renders tracks to a cached 48 kHz / 16-bit stereo preview WAV via FFmpeg
(with 30 kHz ultrasonic LPF + +6 dB gain + true-peak limiter for DSD sources),
and plays via native Windows MCI (`winmm.dll`) or `ffplay` fallback.
"""

import atexit
import ctypes
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from typing import Callable, Optional, Tuple

from dsd_reader import _find_wvunpack
from sacd_extractor import (
    SacdAreaInfo,
    SacdDiscInfo,
    SacdTrackInfo,
    _build_pcm_af_filter,
    _extract_raw_frames,
    _produce_dsf_from_frames,
    find_ffmpeg,
)
from tools_manager import find_tool_binary


class QuickAuditionPlayer:
    def __init__(self):
        self._tmp_dir = tempfile.mkdtemp(prefix="sacd_audition_")
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._mci_open = False
        self._alias = "sacd_audition"
        self._current_wav: Optional[str] = None
        self._wav_raw: Optional[str] = None
        self._wav_mastered: Optional[str] = None
        self._ab_mode: str = "mastered"  # "mastered" | "raw"
        self._volume: int = 85
        self._current_label: str = ""
        self._duration_sec: float = 0.0
        self._state: str = "stopped"  # stopped | loading | playing | paused
        self._play_offset_sec: float = 0.0
        self._play_started_ts: float = 0.0
        self._load_seq: int = 0
        atexit.register(self.cleanup)

    @property
    def ab_mode(self) -> str:
        return self._ab_mode

    @property
    def volume(self) -> int:
        return self._volume

    def cleanup(self) -> None:
        self.stop()
        if os.path.isdir(self._tmp_dir):
            try:
                shutil.rmtree(self._tmp_dir, ignore_errors=True)
            except OSError:
                pass

    def _mci(self, cmd: str) -> str:
        if sys.platform != "win32":
            return ""
        buf = ctypes.create_unicode_buffer(512)
        err = ctypes.windll.winmm.mciSendStringW(cmd, buf, 511, None)
        if err != 0:
            err_buf = ctypes.create_unicode_buffer(256)
            ctypes.windll.winmm.mciGetErrorStringW(err, err_buf, 255)
            raise RuntimeError(err_buf.value or f"MCI error {err}")
        return buf.value

    def _wav_duration(self, wav_path: str) -> float:
        with wave.open(wav_path, "rb") as w:
            fr = w.getframerate() or 48000
            return w.getnframes() / float(fr)

    def set_volume(self, vol_0_100: int) -> int:
        """Set playback volume in range 0..100 (applies live on Windows MCI and at launch on ffplay)."""
        with self._lock:
            v = max(0, min(100, int(vol_0_100)))
            self._volume = v
            if sys.platform == "win32" and self._mci_open:
                try:
                    self._mci(f"setaudio {self._alias} volume to {v * 10}")
                except Exception:
                    pass
            return v

    def prepare_iso_track_preview(
        self,
        disc: SacdDiscInfo,
        area: SacdAreaInfo,
        track: SacdTrackInfo,
        max_sec: Optional[float] = None,
        mastering_preview: bool = True,
        pcm_gain_db: float = 6.0,
        pcm_lpf_hz: Optional[int] = 30000,
        limiter_mode: str = "limiter",
        downmix_mode: str = "bs775",
        dc_block: bool = False,
        phase_invert: bool = False,
        channel_map: str = "default",
    ) -> str:
        """Render an SACD ISO track to a cached 48 kHz stereo preview WAV (Mastered or Raw A/B)."""
        mode_tag = "mast" if mastering_preview else "raw"
        key = (
            f"iso|{os.path.abspath(disc.iso_path)}|{area.toc_start_lsn}|{track.index}|"
            f"{track.start_lsn}|{max_sec or ''}|{mode_tag}|{pcm_gain_db:g}|{pcm_lpf_hz or 0}|"
            f"{limiter_mode}|{downmix_mode}|{int(dc_block)}|{int(phase_invert)}|{channel_map}"
        )
        h = hashlib.sha1(key.encode("utf-8", errors="ignore")).hexdigest()[:16]
        out_wav = os.path.join(self._tmp_dir, f"aud_{h}.wav")
        if os.path.isfile(out_wav) and os.path.getsize(out_wav) > 44:
            return out_wav

        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            raise FileNotFoundError("ffmpeg not found (required for Quick Audition playback).")

        frames, is_dst = _extract_raw_frames(disc, track.start_lsn, track.length_lsn)
        if not frames:
            raise ValueError(f"No audio frames found for track {track.index}.")

        if mastering_preview:
            af_chain = _build_pcm_af_filter(
                pcm_gain_db=pcm_gain_db,
                pcm_lpf_hz=pcm_lpf_hz,
                limiter_mode=limiter_mode,
                downmix_mode=downmix_mode,
                channels=area.channels,
                dc_block=dc_block,
                phase_invert=phase_invert,
                channel_map=channel_map,
            )
        else:
            af_chain = "lowpass=f=30000:p=2"

        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        with tempfile.TemporaryDirectory(prefix="sacd_aud_tmp_") as sub:
            tmp_dsf = os.path.join(sub, "track.dsf")
            _produce_dsf_from_frames(frames, is_dst, area.channels, area.sample_rate, tmp_dsf, b"")
            cmd = [ffmpeg, "-y", "-v", "error", "-i", tmp_dsf]
            if max_sec and max_sec > 0:
                cmd += ["-t", f"{max_sec:.3f}"]
            if af_chain:
                cmd += ["-af", af_chain]
            cmd += ["-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", out_wav]
            res = subprocess.run(cmd, capture_output=True, text=True, creationflags=creation_flags)
            if res.returncode != 0 or not os.path.isfile(out_wav):
                raise RuntimeError(f"Audition render failed: {(res.stderr or res.stdout).strip()}")
        return out_wav

    def prepare_file_preview(
        self,
        file_path: str,
        start_sec: float = 0.0,
        end_sec: Optional[float] = None,
        mastering_preview: bool = True,
        pcm_gain_db: float = 6.0,
        pcm_lpf_hz: Optional[int] = 30000,
        limiter_mode: str = "limiter",
        downmix_mode: str = "bs775",
        dc_block: bool = False,
        phase_invert: bool = False,
        channel_map: str = "default",
    ) -> str:
        """Render a local audio file (.dsf/.dff/.wv/.flac/.wav/.aiff/.m4a) to a cached 48 kHz stereo preview WAV."""
        mode_tag = "mast" if mastering_preview else "raw"
        key = (
            f"file|{os.path.abspath(file_path)}|{start_sec:.3f}|{end_sec or ''}|{mode_tag}|"
            f"{pcm_gain_db:g}|{pcm_lpf_hz or 0}|{limiter_mode}|{downmix_mode}|"
            f"{int(dc_block)}|{int(phase_invert)}|{channel_map}"
        )
        h = hashlib.sha1(key.encode("utf-8", errors="ignore")).hexdigest()[:16]
        out_wav = os.path.join(self._tmp_dir, f"aud_{h}.wav")
        if os.path.isfile(out_wav) and os.path.getsize(out_wav) > 44:
            return out_wav

        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            raise FileNotFoundError("ffmpeg not found (required for Quick Audition playback).")

        ext = os.path.splitext(file_path)[1].lower()
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        def _render(src_path: str, is_dsd: bool) -> None:
            cmd = [ffmpeg, "-y", "-v", "error"]
            if start_sec > 0:
                cmd += ["-ss", f"{start_sec:.6f}"]
            if end_sec is not None:
                cmd += ["-to", f"{end_sec:.6f}"]
            cmd += ["-i", src_path]
            if mastering_preview:
                gain = pcm_gain_db if is_dsd else 0.0
                af_chain = _build_pcm_af_filter(
                    pcm_gain_db=gain,
                    pcm_lpf_hz=pcm_lpf_hz if is_dsd else None,
                    limiter_mode=limiter_mode,
                    downmix_mode=downmix_mode,
                    channels=2,
                    dc_block=dc_block,
                    phase_invert=phase_invert,
                    channel_map=channel_map,
                )
            else:
                af_chain = "lowpass=f=30000:p=2" if is_dsd else None
            if af_chain:
                cmd += ["-af", af_chain]
            cmd += ["-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", out_wav]
            res = subprocess.run(cmd, capture_output=True, text=True, creationflags=creation_flags)
            if res.returncode != 0 or not os.path.isfile(out_wav):
                raise RuntimeError(f"Audition render failed: {(res.stderr or res.stdout).strip()}")

        if ext == ".wv":
            wvunpack = _find_wvunpack()
            with tempfile.TemporaryDirectory(prefix="sacd_aud_wv_") as sub:
                tmp_dsf = os.path.join(sub, "unpacked.dsf")
                res = subprocess.run([wvunpack, "--dsf", "-y", "-q", file_path, "-o", tmp_dsf], capture_output=True, text=True, creationflags=creation_flags)
                if res.returncode != 0 or not os.path.isfile(tmp_dsf):
                    raise RuntimeError(f"WavPack unpack failed: {(res.stderr or res.stdout).strip()}")
                _render(tmp_dsf, True)
        else:
            _render(file_path, ext in (".dsf", ".dff"))
        return out_wav

    def _stop_backend_locked(self) -> None:
        if sys.platform == "win32":
            if self._mci_open:
                try:
                    self._mci(f"stop {self._alias}")
                except Exception:
                    pass
                try:
                    self._mci(f"close {self._alias}")
                except Exception:
                    pass
                self._mci_open = False
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=1.5)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None

    def _play_wav_from(self, wav_path: str, pos_sec: float = 0.0) -> None:
        with self._lock:
            self._stop_backend_locked()
            self._current_wav = wav_path
            self._duration_sec = self._wav_duration(wav_path)
            pos_sec = max(0.0, min(pos_sec, max(0.0, self._duration_sec - 0.05)))

            if sys.platform == "win32":
                safe_path = wav_path.replace('"', "")
                self._mci(f'open "{safe_path}" type waveaudio alias {self._alias}')
                self._mci_open = True
                self._mci(f"set {self._alias} time format milliseconds")
                try:
                    self._mci(f"setaudio {self._alias} volume to {self._volume * 10}")
                except Exception:
                    pass
                ms = int(round(pos_sec * 1000.0))
                self._mci(f"play {self._alias} from {ms}")
            else:
                ffplay = find_tool_binary("ffplay")
                if not ffplay:
                    raise FileNotFoundError("ffplay not found for audio audition.")
                cmd = [
                    ffplay, "-nodisp", "-autoexit", "-loglevel", "quiet",
                    "-volume", str(self._volume),
                    "-ss", f"{pos_sec:.3f}",
                    wav_path,
                ]
                self._proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            self._play_offset_sec = pos_sec
            self._play_started_ts = time.monotonic()
            self._state = "playing"

    def play_iso_track_async(
        self,
        disc: SacdDiscInfo,
        area: SacdAreaInfo,
        track: SacdTrackInfo,
        label: str = "",
        on_ready: Optional[Callable[[], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
        pcm_gain_db: float = 6.0,
        pcm_lpf_hz: Optional[int] = 30000,
        limiter_mode: str = "limiter",
        downmix_mode: str = "bs775",
        dc_block: bool = False,
        phase_invert: bool = False,
        channel_map: str = "default",
    ) -> None:
        return self.play_iso_track_ab(
            disc,
            area,
            track,
            label=label,
            on_ready=on_ready,
            on_error=on_error,
            pcm_gain_db=pcm_gain_db,
            pcm_lpf_hz=pcm_lpf_hz,
            limiter_mode=limiter_mode,
            downmix_mode=downmix_mode,
            dc_block=dc_block,
            phase_invert=phase_invert,
            channel_map=channel_map,
        )

    def play_iso_track(
        self,
        disc: SacdDiscInfo,
        area: SacdAreaInfo,
        track: SacdTrackInfo,
        label: str = "",
        **kwargs,
    ) -> None:
        self.play_iso_track_ab(disc, area, track, label=label, **kwargs)

    def play_iso_track_ab(
        self,
        disc: SacdDiscInfo,
        area: SacdAreaInfo,
        track: SacdTrackInfo,
        label: str = "",
        on_ready: Optional[Callable[[], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
        pcm_gain_db: float = 6.0,
        pcm_lpf_hz: Optional[int] = 30000,
        limiter_mode: str = "limiter",
        downmix_mode: str = "bs775",
        dc_block: bool = False,
        phase_invert: bool = False,
        channel_map: str = "default",
    ) -> None:
        with self._lock:
            self._load_seq += 1
            seq = self._load_seq
            self._stop_backend_locked()
            self._state = "loading"
            self._current_label = label or f"{track.index:02d} - {track.title}"

        def worker():
            try:
                wav_mast = self.prepare_iso_track_preview(
                    disc,
                    area,
                    track,
                    mastering_preview=True,
                    pcm_gain_db=pcm_gain_db,
                    pcm_lpf_hz=pcm_lpf_hz,
                    limiter_mode=limiter_mode,
                    downmix_mode=downmix_mode,
                    dc_block=dc_block,
                    phase_invert=phase_invert,
                    channel_map=channel_map,
                )
                wav_raw = self.prepare_iso_track_preview(
                    disc,
                    area,
                    track,
                    mastering_preview=False,
                )
                with self._lock:
                    if seq != self._load_seq:
                        return
                    self._wav_mastered = wav_mast
                    self._wav_raw = wav_raw
                    active_wav = wav_mast if self._ab_mode == "mastered" else wav_raw
                self._play_wav_from(active_wav, 0.0)
                if on_ready:
                    on_ready()
            except Exception as exc:
                with self._lock:
                    if seq == self._load_seq:
                        self._state = "stopped"
                if on_error:
                    on_error(str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def toggle_ab_mode(self) -> str:
        """Toggle between 'mastered' and 'raw' preview seamlessly at the current playback timestamp."""
        play_target: Optional[str] = None
        play_pos = 0.0
        with self._lock:
            new_mode = "raw" if self._ab_mode == "mastered" else "mastered"
            self._ab_mode = new_mode
            cand = self._wav_mastered if new_mode == "mastered" else self._wav_raw
            if cand and os.path.isfile(cand):
                if self._state == "playing":
                    if sys.platform == "win32" and self._mci_open:
                        try:
                            play_pos = int(self._mci(f"status {self._alias} position")) / 1000.0
                        except Exception:
                            play_pos = self._play_offset_sec + (time.monotonic() - self._play_started_ts)
                    else:
                        play_pos = self._play_offset_sec + (time.monotonic() - self._play_started_ts)
                    play_target = cand
                else:
                    self._current_wav = cand
                    self._duration_sec = self._wav_duration(cand)
        if play_target:
            self._play_wav_from(play_target, play_pos)
        return new_mode

    def pause_or_resume(self) -> str:
        with self._lock:
            if not self._current_wav:
                return self._state
            if self._state == "playing":
                if sys.platform == "win32" and self._mci_open:
                    self._mci(f"pause {self._alias}")
                    try:
                        ms = int(self._mci(f"status {self._alias} position"))
                        self._play_offset_sec = ms / 1000.0
                    except Exception:
                        self._play_offset_sec += time.monotonic() - self._play_started_ts
                else:
                    self._play_offset_sec += time.monotonic() - self._play_started_ts
                    self._stop_backend_locked()
                self._state = "paused"
                return self._state
            elif self._state == "paused":
                if sys.platform == "win32" and self._mci_open:
                    self._mci(f"resume {self._alias}")
                    self._play_started_ts = time.monotonic()
                    self._state = "playing"
                    return self._state
                wav = self._current_wav
                off = self._play_offset_sec
            else:
                return self._state

        if wav:
            self._play_wav_from(wav, off)
        return self._state

    def seek(self, sec: float) -> None:
        with self._lock:
            wav = self._current_wav
            if not wav:
                return
            sec = max(0.0, min(sec, max(0.0, self._duration_sec - 0.05)))
            if self._state == "paused":
                self._play_offset_sec = sec
                if sys.platform == "win32" and self._mci_open:
                    ms = int(round(sec * 1000.0))
                    self._mci(f"seek {self._alias} to {ms}")
                return
        self._play_wav_from(wav, sec)

    def stop(self) -> None:
        with self._lock:
            self._load_seq += 1
            self._stop_backend_locked()
            self._state = "stopped"
            self._play_offset_sec = 0.0

    def get_status(self) -> Tuple[float, float, str, str]:
        """Return `(position_sec, duration_sec, state, track_label)`."""
        with self._lock:
            dur = self._duration_sec
            lbl = self._current_label
            if self._state == "playing":
                if sys.platform == "win32" and self._mci_open:
                    try:
                        mode = self._mci(f"status {self._alias} mode").strip().lower()
                        pos = int(self._mci(f"status {self._alias} position")) / 1000.0
                        if mode == "stopped":
                            self._stop_backend_locked()
                            self._state = "stopped"
                            self._play_offset_sec = 0.0
                            return 0.0, dur, "stopped", lbl
                        return min(pos, dur), dur, "playing", lbl
                    except Exception:
                        pass
                if self._proc is not None and self._proc.poll() is not None:
                    self._proc = None
                    self._state = "stopped"
                    self._play_offset_sec = 0.0
                    return 0.0, dur, "stopped", lbl
                pos = self._play_offset_sec + (time.monotonic() - self._play_started_ts)
                if dur > 0 and pos >= dur:
                    self._stop_backend_locked()
                    self._state = "stopped"
                    self._play_offset_sec = 0.0
                    return 0.0, dur, "stopped", lbl
                return min(pos, dur), dur, "playing", lbl
            return self._play_offset_sec, dur, self._state, lbl
