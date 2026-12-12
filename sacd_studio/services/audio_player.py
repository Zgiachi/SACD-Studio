"""
Built-in Single-Instance Quick Audition Player for DSD/PCM files and SACD ISO tracks.
Supports:
  - WASAPI Shared (auto-converted/mixed preview WAV via audio_out.dll)
  - WASAPI Exclusive (bit-exact high-res PCM via audio_out.dll)
  - WASAPI Exclusive DoP v1.1 (bit-exact DSD64/128/256 over PCM with unity gain lock)
  - Windows ASIO v2.x (native ASIO driver via audio_out.dll, DoP or high-res PCM)
  - Persistent single-STA Windows MCI fallback & Linux ffplay fallback

v1.40 eliminates overlapping/duplicate playback instances via:
  1. Monotonic `_play_gen` generation guard checked atomically inside `self._lock`.
  2. Immediate cancellation & termination of stale in-flight FFmpeg/cladst/wvunpack subprocesses.
  3. Global singleton C engine lock in `audio_out.dll` and single-thread STA MCI worker.
"""

import atexit
import ctypes
import hashlib
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np

from sacd_studio.core.dsd_reader import _find_wvunpack, _read_dff, _read_dsf, _read_wv
from sacd_studio.core.sacd_extractor import (
    SacdAreaInfo,
    SacdDiscInfo,
    SacdTrackInfo,
    _build_pcm_af_filter,
    _extract_raw_frames,
    _find_cladst,
    _produce_dsf_from_frames,
    _write_dff,
    _write_dsf_from_interleaved_frames,
    find_ffmpeg,
)
from sacd_studio.services.tools_manager import find_audio_out_library, find_tool_binary

DOP_MARKER_EVEN = 0x05
DOP_MARKER_ODD = 0xFA
AUDIO_OUTPUT_MODES = ("wasapi_shared", "wasapi_exclusive", "wasapi_dop", "asio")

_AUDIO_LIB_LOCK = threading.Lock()
_AUDIO_LIB_INSTANCE: Optional[ctypes.CDLL] = None
_AUDIO_LIB_PATH: Optional[str] = None

_GLOBAL_PLAYER_LOCK = threading.Lock()
_GLOBAL_ACTIVE_PLAYER: Optional["QuickAuditionPlayer"] = None


def _claim_global_player(player: "QuickAuditionPlayer") -> None:
    """Ensure only one QuickAuditionPlayer instance across the process can hold audio hardware."""
    global _GLOBAL_ACTIVE_PLAYER
    prev: Optional["QuickAuditionPlayer"] = None
    with _GLOBAL_PLAYER_LOCK:
        if _GLOBAL_ACTIVE_PLAYER is not None and _GLOBAL_ACTIVE_PLAYER is not player:
            prev = _GLOBAL_ACTIVE_PLAYER
        _GLOBAL_ACTIVE_PLAYER = player
    if prev is not None:
        try:
            prev.stop()
        except Exception:
            pass


def _release_global_player(player: "QuickAuditionPlayer") -> None:
    global _GLOBAL_ACTIVE_PLAYER
    with _GLOBAL_PLAYER_LOCK:
        if _GLOBAL_ACTIVE_PLAYER is player:
            _GLOBAL_ACTIVE_PLAYER = None


def dop_sample_rate_for_dsd(dsd_rate: int) -> int:
    """Return DoP v1.1 PCM container sample rate (`dsd_rate // 16`) for a DSD rate."""
    if dsd_rate <= 0 or dsd_rate % 16 != 0:
        raise ValueError(f"Unsupported DSD sample rate for DoP: {dsd_rate}")
    return dsd_rate // 16


def pack_dsd_to_dop_pcm32(
    channel_data: List[bytes],
    dsd_rate: int = 2822400,
) -> Tuple[np.ndarray, int]:
    """
    Pack planar MSB-first DSD channel bytes `[L_bytes, R_bytes]` into DoP v1.1
    signed int32 (`24-in-32`) stereo array shaped `(n_frames, 2)`.
    Each int32 sample places:
      byte 3 (MSB) = marker (0x05 even frame, 0xFA odd frame)
      byte 2       = first DSD byte (MSB = earliest bit)
      byte 1       = second DSD byte
      byte 0 (LSB) = 0x00
    Returns `(dop_i32, dop_sample_rate)`.
    """
    if not channel_data:
        raise ValueError("No DSD channel data supplied for DoP packing.")
    ch_left = channel_data[0]
    ch_right = channel_data[1] if len(channel_data) >= 2 else channel_data[0]
    max_b = max(len(ch_left), len(ch_right))
    if max_b % 2 == 1:
        max_b += 1
    if max_b == 0:
        return np.zeros((0, 2), dtype="<i4"), dop_sample_rate_for_dsd(dsd_rate)

    if len(ch_left) < max_b:
        ch_left = ch_left + (b"\x69" * (max_b - len(ch_left)))
    if len(ch_right) < max_b:
        ch_right = ch_right + (b"\x69" * (max_b - len(ch_right)))

    n_frames = max_b // 2
    l_pairs = np.frombuffer(ch_left, dtype=np.uint8).reshape(n_frames, 2)
    r_pairs = np.frombuffer(ch_right, dtype=np.uint8).reshape(n_frames, 2)

    markers = np.empty(n_frames, dtype=np.uint32)
    markers[0::2] = DOP_MARKER_EVEN
    markers[1::2] = DOP_MARKER_ODD

    out_u32 = np.empty((n_frames, 2), dtype="<u4")
    out_u32[:, 0] = (markers << 24) | (l_pairs[:, 0].astype(np.uint32) << 16) | (l_pairs[:, 1].astype(np.uint32) << 8)
    out_u32[:, 1] = (markers << 24) | (r_pairs[:, 0].astype(np.uint32) << 16) | (r_pairs[:, 1].astype(np.uint32) << 8)
    return out_u32.view("<i4"), dop_sample_rate_for_dsd(dsd_rate)


def pack_dsd_to_dop_pcm24_bytes(
    channel_data: List[bytes],
    dsd_rate: int = 2822400,
) -> Tuple[bytes, int]:
    """Pack planar MSB-first DSD channel bytes into interleaved 24-bit PCM DoP bytes."""
    dop_i32, dop_sr = pack_dsd_to_dop_pcm32(channel_data, dsd_rate=dsd_rate)
    if dop_i32.size == 0:
        return b"", dop_sr
    raw_u8 = dop_i32.view(np.uint8).reshape(-1, 4)[:, 1:4]
    return np.ascontiguousarray(raw_u8).tobytes(), dop_sr


