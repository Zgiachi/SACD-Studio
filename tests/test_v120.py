"""
Comprehensive automated verification suite for SACD Studio v1.20.
Runs identically on Linux (with SACD_SDM_LIB=/tmp/libsdm5.so) and Windows CI (bin/sdm5.dll).
"""

import json
import math
import os
import py_compile
import struct
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from audio_player import QuickAuditionPlayer
from cue_utils import parse_cue_sheet
from dsd_reader import (
    DSD_PRESETS,
    DsdTrack,
    load_dsd_track,
    modulate_pcm_to_dsd,
    probe_cue_tracks,
    probe_dsd_track,
)
from flac_utils import read_flac_streaminfo
from loudness import LoudnessInfo, compute_album_replaygain, scan_audio_loudness
from sacd_builder import build_sacd_iso
from sacd_editor import _dvd_edc, convert_2064_to_2048_iso, patch_sacd_iso_metadata
from sacd_extractor import (
    extract_sacd_tracks,
    format_iso_info_report,
    format_track_output_path,
    inspect_sacd_iso,
    scan_sacd_area_loudness,
    verify_sacd_iso,
)
from tools_manager import (
    APP_VERSION,
    _parse_ver_tuple,
    check_tools_status,
    find_sdm_library,
    find_tool_binary,
    get_settings_path,
    load_settings,
    save_settings,
)


def _write_stereo_wav(path: str, sr: int, freq_hz: float, dur_sec: float, amp: float = 0.5) -> None:
    n = int(round(sr * dur_sec))
    t = np.arange(n, dtype=np.float64) / sr
    sig = amp * np.sin(2.0 * np.pi * freq_hz * t)
    pcm24 = np.clip(np.round(sig * 8388607.0), -8388608, 8388607).astype("<i4")
    inter = np.column_stack([pcm24, pcm24]).ravel()
    raw = inter.view(np.uint8).reshape(-1, 4)[:, :3].tobytes()
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(3)
        w.setframerate(sr)
        w.writeframes(raw)


def _write_dsd128_dsf(path: str, dur_sec: float = 0.25) -> None:
    """Create a valid synthetic DSD128 (5.6448 MHz) stereo .dsf file for downsampling tests."""
    sr = 5644800
    sample_count = (int(round(sr * dur_sec)) // 32768) * 32768
    bytes_per_ch = sample_count // 8
    blk = 4096
    n_blocks = (bytes_per_ch + blk - 1) // blk

    # Generate alternating bit pattern modulated at audio band (1 kHz square/filtered via simple pattern)
    # 0x55/0xAA with smooth periodic duty alternation produces finite signal without DC instability
    t_bits = np.arange(sample_count, dtype=np.float64) / sr
    # Simple 1st-order delta-sigma in numpy at 5.6448 MHz for a clean 1 kHz tone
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
    # Pack LSB-first for DSF (8 bits per byte)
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

    dsd_chunk = b"DSD " + struct.pack("<QQQ", dsd_size, total_size, 0)
    fmt_chunk = b"fmt " + struct.pack("<QIIIIIIQII", fmt_size, 1, 0, 2, 2, sr, 1, sample_count, blk, 0)
    data_chunk_hdr = b"data" + struct.pack("<Q", data_size)

    with open(path, "wb") as f:
        f.write(dsd_chunk)
        f.write(fmt_chunk)
        f.write(data_chunk_hdr)
        f.write(data_payload)


def _read_apev2_items(path: str) -> dict:
    with open(path, "rb") as f:
        data = f.read()
    idx = data.rfind(b"APETAGEX")
    assert idx != -1, f"No APETAGEX footer found in {path}"
    _magic, _ver, tag_size, item_count, _flags = struct.unpack("<8sIIII", data[idx : idx + 24])
    items_raw = data[idx + 32 - tag_size : idx]
    pos = 0
    out = {}
    for _ in range(item_count):
        vlen, _iflags = struct.unpack("<II", items_raw[pos : pos + 8])
        pos += 8
        nul = items_raw.find(b"\x00", pos)
        key = items_raw[pos:nul].decode("utf-8", errors="replace")
        pos = nul + 1
        val = items_raw[pos : pos + vlen].decode("utf-8", errors="replace")
        pos += vlen
        out[key.upper()] = val
    return out


def _read_flac_vorbis_comments(path: str) -> dict:
    ffprobe = find_tool_binary("ffprobe")
    assert ffprobe, "ffprobe is required to inspect FLAC tags"
    res = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries", "format_tags", "-of", "json", path],
        capture_output=True,
        text=True,
        check=True,
    )
    tags = json.loads(res.stdout).get("format", {}).get("tags", {})
    return {k.upper(): str(v) for k, v in tags.items()}


