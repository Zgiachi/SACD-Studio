"""
SACD ISO Inspector & Extractor.
Reads 2,048-byte and 2,064-byte/sector SACD ISOs (Stereo TWOCHTOC and Multichannel MULCHTOC),
both uncompressed Plain DSD and DST-compressed streams.
Outputs:
- .dsf (with embedded ID3v2.3 metadata)
- .dff (uncompressed DSDIFF with DIIN metadata)
- .flac / .wav (24-bit PCM via ffmpeg)
"""

import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from cue_utils import write_cue_sheet
from dst_encoder import _find_cladst
from sacd_builder import genre_name_from_index

_BIT_REV = bytes(int(f"{b:08b}"[::-1], 2) for b in range(256))
_DSF_BLOCK = 4096
_DSF_CH_TYPE = {2: 2, 4: 4, 5: 6, 6: 7}
_DFF_CH_IDS = {
    2: [b"SLFT", b"SRGT"],
    4: [b"SLFT", b"SRGT", b"LS  ", b"RS  "],
    5: [b"SLFT", b"SRGT", b"C   ", b"LS  ", b"RS  "],
    6: [b"SLFT", b"SRGT", b"C   ", b"LFE ", b"LS  ", b"RS  "],
}


@dataclass
class SacdTrackInfo:
    index: int  # 1-based
    title: str
    performer: str
    composer: str
    start_lsn: int
    length_lsn: int
    duration_sec: float
    songwriter: str = ""
    arranger: str = ""
    isrc: str = ""
    start_time_str: str = ""


@dataclass
class SacdAreaInfo:
    name: str  # "Stereo 2.0" or "Multichannel 5.1"
    is_multichannel: bool
    channels: int
    sample_rate: int
    is_dst: bool
    frame_format: int
    toc_start_lsn: int
    toc_sectors: int
    audio_start_lsn: int
    audio_end_lsn: int
    tracks: List[SacdTrackInfo] = field(default_factory=list)
    toc2_start_lsn: int = 0
    total_duration_sec: float = 0.0
    total_audio_sectors: int = 0
    avg_bitrate_kbps: float = 0.0


@dataclass
class SacdDiscInfo:
    iso_path: str
    sector_size: int
    data_offset: int
    album_title: str
    album_artist: str
    catalog: str
    year: int
    areas: List[SacdAreaInfo] = field(default_factory=list)
    scarletbook_version: str = "1.20"
    file_size: int = 0
    total_sectors: int = 0
    genre: str = ""
    publisher: str = ""
    copyright_str: str = ""
    month: int = 1
    day: int = 1


def find_wavpack() -> Optional[str]:
    candidates = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidates.append(os.path.join(sys._MEIPASS, "bin", "wavpack.exe"))
        candidates.append(os.path.join(sys._MEIPASS, "wavpack.exe"))
    here = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.join(here, "bin", "wavpack.exe"))
    for c in candidates:
        if os.path.isfile(c):
            return c
    return shutil.which("wavpack")


def _decode_sacd_str(raw: bytes, charset_code: int) -> str:
    if charset_code == 7:
        try:
            return raw.decode("utf-8").strip()
        except UnicodeDecodeError:
            pass
    return raw.decode("latin-1", errors="replace").strip()


def find_ffmpeg() -> Optional[str]:
    candidates = []
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(sys.executable)
        candidates.append(os.path.join(exe_dir, "bin", "ffmpeg.exe"))
        candidates.append(os.path.join(exe_dir, "ffmpeg.exe"))
        if hasattr(sys, "_MEIPASS"):
            candidates.append(os.path.join(sys._MEIPASS, "bin", "ffmpeg.exe"))
            candidates.append(os.path.join(sys._MEIPASS, "ffmpeg.exe"))
    here = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.join(here, "bin", "ffmpeg.exe"))
    candidates.append(r"C:\ffmpeg\bin\ffmpeg.exe")
    for c in candidates:
        if os.path.isfile(c):
            return c
    return shutil.which("ffmpeg")


def find_cover_art_near(path: str) -> Optional[str]:
    """Auto-detect Cover.jpg / folder.jpg / front.jpg / cover.png in the same folder as `path`."""
    if not path:
        return None
    folder = path if os.path.isdir(path) else os.path.dirname(path)
    if not folder or not os.path.isdir(folder):
        return None
    priority = ("cover.jpg", "folder.jpg", "front.jpg", "cover.jpeg", "cover.png", "folder.png", "front.png")
    try:
        entries = {f.lower(): os.path.join(folder, f) for f in os.listdir(folder)}
    except OSError:
        return None
    for name in priority:
        if name in entries and os.path.isfile(entries[name]):
            return entries[name]
    return None


def _safe_filename(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]+', "_", name).strip(". ")
    return cleaned or "track"


def _read_sectors(f, sec_sz: int, data_off: int, lsn: int, count: int = 1) -> bytes:
    if sec_sz == 2048 and data_off == 0:
        f.seek(lsn * 2048)
        return f.read(count * 2048)
    buf = bytearray()
    for i in range(count):
        f.seek((lsn + i) * sec_sz + data_off)
        buf.extend(f.read(2048))
    return bytes(buf)