def unpack_dop_pcm32_to_dsd(dop_i32: np.ndarray) -> Tuple[List[bytes], bool]:
    """
    Decode DoP v1.1 signed int32 array `(n_frames, 2)` back to planar MSB-first
    DSD bytes `[L_bytes, R_bytes]` and verify marker integrity across all frames.
    Returns `(channel_data, markers_valid)`.
    """
    arr = np.asarray(dop_i32, dtype="<i4")
    if arr.ndim != 2 or arr.shape[1] < 2:
        raise ValueError(f"Expected DoP array shape (N, 2), got {arr.shape}")
    n_frames = arr.shape[0]
    if n_frames == 0:
        return [b"", b""], True

    u32 = arr.view(np.uint32)
    exp_markers = np.empty((n_frames, 1), dtype=np.uint32)
    exp_markers[0::2, 0] = DOP_MARKER_EVEN
    exp_markers[1::2, 0] = DOP_MARKER_ODD

    got_markers = (u32[:, :2] >> 24) & 0xFF
    markers_ok = bool(np.array_equal(got_markers, np.broadcast_to(exp_markers, (n_frames, 2))))

    out_chs: List[bytes] = []
    for c in range(2):
        b0 = ((u32[:, c] >> 16) & 0xFF).astype(np.uint8)
        b1 = ((u32[:, c] >> 8) & 0xFF).astype(np.uint8)
        inter = np.column_stack([b0, b1]).ravel()
        out_chs.append(inter.tobytes())
    return out_chs, markers_ok