def _direct_c_sdm_snr(order_code: int, dither_code: int, freq_req: float = 1000.0, amp: float = 0.5) -> float:
    import ctypes
    from dsd_reader import _SdmStateEx, _load_sdm5_dll

    lib = _load_sdm5_dll()
    assert lib is not None and hasattr(lib, "sdm_modulate_ex"), "Extended C SDM library required"
    fs = 2822400
    m = 262144  # exact power-of-two FFT slice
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
        order_code,
        dither_code,
    )
    bits = np.unpackbits(out).astype(np.float64) * 2.0 - 1.0
    seg = bits[warmup : warmup + m]
    n = np.arange(m, dtype=np.float64)
    w = (
        0.35875
        - 0.48829 * np.cos(2.0 * np.pi * n / (m - 1))
        + 0.14128 * np.cos(4.0 * np.pi * n / (m - 1))
        - 0.01168 * np.cos(6.0 * np.pi * n / (m - 1))
    )
    spec = np.abs(np.fft.rfft(seg * w)) ** 2
    freqs = np.fft.rfftfreq(m, 1.0 / fs)
    in_band = (freqs >= 20.0) & (freqs <= 20000.0)
    peak_bin = int(np.argmax(spec * in_band))
    sig_mask = (freqs >= freqs[peak_bin] - 120.0) & (freqs <= freqs[peak_bin] + 120.0)
    sig_p = float(np.sum(spec[sig_mask]))
    noise_p = float(np.sum(spec[in_band & (~sig_mask)]))
    return 10.0 * math.log10(max(sig_p, 1e-30) / max(noise_p, 1e-30))


def _pipeline_sdm_snr(order: str, dither: str, preset: str = "archival", freq_req: float = 1000.0, amp: float = 0.5) -> float:
    fs = 2822400
    m = 262144
    warmup = 32768
    pad = 32768
    n_dsd = warmup + m + pad
    n_pcm = n_dsd // 8
    cycles = max(1, int(round(freq_req * m / fs)))
    f_exact = cycles * fs / m
    t = np.arange(n_pcm, dtype=np.float32) / 352800.0
    pcm = (amp * np.sin(2.0 * np.pi * f_exact * t)).reshape(-1, 1).astype(np.float32)

    ch_data, _ = modulate_pcm_to_dsd(pcm, sdm_order=order, sdm_dither=dither, dsd_preset=preset)
    bits = np.unpackbits(np.frombuffer(ch_data[0], dtype=np.uint8)).astype(np.float64) * 2.0 - 1.0
    seg = bits[warmup : warmup + m]
    # 4-term Blackman-Harris handles sub-sample group delay phase cleanly
    w = (
        0.35875
        - 0.48829 * np.cos(2.0 * np.pi * np.arange(m) / (m - 1))
        + 0.14128 * np.cos(4.0 * np.pi * np.arange(m) / (m - 1))
        - 0.01168 * np.cos(6.0 * np.pi * np.arange(m) / (m - 1))
    )
    spec = np.abs(np.fft.rfft(seg * w)) ** 2
    freqs = np.fft.rfftfreq(m, 1.0 / fs)
    in_band = (freqs >= 20.0) & (freqs <= 20000.0)
    peak_bin = int(np.argmax(spec * in_band))
    sig_mask = (freqs >= freqs[peak_bin] - 120.0) & (freqs <= freqs[peak_bin] + 120.0)
    sig_p = float(np.sum(spec[sig_mask]))
    noise_p = float(np.sum(spec[in_band & (~sig_mask)]))
    return 10.0 * math.log10(max(sig_p, 1e-30) / max(noise_p, 1e-30))


def test_1_py_compile():
    print("[1/12] Testing py_compile across all Python source files...")
    py_files = [
        "gui.py",
        "main.py",
        "sacd_builder.py",
        "sacd_extractor.py",
        "sacd_editor.py",
        "sacd_reauthor.py",
        "dsd_reader.py",
        "cue_utils.py",
        "dst_encoder.py",
        "flac_utils.py",
        "loudness.py",
        "audio_player.py",
        "tools_manager.py",
    ]
    for fn in py_files:
        py_compile.compile(str(ROOT / fn), doraise=True)
    pkg_files = sorted((ROOT / "sacd_studio").rglob("*.py"))
    assert pkg_files, "Expected modular sacd_studio package files"
    for pf in pkg_files:
        py_compile.compile(str(pf), doraise=True)
    print(f"  PASS: {len(py_files) + len(pkg_files)} modules compiled cleanly.")


