"""
EBU R128 Loudness, True-Peak (dBTP), and ReplayGain 2.0 Scanner using FFmpeg.
"""

import math
import re
import subprocess
from dataclasses import dataclass
from typing import List, Optional, Tuple

from tools_manager import find_tool_binary


@dataclass
class LoudnessInfo:
    integrated_lufs: float
    loudness_range_lu: float
    true_peak_dbfs: float
    replaygain_db: float
    peak_linear: float


def scan_audio_loudness(
    input_path: str,
    af_prefix: Optional[str] = None,
    ffmpeg_path: Optional[str] = None,
) -> LoudnessInfo:
    """
    Scan integrated loudness (LUFS), loudness range (LRA), and True Peak (dBTP)
    via FFmpeg `ebur128=peak=true`.
    """
    ffmpeg = ffmpeg_path or find_tool_binary("ffmpeg")
    if not ffmpeg:
        raise FileNotFoundError("ffmpeg not found (required for EBU R128 loudness / true-peak scan).")

    af_chain = f"{af_prefix},ebur128=peak=true:framelog=quiet" if af_prefix else "ebur128=peak=true:framelog=quiet"
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    res = subprocess.run(
        [ffmpeg, "-v", "info", "-i", input_path, "-af", af_chain, "-f", "null", "-"],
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

    return LoudnessInfo(
        integrated_lufs=round(lufs, 2),
        loudness_range_lu=round(lra, 2),
        true_peak_dbfs=round(peak_db, 2),
        replaygain_db=rg_db,
        peak_linear=peak_lin,
    )


def compute_album_replaygain(stats: List[LoudnessInfo]) -> Tuple[float, float]:
    """Compute energy-averaged Album ReplayGain (dB) and maximum linear true peak."""
    if not stats:
        return 0.0, 0.0
    energies = [10.0 ** (max(-70.0, s.integrated_lufs) / 10.0) for s in stats]
    avg_energy = sum(energies) / len(energies)
    album_lufs = 10.0 * math.log10(max(avg_energy, 1e-12))
    album_gain = round(max(-30.0, min(30.0, -18.0 - album_lufs)), 2)
    album_peak = round(max(s.peak_linear for s in stats), 6)
    return album_gain, album_peak


def format_rg_gain(db: float) -> str:
    return f"{db:+.2f} dB"


def format_rg_peak(peak_linear: float) -> str:
    return f"{peak_linear:.6f}"