def write_dop_wav(
    channel_data: List[bytes],
    out_wav: str,
    dsd_rate: int = 2822400,
) -> Tuple[str, int]:
    """Write a standard 24-bit stereo WAV file encapsulating DoP v1.1 frames."""
    raw24, dop_sr = pack_dsd_to_dop_pcm24_bytes(channel_data, dsd_rate=dsd_rate)
    os.makedirs(os.path.dirname(os.path.abspath(out_wav)), exist_ok=True)
    with wave.open(out_wav, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(3)
        w.setframerate(dop_sr)
        w.writeframes(raw24)
    return out_wav, dop_sr


def _load_audio_out_dll() -> Optional[ctypes.CDLL]:
    """Load `bin/audio_out.dll` on Windows with configured ctypes signatures."""
    if sys.platform != "win32":
        return None
    global _AUDIO_LIB_INSTANCE, _AUDIO_LIB_PATH
    with _AUDIO_LIB_LOCK:
        path = find_audio_out_library()
        if not path:
            return None
        if _AUDIO_LIB_INSTANCE is not None and _AUDIO_LIB_PATH == path:
            return _AUDIO_LIB_INSTANCE
        try:
            lib = ctypes.CDLL(path)
            lib.audio_list_wasapi_devices.argtypes = [ctypes.c_char_p, ctypes.c_int]
            lib.audio_list_wasapi_devices.restype = ctypes.c_int
            lib.audio_list_asio_drivers.argtypes = [ctypes.c_char_p, ctypes.c_int]
            lib.audio_list_asio_drivers.restype = ctypes.c_int
            lib.audio_open_wasapi.argtypes = [
                ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                ctypes.c_char_p, ctypes.c_int,
            ]
            lib.audio_open_wasapi.restype = ctypes.c_int
            lib.audio_open_asio.argtypes = [
                ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                ctypes.c_char_p, ctypes.c_int,
            ]
            lib.audio_open_asio.restype = ctypes.c_int
            lib.audio_write.argtypes = [ctypes.c_void_p, ctypes.c_int]
            lib.audio_write.restype = ctypes.c_int
            lib.audio_set_eof.argtypes = []
            lib.audio_set_eof.restype = None
            lib.audio_set_paused.argtypes = [ctypes.c_int]
            lib.audio_set_paused.restype = None
            lib.audio_set_volume.argtypes = [ctypes.c_float]
            lib.audio_set_volume.restype = None
            lib.audio_get_position_frames.argtypes = []
            lib.audio_get_position_frames.restype = ctypes.c_uint64
            lib.audio_is_finished.argtypes = []
            lib.audio_is_finished.restype = ctypes.c_int
            lib.audio_close.argtypes = []
            lib.audio_close.restype = None
            if hasattr(lib, "audio_get_stream_id"):
                lib.audio_get_stream_id.argtypes = []
                lib.audio_get_stream_id.restype = ctypes.c_uint64
            if hasattr(lib, "audio_write_stream"):
                lib.audio_write_stream.argtypes = [ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
                lib.audio_write_stream.restype = ctypes.c_int
            _AUDIO_LIB_INSTANCE = lib
            _AUDIO_LIB_PATH = path
            return lib
        except Exception:
            return None


def list_audio_devices(mode: str = "wasapi_shared") -> List[Dict[str, object]]:
    """
    Enumerate available audio output devices for `mode`:
      - `'wasapi_shared'`, `'wasapi_exclusive'`, `'wasapi_dop'`: active WASAPI render endpoints
      - `'asio'`: registered Windows ASIO drivers
    Always includes a safe default fallback entry and works gracefully headless/non-Windows.
    """
    m = (mode or "wasapi_shared").strip().lower()
    out: List[Dict[str, object]] = [{"id": "", "name": "System Default", "default": True}]
    lib = _load_audio_out_dll()
    if lib is None:
        return out

    buf = ctypes.create_string_buffer(16384)
    try:
        if m == "asio":
            rc = lib.audio_list_asio_drivers(buf, len(buf))
        else:
            rc = lib.audio_list_wasapi_devices(buf, len(buf))
        if rc >= 0:
            items = json.loads(buf.value.decode("utf-8", errors="replace") or "[]")
            for it in items:
                if isinstance(it, dict) and it.get("name"):
                    out.append({"id": str(it.get("id", "")), "name": str(it["name"]), "default": False})
    except Exception:
        pass
    return out


class _MciWorkerThread:
    """Dedicated single-STA thread for all WinMM MCI commands (prevents multi-thread MCI leaks)."""

    def __init__(self, alias: str = "sacd_audition"):
        self.alias = alias
        self._q: "queue.Queue[Optional[Tuple[str, Optional[queue.Queue]]]]" = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._open = False
        self._ever_opened = False

    def _ensure_started(self) -> None:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, daemon=True, name="SacdMciWorker")
                self._thread.start()

    def _raw_mci(self, cmd: str) -> str:
        buf = ctypes.create_unicode_buffer(512)
        err = ctypes.windll.winmm.mciSendStringW(cmd, buf, 511, None)
        if err != 0:
            err_buf = ctypes.create_unicode_buffer(256)
            ctypes.windll.winmm.mciGetErrorStringW(err, err_buf, 255)
            raise RuntimeError(err_buf.value or f"MCI error {err}")
        return buf.value

    def _loop(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                break
            cmd, resp_q = item
            try:
                if cmd.startswith("open "):
                    for pre_c in (f"stop {self.alias}", f"close {self.alias}", "stop all", "close all"):
                        try:
                            self._raw_mci(pre_c)
                        except Exception:
                            pass
                    self._ever_opened = True
                res = self._raw_mci(cmd)
                if cmd.startswith("open "):
                    self._open = True
                elif cmd.startswith("close "):
                    self._open = False
                if resp_q is not None:
                    resp_q.put((True, res))
            except Exception as exc:
                if cmd.startswith("open "):
                    self._open = False
                if resp_q is not None:
                    resp_q.put((False, exc))

    def call(self, cmd: str) -> str:
        if sys.platform != "win32":
            return ""
        self._ensure_started()
        rq: "queue.Queue[Tuple[bool, object]]" = queue.Queue(maxsize=1)
        self._q.put((cmd, rq))
        ok, payload = rq.get(timeout=5.0)
        if not ok:
            raise payload  # type: ignore[misc]
        return str(payload)

    def close_quiet(self) -> None:
        if sys.platform != "win32":
            return
        if not self._ever_opened and not self._open:
            return
        for c in (f"stop {self.alias}", f"close {self.alias}", "stop all", "close all"):
            try:
                self.call(c)
            except Exception:
                pass
        self._open = False


class QuickAuditionPlayer:
    def __init__(self):
        self._tmp_dir = tempfile.mkdtemp(prefix="sacd_audition_")
        self._lock = threading.Lock()
        self._backend_op_lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._all_play_procs: set = set()
        self._active_render_procs: set = set()
        self._render_cancel: threading.Event = threading.Event()
        self._feeder_thread: Optional[threading.Thread] = None
        self._feeder_stop: threading.Event = threading.Event()
        self._dll_active: bool = False
        self._dll_stream_id: int = 0
        self._dll_sr: int = 48000
        self._dll_start_frame: int = 0
        self._mci_worker = _MciWorkerThread("sacd_audition")
        self._mci_open = False

        self._output_mode: str = "wasapi_shared"
        self._device_id: str = ""
        self._exclusive_rate: int = 88200

        self._current_wav: Optional[str] = None
        self._wav_raw: Optional[str] = None
        self._wav_mastered: Optional[str] = None
        self._wav_dop: Optional[str] = None
        self._playing_dop: bool = False
        self._ab_mode: str = "mastered"  # "mastered" | "raw"
        self._volume: int = 85
        self._current_label: str = ""
        self._duration_sec: float = 0.0
        self._state: str = "stopped"  # stopped | loading | playing | paused
        self._play_offset_sec: float = 0.0
        self._play_started_ts: float = 0.0
        self._play_gen: int = 0

        # Optional test hook `(wav_path, is_dop, gen) -> None` for deterministic headless stress tests
        self._test_backend_hook: Optional[Callable[[str, bool, int], None]] = None
        atexit.register(self.cleanup)

    @property
    def ab_mode(self) -> str:
        return self._ab_mode

    @property
    def volume(self) -> int:
        return self._volume

    @property
    def output_mode(self) -> str:
        return self._output_mode

    @property
    def device_id(self) -> str:
        return self._device_id

    @property
    def is_dop_active(self) -> bool:
        with self._lock:
            return bool(self._playing_dop and self._state in ("playing", "paused", "loading"))

    def configure_output(
        self,
        mode: str = "wasapi_shared",
        device_id: str = "",
        exclusive_rate: int = 88200,
    ) -> None:
        """Select playback backend mode (`wasapi_shared`, `wasapi_exclusive`, `wasapi_dop`, `asio`) & target device."""
        clean_mode = (mode or "wasapi_shared").strip().lower()
        if clean_mode not in AUDIO_OUTPUT_MODES:
            clean_mode = "wasapi_shared"
        need_stop = False
        with self._lock:
            if (
                clean_mode != self._output_mode
                or (device_id or "") != self._device_id
                or int(exclusive_rate or 88200) != self._exclusive_rate
            ):
                need_stop = True
                self._output_mode = clean_mode
                self._device_id = device_id or ""
                self._exclusive_rate = int(exclusive_rate or 88200)
        if need_stop:
            self.stop()

    def cleanup(self) -> None:
        self.stop()
        _release_global_player(self)
        if os.path.isdir(self._tmp_dir):
            try:
                shutil.rmtree(self._tmp_dir, ignore_errors=True)
            except OSError:
                pass

    def _wav_duration(self, wav_path: str) -> float:
        with wave.open(wav_path, "rb") as w:
            fr = w.getframerate() or 48000
            return w.getnframes() / float(fr)

    def _run_cancellable(self, cmd: List[str], cancel_event: Optional[threading.Event] = None) -> subprocess.CompletedProcess:
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=creation_flags,
        )
        with self._lock:
            if cancel_event is not None and cancel_event.is_set():
                try:
                    proc.terminate()
                except Exception:
                    pass
                raise InterruptedError("Audition render cancelled.")
            self._active_render_procs.add(proc)
        try:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    try:
                        proc.terminate()
                        proc.wait(timeout=0.5)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                    raise InterruptedError("Audition render cancelled.")
                rc = proc.poll()
                if rc is not None:
                    out, err = proc.communicate()
                    return subprocess.CompletedProcess(cmd, rc, out, err)
                time.sleep(0.03)
        finally:
            with self._lock:
                self._active_render_procs.discard(proc)

    def set_volume(self, vol_0_100: int) -> int:
        """
        Set playback volume in range 0..100.
        Strictly ignores hardware/digital attenuation when bit-exact DoP streaming is active.
        """
        with self._lock:
            v = max(0, min(100, int(vol_0_100)))
            if self._playing_dop and self._state in ("playing", "paused"):
                return self._volume
            self._volume = v
            if self._dll_active and not self._playing_dop:
                lib = _load_audio_out_dll()
                if lib is not None:
                    try:
                        lib.audio_set_volume(ctypes.c_float(v / 100.0))
                    except Exception:
                        pass
            elif sys.platform == "win32" and self._mci_open:
                try:
                    self._mci_worker.call(f"setaudio {self._mci_worker.alias} volume to {v * 10}")
                except Exception:
                    pass
            return v

    # -------------------------------------------------------------------------
    # Preview Renderers (Standard PCM, High-Res Exclusive PCM, & Native DoP)
    # -------------------------------------------------------------------------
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
        sample_rate: int = 48000,
        bit_depth: int = 16,
        cancel_event: Optional[threading.Event] = None,
    ) -> str:
        """Render an SACD ISO track to a cached stereo preview WAV (Mastered or Raw A/B)."""
        mode_tag = "mast" if mastering_preview else "raw"
        key = (
            f"iso|{os.path.abspath(disc.iso_path)}|{area.toc_start_lsn}|{track.index}|"
            f"{track.start_lsn}|{max_sec or ''}|{mode_tag}|{pcm_gain_db:g}|{pcm_lpf_hz or 0}|"
            f"{limiter_mode}|{downmix_mode}|{int(dc_block)}|{int(phase_invert)}|{channel_map}|"
            f"{sample_rate}|{bit_depth}"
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
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Audition render cancelled.")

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

        codec = "pcm_s24le" if int(bit_depth) == 24 else "pcm_s16le"
        with tempfile.TemporaryDirectory(prefix="sacd_aud_tmp_") as sub:
            tmp_dsf = os.path.join(sub, "track.dsf")
            self._produce_dsf_cancellable(frames, is_dst, area.channels, area.sample_rate, tmp_dsf, cancel_event=cancel_event)
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Audition render cancelled.")
            cmd = [ffmpeg, "-y", "-v", "error", "-i", tmp_dsf]
            if max_sec and max_sec > 0:
                cmd += ["-t", f"{max_sec:.3f}"]
            if af_chain:
                cmd += ["-af", af_chain]
            cmd += ["-ac", "2", "-ar", str(int(sample_rate)), "-c:a", codec, out_wav]
            res = self._run_cancellable(cmd, cancel_event=cancel_event)
            if res.returncode != 0 or not os.path.isfile(out_wav):
                raise RuntimeError(f"Audition render failed: {(res.stderr or res.stdout).strip()}")
        return out_wav

    def _produce_dsf_cancellable(
        self,
        frames: List[bytes],
        is_dst: bool,
        channels: int,
        sample_rate: int,
        target_dsf: str,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        if not is_dst:
            _write_dsf_from_interleaved_frames(frames, channels, sample_rate, target_dsf, b"")
            return
        cladst = _find_cladst()
        with tempfile.TemporaryDirectory(prefix="sacd_ext_c_") as sub:
            tmp_dst_dff = os.path.join(sub, "dst.dff")
            _write_dff(frames, channels, sample_rate, tmp_dst_dff, is_dst=True)
            res = self._run_cancellable([cladst, "-d", "-f", tmp_dst_dff, target_dsf], cancel_event=cancel_event)
            if res.returncode != 0 or not os.path.isfile(target_dsf):
                raise RuntimeError(f"DST decode failed: {(res.stderr or res.stdout).strip()}")

    def prepare_iso_track_dop(
        self,
        disc: SacdDiscInfo,
        area: SacdAreaInfo,
        track: SacdTrackInfo,
        cancel_event: Optional[threading.Event] = None,
    ) -> Tuple[str, int]:
        """Extract raw DSD64 frames from an ISO track (decoding DST if needed) and encapsulate as DoP v1.1 WAV."""
        key = f"iso_dop|{os.path.abspath(disc.iso_path)}|{area.toc_start_lsn}|{track.index}|{track.start_lsn}"
        h = hashlib.sha1(key.encode("utf-8", errors="ignore")).hexdigest()[:16]
        out_wav = os.path.join(self._tmp_dir, f"aud_dop_{h}.wav")
        dop_sr = dop_sample_rate_for_dsd(area.sample_rate or 2822400)
        if os.path.isfile(out_wav) and os.path.getsize(out_wav) > 44:
            return out_wav, dop_sr

        frames, is_dst = _extract_raw_frames(disc, track.start_lsn, track.length_lsn)
        if not frames:
            raise ValueError(f"No audio frames found for track {track.index}.")
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Audition render cancelled.")

        if not is_dst:
            raw = b"".join(frames)
            usable = (len(raw) // area.channels) * area.channels
            raw = raw[:usable]
            ch_bufs = [raw[c::area.channels] for c in range(area.channels)]
            return write_dop_wav(ch_bufs[:2], out_wav, dsd_rate=area.sample_rate or 2822400)

        cladst = _find_cladst()
        with tempfile.TemporaryDirectory(prefix="sacd_dop_iso_") as sub:
            tmp_dff = os.path.join(sub, "dst.dff")
            tmp_dsf = os.path.join(sub, "dec.dsf")
            _write_dff(frames, area.channels, area.sample_rate, tmp_dff, is_dst=True)
            res = self._run_cancellable([cladst, "-d", "-f", tmp_dff, tmp_dsf], cancel_event=cancel_event)
            if res.returncode != 0 or not os.path.isfile(tmp_dsf):
                raise RuntimeError(f"cladst decode failed for DoP: {(res.stderr or res.stdout).strip()}")
            trk = _read_dsf(tmp_dsf)
            return write_dop_wav(trk.channel_data[:2], out_wav, dsd_rate=trk.sample_rate)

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
        sample_rate: int = 48000,
        bit_depth: int = 16,
        cancel_event: Optional[threading.Event] = None,
    ) -> str:
        """Render a local audio file (.dsf/.dff/.wv/.flac/.wav/.aiff/.m4a) to a cached stereo preview WAV."""
        mode_tag = "mast" if mastering_preview else "raw"
        key = (
            f"file|{os.path.abspath(file_path)}|{start_sec:.3f}|{end_sec or ''}|{mode_tag}|"
            f"{pcm_gain_db:g}|{pcm_lpf_hz or 0}|{limiter_mode}|{downmix_mode}|"
            f"{int(dc_block)}|{int(phase_invert)}|{channel_map}|{sample_rate}|{bit_depth}"
        )
        h = hashlib.sha1(key.encode("utf-8", errors="ignore")).hexdigest()[:16]
        out_wav = os.path.join(self._tmp_dir, f"aud_{h}.wav")
        if os.path.isfile(out_wav) and os.path.getsize(out_wav) > 44:
            return out_wav

        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            raise FileNotFoundError("ffmpeg not found (required for Quick Audition playback).")

        ext = os.path.splitext(file_path)[1].lower()
        codec = "pcm_s24le" if int(bit_depth) == 24 else "pcm_s16le"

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
            cmd += ["-ac", "2", "-ar", str(int(sample_rate)), "-c:a", codec, out_wav]
            res = self._run_cancellable(cmd, cancel_event=cancel_event)
            if res.returncode != 0 or not os.path.isfile(out_wav):
                raise RuntimeError(f"Audition render failed: {(res.stderr or res.stdout).strip()}")

        if ext == ".wv":
            wvunpack = _find_wvunpack()
            with tempfile.TemporaryDirectory(prefix="sacd_aud_wv_") as sub:
                tmp_dsf = os.path.join(sub, "unpacked.dsf")
                res = self._run_cancellable([wvunpack, "--dsf", "-y", "-q", file_path, "-o", tmp_dsf], cancel_event=cancel_event)
                if res.returncode != 0 or not os.path.isfile(tmp_dsf):
                    raise RuntimeError(f"WavPack unpack failed: {(res.stderr or res.stdout).strip()}")
                _render(tmp_dsf, True)
        else:
            _render(file_path, ext in (".dsf", ".dff"))
        return out_wav

    def prepare_file_dop(
        self,
        file_path: str,
        cancel_event: Optional[threading.Event] = None,
    ) -> Tuple[str, int]:
        """Encapsulate a native `.dsf`, `.dff`, or `.wv` DSD track directly into DoP v1.1 WAV at native rate."""
        ext = os.path.splitext(file_path)[1].lower()
        if ext not in (".dsf", ".dff", ".wv"):
            raise ValueError(f"Native DoP requires DSD source (.dsf, .dff, .wv); got '{ext}'.")
        key = f"file_dop|{os.path.abspath(file_path)}|{os.path.getsize(file_path)}"
        h = hashlib.sha1(key.encode("utf-8", errors="ignore")).hexdigest()[:16]
        out_wav = os.path.join(self._tmp_dir, f"aud_dop_{h}.wav")

        if ext == ".dsf":
            trk = _read_dsf(file_path)
        elif ext == ".dff":
            trk = _read_dff(file_path)
        else:
            trk = _read_wv(file_path)

        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Audition render cancelled.")
        dop_sr = dop_sample_rate_for_dsd(trk.sample_rate)
        if os.path.isfile(out_wav) and os.path.getsize(out_wav) > 44:
            return out_wav, dop_sr
        return write_dop_wav(trk.channel_data[:2], out_wav, dsd_rate=trk.sample_rate)

    # -------------------------------------------------------------------------
    # Single-Instance Playback & Streaming Engine Control
    # -------------------------------------------------------------------------
    def _stop_backend_locked(self) -> Tuple[Optional[threading.Thread], list]:
        """
        Halt active native output, signal feeder thread to exit, cancel in-flight
        render subprocesses, and return `(feeder_thread_to_join, procs_to_kill)`.
        Caller must hold `self._lock`.
        """
        self._feeder_stop.set()
        ft = self._feeder_thread
        self._feeder_thread = None
        self._dll_stream_id = 0

        if self._dll_active:
            lib = _load_audio_out_dll()
            if lib is not None:
                try:
                    lib.audio_close()
                except Exception:
                    pass
            self._dll_active = False

        if sys.platform == "win32" and (self._mci_open or self._mci_worker._ever_opened):
            self._mci_worker.close_quiet()
            self._mci_open = False

        procs: list = []
        if self._proc is not None:
            procs.append(self._proc)
            self._all_play_procs.discard(self._proc)
            self._proc = None
        if self._all_play_procs:
            procs.extend(self._all_play_procs)
            self._all_play_procs.clear()
        for p in procs:
            try:
                p.terminate()
            except Exception:
                pass

        procs.extend(self._active_render_procs)
        return ft, procs

    def _kill_procs_fast(self, procs: list) -> None:
        if not procs:
            return
        for p in procs:
            try:
                if p.poll() is None:
                    p.terminate()
            except Exception:
                pass
        deadline = time.monotonic() + 0.15
        for p in procs:
            try:
                if p.poll() is None:
                    rem = max(0.0, deadline - time.monotonic())
                    p.wait(timeout=rem)
            except Exception:
                pass
            try:
                if p.poll() is None:
                    p.kill()
                    p.wait(timeout=0.1)
            except Exception:
                pass

    def _finish_teardown(self, ft: Optional[threading.Thread], procs: list) -> None:
        """Terminate subprocesses and join feeder thread outside `self._lock` to prevent deadlock."""
        self._kill_procs_fast(procs)
        if ft is not None and ft is not threading.current_thread():
            ft.join(timeout=2.5)

    def _cancel_inflight(self) -> int:
        """Invalidate prior loads, stop active audio/renders atomically, and return new `_play_gen`."""
        with self._lock:
            self._play_gen += 1
            stop_gen = self._play_gen
            self._render_cancel.set()
            self._feeder_stop.set()
            self._state = "stopped"
        with self._backend_op_lock:
            ft: Optional[threading.Thread] = None
            procs: list = []
            with self._lock:
                if self._play_gen == stop_gen:
                    ft, procs = self._stop_backend_locked()
            self._finish_teardown(ft, procs)
        return stop_gen

    def _feeder_loop(
        self,
        wav_path: str,
        pos_sec: float,
        is_dop: bool,
        stop_evt: threading.Event,
        gen: int,
        stream_id: int = 0,
    ) -> None:
        lib = _load_audio_out_dll()
        if lib is None:
            return
        use_stream_api = bool(stream_id and hasattr(lib, "audio_write_stream"))
        try:
            with wave.open(wav_path, "rb") as w:
                ch = w.getnchannels()
                sw = w.getsampwidth()
                sr = w.getframerate()
                start_frame = max(0, min(int(round(pos_sec * sr)), max(0, w.getnframes() - 1)))
                w.setpos(start_frame)
                chunk_frames = 4096

                while not stop_evt.is_set():
                    raw = w.readframes(chunk_frames)
                    if not raw:
                        break
                    if sw == 3:
                        # Convert packed 24-bit signed LE [b0, b1, b2] -> int32 [0x00, b0, b1, b2]
                        u8 = np.frombuffer(raw, dtype=np.uint8)
                        n_s = len(u8) // 3
                        u8 = u8[: n_s * 3].reshape(n_s, 3)
                        pad = np.zeros((n_s, 4), dtype=np.uint8)
                        pad[:, 1:4] = u8
                        feed = np.ascontiguousarray(pad).tobytes()
                    elif sw == 2:
                        # int16 -> int32 left-shifted for shared float/24-bit or exclusive 24-in-32
                        s16 = np.frombuffer(raw, dtype="<i2").astype(np.int32)
                        feed = np.ascontiguousarray(s16 << 16).astype("<i4").tobytes()
                    elif sw == 4:
                        feed = raw
                    else:
                        feed = raw

                    off = 0
                    mv = memoryview(feed)
                    total_b = len(feed)
                    frame_bytes = max(4, ch * 4)
                    max_chunk = max(frame_bytes, (65536 // frame_bytes) * frame_bytes)
                    while off < total_b and not stop_evt.is_set():
                        chunk_bytes = bytes(mv[off : off + max_chunk])
                        if use_stream_api:
                            rc = lib.audio_write_stream(stream_id, chunk_bytes, len(chunk_bytes))
                        else:
                            rc = lib.audio_write(chunk_bytes, len(chunk_bytes))
                        if rc < 0:
                            return
                        if rc == 0:
                            stop_evt.wait(0.005)
                        else:
                            off += rc
            if not stop_evt.is_set():
                if not stream_id or not hasattr(lib, "audio_get_stream_id") or int(lib.audio_get_stream_id()) == stream_id:
                    lib.audio_set_eof()
        except Exception:
            pass

    def _start_playback(self, wav_path: str, pos_sec: float, is_dop: bool, expected_gen: int) -> bool:
        """
        Atomically check generation and start audio output.
        Returns True if playback started cleanly, False if superseded by a newer generation.
        """
        _claim_global_player(self)
        with self._backend_op_lock:
            with self._lock:
                if expected_gen != self._play_gen:
                    return False
                ft, procs = self._stop_backend_locked()

            self._finish_teardown(ft, procs)

            with self._lock:
                if expected_gen != self._play_gen:
                    return False

                self._current_wav = wav_path
                self._playing_dop = bool(is_dop)
                self._duration_sec = self._wav_duration(wav_path)
                pos_sec = max(0.0, min(pos_sec, max(0.0, self._duration_sec - 0.05)))

                if self._test_backend_hook is not None:
                    self._test_backend_hook(wav_path, bool(is_dop), expected_gen)
                    self._play_offset_sec = pos_sec
                    self._play_started_ts = time.monotonic()
                    self._state = "playing"
                    return True

                if sys.platform == "win32":
                    def _start_mci_win() -> None:
                        safe_path = wav_path.replace('"', "")
                        alias = self._mci_worker.alias
                        try:
                            self._mci_worker.call(f'open "{safe_path}" type waveaudio alias {alias}')
                            self._mci_open = True
                            self._mci_worker.call(f"set {alias} time format milliseconds")
                            try:
                                self._mci_worker.call(f"setaudio {alias} volume to {self._volume * 10}")
                            except Exception:
                                pass
                            ms = int(round(pos_sec * 1000.0))
                            self._mci_worker.call(f"play {alias} from {ms}")
                        except Exception:
                            self._mci_worker.close_quiet()
                            self._mci_open = False
                            raise

                    lib = _load_audio_out_dll()
                    if lib is not None:
                        with wave.open(wav_path, "rb") as w:
                            sr = w.getframerate()
                            ch = w.getnchannels()
                        err_buf = ctypes.create_string_buffer(512)
                        mode = self._output_mode
                        use_dll = True
                        if mode == "asio":
                            rc = lib.audio_open_asio(
                                self._device_id.encode("utf-8"),
                                sr,
                                ch,
                                1 if is_dop else 0,
                                err_buf,
                                len(err_buf),
                            )
                            if rc != 0:
                                raise RuntimeError(err_buf.value.decode("utf-8", errors="replace") or "ASIO open failed.")
                        else:
                            excl = 1 if (mode in ("wasapi_exclusive", "wasapi_dop") or is_dop) else 0
                            rc = lib.audio_open_wasapi(
                                self._device_id.encode("utf-8"),
                                excl,
                                sr,
                                ch,
                                32,
                                24,
                                0,
                                1 if is_dop else 0,
                                err_buf,
                                len(err_buf),
                            )
                            if rc != 0:
                                if mode == "wasapi_shared" and not is_dop:
                                    use_dll = False
                                else:
                                    raise RuntimeError(err_buf.value.decode("utf-8", errors="replace") or "WASAPI open failed.")

                        if use_dll:
                            stream_id = int(lib.audio_get_stream_id()) if hasattr(lib, "audio_get_stream_id") else 0
                            lib.audio_set_volume(ctypes.c_float(1.0 if is_dop else (self._volume / 100.0)))
                            self._dll_active = True
                            self._dll_stream_id = stream_id
                            self._dll_sr = sr
                            self._dll_start_frame = int(round(pos_sec * sr))
                            self._feeder_stop = threading.Event()
                            self._feeder_thread = threading.Thread(
                                target=self._feeder_loop,
                                args=(wav_path, pos_sec, is_dop, self._feeder_stop, expected_gen, stream_id),
                                daemon=True,
                                name="SacdAudioFeeder",
                            )
                            self._feeder_thread.start()
                        else:
                            _start_mci_win()
                    else:
                        if is_dop or self._output_mode != "wasapi_shared":
                            raise RuntimeError("Native DoP/Exclusive/ASIO playback requires bin/audio_out.dll.")
                        _start_mci_win()
                else:
                    ffplay = find_tool_binary("ffplay")
                    if not ffplay:
                        raise FileNotFoundError("ffplay not found for audio audition.")
                    vol = 100 if is_dop else self._volume
                    cmd = [
                        ffplay, "-nodisp", "-autoexit", "-loglevel", "quiet",
                        "-volume", str(vol),
                        "-ss", f"{pos_sec:.3f}",
                        wav_path,
                    ]
                    self._proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    self._all_play_procs.add(self._proc)

                self._play_offset_sec = pos_sec
                self._play_started_ts = time.monotonic()
                self._state = "playing"
                return True

    def _play_wav_from(self, wav_path: str, pos_sec: float = 0.0, is_dop: bool = False) -> None:
        with self._lock:
            gen = self._play_gen
        self._start_playback(wav_path, pos_sec, is_dop, gen)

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
        _claim_global_player(self)
        with self._lock:
            self._play_gen += 1
            seq = self._play_gen
            self._render_cancel.set()
            self._feeder_stop.set()
            self._render_cancel = threading.Event()
            cancel_evt = self._render_cancel
            self._current_wav = None
            self._wav_mastered = None
            self._wav_raw = None
            self._wav_dop = None
            self._duration_sec = 0.0
            self._play_offset_sec = 0.0
            self._playing_dop = False
            self._state = "loading"
            self._current_label = label or f"{track.index:02d} - {track.title}"
            out_mode = self._output_mode
            excl_rate = self._exclusive_rate
        with self._backend_op_lock:
            ft: Optional[threading.Thread] = None
            procs: list = []
            with self._lock:
                if self._play_gen == seq:
                    ft, procs = self._stop_backend_locked()
            self._finish_teardown(ft, procs)

        def _render_pcm_pair(hi_res: bool) -> Tuple[str, str]:
            target_sr = excl_rate if hi_res else 48000
            target_bits = 24 if hi_res else 16
            w_mast = self.prepare_iso_track_preview(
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
                sample_rate=target_sr,
                bit_depth=target_bits,
                cancel_event=cancel_evt,
            )
            w_raw = self.prepare_iso_track_preview(
                disc,
                area,
                track,
                mastering_preview=False,
                sample_rate=target_sr,
                bit_depth=target_bits,
                cancel_event=cancel_evt,
            )
            return w_mast, w_raw

        def worker():
            try:
                use_dop = out_mode in ("wasapi_dop", "asio")
                wav_dop = None
                if use_dop:
                    try:
                        wav_dop, _sr = self.prepare_iso_track_dop(disc, area, track, cancel_event=cancel_evt)
                    except InterruptedError:
                        return
                    except Exception:
                        if out_mode == "wasapi_dop":
                            raise
                        use_dop = False

                if use_dop and wav_dop:
                    with self._lock:
                        if seq != self._play_gen or cancel_evt.is_set():
                            return
                        self._wav_mastered = None
                        self._wav_raw = None
                        self._wav_dop = wav_dop

                    try:
                        started = self._start_playback(wav_dop, 0.0, True, seq)
                    except Exception:
                        if out_mode == "asio":
                            wav_mast, wav_raw = _render_pcm_pair(True)
                            with self._lock:
                                if seq != self._play_gen or cancel_evt.is_set():
                                    return
                                self._wav_mastered = wav_mast
                                self._wav_raw = wav_raw
                                fallback_wav = wav_mast if self._ab_mode == "mastered" else wav_raw
                            started = self._start_playback(fallback_wav, 0.0, False, seq)
                        else:
                            raise
                else:
                    hi_res = out_mode in ("wasapi_exclusive", "asio")
                    wav_mast, wav_raw = _render_pcm_pair(hi_res)
                    with self._lock:
                        if seq != self._play_gen or cancel_evt.is_set():
                            return
                        self._wav_mastered = wav_mast
                        self._wav_raw = wav_raw
                        self._wav_dop = wav_dop
                        active_wav = wav_mast if self._ab_mode == "mastered" else wav_raw
                    started = self._start_playback(active_wav, 0.0, False, seq)

                if started and on_ready:
                    on_ready()
            except InterruptedError:
                pass
            except Exception as exc:
                notify_err = False
                with self._lock:
                    if seq == self._play_gen and not cancel_evt.is_set():
                        self._state = "stopped"
                        notify_err = True
                if notify_err and on_error:
                    on_error(str(exc))

        threading.Thread(target=worker, daemon=True, name="SacdAuditionLoader").start()

    def play_file_ab(
        self,
        file_path: str,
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
        start_sec: float = 0.0,
        end_sec: Optional[float] = None,
    ) -> None:
        """Audition a local audio file (`.dsf`, `.dff`, `.wv`, `.flac`, `.wav`, `.aiff`, `.m4a`) or CUE slice."""
        _claim_global_player(self)
        with self._lock:
            self._play_gen += 1
            seq = self._play_gen
            self._render_cancel.set()
            self._feeder_stop.set()
            self._render_cancel = threading.Event()
            cancel_evt = self._render_cancel
            self._current_wav = None
            self._wav_mastered = None
            self._wav_raw = None
            self._wav_dop = None
            self._duration_sec = 0.0
            self._play_offset_sec = 0.0
            self._playing_dop = False
            self._state = "loading"
            self._current_label = label or os.path.basename(file_path)
            out_mode = self._output_mode
            excl_rate = self._exclusive_rate
        with self._backend_op_lock:
            ft: Optional[threading.Thread] = None
            procs: list = []
            with self._lock:
                if self._play_gen == seq:
                    ft, procs = self._stop_backend_locked()
            self._finish_teardown(ft, procs)

        def _render_pcm_pair(hi_res: bool) -> Tuple[str, str]:
            target_sr = excl_rate if hi_res else 48000
            target_bits = 24 if hi_res else 16
            w_mast = self.prepare_file_preview(
                file_path,
                start_sec=start_sec,
                end_sec=end_sec,
                mastering_preview=True,
                pcm_gain_db=pcm_gain_db,
                pcm_lpf_hz=pcm_lpf_hz,
                limiter_mode=limiter_mode,
                downmix_mode=downmix_mode,
                dc_block=dc_block,
                phase_invert=phase_invert,
                channel_map=channel_map,
                sample_rate=target_sr,
                bit_depth=target_bits,
                cancel_event=cancel_evt,
            )
            w_raw = self.prepare_file_preview(
                file_path,
                start_sec=start_sec,
                end_sec=end_sec,
                mastering_preview=False,
                sample_rate=target_sr,
                bit_depth=target_bits,
                cancel_event=cancel_evt,
            )
            return w_mast, w_raw

        def worker():
            try:
                ext = os.path.splitext(file_path)[1].lower()
                is_dsd_file = ext in (".dsf", ".dff", ".wv")
                is_cue_slice = (float(start_sec or 0.0) > 0.0) or (end_sec is not None)
                use_dop = (out_mode in ("wasapi_dop", "asio")) and is_dsd_file and (not is_cue_slice)
                wav_dop = None
                if use_dop:
                    try:
                        wav_dop, _sr = self.prepare_file_dop(file_path, cancel_event=cancel_evt)
                    except InterruptedError:
                        return
                    except Exception:
                        if out_mode == "wasapi_dop":
                            raise
                        use_dop = False

                if use_dop and wav_dop:
                    with self._lock:
                        if seq != self._play_gen or cancel_evt.is_set():
                            return
                        self._wav_mastered = None
                        self._wav_raw = None
                        self._wav_dop = wav_dop

                    try:
                        started = self._start_playback(wav_dop, 0.0, True, seq)
                    except Exception:
                        if out_mode == "asio":
                            wav_mast, wav_raw = _render_pcm_pair(True)
                            with self._lock:
                                if seq != self._play_gen or cancel_evt.is_set():
                                    return
                                self._wav_mastered = wav_mast
                                self._wav_raw = wav_raw
                                fallback_wav = wav_mast if self._ab_mode == "mastered" else wav_raw
                            started = self._start_playback(fallback_wav, 0.0, False, seq)
                        else:
                            raise
                else:
                    hi_res = out_mode in ("wasapi_exclusive", "asio")
                    wav_mast, wav_raw = _render_pcm_pair(hi_res)
                    with self._lock:
                        if seq != self._play_gen or cancel_evt.is_set():
                            return
                        self._wav_mastered = wav_mast
                        self._wav_raw = wav_raw
                        self._wav_dop = wav_dop
                        active_wav = wav_mast if self._ab_mode == "mastered" else wav_raw
                    started = self._start_playback(active_wav, 0.0, False, seq)

                if started and on_ready:
                    on_ready()
            except InterruptedError:
                pass
            except Exception as exc:
                notify_err = False
                with self._lock:
                    if seq == self._play_gen and not cancel_evt.is_set():
                        self._state = "stopped"
                        notify_err = True
                if notify_err and on_error:
                    on_error(str(exc))

        threading.Thread(target=worker, daemon=True, name="SacdAuditionLoader").start()

    def _current_pos_locked(self) -> float:
        if self._dll_active:
            lib = _load_audio_out_dll()
            if lib is not None and self._dll_sr > 0:
                try:
                    frames = int(lib.audio_get_position_frames())
                    return (self._dll_start_frame + frames) / float(self._dll_sr)
                except Exception:
                    pass
        if sys.platform == "win32" and self._mci_open:
            try:
                return int(self._mci_worker.call(f"status {self._mci_worker.alias} position")) / 1000.0
            except Exception:
                pass
        return self._play_offset_sec + (time.monotonic() - self._play_started_ts)

    def toggle_ab_mode(self) -> str:
        """Toggle between 'mastered' and 'raw' preview seamlessly at the current playback timestamp."""
        play_target: Optional[str] = None
        play_pos = 0.0
        target_gen = 0
        with self._lock:
            new_mode = "raw" if self._ab_mode == "mastered" else "mastered"
            self._ab_mode = new_mode
            if self._playing_dop or self._state not in ("playing", "paused"):
                return new_mode
            cand = self._wav_mastered if new_mode == "mastered" else self._wav_raw
            if cand and os.path.isfile(cand):
                if self._state == "playing":
                    play_pos = self._current_pos_locked()
                    play_target = cand
                    self._play_gen += 1
                    target_gen = self._play_gen
                else:
                    self._current_wav = cand
                    self._duration_sec = self._wav_duration(cand)
        if play_target:
            self._start_playback(play_target, play_pos, False, target_gen)
        return new_mode

    def pause_or_resume(self) -> str:
        wav: Optional[str] = None
        off = 0.0
        is_dop = False
        target_gen = 0
        with self._lock:
            if not self._current_wav or self._state not in ("playing", "paused"):
                return self._state
            if self._state == "playing":
                self._play_offset_sec = self._current_pos_locked()
                if self._dll_active:
                    lib = _load_audio_out_dll()
                    if lib is not None:
                        lib.audio_set_paused(1)
                elif sys.platform == "win32" and self._mci_open:
                    self._mci_worker.call(f"pause {self._mci_worker.alias}")
                else:
                    if self._proc is not None:
                        p = self._proc
                        self._proc = None
                        self._all_play_procs.discard(p)
                        try:
                            p.terminate()
                            p.wait(timeout=0.3)
                        except Exception:
                            try:
                                p.kill()
                            except Exception:
                                pass
                self._state = "paused"
                return self._state
            elif self._state == "paused":
                if self._dll_active:
                    lib = _load_audio_out_dll()
                    if lib is not None:
                        lib.audio_set_paused(0)
                    self._play_started_ts = time.monotonic()
                    self._state = "playing"
                    return self._state
                if sys.platform == "win32" and self._mci_open:
                    self._mci_worker.call(f"resume {self._mci_worker.alias}")
                    self._play_started_ts = time.monotonic()
                    self._state = "playing"
                    return self._state
                wav = self._current_wav
                off = self._play_offset_sec
                is_dop = self._playing_dop
                self._play_gen += 1
                target_gen = self._play_gen
            else:
                return self._state

        if wav:
            self._start_playback(wav, off, is_dop, target_gen)
        return self._state

    def seek(self, sec: float) -> None:
        wav: Optional[str] = None
        is_dop = False
        target_gen = 0
        ft: Optional[threading.Thread] = None
        procs: list = []
        paused_only = False
        with self._lock:
            wav = self._current_wav
            if not wav or self._state not in ("playing", "paused"):
                return
            is_dop = self._playing_dop
            sec = max(0.0, min(sec, max(0.0, self._duration_sec - 0.05)))
            if self._state == "paused":
                self._play_offset_sec = sec
                if self._dll_active:
                    ft, procs = self._stop_backend_locked()
                elif sys.platform == "win32" and self._mci_open:
                    ms = int(round(sec * 1000.0))
                    self._mci_worker.call(f"seek {self._mci_worker.alias} to {ms}")
                paused_only = True
            else:
                self._play_gen += 1
                target_gen = self._play_gen
        if paused_only:
            self._finish_teardown(ft, procs)
            return
        self._start_playback(wav, sec, is_dop, target_gen)

    def stop(self) -> None:
        with self._lock:
            self._play_gen += 1
            stop_gen = self._play_gen
            self._render_cancel.set()
            self._feeder_stop.set()
            self._current_wav = None
            self._wav_mastered = None
            self._wav_raw = None
            self._wav_dop = None
            self._duration_sec = 0.0
            self._play_offset_sec = 0.0
            self._playing_dop = False
            self._state = "stopped"
        with self._backend_op_lock:
            ft: Optional[threading.Thread] = None
            procs: list = []
            with self._lock:
                if self._play_gen == stop_gen:
                    ft, procs = self._stop_backend_locked()
            self._finish_teardown(ft, procs)

    def get_status(self) -> Tuple[float, float, str, str]:
        """Return `(position_sec, duration_sec, state, track_label)`."""
        ft: Optional[threading.Thread] = None
        procs: list = []
        result: Optional[Tuple[float, float, str, str]] = None

        with self._lock:
            dur = self._duration_sec
            lbl = self._current_label
            if self._state == "playing":
                if self._dll_active:
                    lib = _load_audio_out_dll()
                    if lib is not None:
                        try:
                            if lib.audio_is_finished():
                                ft, procs = self._stop_backend_locked()
                                self._state = "stopped"
                                self._play_offset_sec = 0.0
                                self._playing_dop = False
                                result = (0.0, dur, "stopped", lbl)
                            else:
                                pos = self._current_pos_locked()
                                result = (min(pos, dur), dur, "playing", lbl)
                        except Exception:
                            pass
                elif sys.platform == "win32" and self._mci_open:
                    try:
                        alias = self._mci_worker.alias
                        mode = self._mci_worker.call(f"status {alias} mode").strip().lower()
                        pos = int(self._mci_worker.call(f"status {alias} position")) / 1000.0
                        if mode == "stopped":
                            ft, procs = self._stop_backend_locked()
                            self._state = "stopped"
                            self._play_offset_sec = 0.0
                            result = (0.0, dur, "stopped", lbl)
                        else:
                            result = (min(pos, dur), dur, "playing", lbl)
                    except Exception:
                        pass
                if result is None:
                    if self._proc is not None and self._proc.poll() is not None:
                        self._all_play_procs.discard(self._proc)
                        self._proc = None
                        self._state = "stopped"
                        self._play_offset_sec = 0.0
                        result = (0.0, dur, "stopped", lbl)
                    else:
                        pos = self._play_offset_sec + (time.monotonic() - self._play_started_ts)
                        if dur > 0 and pos >= dur:
                            ft, procs = self._stop_backend_locked()
                            self._state = "stopped"
                            self._play_offset_sec = 0.0
                            result = (0.0, dur, "stopped", lbl)
                        else:
                            result = (min(pos, dur), dur, "playing", lbl)
            else:
                result = (self._play_offset_sec, dur, self._state, lbl)

        if ft is not None or procs:
            self._finish_teardown(ft, procs)
        return result