def test_2_sdm_orders_and_dither():
    print("[2/12] Testing Multi-Order SDM (5th / 5th_gentle / 7th) & 4 dither modes...")
    lib = find_sdm_library()
    assert lib is not None and os.path.isfile(lib), f"Native SDM library not found (SACD_SDM_LIB={os.environ.get('SACD_SDM_LIB')})"
    c_snr_g = _direct_c_sdm_snr(1, 0, 1000.0, 0.5)
    c_snr_5 = _direct_c_sdm_snr(0, 0, 1000.0, 0.5)
    c_snr_7 = _direct_c_sdm_snr(2, 0, 1000.0, 0.5)
    p_snr_7 = _pipeline_sdm_snr("7th", "tpdf", "archival", 1000.0, 0.5)
    print(f"  C SDM SNR (20Hz-20kHz): gentle={c_snr_g:.1f} dB, 5th={c_snr_5:.1f} dB, 7th={c_snr_7:.1f} dB; Full pipeline (archival 7th)={p_snr_7:.1f} dB")
    assert c_snr_g >= 107.0, f"5th Gentle SNR too low: {c_snr_g:.1f}"
    assert c_snr_5 >= 113.0, f"5th CRFB SNR too low: {c_snr_5:.1f}"
    assert c_snr_7 >= 123.0, f"7th CRFB SNR too low: {c_snr_7:.1f}"
    assert c_snr_7 > c_snr_5 > c_snr_g, "Expected 7th > 5th CRFB > 5th Gentle in-band SNR"
    assert p_snr_7 >= 105.0, f"Archival PCM->DSD pipeline SNR too low: {p_snr_7:.1f}"

    # Verify all 4 dither modes produce valid finite DSD bitstreams without oscillation runaway
    sig = (0.4 * np.sin(2.0 * np.pi * 997.0 * np.arange(35280) / 352800.0)).reshape(-1, 1).astype(np.float32)
    for dmode in ("tpdf", "rpdf", "shaped", "none"):
        ch, _ = modulate_pcm_to_dsd(sig, sdm_order="7th", sdm_dither=dmode)
        arr = np.unpackbits(np.frombuffer(ch[0], dtype=np.uint8))
        ones_frac = float(np.mean(arr))
        assert 0.35 <= ones_frac <= 0.65, f"Unstable ones fraction {ones_frac} for dither={dmode}"
    print("  PASS: All SDM orders & dither modes verified.")


