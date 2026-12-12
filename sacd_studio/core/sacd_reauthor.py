"""
SACD ISO Shrink & Re-authoring Engine.
- 1-Click DST Lossless Compression (~50% smaller ISO from uncompressed Plain DSD ISO).
- Area Strip (keep Stereo 2.0 only, or keep Multichannel only) while preserving all
  Scarlet Book disc/track metadata, ISRC codes, Songwriter/Arranger credits, and cover art.
- Fast-path lossless passthrough when stripping an already-DST area with use_dst=True.
"""

import os
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional

from sacd_studio.core.dsd_reader import DsdTrack, load_dsd_track
from sacd_studio.core.dst_encoder import _find_cladst, encode_track_to_dst
from sacd_studio.core.sacd_builder import (
    AREA_TOC_START_LSN,
    AREA_TOC_SECTORS,
    SECTOR_SIZE,
    BuildCancelledError,
    _build_area_toc,
    _build_iso9660_pvd,
    _build_iso9660_terminator,
    _build_master_text,
    _build_master_toc,
    _pack_dst_frames,
    _pack_track_dst,
    _pack_track_multichannel,
    _pack_track_stereo_3_in_14,
)
from sacd_studio.core.sacd_extractor import (
    SacdAreaInfo,
    SacdDiscInfo,
    SacdTrackInfo,
    _extract_raw_frames,
    _write_dff,
    find_cover_art_near,
    inspect_sacd_iso,
)
from sacd_studio.services.tools_manager import get_parallel_workers


def _track_from_plain_frames(frames: List[bytes], area: SacdAreaInfo, trk: SacdTrackInfo, disc: SacdDiscInfo) -> DsdTrack:
    raw = b"".join(frames)
    ch = area.channels
    ch_data = [raw[c::ch] for c in range(ch)]
    sample_count = len(ch_data[0]) * 8 if ch_data else 0
    return DsdTrack(
        title=trk.title,
        channels=ch,
        sample_rate=area.sample_rate,
        sample_count=sample_count,
        channel_data=ch_data,
        artist=trk.performer or disc.album_artist,
        album=disc.album_title,
        album_artist=disc.album_artist,
        composer=trk.composer,
        songwriter=trk.songwriter,
        arranger=trk.arranger,
        isrc=trk.isrc,
        year=disc.year,
        genre=disc.genre,
    )


def _track_from_dst_frames_decoded(frames: List[bytes], area: SacdAreaInfo, trk: SacdTrackInfo, disc: SacdDiscInfo) -> DsdTrack:
    cladst = _find_cladst()
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with tempfile.TemporaryDirectory(prefix="sacd_reauth_") as tmp:
        tmp_dff = os.path.join(tmp, "dst.dff")
        tmp_dsf = os.path.join(tmp, "dec.dsf")
        _write_dff(frames, area.channels, area.sample_rate, tmp_dff, is_dst=True)
        res = subprocess.run(
            [cladst, "-d", "-f", tmp_dff, tmp_dsf],
            capture_output=True,
            text=True,
            creationflags=creation_flags,
        )
        if res.returncode != 0 or not os.path.isfile(tmp_dsf):
            raise RuntimeError(f"DST decode failed for '{trk.title}': {(res.stderr or res.stdout).strip()}")
        loaded = load_dsd_track(tmp_dsf)
    loaded.title = trk.title
    loaded.artist = trk.performer or disc.album_artist
    loaded.album = disc.album_title
    loaded.album_artist = disc.album_artist
    loaded.composer = trk.composer
    loaded.songwriter = trk.songwriter
    loaded.arranger = trk.arranger
    loaded.isrc = trk.isrc
    loaded.year = disc.year
    loaded.genre = disc.genre
    return loaded


def _meta_track_stub(area: SacdAreaInfo, trk: SacdTrackInfo, disc: SacdDiscInfo) -> DsdTrack:
    return DsdTrack(
        title=trk.title,
        channels=area.channels,
        sample_rate=area.sample_rate,
        sample_count=int(round(trk.duration_sec * area.sample_rate)),
        channel_data=[],
        artist=trk.performer or disc.album_artist,
        album=disc.album_title,
        album_artist=disc.album_artist,
        composer=trk.composer,
        songwriter=trk.songwriter,
        arranger=trk.arranger,
        isrc=trk.isrc,
        year=disc.year,
        genre=disc.genre,
    )


