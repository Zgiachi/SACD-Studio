"""
Ultrasonic Spectrum, Waveform Peak, DR14 & Noise-Shaping Analyzer for SACD Studio v1.30.
Pure NumPy + Pillow rendering with zero matplotlib dependency.
"""

import math
import os
import subprocess
import tempfile
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from sacd_studio.dsp.loudness import LoudnessInfo, compute_dr_from_pcm, scan_audio_loudness
from sacd_studio.services.tools_manager import find_tool_binary

_BIT_REV = bytes(int(f"{b:08b}"[::-1], 2) for b in range(256))


def _welch_spectrum_db(sig: np.ndarray, fs: float, max_freq_hz: float, nfft: int = 65536, n_out: int = 1200) -> Tuple[np.ndarray, np.ndarray]:
    """Compute Welch-averaged Hann-windowed FFT magnitude spectrum in dBFS up to `max_freq_hz`."""
    if len(sig) < nfft:
        nfft = max(512, 1 << (len(sig).bit_length() - 1))
    hop = max(256, nfft // 2)
    win = np.hanning(nfft)
    win_norm = float(np.sum(win)) * 0.5
    acc = np.zeros(nfft // 2 + 1, dtype=np.float64)
    count = 0
    for start in range(0, len(sig) - nfft + 1, hop):
        seg = sig[start : start + nfft] * win
        mag = np.abs(np.fft.rfft(seg)) / max(win_norm, 1e-12)
        acc += mag * mag
        count += 1
        if count >= 48:
            break
    if count == 0:
        seg = np.pad(sig, (0, max(0, nfft - len(sig))))[:nfft] * win
        acc = (np.abs(np.fft.rfft(seg)) / max(win_norm, 1e-12)) ** 2
        count = 1

    psd = acc / count
    freqs = np.fft.rfftfreq(nfft, 1.0 / fs)
    mask = freqs <= min(max_freq_hz, fs * 0.5)
    freqs_sel = freqs[mask]
    mag_db = 10.0 * np.log10(np.maximum(psd[mask], 1e-16))

    # Downsample smoothly onto high-resolution visual frequency bins (preserving peaks cleanly)
    if len(freqs_sel) > n_out:
        edges = np.linspace(0, len(freqs_sel), n_out + 1, dtype=int)
        f_out = np.empty(n_out, dtype=np.float64)
        m_out = np.empty(n_out, dtype=np.float64)
        for i in range(n_out):
            s, e = edges[i], max(edges[i] + 1, edges[i + 1])
            f_out[i] = float(np.mean(freqs_sel[s:e]))
            m_out[i] = float(np.max(mag_db[s:e]))
        return f_out, m_out
    return freqs_sel, mag_db


def _extract_waveform_envelope(samples_f32: np.ndarray, bins: int = 1200) -> Tuple[np.ndarray, np.ndarray, np.ndarray, List[int]]:
    if samples_f32.size == 0:
        z = np.zeros(bins, dtype=np.float32)
        return z, z, z, []
    arr = samples_f32 if samples_f32.ndim == 2 else samples_f32[:, None]
    mono = np.mean(arr, axis=1)
    peak_per_sample = np.max(np.abs(arr), axis=1)
    n = len(mono)
    b = min(bins, max(16, n))
    edges = np.linspace(0, n, b + 1, dtype=int)
    w_min = np.empty(b, dtype=np.float32)
    w_max = np.empty(b, dtype=np.float32)
    w_rms = np.empty(b, dtype=np.float32)
    clips: List[int] = []
    for i in range(b):
        s, e = edges[i], max(edges[i] + 1, edges[i + 1])
        seg = mono[s:e]
        w_min[i] = float(np.min(seg))
        w_max[i] = float(np.max(seg))
        w_rms[i] = float(np.sqrt(np.mean(seg * seg)))
        if float(np.max(peak_per_sample[s:e])) >= 0.988:
            clips.append(i)
    return w_min, w_max, w_rms, clips


def _decode_pcm_slice(path: str, sample_rate: int = 88200, max_sec: float = 20.0, af_prefix: Optional[str] = None) -> np.ndarray:
    ffmpeg = find_tool_binary("ffmpeg")
    if not ffmpeg:
        raise FileNotFoundError("ffmpeg not found (required for waveform/spectrum analysis).")
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    cmd = [ffmpeg, "-v", "error", "-t", f"{max_sec:.2f}", "-i", path]
    if af_prefix:
        cmd += ["-af", af_prefix]
    cmd += ["-ac", "2", "-ar", str(sample_rate), "-f", "f32le", "pipe:1"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=creation_flags)
    raw, err = proc.communicate()
    if proc.returncode != 0 or len(raw) < 8:
        raise RuntimeError(f"FFmpeg analysis decode failed: {err.decode('utf-8', errors='replace').strip()}")
    arr = np.frombuffer(raw, dtype="<f4")
    n = len(arr) // 2
    return arr[: n * 2].reshape(n, 2)


def compute_dsd_spectrum_and_waveform(
    dsf_path: str,
    title: str = "",
    pcm_gain_db: float = 0.0,
    pcm_lpf_hz: Optional[int] = None,
    max_sec: float = 20.0,
) -> Dict:
    """
    Analyze a `.dsf` track directly:
    - Reads 1-bit DSD64 stream up to `max_sec` for exact ultrasonic noise-shaping spectrum (0..120 kHz)
    - Uses FFmpeg for PCM waveform envelope, EBU R128 loudness, True Peak, and TT-DR score.
    """
    import struct

    with open(dsf_path, "rb") as f:
        hdr = f.read(28)
        if hdr[:4] != b"DSD ":
            return compute_file_analysis(dsf_path, title=title, max_sec=max_sec)
        if f.read(4) != b"fmt ":
            raise ValueError("Invalid DSF fmt chunk.")
        fmt_sz = struct.unpack("<Q", f.read(8))[0]
        fmt_data = f.read(fmt_sz - 12)
        _fv, _fi, _ct, ch, sr, _bps, sample_count, blk_sz, _res = struct.unpack("<IIIIIIQII", fmt_data[:40])
        if f.read(4) != b"data":
            raise ValueError("Invalid DSF data chunk.")
        _data_sz = struct.unpack("<Q", f.read(8))[0]

        max_bytes_ch = min(int(max_sec * sr / 8.0), (sample_count + 7) // 8)
        n_blocks = max(1, (max_bytes_ch + blk_sz - 1) // blk_sz)
        ch0 = bytearray()
        for _ in range(n_blocks):
            blk = f.read(blk_sz)
            if not blk:
                break
            ch0.extend(blk.translate(_BIT_REV))
            if ch > 1:
                f.seek(blk_sz * (ch - 1), os.SEEK_CUR)

    bits = np.unpackbits(np.frombuffer(bytes(ch0[:max_bytes_ch]), dtype=np.uint8)).astype(np.float32) * 2.0 - 1.0
    freqs, mag_db = _welch_spectrum_db(bits, float(sr), max_freq_hz=120000.0, nfft=32768)

    af_parts = []
    if pcm_lpf_hz:
        af_parts.append(f"lowpass=f={int(pcm_lpf_hz)}:p=2")
    if abs(pcm_gain_db) > 1e-6:
        af_parts.append(f"volume={pcm_gain_db:+.2f}dB")
    af_prefix = ",".join(af_parts) if af_parts else None

    pcm = _decode_pcm_slice(dsf_path, sample_rate=88200, max_sec=max_sec, af_prefix=af_prefix)
    w_min, w_max, w_rms, clips = _extract_waveform_envelope(pcm)
    loud = scan_audio_loudness(dsf_path, af_prefix=af_prefix, include_dr=True)

    return {
        "title": title or os.path.basename(dsf_path),
        "is_dsd": True,
        "sample_rate": sr,
        "duration_sec": sample_count / float(sr),
        "freqs_hz": freqs,
        "mag_db": mag_db,
        "max_freq_hz": 120000.0,
        "wave_min": w_min,
        "wave_max": w_max,
        "wave_rms": w_rms,
        "clip_indices": clips,
        "lufs": loud.integrated_lufs,
        "true_peak_dbfs": loud.true_peak_dbfs,
        "dr_score": loud.dr_score,
        "crest_db": loud.crest_db,
        "lra_lu": loud.loudness_range_lu,
    }


def compute_file_analysis(
    input_path: str,
    title: str = "",
    pcm_gain_db: float = 0.0,
    pcm_lpf_hz: Optional[int] = None,
    max_sec: float = 20.0,
) -> Dict:
    """Analyze any audio file (.dsf, .flac, .wav, .wv, .dff, .m4a, .aiff)."""
    ext = os.path.splitext(input_path)[1].lower()
    if ext == ".dsf":
        return compute_dsd_spectrum_and_waveform(
            input_path, title=title, pcm_gain_db=pcm_gain_db, pcm_lpf_hz=pcm_lpf_hz, max_sec=max_sec
        )

    af_parts = []
    if pcm_lpf_hz:
        af_parts.append(f"lowpass=f={int(pcm_lpf_hz)}:p=2")
    if abs(pcm_gain_db) > 1e-6:
        af_parts.append(f"volume={pcm_gain_db:+.2f}dB")
    af_prefix = ",".join(af_parts) if af_parts else None

    pcm = _decode_pcm_slice(input_path, sample_rate=88200, max_sec=max_sec, af_prefix=af_prefix)
    mono = np.mean(pcm, axis=1)
    freqs, mag_db = _welch_spectrum_db(mono, 88200.0, max_freq_hz=44100.0, nfft=16384)
    w_min, w_max, w_rms, clips = _extract_waveform_envelope(pcm)
    loud = scan_audio_loudness(input_path, af_prefix=af_prefix, include_dr=True)
    dr_fast, crest_fast = compute_dr_from_pcm(pcm, 88200)

    return {
        "title": title or os.path.basename(input_path),
        "is_dsd": False,
        "sample_rate": 88200,
        "duration_sec": len(pcm) / 88200.0,
        "freqs_hz": freqs,
        "mag_db": mag_db,
        "max_freq_hz": 44100.0,
        "wave_min": w_min,
        "wave_max": w_max,
        "wave_rms": w_rms,
        "clip_indices": clips,
        "lufs": loud.integrated_lufs,
        "true_peak_dbfs": loud.true_peak_dbfs,
        "dr_score": loud.dr_score or dr_fast,
        "crest_db": loud.crest_db or crest_fast,
        "lra_lu": loud.loudness_range_lu,
    }


def compute_sdm_comparison_curves(
    orders: Tuple[str, ...] = ("5th", "5th_gentle", "7th", "8th_clans"),
) -> Dict[str, Tuple[np.ndarray, np.ndarray]]:
    """
    Simulate and return `(freqs_hz, mag_db)` noise-shaping spectra (0..120 kHz)
    for comparing DSD sigma-delta modulator profiles.
    """
    from sacd_studio.core.dsd_reader import modulate_pcm_to_dsd

    fs_pcm = 352800
    n_pcm = int(0.35 * fs_pcm)
    t = np.arange(n_pcm, dtype=np.float32) / fs_pcm
    sig = (0.35 * np.sin(2.0 * math.pi * 1000.0 * t)).reshape(-1, 1).astype(np.float32)
    curves: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}
    for order in orders:
        ch_data, _ = modulate_pcm_to_dsd(sig, sdm_order=order, sdm_dither="tpdf", dsd_preset="balanced")
        bits = (np.unpackbits(np.frombuffer(ch_data[0], dtype=np.uint8)).astype(np.float32) * 2.0 - 1.0)[65536:]
        freqs, mag_db = _welch_spectrum_db(bits, 2822400.0, max_freq_hz=120000.0, nfft=32768)
        curves[order] = (freqs, mag_db)
    return curves


def render_analysis_image(
    analysis: Dict,
    width: int = 1960,
    height: int = 1030,
    lpf_cutoff_hz: Optional[int] = 30000,
    overlay_curves: Optional[Dict[str, Tuple[np.ndarray, np.ndarray]]] = None,
) -> Image.Image:
    """Render dark-studio spectrum + waveform + LUFS/dBTP/DR summary chart as a PIL Image."""
    img = Image.new("RGB", (width, height), "#0d1016")
    draw = ImageDraw.Draw(img, "RGBA")
    s = max(1.0, min(width / 860.0, height / 450.0))
    try:
        font = ImageFont.load_default(size=max(11, int(round(12 * s))))
        font_hdr = ImageFont.load_default(size=max(12, int(round(13.5 * s))))
    except TypeError:
        font = ImageFont.load_default()
        font_hdr = font

    def _px(v: float) -> int:
        return int(round(v * s))

    # Header banner
    hdr_text = (
        f"{analysis.get('title', 'Track')[:48]}   |   "
        f"{analysis.get('lufs', -70.0):.1f} LUFS   |   "
        f"Peak: {analysis.get('true_peak_dbfs', -120.0):+.2f} dBTP   |   "
        f"DR: {analysis.get('dr_score', 0.0):.1f}   |   "
        f"Crest: {analysis.get('crest_db', 0.0):.1f} dB"
    )
    draw.text((_px(16), _px(10)), hdr_text, fill="#f3f4f6", font=font_hdr)

    # Panel geometry
    pad_l, pad_r = _px(58), _px(22)
    spec_t, spec_b = _px(36), int(height * 0.62)
    wave_t, wave_b = spec_b + _px(32), height - _px(26)
    pw = max(100, width - pad_l - pad_r)
    sh = max(60, spec_b - spec_t)
    wh = max(40, wave_b - wave_t)
    line_w = max(1, int(round(1.6 * s)))
    grid_w = max(1, int(round(1.0 * s)))

    # Top Panel: Spectrum
    draw.rectangle((pad_l, spec_t, pad_l + pw, spec_b), fill="#111520", outline="#242b3d", width=grid_w)
    max_f = float(analysis.get("max_freq_hz") or 120000.0)
    db_min, db_max = -140.0, 0.0

    # Audio band shade (0 .. 20 kHz)
    audio_x = pad_l + int(min(1.0, 20000.0 / max_f) * pw)
    draw.rectangle((pad_l + 1, spec_t + 1, audio_x, spec_b - 1), fill=(59, 130, 246, 22))
    draw.text((pad_l + _px(8), spec_t + _px(6)), "Audio Band (<= 20 kHz)", fill="#60a5fa", font=font)

    # Gridlines (dB & kHz)
    for db_tick in (-20, -40, -60, -80, -100, -120):
        y = spec_t + int((db_max - db_tick) / (db_max - db_min) * sh)
        draw.line((pad_l, y, pad_l + pw, y), fill="#1e2638", width=grid_w)
        draw.text((_px(8), y - _px(7)), f"{db_tick}dB", fill="#64748b", font=font)

    step_khz = 20 if max_f > 60000 else 10
    for khz in range(step_khz, int(max_f // 1000) + 1, step_khz):
        x = pad_l + int((khz * 1000.0 / max_f) * pw)
        draw.line((x, spec_t, x, spec_b), fill="#1e2638", width=grid_w)
        draw.text((x - _px(10), spec_b + _px(5)), f"{khz}k", fill="#94a3b8", font=font)

    # LPF Cutoff Vertical Marker
    if lpf_cutoff_hz and 0 < lpf_cutoff_hz < max_f:
        lx = pad_l + int((lpf_cutoff_hz / max_f) * pw)
        dash_step = max(6, _px(8))
        dash_len = max(3, _px(4))
        for yy in range(spec_t, spec_b, dash_step):
            draw.line((lx, yy, lx, min(spec_b, yy + dash_len)), fill="#fbbf24", width=line_w)
        draw.text((lx + _px(6), spec_t + _px(18)), f"LPF {lpf_cutoff_hz // 1000}kHz", fill="#fbbf24", font=font)

    def _plot_curve(f_arr, m_arr, color, cw=line_w):
        pts = []
        for fv, mv in zip(f_arr, m_arr):
            x = pad_l + int(max(0.0, min(1.0, float(fv) / max_f)) * pw)
            y = spec_t + int(max(0.0, min(1.0, (db_max - float(mv)) / (db_max - db_min))) * sh)
            pts.append((x, y))
        if len(pts) >= 2:
            draw.line(pts, fill=color, width=cw, joint="curve")

    # Main track spectrum
    freqs = analysis.get("freqs_hz")
    mag_db = analysis.get("mag_db")
    if freqs is not None and mag_db is not None and len(freqs) >= 2:
        _plot_curve(freqs, mag_db, "#38bdf8", cw=line_w)

    # Optional SDM comparison overlays
    if overlay_curves:
        palette = ["#f472b6", "#34d399", "#fbbf24", "#a78bfa"]
        leg_x = pad_l + pw - _px(290)
        for idx, (label, (cf, cm)) in enumerate(overlay_curves.items()):
            col = palette[idx % len(palette)]
            _plot_curve(cf, cm, col, cw=line_w)
            draw.rectangle(
                (leg_x, spec_t + _px(6 + idx * 16), leg_x + _px(10), spec_t + _px(15 + idx * 16)),
                fill=col,
            )
            draw.text((leg_x + _px(16), spec_t + _px(4 + idx * 16)), f"SDM: {label}", fill=col, font=font)

    # Bottom Panel: Waveform & Clips
    draw.rectangle((pad_l, wave_t, pad_l + pw, wave_b), fill="#111520", outline="#242b3d", width=grid_w)
    mid_y = wave_t + wh // 2
    draw.line((pad_l, mid_y, pad_l + pw, mid_y), fill="#242b3d", width=grid_w)
    draw.text((_px(8), wave_t + _px(2)), "+1.0", fill="#64748b", font=font)
    draw.text((_px(14), mid_y - _px(7)), "0.0", fill="#64748b", font=font)
    draw.text((_px(8), wave_b - _px(14)), "-1.0", fill="#64748b", font=font)

    w_min = analysis.get("wave_min")
    w_max = analysis.get("wave_max")
    w_rms = analysis.get("wave_rms")
    clips = set(analysis.get("clip_indices") or [])
    if w_min is not None and len(w_min) > 0:
        n_b = len(w_min)
        bar_w = max(1, int(round(1.5 * s)))
        rms_w = max(1, int(round(1.0 * s)))
        for i in range(n_b):
            x = pad_l + int((i / max(1, n_b - 1)) * (pw - 2)) + 1
            y_hi = mid_y - int(max(-1.0, min(1.0, float(w_max[i]))) * (wh * 0.46))
            y_lo = mid_y - int(max(-1.0, min(1.0, float(w_min[i]))) * (wh * 0.46))
            col = "#f87171" if i in clips else "#3b82f6"
            draw.line((x, y_hi, x, y_lo), fill=col, width=bar_w)
            r_hi = mid_y - int(min(1.0, float(w_rms[i])) * (wh * 0.46))
            r_lo = mid_y + int(min(1.0, float(w_rms[i])) * (wh * 0.46))
            draw.line((x, r_hi, x, r_lo), fill="#93c5fd", width=rms_w)

    draw.text((pad_l, wave_b + _px(5)), "Waveform Envelope (Peak / RMS; red = >= -0.1 dBFS hotspot)", fill="#94a3b8", font=font)
    return img