def test_3_gapless_crossfade_pregap_and_iso_authoring(tmp: Path):
    print("[3/12] Testing Gapless PCM->DSD authoring, Crossfade, and PREGAP/INDEX 00...")
    wav1 = str(tmp / "t1.wav")
    wav2 = str(tmp / "t2.wav")
    wav3 = str(tmp / "t3.wav")
    # Loud 0.5s waveforms (-6 dBFS -> 0.5 amplitude cleanly modulated)
    _write_stereo_wav(wav1, 88200, 440.0, 0.6, amp=0.45)
    _write_stereo_wav(wav2, 88200, 880.0, 0.6, amp=0.45)
    _write_stereo_wav(wav3, 88200, 660.0, 0.6, amp=0.45)

    # CUE with PREGAP and INDEX 00 -> INDEX 01 test
    cue_path = str(tmp / "album.cue")
    with open(cue_path, "w", encoding="utf-8") as f:
        f.write(
            'TITLE "Gapless Master"\n'
            'PERFORMER "Test Ensemble"\n'
            f'FILE "{os.path.basename(wav1)}" WAVE\n'
            '  TRACK 01 AUDIO\n'
            '    TITLE "Opening"\n'
            '    ISRC USRC17600001\n'
            '    INDEX 01 00:00:00\n'
            f'FILE "{os.path.basename(wav2)}" WAVE\n'
            '  TRACK 02 AUDIO\n'
            '    TITLE "Segued"\n'
            '    PREGAP 00:00:15\n'
            '    ISRC USRC17600002\n'
            '    INDEX 01 00:00:00\n'
            f'FILE "{os.path.basename(wav3)}" WAVE\n'
            '  TRACK 03 AUDIO\n'
            '    TITLE "Finale"\n'
            '    ISRC USRC17600003\n'
            '    INDEX 00 00:00:00\n'
            '    INDEX 01 00:00:10\n'
        )
    parsed = parse_cue_sheet(cue_path)
    assert len(parsed) == 3
    assert abs(parsed[1].pregap_sec - 0.2) < 0.02, f"Expected ~0.20s pregap, got {parsed[1].pregap_sec}"
    assert abs(parsed[2].pregap_sec - (10.0 / 75.0)) < 0.02

    probed_tracks = probe_cue_tracks(cue_path)
    iso_pregap = str(tmp / "gapless_pregap.iso")
    build_sacd_iso(
        tracks=probed_tracks,
        output_iso_path=iso_pregap,
        album_title="Gapless Master",
        album_artist="Test Ensemble",
        catalog="TEST-120",
        year=2026,
        genre="Classical",
        publisher="Test Records",
        copyright_str="2026 Test Records",
        gapless=True,
        crossfade_sec=0.0,
        sdm_order="7th",
        sdm_dither="shaped",
        dsd_preset="balanced",
    )
    disc = inspect_sacd_iso(iso_pregap)
    assert len(disc.areas) == 1
    assert len(disc.areas[0].tracks) == 3
    assert disc.areas[0].tracks[1].pregap_sec > 0.15, f"ISO TOC missed Track 2 pregap: {disc.areas[0].tracks[1].pregap_sec}"
    report = verify_sacd_iso(disc)
    assert report.passed, f"Verify failed on pregap ISO: {report.errors}"

    # Equal-power PCM crossfade ISO
    iso_xfade = str(tmp / "xfade.iso")
    t_a = probe_dsd_track(wav1)
    t_b = probe_dsd_track(wav2)
    t_a.isrc = "USRC17600011"
    t_b.isrc = "USRC17600012"
    build_sacd_iso(
        tracks=[t_a, t_b],
        output_iso_path=iso_xfade,
        album_title="Crossfade Album",
        album_artist="Test Artist",
        gapless=True,
        crossfade_sec=0.1,
        sdm_order="5th",
        sdm_dither="tpdf",
    )
    disc_xf = inspect_sacd_iso(iso_xfade)
    rep_xf = verify_sacd_iso(disc_xf)
    assert rep_xf.passed, f"Crossfade ISO verify failed: {rep_xf.errors}"
    print("  PASS: Gapless, Crossfade, and PREGAP/INDEX 00 authoring + ISO verification passed.")
    return iso_pregap


def test_4_dsd128_presets(tmp: Path):
    print("[4/12] Testing DSD128 -> DSD64 downsampling presets (fast, balanced, archival)...")
    dsd128_path = str(tmp / "test_dsd128.dsf")
    _write_dsd128_dsf(dsd128_path, dur_sec=0.25)
    for preset in ("fast", "balanced", "archival"):
        trk = load_dsd_track(dsd128_path, dsd_preset=preset)
        assert trk.sample_rate == 2822400, f"Expected DSD64 rate, got {trk.sample_rate}"
        assert len(trk.channel_data) == 2 and len(trk.channel_data[0]) > 40000
    print("  PASS: All 3 DSD128 downsampling quality presets succeeded.")


def test_5_true_peak_clip_guard_and_loudness(tmp: Path):
    print("[5/12] Testing Loudness/True-Peak Scanner, -0.1 dBFS Limiter, and Auto-Safe Gain...")
    # Build an ISO from a hot PCM track (~ -1.2 dBFS -> amp=0.87) so +6 dB boost clips without protection
    hot_wav = str(tmp / "hot.wav")
    _write_stereo_wav(hot_wav, 88200, 1000.0, 1.0, amp=0.87)
    hot_iso = str(tmp / "hot.iso")
    trk = probe_dsd_track(hot_wav)
    trk.title = "Hot Tone"
    build_sacd_iso(tracks=[trk], output_iso_path=hot_iso, album_title="Loud Master", album_artist="Loud Artist", sdm_order="7th")
    disc = inspect_sacd_iso(hot_iso)
    area = disc.areas[0]

    # Verify loudness scanner parses finite LUFS and True Peak (not fallback -70.0 / -120.0)
    stats, alb_g, alb_p = scan_sacd_area_loudness(disc, area, area.tracks, pcm_lpf_hz=30000)
    assert len(stats) == 1
    assert stats[0].integrated_lufs > -25.0, f"Unexpected LUFS fallback value: {stats[0]}"
    assert -10.0 < stats[0].true_peak_dbfs < 2.0, f"Unexpected True Peak: {stats[0].true_peak_dbfs}"
    print(f"  Hot track scan (+0dB): {stats[0].integrated_lufs:.2f} LUFS, TP {stats[0].true_peak_dbfs:+.2f} dBTP, RG {alb_g:+.2f} dB")

    # Extract with +6 dB + Limiter -> True Peak must be <= -0.05 dBTP
    out_lim = str(tmp / "ext_lim")
    files_lim = extract_sacd_tracks(
        disc, area, area.tracks, out_lim, fmt="flac", pcm_rate=88200,
        pcm_gain_db=6.0, pcm_lpf_hz=30000, limiter_mode="limiter",
    )
    li_lim = scan_audio_loudness(files_lim[0])
    assert li_lim.true_peak_dbfs <= -0.05, f"Limiter failed to tame True Peak: {li_lim.true_peak_dbfs} dBTP"

    # Extract with +6 dB + Auto-Safe Gain -> True Peak must be <= -0.05 dBTP
    out_safe = str(tmp / "ext_safe")
    files_safe = extract_sacd_tracks(
        disc, area, area.tracks, out_safe, fmt="wav", pcm_rate=88200,
        pcm_gain_db=6.0, pcm_lpf_hz=30000, limiter_mode="auto_safe",
    )
    li_safe = scan_audio_loudness(files_safe[0])
    assert li_safe.true_peak_dbfs <= -0.05, f"Auto-Safe Gain failed to cap True Peak: {li_safe.true_peak_dbfs} dBTP"
    print(f"  PASS: Clip Guard verified (limiter TP={li_lim.true_peak_dbfs:+.2f} dBTP, auto_safe TP={li_safe.true_peak_dbfs:+.2f} dBTP).")
    return hot_iso


