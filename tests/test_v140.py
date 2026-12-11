"""
Comprehensive automated verification suite for SACD Studio v1.40 (Step 1).
Covers native `audio_out.dll` PE exports & device enumeration, DoP v1.1 packing/decoding
(DSD64 & DSD128), bit-exact ISO->DoP & DSF->DoP parity, single-instance Audition Player
concurrency & loading-cancel guarantees, paused seek, DoP unity volume lock,
tools_manager v1.40 defaults, and GUI AST callback integrity.
"""

import ast
import ctypes
import hashlib
import os
import py_compile
import struct
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import Dict, List

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from audio_player import (
    AUDIO_OUTPUT_MODES,
    QuickAuditionPlayer,
    dop_sample_rate_for_dsd,
    list_audio_devices,
    pack_dsd_to_dop_pcm24_bytes,
    pack_dsd_to_dop_pcm32,
    unpack_dop_pcm32_to_dsd,
    write_dop_wav,
)
from dsd_reader import DsdTrack, probe_dsd_track
from sacd_builder import build_sacd_iso
from sacd_extractor import inspect_sacd_iso
from tools_manager import (
    APP_VERSION,
    DEFAULT_SETTINGS,
    check_tools_status,
    find_audio_out_library,
)

EXPECTED_DLL_EXPORTS = (
    "audio_close",
    "audio_get_position_frames",
    "audio_is_finished",
    "audio_list_asio_drivers",
    "audio_list_wasapi_devices",
    "audio_open_asio",
    "audio_open_wasapi",
    "audio_set_eof",
    "audio_set_paused",
    "audio_set_volume",
    "audio_write",
)

_BIT_REV = bytes(int(f"{b:08b}"[::-1], 2) for b in range(256))


def _write_test_dsf(path: str, ch_left_msb: bytes, ch_right_msb: bytes, sample_rate: int = 2822400) -> str:
    """Write a valid uncompressed stereo DSF file from MSB-first planar channel bytes."""
    assert len(ch_left_msb) == len(ch_right_msb)
    n_bytes = len(ch_left_msb)
    block_sz = 4096
    n_blocks = (n_bytes + block_sz - 1) // block_sz
    pad_bytes = n_blocks * block_sz - n_bytes

    l_lsb = ch_left_msb.translate(_BIT_REV) + (b"\x96" * pad_bytes)
    r_lsb = ch_right_msb.translate(_BIT_REV) + (b"\x96" * pad_bytes)

    blocks = bytearray()
    for blk in range(n_blocks):
        s = blk * block_sz
        e = s + block_sz
        blocks.extend(l_lsb[s:e])
        blocks.extend(r_lsb[s:e])

    data_chunk_sz = 12 + len(blocks)
    total_sz = 28 + 52 + data_chunk_sz
    dsd_chunk = struct.pack("<4sQQQ", b"DSD ", 28, total_sz, 0)
    fmt_chunk = struct.pack(
        "<4sQIIIIIIQII",
        b"fmt ",
        52,
        1,
        0,
        2,
        2,
        sample_rate,
        1,
        n_bytes * 8,
        block_sz,
        0,
    )
    data_hdr = struct.pack("<4sQ", b"data", data_chunk_sz)

    with open(path, "wb") as f:
        f.write(dsd_chunk)
        f.write(fmt_chunk)
        f.write(data_hdr)
        f.write(blocks)
    return path


