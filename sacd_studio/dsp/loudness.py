"""
EBU R128 Loudness, True-Peak (dBTP), Dynamic Range (DR14), and ReplayGain 2.0 Scanner using FFmpeg.
"""

import math
import re
import subprocess
from dataclasses import dataclass
from typing import List, Optional, Tuple

import numpy as np

from sacd_studio.services.tools_manager import find_tool_binary


@dataclass
class LoudnessInfo:
    integrated_lufs: float
    loudness_range_lu: float
    true_peak_dbfs: float
    replaygain_db: float
    peak_linear: float
    dr_score: float = 0.0
    crest_db: float = 0.0


def compute_dr_from_pcm(samples_f32: np.ndarray, sample_rate: int = 44100) -> Tuple[float, float]:
    """
    Compute TT-DR / Dynamic Range (DR score) and overall Crest Factor (dB)
    from float32 PCM samples shape `(n_frames, channels)`.
    """
    if samples_f32.size == 0:
        return 0.0, 0.0
    arr = np.asarray(samples_f32, dtype=np.float64)
    if arr.ndim == 1:
        arr = arr[:, None]
    n_frames, channels = arr.shape
    if n_frames == 0 or channels == 0:
        return 0.0, 0.0

    # Global Crest Factor
    g_peak = float(np.max(np.abs(arr)))
    g_rms = float(np.sqrt(np.mean(arr * arr)))
    crest_db = round(20.0 * math.log10(g_peak / max(g_rms, 1e-12)), 2) if g_peak > 1e-12 else 0.0

    block_len = max(1, int(round(3.0 * sample_rate)))
    n_blocks = max(1, n_frames // block_len)
    dr_vals: List[float] = []

    for c in range(channels):
        sig = arr[:, c]
        block_rms: List[float] = []
        block_peaks: List[float] = []
        if n_frames < block_len:
            b = sig
            pk = float(np.max(np.abs(b)))
            # TT-DR weights RMS by sqrt(2) so 0 dBFS full-scale sine wave = DR0
            rms = float(np.sqrt(2.0 * np.mean(b * b)))
            if pk > 1e-9 and rms > 1e-9:
                block_rms.append(rms)
                block_peaks.append(pk)
        else:
            for i in range(n_blocks):
                b = sig[i * block_len : (i + 1) * block_len]
                pk = float(np.max(np.abs(b)))
                rms = float(np.sqrt(2.0 * np.mean(b * b)))
                if pk > 1e-9 and rms > 1e-9:
                    block_rms.append(rms)
                    block_peaks.append(pk)
        if not block_rms:
            continue
        rms_sorted = sorted(block_rms, reverse=True)
        n_top = max(1, int(round(0.2 * len(rms_sorted))))
        top_rms = math.sqrt(sum(r * r for r in rms_sorted[:n_top]) / n_top)
        peaks_sorted = sorted(block_peaks, reverse=True)
        ref_peak = peaks_sorted[1] if len(peaks_sorted) >= 2 else peaks_sorted[0]
        dr_ch = 20.0 * math.log10(max(ref_peak, 1e-12) / max(top_rms, 1e-12))
        dr_vals.append(max(0.0, dr_ch))

    dr_score = round(sum(dr_vals) / len(dr_vals), 2) if dr_vals else 0.0
    return dr_score, crest_db


def scan_file_dr(
    input_path: str,
    af_prefix: Optional[str] = None,
    ffmpeg_path: Optional[str] = None,
) -> Tuple[float, float]:
    """Decode audio via FFmpeg at 44.1 kHz float32 (max 10 min) and compute `(dr_score, crest_db)`."""
    ffmpeg = ffmpeg_path or find_tool_binary("ffmpeg")
    if not ffmpeg:
        return 0.0, 0.0
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    cmd = [ffmpeg, "-v", "error", "-t", "600", "-i", input_path]
    if af_prefix:
        cmd += ["-af", af_prefix]
    cmd += ["-ac", "2", "-ar", "44100", "-f", "f32le", "pipe:1"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=creation_flags)
    raw, _err = proc.communicate()
    if proc.returncode != 0 or len(raw) < 8:
        return 0.0, 0.0
    arr = np.frombuffer(raw, dtype="<f4")
    n = len(arr) // 2
    if n == 0:
        return 0.0, 0.0
    return compute_dr_from_pcm(arr[: n * 2].reshape(n, 2), 44100)


def scan_audio_loudness(
    input_path: str,
    af_prefix: Optional[str] = None,
    ffmpeg_path: Optional[str] = None,
    include_dr: bool = True,
    start_sec: float = 0.0,
    end_sec: Optional[float] = None,
) -> LoudnessInfo:
    """
    Scan integrated loudness (LUFS), loudness range (LRA), True Peak (dBTP),
    and Dynamic Range (DR14 / crest factor) via FFmpeg.
    """
    ffmpeg = ffmpeg_path or find_tool_binary("ffmpeg")
    if not ffmpeg:
        raise FileNotFoundError("ffmpeg not found (required for EBU R128 loudness / true-peak scan).")

    af_chain = f"{af_prefix},ebur128=peak=true:framelog=quiet" if af_prefix else "ebur128=peak=true:framelog=quiet"
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    cmd = [ffmpeg, "-v", "info"]
    if start_sec and float(start_sec) > 0.0:
        cmd += ["-ss", f"{float(start_sec):.6f}"]
    if end_sec is not None:
        cmd += ["-to", f"{float(end_sec):.6f}"]
    cmd += ["-i", input_path, "-af", af_chain, "-f", "null", "-"]
    res = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        creationflags=creation_flags,
    )
    stderr = res.stderr or ""
    if res.returncode != 0 and "Summary:" not in stderr:
        raise RuntimeError(f"Loudness scan failed: {stderr.strip()}")

    summary_idx = stderr.rfind("Summary:")
    block = stderr[summary_idx:] if summary_idx != -1 else stderr

    def _extract_val(pattern: str, default: float) -> float:
        m = re.search(pattern, block, re.IGNORECASE | re.MULTILINE)
        if not m:
            return default
        raw = m.group(1).strip().lower()
        if "inf" in raw or "nan" in raw:
            return default
        try:
            return float(raw)
        except ValueError:
            return default

    lufs = _extract_val(r"^\s*I:\s*([+-]?\d+(?:\.\d+)?|-?inf)\s+LUFS", -70.0)
    lra = _extract_val(r"^\s*LRA:\s*([+-]?\d+(?:\.\d+)?|-?inf)\s+LU", 0.0)
    peak_db = _extract_val(r"^\s*Peak:\s*([+-]?\d+(?:\.\d+)?|-?inf)\s+dBFS", -120.0)

    # ReplayGain 2.0 / EBU R128 reference is -18.0 LUFS
    rg_db = round(-18.0 - lufs, 2)
    rg_db = max(-30.0, min(30.0, rg_db))
    peak_lin = round(10.0 ** (peak_db / 20.0), 6) if peak_db > -120.0 else 0.0

    dr_score, crest_db = (0.0, 0.0)
    if include_dr:
        try:
            dr_score, crest_db = scan_file_dr(input_path, af_prefix=af_prefix, ffmpeg_path=ffmpeg)
        except Exception:
            dr_score, crest_db = (0.0, 0.0)

    return LoudnessInfo(
        integrated_lufs=round(lufs, 2),
        loudness_range_lu=round(lra, 2),
        true_peak_dbfs=round(peak_db, 2),
        replaygain_db=rg_db,
        peak_linear=peak_lin,
        dr_score=dr_score,
        crest_db=crest_db,
    )


def compute_album_lufs(stats: List[LoudnessInfo]) -> float:
    """Compute energy-averaged Album Integrated LUFS across non-silent tracks."""
    if not stats:
        return -70.0
    valid = [s.integrated_lufs for s in stats if s.integrated_lufs > -69.5]
    if not valid:
        return -70.0
    energies = [10.0 ** (v / 10.0) for v in valid]
    avg_energy = sum(energies) / len(energies)
    return round(10.0 * math.log10(max(avg_energy, 1e-12)), 2)


def compute_album_replaygain(stats: List[LoudnessInfo]) -> Tuple[float, float]:
    """Compute energy-averaged Album ReplayGain (dB) and maximum linear true peak."""
    if not stats:
        return 0.0, 0.0
    album_lufs = compute_album_lufs(stats)
    album_gain = round(max(-30.0, min(30.0, -18.0 - album_lufs)), 2)
    album_peak = round(max(s.peak_linear for s in stats), 6)
    return album_gain, album_peak


def format_rg_gain(db: float) -> str:
    return f"{db:+.2f} dB"


def format_rg_peak(peak_linear: float) -> str:
    return f"{peak_linear:.6f}"