def test_6_replaygain_templates_cue_and_single_file(tmp: Path, iso_path: str):
    print("[6/12] Testing ReplayGain 2.0 (.flac/.wv), Dynamic Templates, Embedded FLAC CUE, & Single-File Album...")
    disc = inspect_sacd_iso(iso_path)
    area = disc.areas[0]

    # Test traversal guard & dynamic subfolder template
    safe_out = format_track_output_path(str(tmp / "root"), "../../{album}/{track:02d} - {title}", disc, area, area.tracks[0], "flac")
    assert os.path.commonpath([os.path.abspath(str(tmp / "root")), os.path.abspath(safe_out)]) == os.path.abspath(str(tmp / "root"))
    assert ".." not in Path(safe_out).parts

    # Dynamic subfolder template + FLAC ReplayGain 2.0 + per-track embedded CUE + self-contained .cue
    out_flac = str(tmp / "ext_flac_rg")
    files_flac = extract_sacd_tracks(
        disc, area, area.tracks, out_flac,
        fmt="flac", pcm_rate=88200, generate_cue=True,
        pcm_gain_db=3.0, pcm_lpf_hz=30000, limiter_mode="limiter",
        filename_template="{album}/{track:02d} - {title}",
        write_replaygain=True, embed_cue=True, single_file_album=False,
    )
    assert len(files_flac) == len(area.tracks)
    sub_dir = os.path.dirname(files_flac[0])
    cue_candidates = [f for f in os.listdir(sub_dir) if f.endswith(".cue")]
    assert cue_candidates, f"Expected self-contained .cue inside {sub_dir}"
    for fp in files_flac:
        vc = _read_flac_vorbis_comments(fp)
        for key in ("REPLAYGAIN_TRACK_GAIN", "REPLAYGAIN_TRACK_PEAK", "REPLAYGAIN_ALBUM_GAIN", "REPLAYGAIN_ALBUM_PEAK"):
            assert key in vc, f"Missing {key} in {fp}: {vc}"

    # WavPack ReplayGain 2.0 (APEv2)
    out_wv = str(tmp / "ext_wv_rg")
    files_wv = extract_sacd_tracks(
        disc, area, area.tracks, out_wv,
        fmt="wv", write_replaygain=True,
    )
    assert len(files_wv) == len(area.tracks)
    for wp in files_wv:
        ape = _read_apev2_items(wp)
        for key in ("REPLAYGAIN_TRACK_GAIN", "REPLAYGAIN_TRACK_PEAK", "REPLAYGAIN_ALBUM_GAIN", "REPLAYGAIN_ALBUM_PEAK"):
            assert key in ape, f"Missing {key} in {wp}: {ape}"

    # Single-File Gapless FLAC + Embedded RFC 9639 METADATA_BLOCK_CUESHEET + Vorbis CUESHEET
    out_single = str(tmp / "ext_single_flac")
    single_files = extract_sacd_tracks(
        disc, area, area.tracks, out_single,
        fmt="flac", pcm_rate=88200, generate_cue=True,
        pcm_gain_db=3.0, pcm_lpf_hz=30000, limiter_mode="limiter",
        write_replaygain=True, embed_cue=True, single_file_album=True,
    )
    assert len(single_files) == 1
    flac_img = single_files[0]
    sr, ch, bps, tot_samples = read_flac_streaminfo(flac_img)
    assert sr == 88200 and ch == 2 and bps == 24 and tot_samples > 0
    vc_single = _read_flac_vorbis_comments(flac_img)
    assert "CUESHEET" in vc_single and "TRACK 01 AUDIO" in vc_single["CUESHEET"]
    assert "REPLAYGAIN_ALBUM_GAIN" in vc_single

    # Validate FLAC structure strictly using ffmpeg -v error -i <flac> -f null -
    ffmpeg = find_tool_binary("ffmpeg")
    chk = subprocess.run([ffmpeg, "-v", "error", "-i", flac_img, "-f", "null", "-"], capture_output=True, text=True)
    assert chk.returncode == 0 and not chk.stderr.strip(), f"FFmpeg FLAC validation failed: {chk.stderr}"
    print("  PASS: ReplayGain (.flac & .wv), Templates, Embedded FLAC CUESHEET, and Single-File Album verified.")