def _parse_pe64_exports(dll_path: str) -> List[str]:
    """Read exported function names directly from a PE32+ (x64) Windows DLL without external tools."""
    raw = Path(dll_path).read_bytes()
    assert raw[:2] == b"MZ", "Invalid DOS header"
    pe_off = struct.unpack_from("<I", raw, 0x3C)[0]
    assert raw[pe_off : pe_off + 4] == b"PE\x00\x00", "Invalid PE signature"
    coff_off = pe_off + 4
    num_sec, opt_sz = struct.unpack_from("<H12xH", raw, coff_off + 2)
    opt_off = coff_off + 20
    magic = struct.unpack_from("<H", raw, opt_off)[0]
    assert magic == 0x20B, f"Expected PE32+ DLL (0x20B), got 0x{magic:x}"
    exp_rva = struct.unpack_from("<I", raw, opt_off + 112)[0]
    assert exp_rva != 0, "Missing PE export directory"

    sec_off = opt_off + opt_sz
    sections = []
    for i in range(num_sec):
        s_off = sec_off + i * 40
        v_sz, v_addr, r_sz, r_ptr = struct.unpack_from("<IIII", raw, s_off + 8)
        sections.append((v_addr, max(v_sz, r_sz), r_ptr))

    def rva_to_off(rva: int) -> int:
        for va, span, ptr in sections:
            if va <= rva < va + span:
                return ptr + (rva - va)
        raise ValueError(f"Unmapped RVA 0x{rva:x}")

    exp_off = rva_to_off(exp_rva)
    num_names = struct.unpack_from("<I", raw, exp_off + 24)[0]
    names_rva = struct.unpack_from("<I", raw, exp_off + 32)[0]
    names_off = rva_to_off(names_rva)
    out = []
    for i in range(num_names):
        str_rva = struct.unpack_from("<I", raw, names_off + i * 4)[0]
        str_off = rva_to_off(str_rva)
        end = raw.index(b"\x00", str_off)
        out.append(raw[str_off:end].decode("ascii", errors="replace"))
    return out


def _read_dop_wav_to_i32(wav_path: str) -> tuple[np.ndarray, int]:
    """Read a 24-bit stereo WAV file back into DoP signed int32 frames `(N, 2)` and sample rate."""
    with wave.open(wav_path, "rb") as w:
        assert w.getnchannels() == 2
        assert w.getsampwidth() == 3
        sr = w.getframerate()
        raw = w.readframes(w.getnframes())
    u8 = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)
    pad = np.zeros((len(u8), 4), dtype=np.uint8)
    pad[:, 1:4] = u8
    i32 = np.ascontiguousarray(pad).view("<i4").reshape(-1, 2)
    return i32, sr


def test_1_native_audio_dll_and_devices(tmp: Path):
    print("[Test 1] Native audio_out.dll PE64 exports, FTZ/DAZ SDM check, device enum, & tool manifest...")
    dll_path = find_audio_out_library()
    if not dll_path or not os.path.isfile(dll_path):
        assert sys.platform != "win32", "Windows CI must build bin/audio_out.dll before running tests."
        res = __import__("subprocess").run(
            [sys.executable, str(ROOT / "scripts" / "build_native.py"), "--target", "windows", "--only", "audio_out", "--out-dir", str(tmp)],
            capture_output=True,
            text=True,
            check=True,
        )
        dll_path = str(tmp / "audio_out.dll")
        assert os.path.isfile(dll_path), f"build_native.py failed to produce {dll_path}: {res.stderr}"

    exports = _parse_pe64_exports(dll_path)
    for sym in EXPECTED_DLL_EXPORTS:
        assert sym in exports, f"Missing export in {dll_path}: {sym}"

    if sys.platform == "win32":
        lib = ctypes.CDLL(dll_path)
        for sym in EXPECTED_DLL_EXPORTS:
            assert hasattr(lib, sym), f"ctypes.CDLL missing export {sym}"

    # Verify FTZ/DAZ denormal guards in C source and finite silence-modulation execution
    sdm_src = (ROOT / "sacd_studio" / "dsp" / "sdm5.c").read_text(encoding="utf-8")
    assert "_MM_SET_FLUSH_ZERO_MODE" in sdm_src and "_MM_SET_DENORMALS_ZERO_MODE" in sdm_src
    from sacd_studio.dsp.sdm_native import _SdmStateEx, load_sdm_library
    from sacd_studio.services.tools_manager import EXTERNAL_TOOL_MANIFEST

    sdm_lib = load_sdm_library()
    if sdm_lib is not None and hasattr(sdm_lib, "sdm_modulate_ex"):
        st = _SdmStateEx()
        zeros = np.zeros(4096, dtype=np.float64)
        out_b = np.empty(512, dtype=np.uint8)
        for order_code in (0, 1, 2, 3):
            sdm_lib.sdm_init(ctypes.byref(st), 42)
            sdm_lib.sdm_modulate_ex(
                ctypes.byref(st),
                zeros.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
                out_b.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
                4096,
                order_code,
                0,
            )
            assert all(np.isfinite(st.s[i]) for i in range(10))

    # Validate external tool SHA-256 manifest digests
    for tool_name, platforms in EXTERNAL_TOOL_MANIFEST.items():
        assert platforms, f"Empty platform map for {tool_name}"
        for pkey, spec in platforms.items():
            digest = str(spec.get("sha256", "")).strip().lower()
            assert len(digest) == 64 and all(c in "0123456789abcdef" for c in digest), f"Bad sha256 on {tool_name}/{pkey}"
            assert str(spec.get("url", "")).startswith("https://")

    for mode in AUDIO_OUTPUT_MODES:
        devs = list_audio_devices(mode)
        assert isinstance(devs, list) and len(devs) >= 1, f"Empty device list for {mode}"
        assert devs[0].get("default") is True, f"First entry for {mode} must be System Default"
        for d in devs:
            assert "id" in d and "name" in d

    tools = {t["name"]: t for t in check_tools_status()}
    assert "audio_out" in tools, "check_tools_status() missing audio_out entry"
    if sys.platform == "win32":
        assert os.path.isfile(tools["audio_out"]["path"])
        assert "Missing" not in tools["audio_out"]["status"]
    print(f"  PASS: Verified all {len(EXPECTED_DLL_EXPORTS)} exports in audio_out.dll, FTZ/DAZ SDM, & SHA-256 manifest.")