def inspect_sacd_iso(iso_path: str) -> SacdDiscInfo:
    if not os.path.isfile(iso_path):
        raise FileNotFoundError(f"ISO not found: {iso_path}")

    file_size = os.path.getsize(iso_path)
    with open(iso_path, "rb") as f:
        head = f.read(2 * 1024 * 1024)
        idx = head.find(b"SACDMTOC")
        if idx == 510 * 2048:
            sec_sz, data_off = 2048, 0
        elif idx == 510 * 2064 + 12:
            sec_sz, data_off = 2064, 12
        else:
            raise ValueError("Not a valid SACD ISO (SACDMTOC signature not found at LSN 510).")

        total_sectors = file_size // sec_sz
        mtoc = _read_sectors(f, sec_sz, data_off, 510, 1)
        sb_ver = f"{mtoc[8]}.{mtoc[9]:02d}"
        acat = mtoc[0x18:0x28].decode("latin-1", errors="replace").strip("\x00 ")
        g_idx = mtoc[0x2B] if mtoc[0x28] else 0
        disc_genre = genre_name_from_index(g_idx) if g_idx else ""
        yr, mo, dy = struct.unpack(">HBB", mtoc[0x78:0x7C])
        m_charset = mtoc[0x8A]
        a1_1, a1_2, a2_1, a2_2 = struct.unpack(">IIII", mtoc[0x40:0x50])
        a1_sz, a2_sz = struct.unpack(">HH", mtoc[0x54:0x58])

        mtext = _read_sectors(f, sec_sz, data_off, 511, 1)

        def _mtxt(ptr_off: int) -> str:
            ptr = struct.unpack(">H", mtext[ptr_off : ptr_off + 2])[0]
            if not ptr or ptr >= len(mtext):
                return ""
            end = mtext.find(b"\x00", ptr)
            if end == -1:
                end = len(mtext)
            return _decode_sacd_str(mtext[ptr:end], m_charset)

        album_title = _mtxt(0x10) or os.path.splitext(os.path.basename(iso_path))[0]
        album_artist = _mtxt(0x12) or "Unknown Artist"
        publisher = _mtxt(0x14)
        copyright_str = _mtxt(0x16)

        areas: List[SacdAreaInfo] = []
        for is_mch, start, toc2_lsn, sz in ((False, a1_1, a1_2, a1_sz), (True, a2_1, a2_2, a2_sz)):
            if not start or not sz:
                continue
            toc = _read_sectors(f, sec_sz, data_off, start, sz)
            if toc[:8] not in (b"TWOCHTOC", b"MULCHTOC"):
                continue
            fs = 2822400 if toc[0x14] == 4 else 2822400
            ff = toc[0x15] & 0x0F
            ch = toc[0x20]
            tcnt = toc[0x45]
            tstart, tend = struct.unpack(">II", toc[0x48:0x50])
            a_charset = toc[0x5A]
            ttxt_off = struct.unpack(">H", toc[0x80:0x82])[0]

            # Peek first audio sector to know definitively if dst_encoded == 1
            first_aud = _read_sectors(f, sec_sz, data_off, tstart, 1)
            is_dst = bool(first_aud and (first_aud[0] & 1))

            trl1 = toc[1 * 2048 : 2 * 2048]
            trl2 = toc[2 * 2048 : 3 * 2048]
            igl = toc[3 * 2048 : 5 * 2048] if sz >= 5 else b""
            ttxt = toc[ttxt_off * 2048 :] if (ttxt_off and ttxt_off < sz) else b""

            tracks: List[SacdTrackInfo] = []
            for i in range(tcnt):
                lsn_s = struct.unpack(">I", trl1[0x008 + i * 4 : 0x00C + i * 4])[0]
                lsn_l = struct.unpack(">I", trl1[0x404 + i * 4 : 0x408 + i * 4])[0]
                sm, ss, sf, _ = trl2[0x008 + i * 4 : 0x00C + i * 4]
                dm, ds, df, _ = trl2[0x404 + i * 4 : 0x408 + i * 4]
                dur = dm * 60 + ds + df / 75.0
                start_tc = f"{sm:02d}:{ss:02d}:{sf:02d}"

                isrc = ""
                if igl[:8] == b"SACD_IGL" and 0x008 + (i + 1) * 12 <= len(igl):
                    raw_isrc = igl[0x008 + i * 12 : 0x008 + (i + 1) * 12]
                    cand = raw_isrc.decode("ascii", errors="ignore").strip("\x00 ")
                    if cand and any(c.isalnum() for c in cand):
                        isrc = cand

                title = f"Track {i + 1:02d}"
                performer = album_artist
                composer = ""
                songwriter = ""
                arranger = ""
                if ttxt[:8] == b"SACDTTxt":
                    pos = struct.unpack(">H", ttxt[8 + i * 2 : 10 + i * 2])[0]
                    if pos and pos + 4 < len(ttxt):
                        icnt = ttxt[pos]
                        cur = pos + 4
                        for _ in range(icnt):
                            if cur + 2 >= len(ttxt):
                                break
                            itype = ttxt[cur]
                            end = ttxt.find(b"\x00", cur + 2)
                            if end == -1:
                                break
                            txt = _decode_sacd_str(ttxt[cur + 2 : end], a_charset)
                            if itype == 1 and txt:
                                title = txt
                            elif itype == 2 and txt:
                                performer = txt
                            elif itype == 3 and txt:
                                songwriter = txt
                            elif itype == 4 and txt:
                                composer = txt
                            elif itype == 5 and txt:
                                arranger = txt
                            cur = end + 1
                            while (cur - pos) % 4 != 0:
                                cur += 1

                tracks.append(
                    SacdTrackInfo(
                        index=i + 1,
                        title=title,
                        performer=performer,
                        composer=composer,
                        start_lsn=lsn_s,
                        length_lsn=lsn_l,
                        duration_sec=dur,
                        songwriter=songwriter,
                        arranger=arranger,
                        isrc=isrc,
                        start_time_str=start_tc,
                    )
                )

            total_dur = sum(t.duration_sec for t in tracks)
            total_aud_sec = sum(t.length_lsn for t in tracks) or max(0, tend - tstart + 1)
            avg_kbps = (total_aud_sec * 2048 * 8) / (total_dur * 1000.0) if total_dur > 0 else 0.0

            ch_label = {2: "Stereo 2.0", 4: "Multichannel 4.0", 5: "Multichannel 5.0", 6: "Multichannel 5.1"}.get(
                ch, f"{ch}-Channel"
            )
            areas.append(
                SacdAreaInfo(
                    name=ch_label,
                    is_multichannel=is_mch,
                    channels=ch,
                    sample_rate=fs,
                    is_dst=is_dst,
                    frame_format=ff,
                    toc_start_lsn=start,
                    toc_sectors=sz,
                    audio_start_lsn=tstart,
                    audio_end_lsn=tend,
                    tracks=tracks,
                    toc2_start_lsn=toc2_lsn,
                    total_duration_sec=total_dur,
                    total_audio_sectors=total_aud_sec,
                    avg_bitrate_kbps=avg_kbps,
                )
            )

        return SacdDiscInfo(
            iso_path=iso_path,
            sector_size=sec_sz,
            data_offset=data_off,
            album_title=album_title,
            album_artist=album_artist,
            catalog=acat,
            year=yr,
            areas=areas,
            scarletbook_version=sb_ver,
            file_size=file_size,
            total_sectors=total_sectors,
            genre=disc_genre,
            publisher=publisher,
            copyright_str=copyright_str,
            month=mo or 1,
            day=dy or 1,
        )