def test_7_inplace_editor_and_2064_converter(tmp: Path, src_2048_iso: str):
    print("[7/12] Testing In-Place ISO Metadata Patcher (2048B & 2064B EDC) and 2064B->2048B Converter...")
    # Copy 2048B ISO and patch metadata in-place
    iso_2048 = str(tmp / "edit_2048.iso")
    with open(src_2048_iso, "rb") as src, open(iso_2048, "wb") as dst:
        dst.write(src.read())

    disc_before = inspect_sacd_iso(iso_2048)
    a0 = disc_before.areas[0]
    audio_lsn = a0.audio_start_lsn
    audio_cnt = a0.total_audio_sectors
    with open(iso_2048, "rb") as f:
        f.seek(audio_lsn * 2048)
        orig_audio_bytes = f.read(min(audio_cnt, 64) * 2048)

    upd_tracks = [
        {
            "title": f"Patched Title {t.index}",
            "performer": "Patched Ensemble",
            "composer": "Mozart",
            "songwriter": "Writer",
            "arranger": "Arranger",
            "isrc": f"USPAT260000{t.index}",
        }
        for t in a0.tracks
    ]
    disc_after = patch_sacd_iso_metadata(
        iso_path=iso_2048,
        album_title="Patched Album Title",
        album_artist="Patched Master Artist",
        catalog="PAT-120",
        year=2027,
        genre="Jazz",
        publisher="Patched Pub",
        copyright_str="(C) 2027 Patched",
        area_track_updates={0: upd_tracks},
    )
    assert disc_after.album_title == "Patched Album Title"
    assert disc_after.album_artist == "Patched Master Artist"
    assert disc_after.catalog == "PAT-120"
    assert disc_after.year == 2027
    assert disc_after.areas[0].tracks[0].title == "Patched Title 1"
    assert disc_after.areas[0].tracks[0].isrc == "USPAT2600001"
    with open(iso_2048, "rb") as f:
        f.seek(audio_lsn * 2048)
        assert f.read(min(audio_cnt, 64) * 2048) == orig_audio_bytes, "Audio sectors were altered by metadata patch!"
    assert verify_sacd_iso(disc_after).passed

    # Test TOC overflow guards raise ValueError cleanly before corrupting ISO
    try:
        patch_sacd_iso_metadata(iso_path=iso_2048, album_title="A" * 2500)
        raise AssertionError("Expected ValueError for oversized SACDText metadata!")
    except ValueError:
        pass
    huge_tracks = [{"title": "X" * 130000, "performer": "P", "composer": "", "songwriter": "", "arranger": "", "isrc": ""} for _ in a0.tracks]
    try:
        patch_sacd_iso_metadata(iso_path=iso_2048, area_track_updates={0: huge_tracks})
        raise AssertionError("Expected ValueError for oversized SACDTTxt metadata!")
    except ValueError:
        pass
    assert inspect_sacd_iso(iso_2048).album_title == "Patched Album Title"

    # Synthesize raw 2064B ISO from iso_2048 with valid 4B DVD-ROM EDC on every sector
    iso_2064 = str(tmp / "raw_2064.iso")
    raw2048 = Path(iso_2048).read_bytes()
    n_sec = len(raw2048) // 2048
    with open(iso_2064, "wb") as out:
        for i in range(n_sec):
            hdr12 = struct.pack(">III", 0x030000 + i, 0, 0x00010203)
            sec2060 = hdr12 + raw2048[i * 2048 : (i + 1) * 2048]
            out.write(sec2060 + _dvd_edc(sec2060))

    d2064 = inspect_sacd_iso(iso_2064)
    assert d2064.sector_size == 2064 and d2064.data_offset == 12
    patch_sacd_iso_metadata(iso_2064, album_title="Edited 2064B Title")
    d2064_patched = inspect_sacd_iso(iso_2064)
    assert d2064_patched.album_title == "Edited 2064B Title"
    # Verify DVD-ROM EDC of LSN 510 & LSN 511 & Area TOC
    with open(iso_2064, "rb") as f:
        for check_lsn in (510, 511, d2064_patched.areas[0].toc_start_lsn):
            f.seek(check_lsn * 2064)
            sec = f.read(2064)
            assert sec[2060:2064] == _dvd_edc(sec[:2060]), f"2064B EDC mismatch at LSN {check_lsn}"

    # Convert 2064B -> clean 2048B and compare parity
    iso_clean = str(tmp / "clean_2048.iso")
    res_conv = convert_2064_to_2048_iso(iso_2064, iso_clean)
    assert res_conv["sectors_converted"] == n_sec
    assert res_conv["saved_bytes"] == n_sec * 16
    assert verify_sacd_iso(inspect_sacd_iso(iso_clean)).passed
    assert inspect_sacd_iso(iso_clean).album_title == "Edited 2064B Title"
    print("  PASS: In-place editor (2048B & 2064B EDC), overflow guard, and 2064->2048 converter verified.")
    return iso_2064