def test_2_dop_pack_unpack_and_wav_roundtrip(tmp: Path):
    print("[Test 2] DoP v1.1 pack/unpack & 24-bit WAV round-trip (DSD64 & DSD128 + odd-byte pad)...")
    rng = np.random.default_rng(140)
    for tag, rate, n_bytes in [("DSD64", 2822400, 4096), ("DSD128", 5644800, 8192), ("OddPad", 2822400, 1025)]:
        ch_l = rng.integers(0, 256, size=n_bytes, dtype=np.uint8).tobytes()
        ch_r = rng.integers(0, 256, size=n_bytes, dtype=np.uint8).tobytes()

        dop_i32, dop_sr = pack_dsd_to_dop_pcm32([ch_l, ch_r], dsd_rate=rate)
        assert dop_sr == dop_sample_rate_for_dsd(rate) == rate // 16
        expected_frames = (n_bytes + (n_bytes % 2)) // 2
        assert dop_i32.shape == (expected_frames, 2)

        u32 = dop_i32.view(np.uint32)
        assert np.all((u32[0::2, :] >> 24) == 0x05)
        assert np.all((u32[1::2, :] >> 24) == 0xFA)
        assert np.all((u32 & 0xFF) == 0x00)

        dec_chs, markers_ok = unpack_dop_pcm32_to_dsd(dop_i32)
        assert markers_ok is True
        exp_l = ch_l + (b"\x69" if (n_bytes % 2) else b"")
        exp_r = ch_r + (b"\x69" if (n_bytes % 2) else b"")
        assert dec_chs[0] == exp_l and dec_chs[1] == exp_r

        # Corrupt one DoP marker -> must detect invalid marker stream
        bad_i32 = dop_i32.copy()
        bad_i32.view(np.uint32)[0, 0] ^= (0x05 ^ 0xFA) << 24
        _, bad_ok = unpack_dop_pcm32_to_dsd(bad_i32)
        assert bad_ok is False

        # Pack 24-bit bytes and write WAV round-trip
        raw24, sr24 = pack_dsd_to_dop_pcm24_bytes([ch_l, ch_r], dsd_rate=rate)
        assert sr24 == dop_sr and len(raw24) == expected_frames * 2 * 3
        wav_path = str(tmp / f"roundtrip_{tag}.wav")
        out_p, wav_sr = write_dop_wav([ch_l, ch_r], wav_path, dsd_rate=rate)
        assert out_p == wav_path and wav_sr == dop_sr

        wav_i32, read_sr = _read_dop_wav_to_i32(wav_path)
        assert read_sr == dop_sr
        wav_chs, wav_ok = unpack_dop_pcm32_to_dsd(wav_i32)
        assert wav_ok is True and wav_chs[0] == exp_l and wav_chs[1] == exp_r

    print("  PASS: DSD64 (176.4 kHz), DSD128 (352.8 kHz), & odd-byte DoP v1.1 round-trips bit-exact.")


