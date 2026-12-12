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
    dr_left: float = 0.0
    dr_right: float = 0.0
    peak_left_dbfs: float = -120.0
    peak_right_dbfs: float = -120.0


def compute_dr_details_from_pcm(samples_f32: np.ndarray, sample_rate: int = 44100) -> dict:
    """
    Compute TT-DR / Dynamic Range (overall + per-channel L/R), Crest Factor (dB),
    and per-channel Peak (dBFS) from float32 PCM samples shape `(n_frames, channels)`.
    """
    if samples_f32.size == 0:
        return {"dr_score": 0.0, "crest_db": 0.0, "dr_channels": [], "peak_channels_dbfs": []}
    arr = np.asarray(samples_f32, dtype=np.float64)
    if arr.ndim == 1:
        arr = arr[:, None]
    n_frames, channels = arr.shape
    if n_frames == 0 or channels == 0:
        return {"dr_score": 0.0, "crest_db": 0.0, "dr_channels": [], "peak_channels_dbfs": []}

    # Global Crest Factor
    g_peak = float(np.max(np.abs(arr)))
    g_rms = float(np.sqrt(np.mean(arr * arr)))
    crest_db = round(20.0 * math.log10(g_peak / max(g_rms, 1e-12)), 2) if g_peak > 1e-12 else 0.0

    block_len = max(1, int(round(3.0 * sample_rate)))
    n_blocks = max(1, n_frames // block_len)
    dr_vals: List[float] = []
    peak_vals_db: List[float] = []

    for c in range(channels):
        sig = arr[:, c]
        ch_peak = float(np.max(np.abs(sig)))
        ch_peak_db = round(20.0 * math.log10(ch_peak), 2) if ch_peak > 1e-12 else -120.0
        peak_vals_db.append(ch_peak_db)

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
            dr_vals.append(0.0)
            continue
        rms_sorted = sorted(block_rms, reverse=True)
        n_top = max(1, int(round(0.2 * len(rms_sorted))))
        top_rms = math.sqrt(sum(r * r for r in rms_sorted[:n_top]) / n_top)
        peaks_sorted = sorted(block_peaks, reverse=True)
        ref_peak = peaks_sorted[1] if len(peaks_sorted) >= 2 else peaks_sorted[0]
        dr_ch = 20.0 * math.log10(max(ref_peak, 1e-12) / max(top_rms, 1e-12))
        dr_vals.append(round(max(0.0, dr_ch), 2))

    nonzero_drs = [v for v in dr_vals if v > 0.0]
    dr_score = round(sum(nonzero_drs) / len(nonzero_drs), 2) if nonzero_drs else 0.0
    return {
        "dr_score": dr_score,
        "crest_db": crest_db,
        "dr_channels": dr_vals,
        "peak_channels_dbfs": peak_vals_db,
    }


def compute_dr_from_pcm(samples_f32: np.ndarray, sample_rate: int = 44100) -> Tuple[float, float]:
    """
    Compute TT-DR / Dynamic Range (DR score) and overall Crest Factor (dB)
    from float32 PCM samples shape `(n_frames, channels)`.
    """
    det = compute_dr_details_from_pcm(samples_f32, sample_rate=sample_rate)
    return float(det["dr_score"]), float(det["crest_db"])


def scan_file_dr_details(
    input_path: str,
    af_prefix: Optional[str] = None,
    ffmpeg_path: Optional[str] = None,
    start_sec: float = 0.0,
    end_sec: Optional[float] = None,
) -> dict:
    """Decode audio via FFmpeg at 44.1 kHz float32 (max 10 min) and compute full L/R DR + Peak details."""
    ffmpeg = ffmpeg_path or find_tool_binary("ffmpeg")
    if not ffmpeg:
        return {"dr_score": 0.0, "crest_db": 0.0, "dr_channels": [], "peak_channels_dbfs": []}
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    cmd = [ffmpeg, "-v", "error"]
    if start_sec and float(start_sec) > 0.0:
        cmd += ["-ss", f"{float(start_sec):.6f}"]
    if end_sec is not None:
        cmd += ["-to", f"{float(end_sec):.6f}"]
    else:
        cmd += ["-t", "600"]
    cmd += ["-i", input_path]
    if af_prefix:
        cmd += ["-af", af_prefix]
    cmd += ["-ac", "2", "-ar", "44100", "-f", "f32le", "pipe:1"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=creation_flags)
    raw, _err = proc.communicate()
    if proc.returncode != 0 or len(raw) < 8:
        return {"dr_score": 0.0, "crest_db": 0.0, "dr_channels": [], "peak_channels_dbfs": []}
    arr = np.frombuffer(raw, dtype="<f4")
    n = len(arr) // 2
    if n == 0:
        return {"dr_score": 0.0, "crest_db": 0.0, "dr_channels": [], "peak_channels_dbfs": []}
    return compute_dr_details_from_pcm(arr[: n * 2].reshape(n, 2), 44100)


def scan_file_dr(
    input_path: str,
    af_prefix: Optional[str] = None,
    ffmpeg_path: Optional[str] = None,
) -> Tuple[float, float]:
    """Decode audio via FFmpeg at 44.1 kHz float32 (max 10 min) and compute `(dr_score, crest_db)`."""
    det = scan_file_dr_details(input_path, af_prefix=af_prefix, ffmpeg_path=ffmpeg_path)
    return float(det["dr_score"]), float(det["crest_db"])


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
    and Dynamic Range (DR14 / L-R DR / crest factor) via FFmpeg.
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
    dr_left, dr_right = (0.0, 0.0)
    peak_left_db, peak_right_db = (-120.0, -120.0)
    if include_dr:
        try:
            det = scan_file_dr_details(
                input_path,
                af_prefix=af_prefix,
                ffmpeg_path=ffmpeg,
                start_sec=start_sec,
                end_sec=end_sec,
            )
            dr_score = float(det.get("dr_score", 0.0))
            crest_db = float(det.get("crest_db", 0.0))
            dr_ch = det.get("dr_channels") or []
            pk_ch = det.get("peak_channels_dbfs") or []
            if len(dr_ch) >= 1:
                dr_left = float(dr_ch[0])
                dr_right = float(dr_ch[1] if len(dr_ch) >= 2 else dr_ch[0])
            if len(pk_ch) >= 1:
                peak_left_db = float(pk_ch[0])
                peak_right_db = float(pk_ch[1] if len(pk_ch) >= 2 else pk_ch[0])
        except Exception:
            pass

    return LoudnessInfo(
        integrated_lufs=round(lufs, 2),
        loudness_range_lu=round(lra, 2),
        true_peak_dbfs=round(peak_db, 2),
        replaygain_db=rg_db,
        peak_linear=peak_lin,
        dr_score=dr_score,
        crest_db=crest_db,
        dr_left=dr_left,
        dr_right=dr_right,
        peak_left_dbfs=peak_left_db,
        peak_right_dbfs=peak_right_db,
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


def format_dr_report_text(
    album_title: str,
    album_artist: str,
    source_path: str,
    rows: List[dict],
    album_dr_rounded: int,
    album_dr_exact: float,
    album_lufs: float,
    max_peak_db: float,
    app_version: str = "1.40",
    album_dr_left_exact: Optional[float] = None,
    album_dr_right_exact: Optional[float] = None,
    max_left_peak_db: Optional[float] = None,
    max_right_peak_db: Optional[float] = None,
) -> str:
    """Format a TT-DR14 album + per-track & L/R channel Dynamic Range report as plain text."""
    def _fmt_dur(sec: float) -> str:
        s = max(0, int(round(sec)))
        m, r = divmod(s, 60)
        return f"{m:02d}:{r:02d}"

    sep = "=" * 116
    dash = "-" * 116
    lines = [
        sep,
        f"SACD Studio v{app_version} — Dynamic Range (TT-DR14) Report",
        sep,
        f"Album / Source : {album_title}",
        f"Artist         : {album_artist or 'Unknown Artist'}",
        f"Path           : {source_path}",
        f"Tracks         : {len(rows)}",
        dash,
        f"{'DR':<6} {'L / R DR':<11} {'Left Peak':<13} {'Right Peak':<13} {'True Peak':<13} {'Loudness':<13} {'Crest':<10} {'Time':<7} {'Track'}",
        dash,
    ]
    for r in rows:
        dr_int = int(round(float(r.get("dr_score", 0.0))))
        dr_str = f"DR{dr_int}" if dr_int > 0 else "DR0"
        dr_l = int(round(float(r.get("dr_left", r.get("dr_score", 0.0)))))
        dr_r = int(round(float(r.get("dr_right", r.get("dr_score", 0.0)))))
        lr_dr_str = f"DR{dr_l}/DR{dr_r}"
        l_pk_str = f"{float(r.get('peak_left_dbfs', -120.0)):+.2f} dBFS"
        r_pk_str = f"{float(r.get('peak_right_dbfs', -120.0)):+.2f} dBFS"
        pk_str = f"{float(r.get('true_peak_dbfs', -120.0)):+.2f} dBTP"
        lufs_str = f"{float(r.get('integrated_lufs', -70.0)):.2f} LUFS"
        crest_str = f"{float(r.get('crest_db', 0.0)):.2f} dB"
        dur_str = _fmt_dur(float(r.get("duration_sec", 0.0)))
        title = str(r.get("title", "Track"))
        lines.append(
            f"{dr_str:<6} {lr_dr_str:<11} {l_pk_str:<13} {r_pk_str:<13} {pk_str:<13} {lufs_str:<13} {crest_str:<10} {dur_str:<7} {title}"
        )

    l_exact = float(album_dr_left_exact if album_dr_left_exact is not None else album_dr_exact)
    r_exact = float(album_dr_right_exact if album_dr_right_exact is not None else album_dr_exact)
    l_round = int(round(l_exact))
    r_round = int(round(r_exact))
    max_l = float(max_left_peak_db if max_left_peak_db is not None else max_peak_db)
    max_r = float(max_right_peak_db if max_right_peak_db is not None else max_peak_db)

    lines.extend([
        dash,
        f"Official Album DR : DR{album_dr_rounded}  (Exact Mean: {album_dr_exact:.2f})",
        f"Channel Album DR  : Left DR{l_round} ({l_exact:.2f})  |  Right DR{r_round} ({r_exact:.2f})",
        f"Album Loudness    : {album_lufs:.2f} LUFS",
        f"Max Peak          : {max_peak_db:+.2f} dBTP  (Left: {max_l:+.2f} dBFS | Right: {max_r:+.2f} dBFS)",
        sep,
        "",
    ])
    return "\n".join(lines)


def generate_album_dr_report(
    source_path: str,
    output_txt_path: Optional[str] = None,
    area_pref: str = "auto",
    workers: int = 0,
    progress_cb=None,
    cancel_event=None,
) -> dict:
    """
    Scan all tracks in an album folder or SACD `.iso` for TT-DR14, LUFS, True Peak,
    and Crest Factor, then export a `.txt` report with per-track DR and Official Album DR.
    """
    import os
    from concurrent.futures import ThreadPoolExecutor

    from sacd_studio.core.dsd_reader import probe_cue_tracks, probe_dsd_track
    from sacd_studio.core.sacd_extractor import inspect_sacd_iso, scan_sacd_area_loudness
    from sacd_studio.services.tools_manager import APP_VERSION, get_parallel_workers

    _DR_AUDIO_EXTS = {".dsf", ".dff", ".wv", ".flac", ".wav", ".aiff", ".aif", ".m4a", ".alac"}

    src = os.path.abspath(source_path)
    rows: List[dict] = []
    stats: List[LoudnessInfo] = []

    if os.path.isfile(src) and src.lower().endswith(".iso"):
        disc = inspect_sacd_iso(src)
        if not disc.areas:
            raise ValueError("No playable audio areas in SACD ISO.")
        area = disc.areas[0]
        pref = (area_pref or "auto").strip().lower()
        if pref == "stereo":
            area = next((a for a in disc.areas if not a.is_multichannel), area)
        elif pref == "multichannel":
            area = next((a for a in disc.areas if a.is_multichannel), area)

        stats, _alb_rg, _alb_pk = scan_sacd_area_loudness(
            disc=disc,
            area=area,
            tracks=area.tracks,
            pcm_lpf_hz=30000,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
            workers=workers,
            include_dr=True,
        )
        for idx, (trk, st) in enumerate(zip(area.tracks, stats)):
            rows.append({
                "index": idx + 1,
                "title": f"{idx + 1:02d} - {trk.title}",
                "duration_sec": float(trk.duration_sec),
                "dr_score": float(st.dr_score),
                "dr_left": float(st.dr_left),
                "dr_right": float(st.dr_right),
                "peak_left_dbfs": float(st.peak_left_dbfs),
                "peak_right_dbfs": float(st.peak_right_dbfs),
                "crest_db": float(st.crest_db),
                "integrated_lufs": float(st.integrated_lufs),
                "true_peak_dbfs": float(st.true_peak_dbfs),
            })
        album_title = disc.album_title or os.path.splitext(os.path.basename(src))[0]
        album_artist = disc.album_artist or "Unknown Artist"
        if not output_txt_path:
            output_txt_path = os.path.splitext(src)[0] + "_DR.txt"
    elif os.path.isdir(src):
        cues = sorted(
            os.path.join(src, f)
            for f in os.listdir(src)
            if os.path.splitext(f)[1].lower() == ".cue"
        )
        tracks = []
        if cues:
            for c in cues:
                tracks.extend(probe_cue_tracks(c))
        else:
            files = sorted(
                os.path.join(src, f)
                for f in os.listdir(src)
                if os.path.splitext(f)[1].lower() in _DR_AUDIO_EXTS
            )
            for fp in files:
                tracks.append(probe_dsd_track(fp))

        if not tracks:
            raise ValueError("No supported audio tracks found in folder.")

        total = len(tracks)
        eff_workers = 1 if workers == 1 else get_parallel_workers(workers)

        def _scan_trk(item):
            _idx, trk = item
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("DR scan cancelled by user.")
            return scan_audio_loudness(
                trk.source_path,
                include_dr=True,
                start_sec=float(getattr(trk, "start_sec", 0.0) or 0.0),
                end_sec=getattr(trk, "end_sec", None),
            )

        if eff_workers > 1 and total > 1:
            if progress_cb:
                progress_cb(0, total, f"Scanning DR14 for {total} track(s) ({eff_workers} workers)...")
            with ThreadPoolExecutor(max_workers=min(eff_workers, total)) as pool:
                stats = list(pool.map(_scan_trk, enumerate(tracks)))
        else:
            stats = []
            for idx, trk in enumerate(tracks):
                if cancel_event is not None and cancel_event.is_set():
                    raise RuntimeError("DR scan cancelled by user.")
                if progress_cb:
                    progress_cb(idx, total, f"Scanning DR14 {idx + 1}/{total}: {trk.title}")
                stats.append(_scan_trk((idx, trk)))

        def _fmt_title(i: int, raw_t: str) -> str:
            t = (raw_t or f"Track {i}").strip()
            p2 = f"{i:02d}"
            if t.startswith(f"{p2} ") or t.startswith(f"{p2}-") or t.startswith(f"{i}."):
                return t
            return f"{p2} - {t}"

        for idx, (trk, st) in enumerate(zip(tracks, stats)):
            dur = float(trk.sample_count) / max(1, int(trk.sample_rate))
            rows.append({
                "index": idx + 1,
                "title": _fmt_title(idx + 1, trk.title),
                "duration_sec": dur,
                "dr_score": float(st.dr_score),
                "dr_left": float(st.dr_left),
                "dr_right": float(st.dr_right),
                "peak_left_dbfs": float(st.peak_left_dbfs),
                "peak_right_dbfs": float(st.peak_right_dbfs),
                "crest_db": float(st.crest_db),
                "integrated_lufs": float(st.integrated_lufs),
                "true_peak_dbfs": float(st.true_peak_dbfs),
            })
        album_title = next((t.album for t in tracks if getattr(t, "album", "")), os.path.basename(src))
        album_artist = next(
            (t.album_artist or t.artist for t in tracks if getattr(t, "album_artist", "") or getattr(t, "artist", "")),
            "Unknown Artist",
        )
        if not output_txt_path:
            output_txt_path = os.path.join(src, "dr_report.txt")
    else:
        raise FileNotFoundError(f"Unsupported DR meter source (expected folder or .iso): {source_path}")

    valid_drs = [r["dr_score"] for r in rows if r["dr_score"] > 0.0]
    album_dr_exact = round(sum(valid_drs) / len(valid_drs), 2) if valid_drs else 0.0
    album_dr_left_exact = round(sum(r["dr_left"] for r in rows) / len(rows), 2) if rows else 0.0
    album_dr_right_exact = round(sum(r["dr_right"] for r in rows) / len(rows), 2) if rows else 0.0
    album_dr_rounded = int(round(album_dr_exact))
    album_lufs = compute_album_lufs(stats)
    max_peak_db = round(max((s.true_peak_dbfs for s in stats), default=-120.0), 2)
    max_left_peak_db = round(max((r["peak_left_dbfs"] for r in rows), default=-120.0), 2)
    max_right_peak_db = round(max((r["peak_right_dbfs"] for r in rows), default=-120.0), 2)

    txt = format_dr_report_text(
        album_title=album_title,
        album_artist=album_artist,
        source_path=src,
        rows=rows,
        album_dr_rounded=album_dr_rounded,
        album_dr_exact=album_dr_exact,
        album_lufs=album_lufs,
        max_peak_db=max_peak_db,
        app_version=APP_VERSION,
        album_dr_left_exact=album_dr_left_exact,
        album_dr_right_exact=album_dr_right_exact,
        max_left_peak_db=max_left_peak_db,
        max_right_peak_db=max_right_peak_db,
    )
    os.makedirs(os.path.dirname(os.path.abspath(output_txt_path)), exist_ok=True)
    with open(output_txt_path, "w", encoding="utf-8") as f:
        f.write(txt)

    if progress_cb:
        progress_cb(len(rows), len(rows), f"DR Report saved: {os.path.basename(output_txt_path)} (DR{album_dr_rounded})")

    return {
        "album_title": album_title,
        "album_artist": album_artist,
        "source_path": src,
        "output_txt_path": output_txt_path,
        "tracks": rows,
        "album_dr_rounded": album_dr_rounded,
        "album_dr_exact": album_dr_exact,
        "album_dr_left_exact": album_dr_left_exact,
        "album_dr_right_exact": album_dr_right_exact,
        "album_lufs": album_lufs,
        "max_peak_db": max_peak_db,
        "max_left_peak_db": max_left_peak_db,
        "max_right_peak_db": max_right_peak_db,
    }