def test_8_quick_audition_player(iso_path: str):
    print("[8/12] Testing QuickAuditionPlayer WAV preview generation and cleanup...")
    disc = inspect_sacd_iso(iso_path)
    area = disc.areas[0]
    player = QuickAuditionPlayer()
    wav_path = player.prepare_iso_track_preview(disc, area, area.tracks[0], max_sec=0.5)
    assert os.path.isfile(wav_path)
    with wave.open(wav_path, "rb") as w:
        assert w.getframerate() == 48000
        assert w.getnchannels() == 2
        assert w.getnframes() > 1000
    tmp_dir = player._tmp_dir
    player.cleanup()
    assert not os.path.exists(tmp_dir), "Audition temp dir was not cleaned up"
    print("  PASS: QuickAuditionPlayer preview + cleanup verified.")


def test_9_tools_manager_and_settings(tmp: Path):
    print("[9/12] Testing tools_manager diagnostics, version comparison, and settings.json isolation...")
    assert _parse_ver_tuple(APP_VERSION) >= (1, 20, 0), f"Unexpected APP_VERSION: {APP_VERSION}"
    assert _parse_ver_tuple("v1.2.1") > _parse_ver_tuple("1.2.0")
    status = check_tools_status()
    names = {item["name"]: item for item in status}
    for req in ("cladst", "wavpack", "wvunpack", "ffmpeg", "ffprobe", "ffplay", "sdm5"):
        assert req in names, f"Missing tool diagnostic entry: {req}"
    assert "Available" in names["sdm5"]["status"], f"SDM library unavailable: {names['sdm5']}"
    assert names["ffmpeg"]["status"] == "Available", f"FFmpeg missing: {names['ffmpeg']}"
    assert names["wavpack"]["status"] == "Available", f"WavPack missing: {names['wavpack']}"

    # Verify load/save settings safely restores any prior settings file state
    sp = get_settings_path()
    had_prev = os.path.isfile(sp)
    prev_bytes = Path(sp).read_bytes() if had_prev else None
    try:
        save_settings({"test_key": 120, "default_limiter": "Auto-Safe Gain"})
        loaded = load_settings()
        assert loaded.get("test_key") == 120
    finally:
        if had_prev and prev_bytes is not None:
            Path(sp).write_bytes(prev_bytes)
        elif os.path.isfile(sp):
            os.remove(sp)
    print("  PASS: tools_manager verified.")