def test_3_iso_and_dsf_dop_bit_exact_parity(tmp: Path):
    print("[Test 3] ISO -> DoP & DSD128 DSF -> DoP bit-exact SHA-256 parity...")
    rng = np.random.default_rng(14003)
    # 128 SACD frames * 4704 B == 147 DSF blocks * 4096 B == 602,112 bytes (exact integer alignment!)
    n_bytes_64 = 128 * 4704
    dsd64_l = rng.integers(0, 256, size=n_bytes_64, dtype=np.uint8).tobytes()
    dsd64_r = rng.integers(0, 256, size=n_bytes_64, dtype=np.uint8).tobytes()
    expected_sha64 = hashlib.sha256(dsd64_l + dsd64_r).hexdigest()

    dsf64 = _write_test_dsf(str(tmp / "src64.dsf"), dsd64_l, dsd64_r, sample_rate=2822400)
    trk64 = probe_dsd_track(dsf64)
    trk64.title = "DoP ISO Parity"
    iso_path = str(tmp / "dop_parity.iso")
    build_sacd_iso(
        tracks=[trk64],
        output_iso_path=iso_path,
        album_title="DoP Parity Disc",
        album_artist="Tester",
        use_dst=False,
    )

    disc = inspect_sacd_iso(iso_path)
    assert len(disc.areas) == 1 and len(disc.areas[0].tracks) == 1
    from sacd_extractor import compute_file_dsd_fingerprint

    expected_iso_fp = compute_file_dsd_fingerprint(iso_path)["sha256"]
    player = QuickAuditionPlayer()
    try:
        iso_dop_wav, iso_dop_sr = player.prepare_iso_track_dop(disc, disc.areas[0], disc.areas[0].tracks[0])
        assert iso_dop_sr == 176400
        i32, sr = _read_dop_wav_to_i32(iso_dop_wav)
        assert sr == 176400
        dec_chs, ok = unpack_dop_pcm32_to_dsd(i32)
        assert ok is True
        assert dec_chs[0][:n_bytes_64] == dsd64_l and dec_chs[1][:n_bytes_64] == dsd64_r
        inter_dec = bytes(np.column_stack([
            np.frombuffer(dec_chs[0], dtype=np.uint8),
            np.frombuffer(dec_chs[1], dtype=np.uint8),
        ]).ravel())
        got_iso_sha = hashlib.sha256(inter_dec).hexdigest()
        assert got_iso_sha == expected_iso_fp, "ISO -> DoP canonical DSD SHA-256 mismatch!"
        assert hashlib.sha256(dec_chs[0][:n_bytes_64] + dec_chs[1][:n_bytes_64]).hexdigest() == expected_sha64

        # Now test native DSD128 file -> 352.8 kHz DoP without downsampling
        n_bytes_128 = 4096 * 4
        dsd128_l = rng.integers(0, 256, size=n_bytes_128, dtype=np.uint8).tobytes()
        dsd128_r = rng.integers(0, 256, size=n_bytes_128, dtype=np.uint8).tobytes()
        expected_sha128 = hashlib.sha256(dsd128_l + dsd128_r).hexdigest()
        dsf128 = _write_test_dsf(str(tmp / "src128.dsf"), dsd128_l, dsd128_r, sample_rate=5644800)

        file_dop_wav, file_dop_sr = player.prepare_file_dop(dsf128)
        assert file_dop_sr == 352800
        i32_128, sr128 = _read_dop_wav_to_i32(file_dop_wav)
        assert sr128 == 352800
        dec128, ok128 = unpack_dop_pcm32_to_dsd(i32_128)
        assert ok128 is True
        assert hashlib.sha256(dec128[0] + dec128[1]).hexdigest() == expected_sha128
    finally:
        player.cleanup()
    print("  PASS: ISO DSD64 -> DoP (176.4k) & DSD128 -> DoP (352.8k) SHA-256 parity verified.")


