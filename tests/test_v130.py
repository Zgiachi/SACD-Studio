"""
Comprehensive automated verification suite for SACD Studio v1.30.
Runs identically on Linux (with SACD_SDM_LIB=/tmp/libsdm5.so) and Windows CI (bin/sdm5.dll).
Covers all 12 v1.30 mastering, DSP, verification, compilation, UI mode, Watch Folder,
updater, and CLI feature areas with zero skips.
"""

import ast
import hashlib
import http.server
import json
import math
import os
import py_compile
import socketserver
import struct
import subprocess
import sys
import tempfile
import threading
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from analyzer import (
    compute_dsd_spectrum_and_waveform,
    compute_file_analysis,
    compute_sdm_comparison_curves,
    render_analysis_image,
)
from audio_player import QuickAuditionPlayer
from dsd_reader import (
    DsdTrack,
    load_sdm_profile,
    modulate_pcm_to_dsd,
    probe_dsd_track,
    probe_iso_tracks,
    save_sdm_profile,
    transcode_high_dsd_to_file,
)
from loudness import compute_dr_from_pcm, scan_audio_loudness
from metadata_lookup import parse_mb_release_details, parse_mb_search_response
from sacd_builder import build_sacd_iso
from sacd_editor import _dvd_edc
from sacd_extractor import (
    _extract_raw_frames,
    _produce_dsf_from_frames,
    compute_dsd_frames_fingerprint,
    compute_file_dsd_fingerprint,
    extract_sacd_tracks,
    format_iso_info_report,
    inspect_sacd_iso,
    scan_sacd_area_loudness,
    verify_sacd_iso,
)
from sacd_reauthor import reauthor_sacd_iso
from tools_manager import (
    APP_VERSION,
    DEFAULT_SETTINGS,
    download_and_verify_update,
    find_tool_binary,
    get_parallel_workers,
    get_settings_path,
    load_settings,
    save_settings,
)
from watch_folder import WatchFolderService


def _write_wav_f32(path: str, sr: int, data_f32: np.ndarray) -> None:
    """Write float array `(n_frames, channels)` as 24-bit WAV via wave module."""
    arr = np.asarray(data_f32, dtype=np.float64)
    if arr.ndim == 1:
        arr = arr[:, None]
    n_frames, ch = arr.shape
    pcm24 = np.clip(np.round(arr * 8388607.0), -8388608, 8388607).astype("<i4")
    raw = pcm24.ravel().view(np.uint8).reshape(-1, 4)[:, :3].tobytes()
    with wave.open(path, "wb") as w:
        w.setnchannels(ch)
        w.setsampwidth(3)
        w.setframerate(sr)
        w.writeframes(raw)


def _write_stereo_wav(path: str, sr: int, freq_hz: float, dur_sec: float, amp: float = 0.5, dc: float = 0.0) -> None:
    n = int(round(sr * dur_sec))
    t = np.arange(n, dtype=np.float64) / sr
    sig = amp * np.sin(2.0 * np.pi * freq_hz * t) + dc
    _write_wav_f32(path, sr, np.column_stack([sig, sig]))