def _repack_area(
    disc: SacdDiscInfo,
    area: SacdAreaInfo,
    toc1_lsn: int,
    use_dst: bool,
    step_offset: int,
    total_steps: int,
    progress_cb=None,
    cancel_event=None,
    workers: int = 0,
) -> Dict:
    meta_tracks = [_meta_track_stub(area, t, disc) for t in area.tracks]
    dummy_toc = _build_area_toc(
        area.is_multichannel,
        area.channels,
        toc1_lsn + AREA_TOC_SECTORS,
        meta_tracks,
        [0] * len(meta_tracks),
        [1] * len(meta_tracks),
        [1] * len(meta_tracks),
        disc.album_artist,
        use_dst=use_dst,
    )
    toc_sectors = len(dummy_toc) // SECTOR_SIZE
    audio_start_lsn = toc1_lsn + toc_sectors

    # Stage 1: extract raw frames from ISO sequentially
    extracted = []
    for idx, trk in enumerate(area.tracks):
        if cancel_event is not None and cancel_event.is_set():
            raise BuildCancelledError("Re-authoring cancelled by user.")
        frames, src_is_dst = _extract_raw_frames(disc, trk.start_lsn, trk.length_lsn)
        if not frames:
            raise ValueError(f"No audio frames found for track {trk.index} ({trk.title}).")
        extracted.append((idx, trk, frames, src_is_dst))

    def _transform_track(item):
        idx, trk, frames, src_is_dst = item
        if cancel_event is not None and cancel_event.is_set():
            raise BuildCancelledError("Re-authoring cancelled by user.")
        if src_is_dst and use_dst:
            return ("dst_frames", frames)
        if (not src_is_dst) and use_dst:
            dsd_trk = _track_from_plain_frames(frames, area, trk, disc)
            return ("dst_frames", encode_track_to_dst(dsd_trk))
        if src_is_dst and (not use_dst):
            return ("dsd_track", _track_from_dst_frames_decoded(frames, area, trk, disc))
        return ("dsd_track", _track_from_plain_frames(frames, area, trk, disc))

    eff_workers = 1 if workers == 1 else get_parallel_workers(workers)
    if eff_workers > 1 and len(extracted) > 1:
        if progress_cb:
            verb = "DST-compressing" if use_dst else "Repacking"
            progress_cb(step_offset, total_steps, f"{verb} {len(extracted)} {area.name} track(s) ({eff_workers} workers)...")
        with ThreadPoolExecutor(max_workers=min(len(extracted), eff_workers)) as pool:
            transformed = list(pool.map(_transform_track, extracted))
    else:
        transformed = []
        for item in extracted:
            idx, trk, _f, _d = item
            if progress_cb:
                verb = "Copying DST" if (area.is_dst and use_dst) else ("DST-compressing" if use_dst else "Decompressing DST" if area.is_dst else "Repacking DSD")
                progress_cb(step_offset + idx, total_steps, f"{verb} {area.name} track {idx + 1}/{len(area.tracks)}: {trk.title}")
            transformed.append(_transform_track(item))

    packed_tracks: List[bytes] = []
    track_lsns: List[int] = []
    track_sector_lens: List[int] = []
    track_frames: List[int] = []

    cur_lsn = audio_start_lsn
    cur_frame = 0
    for kind, payload in transformed:
        if cancel_event is not None and cancel_event.is_set():
            raise BuildCancelledError("Re-authoring cancelled by user.")
        if kind == "dst_frames":
            data, fcnt = _pack_dst_frames(payload, area.channels, cur_frame)
        elif area.is_multichannel:
            data, fcnt = _pack_track_multichannel(payload, cur_frame)
        else:
            data, fcnt = _pack_track_stereo_3_in_14(payload, cur_frame)

        slen = len(data) // SECTOR_SIZE
        packed_tracks.append(data)
        track_lsns.append(cur_lsn)
        track_sector_lens.append(slen)
        track_frames.append(fcnt)
        cur_lsn += slen
        cur_frame += fcnt

    toc2_lsn = cur_lsn
    area_toc = _build_area_toc(
        area.is_multichannel,
        area.channels,
        audio_start_lsn,
        meta_tracks,
        track_lsns,
        track_sector_lens,
        track_frames,
        disc.album_artist,
        use_dst=use_dst,
    )
    return {
        "toc1_lsn": toc1_lsn,
        "toc2_lsn": toc2_lsn,
        "toc_sectors": toc_sectors,
        "area_toc": area_toc,
        "packed_tracks": packed_tracks,
        "next_lsn": toc2_lsn + toc_sectors,
    }