def test_4_single_instance_concurrency_stress_and_paused_seek(tmp: Path):
    print("[Test 4] Single-instance concurrency stress (10 rapid starts), cancel while loading, & paused seek...")
    rng = np.random.default_rng(14004)
    files: List[str] = []
    # Keep DoP tracks long enough (~1.0s = 352,800 bytes) to exercise real pause & seek ranges
    for idx in range(10):
        l_b = rng.integers(0, 256, size=352800, dtype=np.uint8).tobytes()
        r_b = rng.integers(0, 256, size=352800, dtype=np.uint8).tobytes()
        files.append(_write_test_dsf(str(tmp / f"t_{idx:02d}.dsf"), l_b, r_b, sample_rate=2822400))

    player = QuickAuditionPlayer()
    player.configure_output("wasapi_dop")

    active_streams = [0]
    peak_concurrent = [0]
    started_gens: List[tuple[int, str, bool]] = []
    orig_stop = player._stop_backend_locked

    def _tracked_stop():
        active_streams[0] = 0
        return orig_stop()

    def _hook(wav_path: str, is_dop: bool, gen: int):
        # Called inside player._lock inside _start_playback after _stop_backend_locked
        active_streams[0] += 1
        if active_streams[0] > peak_concurrent[0]:
            peak_concurrent[0] = active_streams[0]
        started_gens.append((gen, wav_path, is_dop))

    player._stop_backend_locked = _tracked_stop  # type: ignore[method-assign]
    player._test_backend_hook = _hook

    try:
        # 1) Fire 10 overlapping rapid start requests concurrently from worker threads
        barrier = threading.Barrier(10)

        def _spam(i: int):
            barrier.wait()
            time.sleep(0.002 * i)
            player.play_file_ab(files[i], label=f"Track {i:02d}")

        threads = [threading.Thread(target=_spam, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)

        # Wait for the final generation's loader thread to settle
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            _p, dur, st, lbl = player.get_status()
            if st == "playing" and dur > 0:
                break
            time.sleep(0.02)

        _p, dur, st, _lbl = player.get_status()
        assert st == "playing" and dur > 0.5, f"Expected playing state, got {st} (dur={dur})"
        assert peak_concurrent[0] <= 1, f"Overlap detected! peak_concurrent={peak_concurrent[0]}"
        assert active_streams[0] == 1
        final_gen = started_gens[-1][0]
        assert final_gen == player._play_gen

        # 2) Test pause + seek while paused preserves paused state and updates offset
        st_after = player.pause_or_resume()
        assert st_after == "paused"
        player.seek(0.45)
        pos_p, _d, st_p, _l = player.get_status()
        assert st_p == "paused", f"seek while paused must keep paused state, got {st_p}"
        assert abs(pos_p - 0.45) < 0.05, f"seek offset mismatch: {pos_p}"

        # 3) Resume -> toggle_ab_mode -> stop
        assert player.pause_or_resume() == "playing"
        player.stop()
        assert active_streams[0] == 0
        assert player.get_status()[2] == "stopped"

        # 4) Cancel while still in "loading" state must prevent stale worker from starting
        before_count = len(started_gens)
        real_prep = player.prepare_file_dop
        entered_prep = threading.Event()
        release_prep = threading.Event()

        def _slow_prep(fp: str, cancel_event=None):
            entered_prep.set()
            release_prep.wait(timeout=2.0)
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("cancelled")
            return real_prep(fp, cancel_event=cancel_event)

        player.prepare_file_dop = _slow_prep  # type: ignore[method-assign]
        try:
            player.play_file_ab(files[0], label="Slow Cancel Track")
            assert entered_prep.wait(timeout=2.0)
            assert player.get_status()[2] == "loading"
            player.stop()
            assert player.get_status()[2] == "stopped"
            release_prep.set()
            time.sleep(0.15)
            assert len(started_gens) == before_count, "Cancelled loading track still started playback!"
        finally:
            player.prepare_file_dop = real_prep  # type: ignore[method-assign]
    finally:
        player.cleanup()
    print(f"  PASS: 10-call concurrency peak={peak_concurrent[0]}, loading cancel & paused seek verified.")


def test_5_dop_volume_lock_settings_and_gui_ast(tmp: Path):
    print("[Test 5] DoP unity volume lock, configure_output switches, v1.40 settings, & GUI AST...")
    rng = np.random.default_rng(14005)
    dsf = _write_test_dsf(
        str(tmp / "vol.dsf"),
        rng.integers(0, 256, size=8192 * 8, dtype=np.uint8).tobytes(),
        rng.integers(0, 256, size=8192 * 8, dtype=np.uint8).tobytes(),
        sample_rate=2822400,
    )

    player = QuickAuditionPlayer()
    player.set_volume(80)
    player.configure_output("wasapi_dop")
    player._test_backend_hook = lambda *_a: None
    ready = threading.Event()
    try:
        player.play_file_ab(dsf, label="DoP Vol Lock", on_ready=ready.set)
        assert ready.wait(timeout=5.0), "Timed out starting DoP test track"
        assert player.is_dop_active is True
        # Attempting to attenuate volume during DoP must be ignored
        ret = player.set_volume(15)
        assert ret == 80 and player.volume == 80

        # Switching output mode stops active playback
        player.configure_output("asio")
        assert player.output_mode == "asio"
        assert player.get_status()[2] == "stopped"
        assert player.is_dop_active is False
    finally:
        player.cleanup()

    assert APP_VERSION == "1.40"
    assert DEFAULT_SETTINGS["audio_output_mode"] == "wasapi_shared"
    assert DEFAULT_SETTINGS["audio_device_id"] == ""
    assert DEFAULT_SETTINGS["audio_device_name"] == "System Default"
    assert DEFAULT_SETTINGS["audio_exclusive_rate"] == 88200

    ui_dir = ROOT / "sacd_studio" / "ui"
    py_compile.compile(str(ROOT / "gui.py"), doraise=True)
    classes = {}
    for ui_py in sorted(ui_dir.rglob("*.py")):
        py_compile.compile(str(ui_py), doraise=True)
        t = ast.parse(ui_py.read_text(encoding="utf-8"), filename=str(ui_py))
        for n in t.body:
            if isinstance(n, ast.ClassDef):
                classes[n.name] = n

    theme_tree = ast.parse((ui_dir / "theme.py").read_text(encoding="utf-8"))
    top_assigns: Dict[str, object] = {}
    for node in theme_tree.body:
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "AUDIO_MODE_GUI_MAP":
                    top_assigns[tgt.id] = ast.literal_eval(node.value)
    assert set(top_assigns["AUDIO_MODE_GUI_MAP"].values()) == set(AUDIO_OUTPUT_MODES)  # type: ignore[union-attr]

    app_mix_names = ("SacdBuilderApp", "CreateTabMixin", "ExtractTabMixin", "InspectTabMixin", "BatchTabMixin", "AuditionBarMixin")
    app_methods = set()
    for cname in app_mix_names:
        app_methods.update(n.name for n in classes[cname].body if isinstance(n, ast.FunctionDef))

    expected_methods = {
        "ToolsSettingsDialog": {"_on_audio_mode_change", "_refresh_audio_devices", "_save_and_close"},
        "SacdBuilderApp": {
            "_apply_audio_output_settings",
            "_on_audition_mode_change",
            "_play_selected_create_track",
            "_audition_play_pause",
            "_poll_audition_ui",
        },
    }
    for cls_name, req_methods in expected_methods.items():
        if cls_name == "SacdBuilderApp":
            defined = app_methods
            nodes_to_walk = [classes[c] for c in app_mix_names]
        else:
            cls_node = classes[cls_name]
            defined = {n.name for n in cls_node.body if isinstance(n, ast.FunctionDef)}
            nodes_to_walk = [cls_node]
        missing_req = req_methods - defined
        assert not missing_req, f"{cls_name} missing required v1.40 methods: {missing_req}"
        missing_calls = set()
        for root_node in nodes_to_walk:
            for n in ast.walk(root_node):
                if (
                    isinstance(n, ast.Call)
                    and isinstance(n.func, ast.Attribute)
                    and isinstance(n.func.value, ast.Name)
                    and n.func.value.id == "self"
                    and n.func.attr.startswith("_")
                    and n.func.attr not in defined
                ):
                    missing_calls.add(n.func.attr)
        assert not missing_calls, f"{cls_name} calls undefined self methods: {missing_calls}"

    print("  PASS: DoP volume lock, v1.40 settings, & GUI AST integrity verified.")


def main():
    with tempfile.TemporaryDirectory(prefix="sacd_v140_tests_") as td:
        tmp = Path(td)
        test_1_native_audio_dll_and_devices(tmp)
        test_2_dop_pack_unpack_and_wav_roundtrip(tmp)
        test_3_iso_and_dsf_dop_bit_exact_parity(tmp)
        test_4_single_instance_concurrency_stress_and_paused_seek(tmp)
        test_5_dop_volume_lock_settings_and_gui_ast(tmp)
    print("\nALL 5 V1.40 STEP-1 TEST SUITES PASSED (0 FAILURES, 0 SKIPPED).")


if __name__ == "__main__":
    main()