def _extract_raw_frames(disc: SacdDiscInfo, start_lsn: int, length_lsn: int) -> Tuple[List[bytes], bool]:
    """Read sectors for one track and reassemble audio frames. Returns (frames, is_dst)."""
    frames: List[bytes] = []
    cur = bytearray()
    started = False
    is_dst = False

    with open(disc.iso_path, "rb") as f:
        for i in range(length_lsn):
            sec = _read_sectors(f, disc.sector_size, disc.data_offset, start_lsn + i, 1)
            if len(sec) < 2048:
                break
            hdr = sec[0]
            p_cnt = (hdr >> 5) & 7
            f_cnt = (hdr >> 2) & 7
            dst = bool(hdr & 1)
            if i == 0:
                is_dst = dst

            pos = 1
            pkts = []
            for _ in range(p_cnt):
                w = struct.unpack(">H", sec[pos : pos + 2])[0]
                pos += 2
                pkts.append(((w >> 15) & 1, (w >> 11) & 7, w & 0x7FF))
            pos += f_cnt * (4 if dst else 3)

            for fstart, dtype, plen in pkts:
                if pos + plen > 2048:
                    break
                chunk = sec[pos : pos + plen]
                pos += plen
                if dtype != 2:  # Only DATA_TYPE_AUDIO
                    continue
                if fstart:
                    if started and cur:
                        frames.append(bytes(cur))
                    cur = bytearray(chunk)
                    started = True
                elif started:
                    cur.extend(chunk)

    if started and cur:
        frames.append(bytes(cur))
    return frames, is_dst


def _build_id3v2(
    title: str,
    artist: str,
    album: str,
    composer: str,
    year: int,
    track_num: int,
    total_tracks: int,
    cover_path: Optional[str] = None,
    songwriter: str = "",
    arranger: str = "",
    isrc: str = "",
) -> bytes:
    def _frm(fid: str, txt: str) -> bytes:
        if not txt:
            return b""
        payload = b"\x03" + txt.encode("utf-8", errors="replace")
        return fid.encode("ascii") + struct.pack(">IH", len(payload), 0) + payload

    body = (
        _frm("TIT2", title)
        + _frm("TPE1", artist)
        + _frm("TALB", album)
        + _frm("TCOM", composer)
        + _frm("TEXT", songwriter)
        + _frm("TPE4", arranger)
        + _frm("TSRC", isrc)
        + (_frm("TYER", str(year)) if year else b"")
        + _frm("TRCK", f"{track_num}/{total_tracks}")
    )

    if cover_path and os.path.isfile(cover_path):
        try:
            with open(cover_path, "rb") as cf:
                img_bytes = cf.read()
            mime = b"image/png" if cover_path.lower().endswith(".png") else b"image/jpeg"
            # APIC: encoding(0=latin1) + mime + NUL + pic_type(3=front cover) + desc(NUL) + image_data
            apic_payload = b"\x00" + mime + b"\x00\x03\x00" + img_bytes
            body += b"APIC" + struct.pack(">IH", len(apic_payload), 0) + apic_payload
        except OSError:
            pass

    sz = len(body)
    syncsafe = bytes([(sz >> 21) & 0x7F, (sz >> 14) & 0x7F, (sz >> 7) & 0x7F, sz & 0x7F])
    return b"ID3\x03\x00\x00" + syncsafe + body


def _build_pcm_af_filter(pcm_gain_db: float = 0.0, pcm_lpf_hz: Optional[int] = None) -> Optional[str]:
    """Build FFmpeg -af filter chain for DSD->PCM ultrasonic low-pass filtering and gain boost."""
    filters: List[str] = []
    if pcm_lpf_hz and pcm_lpf_hz > 0:
        # Cascaded 2-pole Butterworth low-pass (24 dB/oct) applied at 352.8 kHz prior to resampling
        hz = int(pcm_lpf_hz)
        filters.append(f"lowpass=f={hz}:p=2")
        filters.append(f"lowpass=f={hz}:p=2")
    if pcm_gain_db and abs(pcm_gain_db) > 1e-6:
        filters.append(f"volume={pcm_gain_db:g}dB")
    return ",".join(filters) if filters else None