def test_10_cli_end_to_end(tmp: Path, iso_2064_path: str):
    print("[10/12] Testing CLI subcommands (check-tools, build, inspect --loudness, edit-meta, clean2048, extract)...")
    env = os.environ.copy()

    def _run_cli(*args):
        res = subprocess.run([sys.executable, str(ROOT / "main.py"), *args], capture_output=True, text=True, env=env)
        assert res.returncode == 0, f"CLI failed ({' '.join(args)}):\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
        return res.stdout

    out_tools = _run_cli("check-tools")
    assert f"SACD Studio v{APP_VERSION}" in out_tools

    cli_wav = str(tmp / "cli_tone.wav")
    _write_stereo_wav(cli_wav, 88200, 1000.0, 0.5, amp=0.5)
    cli_iso = str(tmp / "cli_out.iso")
    _run_cli(
        "build", cli_wav, "-o", cli_iso,
        "--title", "CLI Album", "--artist", "CLI Artist",
        "--sdm-order", "7th", "--sdm-dither", "shaped", "--dsd-preset", "fast",
    )
    assert os.path.isfile(cli_iso)

    report_txt = str(tmp / "cli_info.txt")
    out_insp = _run_cli("inspect", cli_iso, "--verify", "--loudness", "--report", report_txt)
    assert "PASSED (0 errors)" in out_insp and "LUFS" in out_insp and os.path.isfile(report_txt)

    _run_cli("edit-meta", cli_iso, "--title", "CLI Patched", "--year", "2028")
    assert inspect_sacd_iso(cli_iso).album_title == "CLI Patched"

    cli_2048 = str(tmp / "cli_clean_2048.iso")
    _run_cli("clean2048", iso_2064_path, "-o", cli_2048)
    assert inspect_sacd_iso(cli_2048).sector_size == 2048

    cli_ext_dir = str(tmp / "cli_ext_flac")
    _run_cli(
        "extract", cli_iso, "-o", cli_ext_dir, "-f", "flac",
        "--rate", "88200", "--gain", "6", "--lpf", "30000",
        "--limiter", "limiter", "--replaygain", "--embed-cue", "--cue", "--single-file",
    )
    flacs = [f for f in os.listdir(cli_ext_dir) if f.endswith(".flac")]
    assert len(flacs) == 1
    assert "CUESHEET" in _read_flac_vorbis_comments(os.path.join(cli_ext_dir, flacs[0]))
    print("  PASS: All CLI subcommands passed.")


def test_11_report_formatter(iso_path: str):
    print("[11/12] Testing archival format_iso_info_report with Loudness + Verify sections...")
    disc = inspect_sacd_iso(iso_path)
    area = disc.areas[0]
    stats, _g, _p = scan_sacd_area_loudness(disc, area, area.tracks)
    lmap = {(0, trk.index): li for trk, li in zip(area.tracks, stats)}
    rep = verify_sacd_iso(disc)
    txt = format_iso_info_report(disc, verify_report=rep, loudness_results=lmap)
    assert "Loudness / True-Peak" in txt and "ReplayGain" in txt and "PreGap:" in txt and "PASSED" in txt
    print("  PASS: Report formatter output verified.")


def test_12_no_repo_polluted():
    print("[12/12] Verifying Git tracks zero compiled binaries and bin/ contains no ffmpeg.exe bloat...")
    if (ROOT / ".git").exists():
        tracked = subprocess.run(
            ["git", "ls-files"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()
        bad_bins = [p for p in tracked if os.path.splitext(p)[1].lower() in (".exe", ".dll", ".so", ".dylib")]
        assert not bad_bins, f"Compiled binaries must not be tracked in Git: {bad_bins}"
    bin_dir = ROOT / "bin"
    files = {p.name for p in bin_dir.iterdir() if p.is_file()}
    assert "ffmpeg.exe" not in files, "ffmpeg.exe should NOT be bundled inside bin/"
    assert not (ROOT / "settings.json").exists(), "settings.json should not be committed in repo"
    sdm_lib = find_sdm_library()
    assert sdm_lib and os.path.isfile(sdm_lib), "Local native sdm5 library should be built in bin/"
    print(f"  PASS: Git has 0 tracked binaries; local bin/ files: {sorted(files)}")


def main():
    test_1_py_compile()
    test_2_sdm_orders_and_dither()
    with tempfile.TemporaryDirectory(prefix="sacd_v120_tests_") as td:
        tmp = Path(td)
        iso_pregap = test_3_gapless_crossfade_pregap_and_iso_authoring(tmp)
        test_4_dsd128_presets(tmp)
        hot_iso = test_5_true_peak_clip_guard_and_loudness(tmp)
        test_6_replaygain_templates_cue_and_single_file(tmp, iso_pregap)
        iso_2064 = test_7_inplace_editor_and_2064_converter(tmp, hot_iso)
        test_8_quick_audition_player(iso_pregap)
        test_9_tools_manager_and_settings(tmp)
        test_10_cli_end_to_end(tmp, iso_2064)
        test_11_report_formatter(iso_pregap)
    test_12_no_repo_polluted()
    print("\nALL 12 V1.20 TEST SUITES PASSED (0 FAILURES, 0 SKIPPED).")


if __name__ == "__main__":
    main()