def _write_dsd128_dsf(path: str, dur_sec: float = 0.25) -> None:
    sr = 5644800
    sample_count = (int(round(sr * dur_sec)) // 32768) * 32768
    bytes_per_ch = sample_count // 8
    blk = 4096
    n_blocks = (bytes_per_ch + blk - 1) // blk

    t_bits = np.arange(sample_count, dtype=np.float64) / sr
    x = 0.35 * np.sin(2.0 * np.pi * 1000.0 * t_bits)
    acc = 0.0
    y = np.empty(sample_count, dtype=np.uint8)
    for i in range(len(x)):
        if acc >= 0.0:
            y[i] = 1
            acc += x[i] - 1.0
        else:
            y[i] = 0
            acc += x[i] + 1.0
    ch_bytes = np.packbits(y.reshape(-1, 8)[:, ::-1], axis=1).ravel().tobytes()
    pad_len = n_blocks * blk - len(ch_bytes)
    ch_padded = ch_bytes + (b"\x69" * pad_len)

    data_payload = bytearray()
    for b in range(n_blocks):
        s = b * blk
        e = s + blk
        data_payload.extend(ch_padded[s:e])
        data_payload.extend(ch_padded[s:e])

    fmt_size = 52
    dsd_size = 28
    data_size = 12 + len(data_payload)
    total_size = dsd_size + fmt_size + data_size
    with open(path, "wb") as f:
        f.write(b"DSD " + struct.pack("<QQQ", dsd_size, total_size, 0))
        f.write(b"fmt " + struct.pack("<QIIIIIIQII", fmt_size, 1, 0, 2, 2, sr, 1, sample_count, blk, 0))
        f.write(b"data" + struct.pack("<Q", data_size))
        f.write(data_payload)


def _ffprobe_stream_and_tags(path: str) -> dict:
    ffprobe = find_tool_binary("ffprobe")
    assert ffprobe, "ffprobe required for codec/tag verification"
    res = subprocess.run(
        [ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", path],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(res.stdout)


def _read_pcm_f32_ff(path: str, sr: int = 44100, channels: int = 2) -> np.ndarray:
    ffmpeg = find_tool_binary("ffmpeg")
    assert ffmpeg, "ffmpeg required"
    res = subprocess.run(
        [ffmpeg, "-v", "error", "-i", path, "-ac", str(channels), "-ar", str(sr), "-f", "f32le", "pipe:1"],
        capture_output=True,
        check=True,
    )
    arr = np.frombuffer(res.stdout, dtype="<f4")
    return arr.reshape(-1, channels)


def _direct_c_sdm_8th_snr(freq_req: float = 1000.0, amp: float = 0.5) -> float:
    import ctypes
    from dsd_reader import _SdmStateEx, _load_sdm5_dll

    lib = _load_sdm5_dll()
    assert lib is not None and hasattr(lib, "sdm_modulate_ex"), "Extended C SDM library required"
    fs = 2822400
    m = 262144
    warmup = 32768
    total = warmup + m
    cycles = max(1, int(round(freq_req * m / fs)))
    f_exact = cycles * fs / m
    t = np.arange(total, dtype=np.float64) / fs
    x = np.ascontiguousarray(amp * np.sin(2.0 * np.pi * f_exact * t), dtype=np.float64)
    out = np.empty(total // 8, dtype=np.uint8)

    st = _SdmStateEx()
    lib.sdm_init(ctypes.byref(st), 42)
    lib.sdm_modulate_ex(
        ctypes.byref(st),
        x.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        out.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
        total,
        3,
        0,
    )
    bits = np.unpackbits(out).astype(np.float64) * 2.0 - 1.0
    seg = bits[warmup : warmup + m]
    n_idx = np.arange(m, dtype=np.float64)
    w = (
        0.35875
        - 0.48829 * np.cos(2.0 * np.pi * n_idx / (m - 1))
        + 0.14128 * np.cos(4.0 * np.pi * n_idx / (m - 1))
        - 0.01168 * np.cos(6.0 * np.pi * n_idx / (m - 1))
    )
    spec = np.abs(np.fft.rfft(seg * w)) ** 2
    freqs = np.fft.rfftfreq(m, 1.0 / fs)
    in_band = (freqs >= 20.0) & (freqs <= 20000.0)
    peak_bin = int(np.argmax(spec * in_band))
    sig_mask = (freqs >= freqs[peak_bin] - 120.0) & (freqs <= freqs[peak_bin] + 120.0)
    sig_p = float(np.sum(spec[sig_mask]))
    noise_p = float(np.sum(spec[in_band & (~sig_mask)]))
    return 10.0 * math.log10(max(sig_p, 1e-30) / max(noise_p, 1e-30))


def _measure_dsd_snr(order_mode: str, custom_profile=None, freq_req: float = 1000.0) -> float:
    fs = 2822400
    m = 262144
    warmup = 32768
    pad = 32768
    n_pcm = (warmup + m + pad) // 8
    cycles = max(1, int(round(freq_req * m / fs)))
    f_exact = cycles * fs / m
    t = np.arange(n_pcm, dtype=np.float32) / 352800.0
    sig = (0.5 * np.sin(2.0 * np.pi * f_exact * t)).astype(np.float32)
    pcm = np.column_stack([sig, sig])
    ch_bytes, _states = modulate_pcm_to_dsd(
        pcm,
        sdm_order=order_mode,
        sdm_dither="tpdf",
        dsd_preset="archival",
        custom_profile=custom_profile,
        workers=1,
    )
    assert len(ch_bytes) == 2
    bits = np.unpackbits(np.frombuffer(ch_bytes[0], dtype=np.uint8)).astype(np.float64) * 2.0 - 1.0
    seg = bits[warmup : warmup + m]
    density = float(np.mean(seg > 0.0))
    assert 0.35 <= density <= 0.65, f"Unstable DSD bit density: {density}"

    n_idx = np.arange(m, dtype=np.float64)
    w = (
        0.35875
        - 0.48829 * np.cos(2.0 * np.pi * n_idx / (m - 1))
        + 0.14128 * np.cos(4.0 * np.pi * n_idx / (m - 1))
        - 0.01168 * np.cos(6.0 * np.pi * n_idx / (m - 1))
    )
    spec = np.abs(np.fft.rfft(seg * w)) ** 2
    freqs = np.fft.rfftfreq(m, d=1.0 / fs)
    in_band = (freqs >= 20.0) & (freqs <= 20000.0)
    peak_bin = int(np.argmax(spec * in_band))
    sig_mask = (freqs >= freqs[peak_bin] - 150.0) & (freqs <= freqs[peak_bin] + 150.0)
    sig_p = float(np.sum(spec[sig_mask]))
    noise_p = max(1e-30, float(np.sum(spec[in_band & ~sig_mask])))
    return 10.0 * math.log10(sig_p / noise_p)


def test_1_8th_clans_and_custom_json_sdm(tmp: Path):
    print("[1/12] Testing 8th-Order CLANS & Custom JSON SDM (sdm5 + dsd_reader)...")
    for mod in (
        "tools_manager", "loudness", "analyzer", "metadata_lookup",
        "watch_folder", "dsd_reader", "sacd_builder", "sacd_extractor",
        "sacd_reauthor", "sacd_editor", "audio_player", "main", "gui",
    ):
        py_compile.compile(str(ROOT / f"{mod}.py"), doraise=True)

    c_snr_8th = _direct_c_sdm_8th_snr()
    assert c_snr_8th > 130.0, f"Direct C 8th-order CLANS SNR too low: {c_snr_8th:.2f} dB"

    snr_8th = _measure_dsd_snr("8th")
    assert snr_8th > 105.0, f"8th-order CLANS pipeline SNR too low: {snr_8th:.2f} dB"

    prof_path = tmp / "custom_5th.json"
    prof_data = {
        "name": "Test Custom 5th",
        "order": 5,
        "c": [0.000816, 0.00912, 0.0558, 0.218, 0.595],
        "g": [0.00066, 0.00215],
        "clamp": 3.5,
    }
    save_sdm_profile(prof_data, str(prof_path))
    loaded = load_sdm_profile(str(prof_path))
    assert loaded["order"] == 5 and len(loaded["c"]) == 5 and len(loaded["g"]) == 2

    snr_custom = _measure_dsd_snr("custom", custom_profile=loaded)
    assert snr_custom > 105.0, f"Custom JSON SDM SNR too low: {snr_custom:.2f} dB"
    print(f"  PASS: Direct C 8th CLANS={c_snr_8th:.1f} dB, Pipeline 8th={snr_8th:.1f} dB, Custom 5th JSON={snr_custom:.1f} dB.")


def test_2_dr14_spectrum_waveform_and_sdm_overlay(tmp: Path):
    print("[2/12] Testing TT-DR14, Crest Factor, Welch 0-120kHz Spectrum, & SDM Curve Overlay PNG...")
    sr = 44100
    n = sr * 12  # 12 seconds -> four 3s TT-DR blocks
    t = np.arange(n, dtype=np.float64) / sr
    # Dynamic transient pulse signal (high peak-to-RMS -> high DR14)
    env = np.where((t % 1.0) < 0.05, 0.9, 0.02)
    dyn_wave = env * np.sin(2.0 * np.pi * 440.0 * t)
    dyn_stereo = np.column_stack([dyn_wave, dyn_wave]).astype(np.float32)

    # Brickwalled signal: heavy hard clip -> near square
    brick_wave = np.clip(4.0 * np.sin(2.0 * np.pi * 440.0 * t), -0.95, 0.95)
    brick_stereo = np.column_stack([brick_wave, brick_wave]).astype(np.float32)

    dr_dyn, crest_dyn = compute_dr_from_pcm(dyn_stereo, sr)
    dr_brick, crest_brick = compute_dr_from_pcm(brick_stereo, sr)
    assert dr_dyn > dr_brick + 8.0, f"Expected higher DR14 on dynamic track: dyn={dr_dyn}, brick={dr_brick}"
    assert crest_dyn > crest_brick + 8.0, f"Expected higher crest on dynamic track: dyn={crest_dyn}, brick={crest_brick}"

    wav_path = str(tmp / "spec_src.wav")
    _write_stereo_wav(wav_path, 88200, 1000.0, 1.0, amp=0.5)
    file_an = compute_file_analysis(wav_path, title="1kHz Reference")
    assert file_an["sample_rate"] == 88200 and len(file_an["freqs_hz"]) > 100

    # Author a DSF and analyze 0..120 kHz DSD spectrum + SDM comparison curves
    dsf_path = str(tmp / "spec_dsd64.dsf")
    transcode_high_dsd_to_file(wav_path, dsf_path, fmt="dsf", sdm_order="8th", dsd_preset="balanced", workers=1)
    dsd_an = compute_dsd_spectrum_and_waveform(dsf_path, title="DSD64 8th CLANS", pcm_gain_db=6.0, pcm_lpf_hz=30000)
    assert float(np.max(dsd_an["freqs_hz"])) >= 115000.0
    assert len(dsd_an["mag_db"]) == len(dsd_an["freqs_hz"]) and len(dsd_an["wave_min"]) > 100
    ultra_mask = np.asarray(dsd_an["freqs_hz"]) >= 24000.0
    assert float(np.max(np.asarray(dsd_an["mag_db"])[ultra_mask])) > -110.0

    curves = compute_sdm_comparison_curves(orders=("5th", "5th_gentle", "7th", "8th_clans"))
    assert len(curves) == 4
    img = render_analysis_image(dsd_an, lpf_cutoff_hz=30000, overlay_curves=curves)
    png_path = tmp / "spectrum_test.png"
    img.save(str(png_path), "PNG")
    raw_png = png_path.read_bytes()
    assert raw_png[:8] == b"\x89PNG\r\n\x1a\n" and len(raw_png) > 10000
    print(f"  PASS: DR dyn={dr_dyn:.1f} vs brick={dr_brick:.1f}, PNG={len(raw_png)//1024} KB verified.")


def test_3_v130_codecs_author_extract_and_dr_tag(tmp: Path):
    print("[3/12] Testing AIFF/ALAC authoring, DXD/wav32f/ALAC/AIFF extraction, & DYNAMIC_RANGE tags...")
    ffmpeg = find_tool_binary("ffmpeg")
    assert ffmpeg, "ffmpeg required"

    sr = 88200
    dur = 1.2
    n = int(sr * dur)
    t = np.arange(n, dtype=np.float64) / sr
    env = np.where((t % 0.4) < 0.05, 0.75, 0.05)
    sig = env * np.sin(2.0 * np.pi * 1000.0 * t)
    src_wav = str(tmp / "master_src.wav")
    _write_wav_f32(src_wav, sr, np.column_stack([sig, sig]))

    in_aiff = str(tmp / "01_aiff.aiff")
    in_alac = str(tmp / "02_alac.m4a")
    subprocess.run([ffmpeg, "-y", "-v", "error", "-i", src_wav, "-c:a", "pcm_s24be", in_aiff], check=True)
    subprocess.run([ffmpeg, "-y", "-v", "error", "-i", src_wav, "-c:a", "alac", in_alac], check=True)

    t1 = probe_dsd_track(in_aiff)
    t2 = probe_dsd_track(in_alac)
    iso_path = str(tmp / "codecs_8th.iso")
    build_sacd_iso(
        tracks=[t1, t2],
        output_iso_path=iso_path,
        album_title="Codec Suite",
        album_artist="SACD Studio",
        sdm_order="8th",
        dsd_preset="fast",
        workers=2,
    )
    disc = inspect_sacd_iso(iso_path)
    assert len(disc.areas) == 1 and len(disc.areas[0].tracks) == 2
    rep = verify_sacd_iso(disc)
    assert rep.passed, f"ISO verify errors: {rep.errors}"

    area = disc.areas[0]
    first_trk = [area.tracks[0]]
    out_dxd = extract_sacd_tracks(disc, area, first_trk, str(tmp / "out_dxd"), fmt="dxd", pcm_rate=352800, pcm_gain_db=6.0)
    info_dxd = _ffprobe_stream_and_tags(out_dxd[0])
    assert int(info_dxd["streams"][0]["sample_rate"]) == 352800

    out_f32 = extract_sacd_tracks(disc, area, first_trk, str(tmp / "out_f32"), fmt="wav32f", pcm_rate=88200, pcm_gain_db=6.0)
    info_f32 = _ffprobe_stream_and_tags(out_f32[0])
    assert info_f32["streams"][0]["codec_name"] == "pcm_f32le"

    out_alac = extract_sacd_tracks(disc, area, first_trk, str(tmp / "out_alac"), fmt="alac", pcm_rate=88200, pcm_gain_db=6.0)
    assert out_alac[0].lower().endswith(".m4a")
    info_alac = _ffprobe_stream_and_tags(out_alac[0])
    assert info_alac["streams"][0]["codec_name"] == "alac"

    out_aiff = extract_sacd_tracks(disc, area, first_trk, str(tmp / "out_aiff"), fmt="aiff", pcm_rate=88200, pcm_gain_db=6.0)
    assert out_aiff[0].lower().endswith(".aiff")
    info_aiff = _ffprobe_stream_and_tags(out_aiff[0])
    assert info_aiff["streams"][0]["codec_name"] == "pcm_s24be"

    out_flac = extract_sacd_tracks(
        disc, area, first_trk, str(tmp / "out_flac"), fmt="flac", pcm_rate=88200, write_replaygain=True
    )
    flac_info = _ffprobe_stream_and_tags(out_flac[0])
    tags = {k.upper(): v for k, v in flac_info.get("format", {}).get("tags", {}).items()}
    assert "DYNAMIC_RANGE" in tags and float(tags["DYNAMIC_RANGE"]) > 2.0, f"Invalid DYNAMIC_RANGE tag: {tags}"
    assert "REPLAYGAIN_TRACK_GAIN" in tags
    print("  PASS: AIFF/ALAC authoring, DXD/wav32f/ALAC/AIFF extraction, & DYNAMIC_RANGE tag verified.")


def test_4_downmix_bs775_and_pcm_dsp(tmp: Path):
    print("[4/12] Testing Auto Dual-Area BS.775 Downmix, DC Block, Phase Invert, & Channel Swap...")
    sr = 44100
    dur = 0.8
    n = int(sr * dur)
    t = np.arange(n, dtype=np.float64) / sr

    # 5.1 input with DC offset +0.20 on FL/FR and asymmetric amplitude L=0.05 vs R=0.50
    fl = 0.05 * np.sin(2.0 * np.pi * 400.0 * t) + 0.20
    fr = 0.50 * np.sin(2.0 * np.pi * 900.0 * t) + 0.20
    fc = 0.25 * np.sin(2.0 * np.pi * 600.0 * t)
    z = np.zeros_like(fl)
    mch_wav = str(tmp / "src_51.wav")
    _write_wav_f32(mch_wav, sr, np.column_stack([fl, fr, fc, z, 0.1 * fl, 0.1 * fr]))
    mch_trk = probe_dsd_track(mch_wav)

    dual_iso = str(tmp / "auto_dual.iso")
    build_sacd_iso(
        mch_tracks=[mch_trk],
        output_iso_path=dual_iso,
        album_title="Dual Auto BS775",
        album_artist="Test Artist",
        sdm_order="5th",
        dsd_preset="fast",
        auto_stereo_downmix=True,
    )
    disc = inspect_sacd_iso(dual_iso)
    assert len(disc.areas) == 2, f"Expected 2 areas from auto_stereo_downmix=True, got {len(disc.areas)}"
    assert disc.areas[0].channels == 2 and disc.areas[1].channels == 6

    # Extract 5.1 -> 2.0 via bs775 downmix
    dm_wavs = extract_sacd_tracks(
        disc, disc.areas[1], disc.areas[1].tracks, str(tmp / "ext_bs775"),
        fmt="wav", pcm_rate=44100, pcm_gain_db=0.0, pcm_lpf_hz=None, downmix_mode="bs775",
    )
    dm_arr = _read_pcm_f32_ff(dm_wavs[0], sr=44100, channels=2)
    assert dm_arr.shape[1] == 2 and len(dm_arr) > 1000

    # Test DC Block, Phase Invert, and Swap L/R on Stereo Area
    st_area = disc.areas[0]
    w_raw = extract_sacd_tracks(disc, st_area, st_area.tracks, str(tmp / "dsp_raw"), fmt="wav", pcm_rate=44100, pcm_gain_db=0.0, pcm_lpf_hz=None)
    w_dc = extract_sacd_tracks(disc, st_area, st_area.tracks, str(tmp / "dsp_dc"), fmt="wav", pcm_rate=44100, pcm_gain_db=0.0, pcm_lpf_hz=None, dc_block=True)
    w_inv = extract_sacd_tracks(disc, st_area, st_area.tracks, str(tmp / "dsp_inv"), fmt="wav", pcm_rate=44100, pcm_gain_db=0.0, pcm_lpf_hz=None, phase_invert=True)
    w_swap = extract_sacd_tracks(disc, st_area, st_area.tracks, str(tmp / "dsp_swap"), fmt="wav", pcm_rate=44100, pcm_gain_db=0.0, pcm_lpf_hz=None, channel_map="swap_lr")

    arr_raw = _read_pcm_f32_ff(w_raw[0], 44100, 2)
    arr_dc = _read_pcm_f32_ff(w_dc[0], 44100, 2)
    arr_inv = _read_pcm_f32_ff(w_inv[0], 44100, 2)
    arr_swap = _read_pcm_f32_ff(w_swap[0], 44100, 2)

    # Trim edge samples for clean steady-state measurements
    s0, s1 = len(arr_raw) // 3, len(arr_raw) - 200
    assert abs(float(np.mean(arr_dc[s0:s1]))) < abs(float(np.mean(arr_raw[s0:s1]))) * 0.25, "DC block did not attenuate offset"
    corr = float(np.corrcoef(arr_raw[s0:s1, 1], arr_inv[s0:s1, 1])[0, 1])
    assert corr < -0.95, f"Phase invert failed (corr={corr:.3f})"

    # Test swap_lr with asymmetric stereo source
    asym_wav = str(tmp / "asym.wav")
    _write_wav_f32(asym_wav, 44100, np.column_stack([0.05 * np.sin(2.0 * np.pi * 400.0 * t), 0.50 * np.sin(2.0 * np.pi * 900.0 * t)]))
    asym_iso = str(tmp / "asym.iso")
    build_sacd_iso(tracks=[probe_dsd_track(asym_wav)], output_iso_path=asym_iso, sdm_order="5th", dsd_preset="fast")
    adisc = inspect_sacd_iso(asym_iso)
    as_swap = extract_sacd_tracks(adisc, adisc.areas[0], adisc.areas[0].tracks, str(tmp / "asym_sw"), fmt="wav", pcm_rate=44100, channel_map="swap_lr")
    as_arr = _read_pcm_f32_ff(as_swap[0], 44100, 2)
    rms_l = float(np.sqrt(np.mean(as_arr[:, 0] ** 2)))
    rms_r = float(np.sqrt(np.mean(as_arr[:, 1] ** 2)))
    assert rms_l > rms_r * 3.0, f"swap_lr did not swap loud right into left: L={rms_l:.4f}, R={rms_r:.4f}"
    print("  PASS: Auto Dual-Area BS.775, downmix extract, DC block, phase invert, & swap_lr verified.")


def test_5_direct_dsd128_transcoder(tmp: Path):
    print("[5/12] Testing Direct DSD128 -> DSD64 (.dsf and .wv) Transcoder...")
    dsd128 = str(tmp / "src_dsd128.dsf")
    _write_dsd128_dsf(dsd128, dur_sec=0.25)

    out_dsf = str(tmp / "out_dsd64.dsf")
    out_wv = str(tmp / "out_dsd64.wv")
    transcode_high_dsd_to_file(dsd128, out_dsf, fmt="dsf", sdm_order="8th", dsd_preset="balanced", workers=2)
    transcode_high_dsd_to_file(dsd128, out_wv, fmt="wv", sdm_order="7th", dsd_preset="fast", workers=2)

    p_dsf = probe_dsd_track(out_dsf)
    p_wv = probe_dsd_track(out_wv)
    assert p_dsf.sample_rate == 2822400 and p_dsf.channels == 2 and p_dsf.sample_count > 0
    assert p_wv.sample_rate == 2822400 and p_wv.channels == 2 and p_wv.sample_count > 0
    print("  PASS: Direct DSD128 -> DSD64 (.dsf & .wv) transcoding verified.")


def test_6_canonical_dsd_fingerprints(tmp: Path):
    print("[6/12] Testing Bit-Exact Canonical DSD SHA-256 & MD5 Fingerprinting (ISO == DSF == DFF == WV)...")
    wav = str(tmp / "fp_tone.wav")
    _write_stereo_wav(wav, 88200, 1000.0, 0.8, amp=0.5)
    iso = str(tmp / "fp.iso")
    build_sacd_iso(tracks=[probe_dsd_track(wav)], output_iso_path=iso, sdm_order="5th", dsd_preset="fast")

    disc = inspect_sacd_iso(iso)
    rep = verify_sacd_iso(disc, compute_fingerprints=True)
    assert rep.passed
    iso_fp = rep.areas[0].tracks[0]
    assert len(iso_fp.sha256) == 64 and len(iso_fp.md5) == 32

    area = disc.areas[0]
    p_dsf = extract_sacd_tracks(disc, area, area.tracks, str(tmp / "fp_dsf"), fmt="dsf")[0]
    p_dff = extract_sacd_tracks(disc, area, area.tracks, str(tmp / "fp_dff"), fmt="dff")[0]
    p_wv = extract_sacd_tracks(disc, area, area.tracks, str(tmp / "fp_wv"), fmt="wv")[0]

    for lbl, fpath in (("DSF", p_dsf), ("DFF", p_dff), ("WV", p_wv)):
        fp = compute_file_dsd_fingerprint(fpath)
        assert fp["sha256"] == iso_fp.sha256, f"{lbl} SHA-256 mismatch: {fp['sha256']} != {iso_fp.sha256}"
        assert fp["md5"] == iso_fp.md5, f"{lbl} MD5 mismatch: {fp['md5']} != {iso_fp.md5}"
    print(f"  PASS: Canonical SHA-256 identical across ISO == DSF == DFF == WV ({iso_fp.sha256[:16]}...).")


def test_7_2064b_edc_and_scarlet_book_linter(tmp: Path):
    print("[7/12] Testing Full 2,064B C DVD-ROM EDC Verifier & Deep Scarlet Book Linter...")
    wav1 = str(tmp / "lint_tone.wav")
    _write_stereo_wav(wav1, 88200, 1000.0, 0.5, amp=0.4)

    trk1 = probe_dsd_track(wav1)
    trk1.isrc = "BAD1"  # intentionally invalid ISRC syntax for Scarlet Book Linter
    n_sil_bytes = (2822400 // 2) // 8  # 0.5s of true 0x69 DSD silence
    trk_sil = DsdTrack(
        title="lint_silence",
        channels=2,
        sample_rate=2822400,
        sample_count=n_sil_bytes * 8,
        channel_data=[b"\x69" * n_sil_bytes, b"\x69" * n_sil_bytes],
    )

    iso_2048 = str(tmp / "lint_2048.iso")
    build_sacd_iso(tracks=[trk1, trk_sil], output_iso_path=iso_2048, sdm_order="5th", dsd_preset="fast", gapless=False)

    # Convert to valid 2,064B/sector image with proper DVD-ROM header + EDC
    raw_2048 = Path(iso_2048).read_bytes()
    n_sec = len(raw_2048) // 2048
    iso_2064 = tmp / "lint_2064.iso"
    with open(iso_2064, "wb") as f:
        for lsn in range(n_sec):
            payload = raw_2048[lsn * 2048 : (lsn + 1) * 2048]
            hdr12 = struct.pack(">I", 0x030000 + lsn) + (b"\x00" * 8)
            sec2060 = hdr12 + payload
            f.write(sec2060 + _dvd_edc(sec2060))

    rep_ok = verify_sacd_iso(inspect_sacd_iso(str(iso_2064)))
    assert rep_ok.passed, f"Clean 2064B EDC failed: {rep_ok.errors}"
    assert rep_ok.edc_sectors_checked == n_sec and rep_ok.edc_errors == 0
    lint_joined = " | ".join(rep_ok.lint_warnings)
    assert "ISRC" in lint_joined and "silence" in lint_joined.lower(), f"Expected lint warnings missing: {rep_ok.lint_warnings}"

    # Flip 1 bit in audio payload sector and verify 2064B C EDC catches it immediately
    bad_2064 = tmp / "lint_2064_bad.iso"
    buf = bytearray(iso_2064.read_bytes())
    target_sec = max(10, n_sec - 5)
    buf[target_sec * 2064 + 12 + 100] ^= 0x01
    bad_2064.write_bytes(bytes(buf))
    rep_bad = verify_sacd_iso(inspect_sacd_iso(str(bad_2064)))
    assert not rep_bad.passed and rep_bad.edc_errors == 1, f"EDC bit flip not detected accurately: errors={rep_bad.edc_errors}"
    print(f"  PASS: 2064B C EDC checked {n_sec} sectors (0 err clean, 1 err detected); Linter caught invalid ISRC + silence.")


def test_8_lossless_iso_to_iso_compilation(tmp: Path):
    print("[8/12] Testing Lossless ISO-to-ISO Track Compilation (Plain DSD + DST passthrough if cladst available)...")
    t1_w = str(tmp / "comp_1.wav")
    t2_w = str(tmp / "comp_2.wav")
    _write_stereo_wav(t1_w, 88200, 440.0, 0.6, amp=0.4)
    _write_stereo_wav(t2_w, 88200, 880.0, 0.6, amp=0.45)

    has_cladst = find_tool_binary("cladst") is not None
    src_iso = str(tmp / "src_comp.iso")
    build_sacd_iso(
        tracks=[probe_dsd_track(t1_w), probe_dsd_track(t2_w)],
        output_iso_path=src_iso,
        album_title="Source Album",
        use_dst=has_cladst,
        sdm_order="5th",
        dsd_preset="fast",
    )
    src_disc = inspect_sacd_iso(src_iso)
    src_rep = verify_sacd_iso(src_disc, compute_fingerprints=True)
    src_fps = [t.sha256 for t in src_rep.areas[0].tracks]

    probed = probe_iso_tracks(src_iso, area_index=0)
    assert len(probed) == 2 and all(t.iso_source_path == os.path.abspath(src_iso) or os.path.abspath(t.iso_source_path) == os.path.abspath(src_iso) for t in probed)
    # Reorder tracks [Track 2, Track 1] and compile losslessly into new ISO
    comp_iso = str(tmp / "compiled.iso")
    build_sacd_iso(
        tracks=[probed[1], probed[0]],
        output_iso_path=comp_iso,
        album_title="Compilation ISO",
        use_dst=has_cladst,
    )
    comp_disc = inspect_sacd_iso(comp_iso)
    comp_rep = verify_sacd_iso(comp_disc, compute_fingerprints=True)
    assert comp_rep.passed, f"Compiled ISO verification failed: {comp_rep.errors}"
    comp_fps = [t.sha256 for t in comp_rep.areas[0].tracks]
    assert comp_fps == [src_fps[1], src_fps[0]], "Compiled ISO tracks did not match source SHA-256 bit-for-bit!"
    print(f"  PASS: Lossless ISO-to-ISO compilation verified ({'DST passthrough' if has_cladst else 'Plain DSD passthrough'}).")


def test_9_multicore_parallel_pool(tmp: Path):
    print("[9/12] Testing Multi-Core Parallel Pool (workers=1 vs workers=2) across Build, Extract, Reauthor, & Scan...")
    trks = []
    for idx, fhz in enumerate((330.0, 550.0, 770.0), start=1):
        w = str(tmp / f"par_{idx}.wav")
        _write_stereo_wav(w, 88200, fhz, 0.4, amp=0.45)
        trks.append(probe_dsd_track(w))

    iso_w1 = str(tmp / "par_w1.iso")
    iso_w2 = str(tmp / "par_w2.iso")
    build_sacd_iso(tracks=trks, output_iso_path=iso_w1, sdm_order="5th", dsd_preset="fast", workers=1)
    build_sacd_iso(tracks=trks, output_iso_path=iso_w2, sdm_order="5th", dsd_preset="fast", workers=2)

    r1 = verify_sacd_iso(inspect_sacd_iso(iso_w1), compute_fingerprints=True)
    r2 = verify_sacd_iso(inspect_sacd_iso(iso_w2), compute_fingerprints=True)
    assert [t.sha256 for t in r1.areas[0].tracks] == [t.sha256 for t in r2.areas[0].tracks]

    disc2 = inspect_sacd_iso(iso_w2)
    ext_w2 = extract_sacd_tracks(disc2, disc2.areas[0], disc2.areas[0].tracks, str(tmp / "par_ext"), fmt="flac", workers=2)
    assert len(ext_w2) == 3

    stats, _ag, _ap = scan_sacd_area_loudness(disc2, disc2.areas[0], disc2.areas[0].tracks, workers=2)
    assert len(stats) == 3 and all(s.integrated_lufs > -70.0 for s in stats)

    reauth_iso = str(tmp / "par_reauth.iso")
    reauthor_sacd_iso(iso_w2, reauth_iso, keep_stereo=True, keep_mch=False, use_dst=False, workers=2)
    assert verify_sacd_iso(inspect_sacd_iso(reauth_iso)).passed
    print("  PASS: Multi-core workers=2 identical fingerprints and parallel extract/scan/reauthor verified.")


def test_10_ab_audition_player(tmp: Path):
    print("[10/12] Testing QuickAuditionPlayer A/B Mastering Preview, Volume Control, & Cleanup...")
    wav = str(tmp / "ab_tone.wav")
    _write_stereo_wav(wav, 88200, 1000.0, 0.8, amp=0.35)
    iso = str(tmp / "ab.iso")
    build_sacd_iso(tracks=[probe_dsd_track(wav)], output_iso_path=iso, sdm_order="5th", dsd_preset="fast")

    disc = inspect_sacd_iso(iso)
    area = disc.areas[0]
    trk = area.tracks[0]
    player = QuickAuditionPlayer()
    assert player.ab_mode == "mastered"

    p_mast = player.prepare_iso_track_preview(disc, area, trk, max_sec=0.5, mastering_preview=True, pcm_gain_db=6.0)
    p_raw = player.prepare_iso_track_preview(disc, area, trk, max_sec=0.5, mastering_preview=False)
    p_file = player.prepare_file_preview(wav, end_sec=0.5, mastering_preview=True, phase_invert=True)
    for p in (p_mast, p_raw, p_file):
        assert os.path.isfile(p) and os.path.getsize(p) > 44

    # +6 dB mastered preview should have higher RMS than raw (+0 dB)
    a_m = _read_pcm_f32_ff(p_mast, 48000, 2)
    a_r = _read_pcm_f32_ff(p_raw, 48000, 2)
    assert float(np.sqrt(np.mean(a_m ** 2))) > float(np.sqrt(np.mean(a_r ** 2))) * 1.4

    assert player.toggle_ab_mode() == "raw" and player.ab_mode == "raw"
    assert player.toggle_ab_mode() == "mastered"
    assert player.set_volume(55) == 55 and player.volume == 55

    tmp_dir = player._tmp_dir
    player.cleanup()
    assert not os.path.exists(tmp_dir)
    print("  PASS: QuickAuditionPlayer A/B mastering vs raw, volume, & cleanup verified.")


def test_11_metadata_watch_folder_and_sha256_updater(tmp: Path):
    print("[11/12] Testing MusicBrainz Parser, WatchFolderService, Tools Settings, & SHA-256 Self-Updater...")
    search_fx = {
        "releases": [
            {
                "id": "mbid-1234",
                "title": "Kind of Blue",
                "date": "1959-08-17",
                "artist-credit": [{"name": "Miles Davis", "joinphrase": ""}],
                "label-info": [{"catalog-number": "CS 8163", "label": {"name": "Columbia"}}],
                "media": [{"track-count": 5}],
            }
        ]
    }
    parsed_s = parse_mb_search_response(search_fx)
    assert len(parsed_s) == 1 and parsed_s[0]["mbid"] == "mbid-1234" and parsed_s[0]["catalog"] == "CS 8163"

    detail_fx = {
        "id": "mbid-1234",
        "title": "Kind of Blue",
        "date": "1959-08-17",
        "artist-credit": [{"name": "Miles Davis", "joinphrase": ""}],
        "label-info": [{"catalog-number": "CS 8163", "label": {"name": "Columbia"}}],
        "genres": [{"name": "jazz", "count": 10}],
        "media": [
            {
                "tracks": [
                    {
                        "title": "So What",
                        "artist-credit": [{"name": "Miles Davis", "joinphrase": ""}],
                        "recording": {"isrcs": ["USSM19904321"]},
                    }
                ]
            }
        ],
    }
    parsed_d = parse_mb_release_details(detail_fx)
    assert parsed_d["year"] == 1959 and parsed_d["genre"] == "Jazz"
    assert parsed_d["tracks"][0]["isrc"] == "USSM19904321"

    # WatchFolderService stability across scan_once() passes
    wdir = tmp / "watch_box"
    wdir.mkdir()
    alb_dir = wdir / "AlbumA"
    alb_dir.mkdir()
    _write_stereo_wav(str(alb_dir / "01.wav"), 44100, 440.0, 0.2)
    growing_iso = wdir / "drop.iso"
    growing_iso.write_bytes(b"\x00" * 1024)

    events = []
    svc = WatchFolderService(str(wdir), on_item_ready=lambda p, k: events.append((os.path.basename(p), k)), settle_checks=2)
    assert svc.scan_once() == 0  # first observation only
    growing_iso.write_bytes(b"\x00" * 2048)  # simulated active copy changes ISO size!
    assert svc.scan_once() == 1  # AlbumA stabilized (2 passes), drop.iso reset count
    assert ("AlbumA", "album_folder") in events and all(e[0] != "drop.iso" for e in events)
    assert svc.scan_once() == 1  # Now drop.iso is stable on 2nd consecutive check
    assert ("drop.iso", "iso") in events

    # Tools & Settings v1.30+ defaults
    assert tuple(int(x) for x in APP_VERSION.split(".")) >= (1, 30)
    assert DEFAULT_SETTINGS["ui_mode"] == "basic"
    assert get_parallel_workers(0) >= 1 and get_parallel_workers(3) == 3

    # Local HTTP server testing SHA-256 updater (valid + tamper rejection)
    srv_dir = tmp / "upd_srv"
    srv_dir.mkdir()
    payload = b"SACD Studio v1.30 Mock Portable Payload" * 64
    good_sha = hashlib.sha256(payload).hexdigest()
    (srv_dir / "SACD Studio.exe").write_bytes(payload)
    (srv_dir / "SACD Studio.exe.sha256").write_text(f"{good_sha}  SACD Studio.exe\n", encoding="utf-8")
    (srv_dir / "bad.sha256").write_text("0" * 64 + "  SACD Studio.exe\n", encoding="utf-8")

    class _QuietHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(srv_dir), **kwargs)

        def log_message(self, format, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _QuietHandler)
    port = server.server_address[1]
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    try:
        ok_dest = str(tmp / "downloaded_ok.exe")
        got = download_and_verify_update(
            f"http://127.0.0.1:{port}/SACD%20Studio.exe",
            f"http://127.0.0.1:{port}/SACD%20Studio.exe.sha256",
            ok_dest,
        )
        assert Path(got).read_bytes() == payload

        bad_dest = str(tmp / "downloaded_bad.exe")
        raised = False
        try:
            download_and_verify_update(
                f"http://127.0.0.1:{port}/SACD%20Studio.exe",
                f"http://127.0.0.1:{port}/bad.sha256",
                bad_dest,
            )
        except ValueError:
            raised = True
        assert raised, "SHA-256 mismatch did not raise ValueError!"
        assert not os.path.exists(bad_dest), "Corrupt update file was not cleaned up!"
    finally:
        server.shutdown()
        server.server_close()
    print("  PASS: MusicBrainz parser, WatchFolderService, settings defaults, & SHA-256 updater verified.")


def test_12_gui_ui_modes_ast_and_cli_e2e(tmp: Path):
    print("[12/12] Testing GUI Basic/Expert Mode AST Integrity + Full v1.30 CLI E2E...")
    py_compile.compile(str(ROOT / "gui.py"), doraise=True)
    ui_dir = ROOT / "sacd_studio" / "ui"
    classes = {}
    for ui_py in sorted(ui_dir.rglob("*.py")):
        src = ui_py.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(ui_py))
        for n in tree.body:
            if isinstance(n, ast.ClassDef):
                classes[n.name] = n

    assert "SacdBuilderApp" in classes
    app_mix_names = ("SacdBuilderApp", "CreateTabMixin", "ExtractTabMixin", "InspectTabMixin", "BatchTabMixin", "TranscodeTabMixin", "AuditionBarMixin")
    methods = set()
    for cname in app_mix_names:
        assert cname in classes, f"Missing UI class {cname}"
        methods.update(n.name for n in classes[cname].body if isinstance(n, ast.FunctionDef))

    for req_fn in (
        "_set_ui_mode", "_apply_ui_mode", "_add_from_iso", "_open_create_lookup",
        "_open_create_spectrum", "_open_ext_spectrum", "_open_insp_spectrum",
        "_save_batch_queue", "_load_batch_queue_from", "_batch_add_transcode_files",
        "_toggle_watch_folder",
    ):
        assert req_fn in methods, f"Missing method on SacdBuilderApp/Mixins: {req_fn}"

    for cname in app_mix_names:
        for node in ast.walk(classes[cname]):
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg == "command" and isinstance(kw.value, ast.Attribute) and isinstance(kw.value.value, ast.Name) and kw.value.value.id == "self":
                        assert kw.value.attr in methods, f"Unwired callback {cname}: command=self.{kw.value.attr}"

    theme_src = (ui_dir / "theme.py").read_text(encoding="utf-8")
    assert "BASIC_EXT_FMTS" in theme_src and "EXPERT_EXT_FMTS" in theme_src

    env = os.environ.copy()

    def _run_cli(*args):
        res = subprocess.run([sys.executable, str(ROOT / "main.py"), *args], capture_output=True, text=True, env=env)
        assert res.returncode == 0, f"CLI failed ({' '.join(args)}):\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
        return res.stdout

    assert f"SACD Studio v{APP_VERSION}" in _run_cli("check-tools")

    # CLI build with 8th CLANS + auto BS.775 dual-area downmix
    mch_wav = str(tmp / "cli_51.wav")
    sr = 44100
    t = np.arange(int(sr * 0.4), dtype=np.float64) / sr
    s = 0.4 * np.sin(2.0 * np.pi * 1000.0 * t)
    _write_wav_f32(mch_wav, sr, np.column_stack([s, s, s, np.zeros_like(s), 0.2 * s, 0.2 * s]))

    cli_iso = str(tmp / "cli_v130.iso")
    _run_cli(
        "build", mch_wav, "-o", cli_iso,
        "--title", "CLI v130", "--artist", "CLI Tester",
        "--sdm-order", "8th", "--dsd-preset", "fast", "--auto-downmix", "--workers", "2",
    )
    out_insp = _run_cli("inspect", cli_iso, "--verify", "--fingerprints", "--loudness")
    assert "PASSED (0 errors)" in out_insp and "SHA256=" in out_insp and "DR" in out_insp

    cli_dxd_dir = str(tmp / "cli_dxd")
    _run_cli("extract", cli_iso, "-o", cli_dxd_dir, "-f", "dxd", "--area", "mch", "--downmix", "bs775", "--dc-block", "--workers", "2")
    assert any(f.endswith(".wav") for f in os.listdir(cli_dxd_dir))

    cli_png = str(tmp / "cli_spec.png")
    out_an = _run_cli("analyze", cli_iso, "--area", "0", "--track", "1", "--png", cli_png, "--overlay-sdm")
    assert "TT-DR14" in out_an and Path(cli_png).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

    cli_dsd128 = str(tmp / "cli_dsd128.dsf")
    _write_dsd128_dsf(cli_dsd128, 0.2)
    cli_dsd64 = str(tmp / "cli_dsd64.dsf")
    _run_cli("transcode", cli_dsd128, "-o", cli_dsd64, "-f", "dsf", "--sdm-order", "8th", "--dsd-preset", "fast")
    assert probe_dsd_track(cli_dsd64).sample_rate == 2822400

    watch_tmp = tmp / "cli_watch"
    watch_tmp.mkdir()
    (watch_tmp / "sample.iso").write_bytes(Path(cli_iso).read_bytes())
    out_watch = _run_cli("watch", str(watch_tmp), "--once", "--dry-run")
    assert "Detected iso:" in out_watch
    print("  PASS: GUI AST check + all v1.30 CLI subcommands passed.")


def main():
    with tempfile.TemporaryDirectory(prefix="sacd_v130_tests_") as td:
        tmp = Path(td)
        test_1_8th_clans_and_custom_json_sdm(tmp)
        test_2_dr14_spectrum_waveform_and_sdm_overlay(tmp)
        test_3_v130_codecs_author_extract_and_dr_tag(tmp)
        test_4_downmix_bs775_and_pcm_dsp(tmp)
        test_5_direct_dsd128_transcoder(tmp)
        test_6_canonical_dsd_fingerprints(tmp)
        test_7_2064b_edc_and_scarlet_book_linter(tmp)
        test_8_lossless_iso_to_iso_compilation(tmp)
        test_9_multicore_parallel_pool(tmp)
        test_10_ab_audition_player(tmp)
        test_11_metadata_watch_folder_and_sha256_updater(tmp)
        test_12_gui_ui_modes_ast_and_cli_e2e(tmp)
    print("\nALL 12 V1.30 TEST SUITES PASSED (0 FAILURES, 0 SKIPPED).")


if __name__ == "__main__":
    main()