def reauthor_sacd_iso(
    src_iso_path: str,
    out_iso_path: str,
    keep_stereo: bool = True,
    keep_mch: bool = True,
    use_dst: bool = True,
    progress_cb=None,
    cancel_event=None,
    workers: int = 0,
) -> Dict:
    """
    Re-author an existing SACD ISO (DST lossless shrink and/or Stereo/Multichannel area strip)
    while preserving all Scarlet Book metadata, ISRC codes, and extended track credits.
    """
    if os.path.abspath(src_iso_path) == os.path.abspath(out_iso_path):
        raise ValueError("Output ISO path must be different from the source ISO path.")

    disc = inspect_sacd_iso(src_iso_path)
    src_stereo = next((a for a in disc.areas if not a.is_multichannel), None)
    src_mch = next((a for a in disc.areas if a.is_multichannel), None)

    sel_stereo = src_stereo if keep_stereo else None
    sel_mch = src_mch if keep_mch else None

    if not sel_stereo and not sel_mch:
        raise ValueError("No matching audio area selected to keep in the output ISO.")

    total_steps = (len(sel_stereo.tracks) if sel_stereo else 0) + (len(sel_mch.tracks) if sel_mch else 0) + 1
    cur_lsn = AREA_TOC_START_LSN
    area1 = None
    area2 = None
    step = 0

    if sel_stereo:
        area1 = _repack_area(disc, sel_stereo, cur_lsn, use_dst, step, total_steps, progress_cb, cancel_event, workers=workers)
        cur_lsn = area1["next_lsn"]
        step += len(sel_stereo.tracks)

    if sel_mch:
        area2 = _repack_area(disc, sel_mch, cur_lsn, use_dst, step, total_steps, progress_cb, cancel_event, workers=workers)
        cur_lsn = area2["next_lsn"]

    if cancel_event is not None and cancel_event.is_set():
        raise BuildCancelledError("Re-authoring cancelled by user.")

    total_sectors = cur_lsn
    if progress_cb:
        progress_cb(total_steps - 1, total_steps, "Writing re-authored SACD ISO...")

    os.makedirs(os.path.dirname(os.path.abspath(out_iso_path)), exist_ok=True)

    pvd = _build_iso9660_pvd(disc.album_title, total_sectors)
    term = _build_iso9660_terminator()
    mtoc = _build_master_toc(
        area1["toc1_lsn"] if area1 else 0,
        area1["toc2_lsn"] if area1 else 0,
        area1["toc_sectors"] if area1 else 0,
        area2["toc1_lsn"] if area2 else 0,
        area2["toc2_lsn"] if area2 else 0,
        area2["toc_sectors"] if area2 else 0,
        disc.catalog or "SACD-0001",
        disc.year or 2026,
        disc.month or 1,
        disc.day or 1,
        genre=disc.genre,
    )
    mtext = _build_master_text(
        disc.album_title,
        disc.album_artist,
        publisher=disc.publisher,
        copyright_str=disc.copyright_str,
    )
    empty_mtext = b"SACDText" + b"\x00" * (SECTOR_SIZE - 8)
    man_sec = b"SACD_Man" + b"\x00" * (SECTOR_SIZE - 8)

    with open(out_iso_path, "wb") as out:
        out.write(b"\x00" * (16 * SECTOR_SIZE))
        out.write(pvd)
        out.write(term)
        out.write(b"\x00" * ((510 - 18) * SECTOR_SIZE))
        for _ in range(3):
            out.write(mtoc)
            out.write(mtext)
            for _ in range(7):
                out.write(empty_mtext)
            out.write(man_sec)
        out.write(b"\x00" * (4 * SECTOR_SIZE))

        for area in (area1, area2):
            if not area:
                continue
            out.write(area["area_toc"])
            for data in area["packed_tracks"]:
                out.write(data)
            out.write(area["area_toc"])

    # Copy adjacent cover art if present
    cov = find_cover_art_near(src_iso_path)
    if cov and os.path.isfile(cov):
        dst_cov = os.path.join(os.path.dirname(os.path.abspath(out_iso_path)), f"Cover{os.path.splitext(cov)[1].lower()}")
        if os.path.abspath(cov) != os.path.abspath(dst_cov):
            try:
                shutil.copy2(cov, dst_cov)
            except OSError:
                pass

    if progress_cb:
        progress_cb(total_steps, total_steps, "Done.")

    src_size = os.path.getsize(src_iso_path)
    out_size = os.path.getsize(out_iso_path)
    saved = src_size - out_size
    pct = (saved / src_size * 100.0) if src_size > 0 else 0.0
    areas_kept = []
    if sel_stereo:
        areas_kept.append(sel_stereo.name)
    if sel_mch:
        areas_kept.append(sel_mch.name)

    return {
        "src_size": src_size,
        "out_size": out_size,
        "saved_bytes": saved,
        "saved_pct": pct,
        "areas_kept": areas_kept,
        "use_dst": use_dst,
    }