def _append_id3_to_dsf(dsf_path: str, id3_bytes: bytes) -> None:
    if not id3_bytes:
        return
    with open(dsf_path, "r+b") as f:
        hdr = f.read(28)
        if hdr[:4] != b"DSD ":
            return
        _dsd_sz, file_sz, meta_off = struct.unpack("<QQQ", hdr[4:28])
        end_pos = meta_off if meta_off > 0 else file_sz
        f.seek(end_pos)
        f.truncate(end_pos)
        f.write(id3_bytes)
        new_file_sz = end_pos + len(id3_bytes)
        f.seek(0)
        f.write(struct.pack("<4sQQQ", b"DSD ", 28, new_file_sz, end_pos))


def _write_dsf_from_interleaved_frames(frames: List[bytes], channels: int, sample_rate: int, out_path: str, id3_bytes: bytes) -> None:
    raw = b"".join(frames)
    ch_bufs = [raw[c::channels].translate(_BIT_REV) for c in range(channels)]
    min_bytes = min(len(b) for b in ch_bufs)
    sample_count = min_bytes * 8
    padded = ((min_bytes + _DSF_BLOCK - 1) // _DSF_BLOCK) * _DSF_BLOCK
    ch_padded = [b[:min_bytes].ljust(padded, b"\x69") for b in ch_bufs]

    payload = bytearray()
    for off in range(0, padded, _DSF_BLOCK):
        for c in range(channels):
            payload.extend(ch_padded[c][off : off + _DSF_BLOCK])

    data_size = 12 + len(payload)
    meta_off = 28 + 52 + data_size if id3_bytes else 0
    file_sz = 28 + 52 + data_size + len(id3_bytes)
    ch_type = _DSF_CH_TYPE.get(channels, channels)

    dsd_ck = struct.pack("<4sQQQ", b"DSD ", 28, file_sz, meta_off)
    fmt_ck = struct.pack("<4sQIIIIIIQII", b"fmt ", 52, 1, 0, ch_type, channels, sample_rate, 1, sample_count, _DSF_BLOCK, 0)
    data_hdr = struct.pack("<4sQ", b"data", data_size)

    with open(out_path, "wb") as f:
        f.write(dsd_ck + fmt_ck + data_hdr + payload + id3_bytes)


def _write_dff(frames: List[bytes], channels: int, sample_rate: int, out_path: str, is_dst: bool, title: str = "", artist: str = "") -> None:
    def _ck(cid: bytes, payload: bytes) -> bytes:
        pad = b"\x00" if (len(payload) % 2 == 1) else b""
        return cid + struct.pack(">Q", len(payload)) + payload + pad

    fver = _ck(b"FVER", struct.pack(">I", 0x01050000))
    fs_ck = _ck(b"FS  ", struct.pack(">I", sample_rate))
    ch_ids = _DFF_CH_IDS.get(channels, [b"SLFT", b"SRGT"][:channels])
    chnl_ck = _ck(b"CHNL", struct.pack(">H", channels) + b"".join(ch_ids))
    cmpr_payload = (b"DST " + b"\x03DST") if is_dst else (b"DSD " + b"\x0enot compressed")
    cmpr_ck = _ck(b"CMPR", cmpr_payload)
    prop = _ck(b"PROP", b"SND " + fs_ck + chnl_ck + cmpr_ck)

    if is_dst:
        frte = _ck(b"FRTE", struct.pack(">IH", len(frames), 75))
        dstf_all = b"".join(_ck(b"DSTF", fr) for fr in frames)
        audio_ck = _ck(b"DST ", frte + dstf_all)
    else:
        audio_ck = _ck(b"DSD ", b"".join(frames))

    diin_sub = b""
    if artist:
        ab = artist.encode("latin-1", errors="replace")
        diin_sub += _ck(b"DIAR", struct.pack(">I", len(ab)) + ab)
    if title:
        tb = title.encode("latin-1", errors="replace")
        diin_sub += _ck(b"DITI", struct.pack(">I", len(tb)) + tb)
    diin = _ck(b"DIIN", diin_sub) if diin_sub else b""

    body = b"DSD " + fver + prop + audio_ck + diin
    with open(out_path, "wb") as f:
        f.write(b"FRM8" + struct.pack(">Q", len(body)) + body)


def extract_sacd_track(
    disc: SacdDiscInfo,
    area: SacdAreaInfo,
    track: SacdTrackInfo,
    output_dir: str,
    fmt: str = "dsf",
    pcm_rate: int = 88200,
    cover_path: Optional[str] = None,
    pcm_gain_db: float = 0.0,
    pcm_lpf_hz: Optional[int] = None,
) -> str:
    """
    Extract a single track from an SACD ISO.
    fmt: 'dsf', 'dff', 'wv', 'flac', or 'wav'
    pcm_gain_db: optional gain boost in dB (+0, +3, +6) for FLAC/WAV output
    pcm_lpf_hz: optional ultrasonic low-pass cutoff in Hz (24000, 30000, 40000, or None) for FLAC/WAV
    Returns the output file path.
    """
    os.makedirs(output_dir, exist_ok=True)
    fmt = fmt.lower()
    stem = f"{track.index:02d} - {_safe_filename(track.title)}"
    out_path = os.path.join(output_dir, f"{stem}.{fmt}")

    frames, is_dst = _extract_raw_frames(disc, track.start_lsn, track.length_lsn)
    if not frames:
        raise ValueError(f"No audio frames found for track {track.index} ({track.title}).")

    resolved_cover = cover_path if (cover_path and os.path.isfile(cover_path)) else find_cover_art_near(disc.iso_path)
    id3 = _build_id3v2(
        title=track.title,
        artist=track.performer or disc.album_artist,
        album=disc.album_title,
        composer=track.composer,
        year=disc.year,
        track_num=track.index,
        total_tracks=len(area.tracks),
        cover_path=resolved_cover,
        songwriter=track.songwriter,
        arranger=track.arranger,
        isrc=track.isrc,
    )

    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    def _produce_dsf(target_dsf: str) -> None:
        if not is_dst:
            _write_dsf_from_interleaved_frames(frames, area.channels, area.sample_rate, target_dsf, id3)
        else:
            cladst = _find_cladst()
            with tempfile.TemporaryDirectory(prefix="sacd_ext_") as tmp:
                tmp_dst_dff = os.path.join(tmp, "dst.dff")
                _write_dff(frames, area.channels, area.sample_rate, tmp_dst_dff, is_dst=True)
                res = subprocess.run(
                    [cladst, "-d", "-f", tmp_dst_dff, target_dsf],
                    capture_output=True,
                    text=True,
                    creationflags=creation_flags,
                )
                if res.returncode != 0 or not os.path.isfile(target_dsf):
                    raise RuntimeError(f"DST decode failed: {(res.stderr or res.stdout).strip()}")
            _append_id3_to_dsf(target_dsf, id3)

    if fmt == "dsf":
        _produce_dsf(out_path)
    elif fmt == "dff":
        if not is_dst:
            _write_dff(frames, area.channels, area.sample_rate, out_path, is_dst=False, title=track.title, artist=track.performer)
        else:
            cladst = _find_cladst()
            with tempfile.TemporaryDirectory(prefix="sacd_ext_") as tmp:
                tmp_dst_dff = os.path.join(tmp, "dst.dff")
                _write_dff(frames, area.channels, area.sample_rate, tmp_dst_dff, is_dst=True)
                res = subprocess.run(
                    [cladst, "-d", "-f", tmp_dst_dff, out_path],
                    capture_output=True,
                    text=True,
                    creationflags=creation_flags,
                )
                if res.returncode != 0 or not os.path.isfile(out_path):
                    raise RuntimeError(f"DST decode to DFF failed: {(res.stderr or res.stdout).strip()}")
    elif fmt == "wv":
        wavpack = find_wavpack()
        if not wavpack:
            raise FileNotFoundError("wavpack.exe not found (required for WavPack .wv output).")
        with tempfile.TemporaryDirectory(prefix="sacd_wv_out_") as tmp:
            tmp_dsf = os.path.join(tmp, "track.dsf")
            _produce_dsf(tmp_dsf)
            wv_tags = [
                "-w", f"Title={track.title}",
                "-w", f"Artist={track.performer or disc.album_artist}",
                "-w", f"Album={disc.album_title}",
                "-w", f"Track={track.index}/{len(area.tracks)}",
            ]
            if disc.year:
                wv_tags += ["-w", f"Year={disc.year}"]
            if track.composer:
                wv_tags += ["-w", f"Composer={track.composer}"]
            if track.songwriter:
                wv_tags += ["-w", f"Songwriter={track.songwriter}"]
            if track.arranger:
                wv_tags += ["-w", f"Arranger={track.arranger}"]
            if track.isrc:
                wv_tags += ["-w", f"ISRC={track.isrc}"]
            res = subprocess.run(
                [wavpack, "-y", "-q"] + wv_tags + [tmp_dsf, "-o", out_path],
                capture_output=True,
                text=True,
                creationflags=creation_flags,
            )
            if res.returncode != 0 or not os.path.isfile(out_path):
                raise RuntimeError(f"WavPack encoding failed: {(res.stderr or res.stdout).strip()}")
    elif fmt in ("flac", "wav"):
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            raise FileNotFoundError("ffmpeg.exe not found (required for FLAC/WAV output).")
        with tempfile.TemporaryDirectory(prefix="sacd_pcm_") as tmp:
            tmp_dsf = os.path.join(tmp, "track.dsf")
            _produce_dsf(tmp_dsf)
            codec_args = ["-c:a", "flac", "-sample_fmt", "s32"] if fmt == "flac" else ["-c:a", "pcm_s24le"]
            meta_args = [
                "-metadata", f"title={track.title}",
                "-metadata", f"artist={track.performer or disc.album_artist}",
                "-metadata", f"album={disc.album_title}",
                "-metadata", f"track={track.index}/{len(area.tracks)}",
            ]
            if disc.year:
                meta_args += ["-metadata", f"date={disc.year}"]
            if track.composer:
                meta_args += ["-metadata", f"composer={track.composer}"]
            if track.songwriter:
                meta_args += ["-metadata", f"songwriter={track.songwriter}"]
            if track.arranger:
                meta_args += ["-metadata", f"arranger={track.arranger}"]
            if track.isrc:
                meta_args += ["-metadata", f"isrc={track.isrc}"]

            cmd = [ffmpeg, "-y", "-v", "error", "-i", tmp_dsf]
            if fmt == "flac" and resolved_cover:
                cmd += ["-i", resolved_cover, "-map", "0:a", "-map", "1:v", "-c:v", "copy", "-disposition:v", "attached_pic"]
            af_chain = _build_pcm_af_filter(pcm_gain_db=pcm_gain_db, pcm_lpf_hz=pcm_lpf_hz)
            if af_chain:
                cmd += ["-af", af_chain]
            cmd += ["-ar", str(pcm_rate)] + codec_args + meta_args + [out_path]
            res = subprocess.run(cmd, capture_output=True, text=True, creationflags=creation_flags)
            if res.returncode != 0 or not os.path.isfile(out_path):
                raise RuntimeError(f"FFmpeg PCM conversion failed: {(res.stderr or res.stdout).strip()}")
    else:
        raise ValueError(f"Unsupported output format: {fmt}")

    return out_path


class ExtractCancelledError(Exception):
    pass


def extract_sacd_tracks(
    disc: SacdDiscInfo,
    area: SacdAreaInfo,
    tracks: List[SacdTrackInfo],
    output_dir: str,
    fmt: str = "dsf",
    pcm_rate: int = 88200,
    generate_cue: bool = False,
    progress_cb=None,
    cancel_event=None,
    cover_path: Optional[str] = None,
    pcm_gain_db: float = 0.0,
    pcm_lpf_hz: Optional[int] = None,
) -> List[str]:
    """Extract multiple tracks with optional cover art embedding, CUE sheet generation, PCM gain/LPF, and cancellation."""
    os.makedirs(output_dir, exist_ok=True)
    resolved_cover = cover_path if (cover_path and os.path.isfile(cover_path)) else find_cover_art_near(disc.iso_path)
    out_files: List[str] = []
    cue_entries = []
    total = len(tracks)

    for idx, trk in enumerate(tracks):
        if cancel_event is not None and cancel_event.is_set():
            raise ExtractCancelledError("Extraction cancelled by user.")
        if progress_cb:
            progress_cb(idx, total, f"Extracting {idx + 1}/{total}: {trk.title} -> .{fmt}")
        out_p = extract_sacd_track(
            disc,
            area,
            trk,
            output_dir,
            fmt=fmt,
            pcm_rate=pcm_rate,
            cover_path=resolved_cover,
            pcm_gain_db=pcm_gain_db,
            pcm_lpf_hz=pcm_lpf_hz,
        )
        out_files.append(out_p)
        cue_entries.append((
            os.path.basename(out_p),
            trk.index,
            trk.title,
            trk.performer or disc.album_artist,
            trk.isrc,
            trk.songwriter,
        ))

    if resolved_cover:
        ext_img = os.path.splitext(resolved_cover)[1].lower()
        dst_cover = os.path.join(output_dir, f"Cover{ext_img}")
        if os.path.abspath(resolved_cover) != os.path.abspath(dst_cover):
            try:
                shutil.copy2(resolved_cover, dst_cover)
            except OSError:
                pass

    if generate_cue and cue_entries:
        cue_name = f"{_safe_filename(disc.album_title)}.cue"
        write_cue_sheet(
            os.path.join(output_dir, cue_name),
            album_title=disc.album_title,
            album_artist=disc.album_artist,
            year=disc.year,
            track_files=cue_entries,
            genre=disc.genre,
        )

    if progress_cb:
        progress_cb(total, total, f"Extracted {len(out_files)} track(s).")
    return out_files


# =============================================================================
# ISO INTEGRITY VERIFIER & INFO.TXT REPORT GENERATOR
# =============================================================================

@dataclass
class SacdVerifyTrackResult:
    index: int
    title: str
    sectors_checked: int
    frames_checked: int
    avg_bitrate_kbps: float
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


@dataclass
class SacdVerifyAreaResult:
    area_name: str
    is_dst: bool
    toc2_ok: bool
    sectors_checked: int
    frames_checked: int
    tracks: List[SacdVerifyTrackResult] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


@dataclass
class SacdVerifyReport:
    iso_path: str
    passed: bool
    mtoc_copies_ok: bool
    sectors_checked: int
    frames_checked: int
    areas: List[SacdVerifyAreaResult] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


def verify_sacd_iso(
    disc: SacdDiscInfo,
    progress_cb=None,
    cancel_event=None,
) -> SacdVerifyReport:
    """
    Verify sector and frame integrity across all areas and tracks of an SACD ISO.
    Checks Master TOC backups, Area TOC backups, sector bounds, packet framing,
    DST/DSD consistency, and expected frame sizes/counts.
    """
    all_errors: List[str] = []
    all_warnings: List[str] = []
    area_results: List[SacdVerifyAreaResult] = []
    total_sectors_checked = 0
    total_frames_checked = 0
    mtoc_copies_ok = True

    total_tracks = sum(len(a.tracks) for a in disc.areas) or 1
    done_tracks = 0

    with open(disc.iso_path, "rb") as f:
        # 1. Verify Master TOC primary and backup copies at LSN 510, 520, 530
        mtoc0 = _read_sectors(f, disc.sector_size, disc.data_offset, 510, 1)
        for backup_lsn in (520, 530):
            mb = _read_sectors(f, disc.sector_size, disc.data_offset, backup_lsn, 1)
            if mb != mtoc0:
                mtoc_copies_ok = False
                all_warnings.append(f"Master TOC backup at LSN {backup_lsn} differs from primary LSN 510.")

        # 2. Verify each area & track
        for area in disc.areas:
            a_errors: List[str] = []
            a_warnings: List[str] = []
            a_sec_checked = 0
            a_frm_checked = 0
            track_results: List[SacdVerifyTrackResult] = []

            toc1 = _read_sectors(f, disc.sector_size, disc.data_offset, area.toc_start_lsn, area.toc_sectors)
            toc2_ok = True
            if area.toc2_start_lsn:
                toc2 = _read_sectors(f, disc.sector_size, disc.data_offset, area.toc2_start_lsn, area.toc_sectors)
                if toc2 != toc1:
                    toc2_ok = False
                    a_warnings.append(f"{area.name}: Area TOC-2 (LSN {area.toc2_start_lsn}) differs from TOC-1.")

            expected_plain_frame_bytes = 4704 * area.channels

            for trk in area.tracks:
                if cancel_event is not None and cancel_event.is_set():
                    raise ExtractCancelledError("Verification cancelled by user.")
                if progress_cb:
                    progress_cb(done_tracks, total_tracks, f"Verifying {area.name} track {trk.index}/{len(area.tracks)}: {trk.title}")

                t_errors: List[str] = []
                t_warnings: List[str] = []
                t_sec = 0
                t_frames = 0
                cur = bytearray()
                started = False

                if trk.length_lsn <= 0:
                    t_errors.append("Track has zero length_lsn in SACDTRL1.")
                elif trk.start_lsn + trk.length_lsn > disc.total_sectors:
                    t_errors.append(
                        f"Track LSN range ({trk.start_lsn}..{trk.start_lsn + trk.length_lsn - 1}) "
                        f"exceeds ISO total sectors ({disc.total_sectors})."
                    )

                for i in range(trk.length_lsn):
                    if cancel_event is not None and (i & 255) == 0 and cancel_event.is_set():
                        raise ExtractCancelledError("Verification cancelled by user.")
                    sec = _read_sectors(f, disc.sector_size, disc.data_offset, trk.start_lsn + i, 1)
                    if len(sec) < 2048:
                        t_errors.append(f"Truncated sector at LSN {trk.start_lsn + i}.")
                        break
                    t_sec += 1
                    hdr = sec[0]
                    p_cnt = (hdr >> 5) & 7
                    f_cnt = (hdr >> 2) & 7
                    dst = bool(hdr & 1)

                    if dst != area.is_dst and len(t_errors) < 5:
                        t_errors.append(
                            f"LSN {trk.start_lsn + i}: DST flag mismatch (sector dst={int(dst)}, area dst={int(area.is_dst)})."
                        )

                    pos = 1
                    pkts = []
                    for _ in range(p_cnt):
                        w = struct.unpack(">H", sec[pos : pos + 2])[0]
                        pos += 2
                        pkts.append(((w >> 15) & 1, (w >> 11) & 7, w & 0x7FF))
                    pos += f_cnt * (4 if dst else 3)

                    for fstart, dtype, plen in pkts:
                        if pos + plen > 2048:
                            if len(t_errors) < 5:
                                t_errors.append(f"LSN {trk.start_lsn + i}: packet payload overflows 2048B sector.")
                            break
                        chunk = sec[pos : pos + plen]
                        pos += plen
                        if dtype != 2:
                            continue
                        if fstart:
                            if started and cur:
                                t_frames += 1
                                if not area.is_dst and len(cur) != expected_plain_frame_bytes and len(t_errors) < 5:
                                    t_errors.append(
                                        f"Frame #{t_frames} size {len(cur)}B != expected {expected_plain_frame_bytes}B."
                                    )
                            cur = bytearray(chunk)
                            started = True
                        elif started:
                            cur.extend(chunk)

                if started and cur:
                    t_frames += 1
                    if not area.is_dst and len(cur) != expected_plain_frame_bytes and len(t_errors) < 5:
                        t_errors.append(
                            f"Final frame #{t_frames} size {len(cur)}B != expected {expected_plain_frame_bytes}B."
                        )

                if t_frames == 0:
                    t_errors.append("No audio frames reassembled for track.")
                elif trk.duration_sec > 0:
                    expected_frames = int(round(trk.duration_sec * 75.0))
                    if abs(t_frames - expected_frames) > 15:
                        t_warnings.append(
                            f"Frame count {t_frames} differs from TOC duration (~{expected_frames} frames)."
                        )

                trk_kbps = (t_sec * 2048 * 8) / (trk.duration_sec * 1000.0) if trk.duration_sec > 0 else 0.0
                track_results.append(
                    SacdVerifyTrackResult(
                        index=trk.index,
                        title=trk.title,
                        sectors_checked=t_sec,
                        frames_checked=t_frames,
                        avg_bitrate_kbps=trk_kbps,
                        errors=t_errors,
                        warnings=t_warnings,
                    )
                )
                a_sec_checked += t_sec
                a_frm_checked += t_frames
                for e in t_errors:
                    a_errors.append(f"{area.name} Track {trk.index:02d} ({trk.title}): {e}")
                for w in t_warnings:
                    a_warnings.append(f"{area.name} Track {trk.index:02d} ({trk.title}): {w}")
                done_tracks += 1

            total_sectors_checked += a_sec_checked
            total_frames_checked += a_frm_checked
            all_errors.extend(a_errors)
            all_warnings.extend(a_warnings)
            area_results.append(
                SacdVerifyAreaResult(
                    area_name=area.name,
                    is_dst=area.is_dst,
                    toc2_ok=toc2_ok,
                    sectors_checked=a_sec_checked,
                    frames_checked=a_frm_checked,
                    tracks=track_results,
                    errors=a_errors,
                    warnings=a_warnings,
                )
            )

    if progress_cb:
        progress_cb(total_tracks, total_tracks, "Verification complete.")

    return SacdVerifyReport(
        iso_path=disc.iso_path,
        passed=(len(all_errors) == 0),
        mtoc_copies_ok=mtoc_copies_ok,
        sectors_checked=total_sectors_checked,
        frames_checked=total_frames_checked,
        areas=area_results,
        errors=all_errors,
        warnings=all_warnings,
    )


def _fmt_dur_hms(seconds: float) -> str:
    total = int(round(seconds))
    m, s = divmod(total, 60)
    return f"{m:02d}:{s:02d}"


def format_iso_info_report(disc: SacdDiscInfo, verify_report: Optional[SacdVerifyReport] = None) -> str:
    """Generate a detailed archival info.txt report for an SACD ISO."""
    sz_mb = disc.file_size / (1024 * 1024) if disc.file_size else 0.0
    lines = [
        "================================================================================",
        "SACD Studio — SACD ISO Inspection Report",
        "================================================================================",
        f"File:                {os.path.basename(disc.iso_path)}",
        f"Path:                {disc.iso_path}",
        f"File Size:           {disc.file_size:,} bytes ({sz_mb:.2f} MB)",
        f"Scarlet Book Ver:    {disc.scarletbook_version}",
        f"Sector Layout:       {disc.sector_size} bytes/sector (payload offset +{disc.data_offset}B)",
        f"Total Sectors:       {disc.total_sectors:,}",
        "",
        "--- Disc Metadata ---",
        f"Album Title:         {disc.album_title}",
        f"Album Artist:        {disc.album_artist}",
        f"Catalog Number:      {disc.catalog or '—'}",
        f"Release Date:        {disc.year:04d}-{disc.month:02d}-{disc.day:02d}" if disc.year else "Release Date:        —",
        f"Genre:               {disc.genre or '—'}",
        f"Publisher:           {disc.publisher or '—'}",
        f"Copyright:           {disc.copyright_str or '—'}",
        f"Audio Areas:         {len(disc.areas)}",
    ]

    for a_idx, area in enumerate(disc.areas, start=1):
        codec = "DST (Lossless Compressed)" if area.is_dst else "Plain DSD64 (Uncompressed)"
        ff_str = {0: "Flexible / DST (0)", 2: "DSD 3-in-14 (2)"}.get(area.frame_format, str(area.frame_format))
        lines += [
            "",
            f"================================================================================",
            f"Area {a_idx}: {area.name} ({'MULCHTOC' if area.is_multichannel else 'TWOCHTOC'})",
            f"================================================================================",
            f"Channels:            {area.channels} ch @ {area.sample_rate:,} Hz (DSD64)",
            f"Encoding:            {codec}",
            f"Frame Format:        {ff_str}",
            f"Average Bitrate:     {area.avg_bitrate_kbps:,.1f} kbps ({area.avg_bitrate_kbps / 1000.0:.2f} Mbps)",
            f"Total Duration:      {_fmt_dur_hms(area.total_duration_sec)}",
            f"Area TOC-1 LSN:      {area.toc_start_lsn} ({area.toc_sectors} sectors)",
            f"Area TOC-2 LSN:      {area.toc2_start_lsn or '—'}",
            f"Audio LSN Range:     {area.audio_start_lsn:,} .. {area.audio_end_lsn:,} ({area.total_audio_sectors:,} sectors)",
            "",
            "  #  | Start    | Length | Start LSN  | Sectors  | ISRC         | Title / Credits",
            "-----+----------+--------+------------+----------+--------------+------------------------------",
        ]
        for trk in area.tracks:
            end_lsn = trk.start_lsn + trk.length_lsn - 1
            isrc_s = trk.isrc or "—"
            credits = [trk.title]
            if trk.performer and trk.performer != disc.album_artist:
                credits.append(f"Perf: {trk.performer}")
            if trk.composer:
                credits.append(f"Comp: {trk.composer}")
            if trk.songwriter:
                credits.append(f"Songwriter: {trk.songwriter}")
            if trk.arranger:
                credits.append(f"Arr: {trk.arranger}")
            lines.append(
                f"  {trk.index:02d} | {trk.start_time_str or '00:00:00':8s} | {_fmt_dur_hms(trk.duration_sec):6s} "
                f"| {trk.start_lsn:10,d} | {trk.length_lsn:8,d} | {isrc_s:12s} | {'  |  '.join(credits)}"
            )

    if verify_report is not None:
        status_txt = "PASSED (0 errors)" if verify_report.passed else f"FAILED ({len(verify_report.errors)} error(s))"
        lines += [
            "",
            "================================================================================",
            "Integrity Verification Summary",
            "================================================================================",
            f"Result:              {status_txt}",
            f"Master TOC Backups:  {'OK' if verify_report.mtoc_copies_ok else 'WARNING (mismatch)'}",
            f"Sectors Verified:    {verify_report.sectors_checked:,}",
            f"Frames Reassembled:  {verify_report.frames_checked:,}",
        ]
        for ar in verify_report.areas:
            lines.append(
                f"  - {ar.area_name}: {ar.sectors_checked:,} sectors, {ar.frames_checked:,} frames, "
                f"TOC-2={'OK' if ar.toc2_ok else 'MISMATCH'}, errors={len(ar.errors)}, warnings={len(ar.warnings)}"
            )
        if verify_report.errors:
            lines.append("")
            lines.append("Errors:")
            for e in verify_report.errors:
                lines.append(f"  [ERROR] {e}")
        if verify_report.warnings:
            lines.append("")
            lines.append("Warnings:")
            for w in verify_report.warnings:
                lines.append(f"  [WARN]  {w}")

    lines.append("")
    return "\n".join(lines)
