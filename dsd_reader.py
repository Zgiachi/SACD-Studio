"""
DSF, DFF (DSDIFF), WavPack DSD (.wv), and PCM (.flac / .wav) readers for SACD ISO authoring.
Supports stereo (2ch) and multichannel (4ch / 5ch / 6ch) streams plus ID3v2, DIIN, APEv2, and FFprobe metadata.
PCM inputs (.flac / .wav) are resampled to 2.8224 MHz and sigma-delta modulated to 1-bit DSD64.
"""

import ctypes
import json
import os
import re
import struct
import subprocess
import tempfile
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np

from cue_utils import parse_cue_sheet
from tools_manager import find_sdm_library, find_tool_binary

_SUPPORTED_DSD_RATES = (2822400, 5644800, 11289600, 22579200)  # DSD64, DSD128, DSD256, DSD512

SDM_ORDER_MAP = {
    "5th": 0,
    "5th-order": 0,
    "5th-order crfb": 0,
    "standard": 0,
    "gentle": 1,
    "5th_gentle": 1,
    "5th-gentle": 1,
    "5th-order gentle": 1,
    "5th-order gentle rolloff": 1,
    "7th": 2,
    "7th-order": 2,
    "7th-order crfb": 2,
    "7th-order mastering": 2,
}

SDM_DITHER_MAP = {
    "tpdf": 0,
    "rpdf": 1,
    "shaped": 2,
    "shaped tpdf": 2,
    "none": 3,
    "off": 3,
}

DSD_PRESETS = {
    "fast": {"half_taps": 8, "window": "blackman", "beta": 0.0, "soxr_prec": 20, "aresample_taps": 32},
    "balanced": {"half_taps": 16, "window": "kaiser", "beta": 9.0, "soxr_prec": 28, "aresample_taps": 64},
    "archival": {"half_taps": 32, "window": "kaiser", "beta": 12.0, "soxr_prec": 33, "aresample_taps": 128},
}


class _Sdm5State(ctypes.Structure):
    _fields_ = [
        ("s1", ctypes.c_double),
        ("s2", ctypes.c_double),
        ("s3", ctypes.c_double),
        ("s4", ctypes.c_double),
        ("s5", ctypes.c_double),
        ("rng", ctypes.c_uint32),
    ]


class _SdmStateEx(ctypes.Structure):
    _fields_ = [
        ("s", ctypes.c_double * 8),
        ("prev_dither", ctypes.c_double),
        ("rng", ctypes.c_uint32),
    ]


_SDM5_DLL = None
_SDM_HAS_EX = False
_FFMPEG_SOXR_CACHE: Optional[bool] = None


def _load_sdm5_dll():
    global _SDM5_DLL, _SDM_HAS_EX
    if _SDM5_DLL is not None:
        return _SDM5_DLL
    candidates: List[str] = []
    env_lib = os.environ.get("SACD_SDM_LIB", "").strip()
    if env_lib and os.path.isfile(env_lib):
        candidates.append(env_lib)
    found = find_sdm_library()
    if found:
        candidates.append(found)

    for c in candidates:
        if os.path.isfile(c):
            dll = ctypes.CDLL(c)
            dll.sdm5_init.argtypes = [ctypes.POINTER(_Sdm5State), ctypes.c_uint32]
            dll.sdm5_modulate.argtypes = [
                ctypes.POINTER(_Sdm5State),
                ctypes.POINTER(ctypes.c_double),
                ctypes.POINTER(ctypes.c_uint8),
                ctypes.c_size_t,
            ]
            if hasattr(dll, "sdm_init") and hasattr(dll, "sdm_modulate_ex"):
                dll.sdm_init.argtypes = [ctypes.POINTER(_SdmStateEx), ctypes.c_uint32]
                dll.sdm_modulate_ex.argtypes = [
                    ctypes.POINTER(_SdmStateEx),
                    ctypes.POINTER(ctypes.c_double),
                    ctypes.POINTER(ctypes.c_uint8),
                    ctypes.c_size_t,
                    ctypes.c_int,
                    ctypes.c_int,
                ]
                _SDM_HAS_EX = True
            _SDM5_DLL = dll
            return dll
    return None


def _ffmpeg_has_soxr(ffmpeg_path: str) -> bool:
    global _FFMPEG_SOXR_CACHE
    if _FFMPEG_SOXR_CACHE is not None:
        return _FFMPEG_SOXR_CACHE
    try:
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run([ffmpeg_path, "-buildconf"], capture_output=True, text=True, creationflags=creation_flags)
        _FFMPEG_SOXR_CACHE = "--enable-libsoxr" in (res.stdout or "")
    except Exception:
        _FFMPEG_SOXR_CACHE = False
    return _FFMPEG_SOXR_CACHE


def _polyphase_upsample_8x(sig: np.ndarray, half_taps: int = 8, window: str = "blackman", beta: float = 9.0) -> np.ndarray:
    """Pure-NumPy 8x windowed-sinc polyphase FIR low-pass upsampler (Blackman or Kaiser window)."""
    up = 8
    n_taps = 2 * half_taps * up + 1
    k = np.arange(n_taps, dtype=np.float64) - half_taps * up
    win = np.kaiser(n_taps, beta) if window == "kaiser" else np.blackman(n_taps)
    h = np.sinc(k / up) * win
    # Normalize each polyphase branch for exact unity DC gain
    padded = np.pad(sig.astype(np.float64), (half_taps, half_taps), mode="edge")
    out = np.empty((len(sig), up), dtype=np.float64)
    for phase in range(up):
        taps = h[phase::up]
        taps = taps / np.sum(taps)
        out[:, phase] = np.convolve(padded, taps, mode="valid")[: len(sig)]
    return out.ravel()


@dataclass
class DsdTrack:
    title: str
    channels: int
    sample_rate: int
    sample_count: int  # per channel
    channel_data: List[bytes]  # normalized to MSB-first planar [ch0_bytes, ..., chN_bytes] (empty if probed only)
    artist: str = ""
    album: str = ""
    album_artist: str = ""
    composer: str = ""
    songwriter: str = ""
    arranger: str = ""
    isrc: str = ""
    year: Optional[int] = None
    genre: str = ""
    source_path: str = ""
    start_sec: float = 0.0
    end_sec: Optional[float] = None
    pregap_sec: float = 0.0

    @property
    def duration_seconds(self) -> float:
        return self.sample_count / self.sample_rate


def _syncsafe_to_int(b: bytes) -> int:
    return ((b[0] & 0x7F) << 21) | ((b[1] & 0x7F) << 14) | ((b[2] & 0x7F) << 7) | (b[3] & 0x7F)


def _decode_id3_text(raw: bytes) -> str:
    if not raw:
        return ""
    enc = raw[0]
    data = raw[1:]
    try:
        if enc == 0:
            text = data.decode("latin-1", errors="replace")
        elif enc == 1:
            text = data.decode("utf-16", errors="replace")
        elif enc == 2:
            text = data.decode("utf-16-be", errors="replace")
        elif enc == 3:
            text = data.decode("utf-8", errors="replace")
        else:
            text = raw.decode("latin-1", errors="replace")
    except Exception:
        text = data.decode("latin-1", errors="replace")
    return text.rstrip("\x00").strip()


def _parse_id3v2(data: bytes) -> Dict[str, str]:
    tags: Dict[str, str] = {}
    if len(data) < 10 or data[:3] != b"ID3":
        return tags
    ver_major = data[3]
    flags = data[5]
    tag_size = _syncsafe_to_int(data[6:10])
    pos = 10
    end = min(len(data), 10 + tag_size)

    if flags & 0x40 and pos + 4 <= end:
        ext_size = _syncsafe_to_int(data[pos : pos + 4]) if ver_major == 4 else struct.unpack(">I", data[pos : pos + 4])[0]
        pos += ext_size if ver_major == 4 else (ext_size + 4)

    frame_map = {
        "TIT2": "title",
        "TPE1": "artist",
        "TPE2": "album_artist",
        "TALB": "album",
        "TCOM": "composer",
        "TEXT": "songwriter",
        "TPE4": "arranger",
        "TSRC": "isrc",
        "TDRC": "year",
        "TYER": "year",
        "TCON": "genre",
    }

    while pos + 10 <= end:
        fid_raw = data[pos : pos + 4]
        if fid_raw == b"\x00\x00\x00\x00":
            break
        try:
            fid = fid_raw.decode("ascii")
        except UnicodeDecodeError:
            break
        if ver_major == 4:
            fsize = _syncsafe_to_int(data[pos + 4 : pos + 8])
        else:
            fsize = struct.unpack(">I", data[pos + 4 : pos + 8])[0]
        pos += 10
        if fsize <= 0 or pos + fsize > end:
            break
        payload = data[pos : pos + fsize]
        pos += fsize

        if fid in frame_map:
            key = frame_map[fid]
            val = _decode_id3_text(payload)
            if val and (key not in tags or fid == "TDRC"):
                tags[key] = val

    return tags


def _parse_apev2_from_file(path: str) -> Dict[str, str]:
    """Read APEv2 footer tags commonly embedded in .wv (WavPack) files."""
    tags: Dict[str, str] = {}
    size = os.path.getsize(path)
    if size < 32:
        return tags
    with open(path, "rb") as f:
        # Check for APEv2 footer at EOF or before 128-byte ID3v1 tag
        footer_pos = None
        for offset in (32, 160):
            if size >= offset:
                f.seek(size - offset)
                if f.read(8) == b"APETAGEX":
                    footer_pos = size - offset
                    break
        if footer_pos is None:
            return tags

        f.seek(footer_pos)
        footer = f.read(32)
        _magic, _ver, tag_size, item_count, _flags = struct.unpack("<8sIIII", footer[:24])
        items_start = footer_pos + 32 - tag_size
        if items_start < 0 or tag_size < 32:
            return tags

        f.seek(items_start)
        raw = f.read(tag_size - 32)

    key_map = {
        "title": "title",
        "artist": "artist",
        "album artist": "album_artist",
        "albumartist": "album_artist",
        "album": "album",
        "composer": "composer",
        "songwriter": "songwriter",
        "lyricist": "songwriter",
        "arranger": "arranger",
        "isrc": "isrc",
        "year": "year",
        "date": "year",
        "genre": "genre",
    }

    pos = 0
    for _ in range(item_count):
        if pos + 8 > len(raw):
            break
        val_len, item_flags = struct.unpack("<II", raw[pos : pos + 8])
        pos += 8
        nul = raw.find(b"\x00", pos)
        if nul == -1:
            break
        key = raw[pos:nul].decode("ascii", errors="replace").strip().lower()
        pos = nul + 1
        val_bytes = raw[pos : pos + val_len]
        pos += val_len
        # Skip binary items (flags bits 1..2 == 1)
        if ((item_flags >> 1) & 3) == 0 and key in key_map:
            val = val_bytes.decode("utf-8", errors="replace").replace("\x00", "; ").strip()
            if val:
                tags[key_map[key]] = val
    return tags


def _parse_year(val: str) -> Optional[int]:
    m = re.search(r"\b(19\d{2}|20\d{2})\b", val or "")
    return int(m.group(1)) if m else None


def _normalize_isrc(val: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]", "", (val or "").strip()).upper()
    return cleaned[:12]


def _read_dsf(path: str, fallback_name: Optional[str] = None) -> DsdTrack:
    with open(path, "rb") as f:
        header = f.read(28)
        if header[:4] != b"DSD ":
            raise ValueError(f"Not a valid DSF file: {path}")
        _dsd_chunk_size, _file_size, metadata_offset = struct.unpack("<QQQ", header[4:28])

        fmt_id = f.read(4)
        if fmt_id != b"fmt ":
            raise ValueError(f"Missing 'fmt ' chunk in DSF: {path}")
        fmt_size = struct.unpack("<Q", f.read(8))[0]
        fmt_data = f.read(fmt_size - 12)
        (
            _fmt_ver,
            _fmt_id,
            _ch_type,
            channels,
            sample_rate,
            bits_per_sample,
            sample_count,
            block_size_per_ch,
            _reserved,
        ) = struct.unpack("<IIIIIIQII", fmt_data[:40])

        if sample_rate not in _SUPPORTED_DSD_RATES:
            raise ValueError(f"Unsupported DSD sample rate {sample_rate} Hz (expected DSD64/128/256/512)")
        if bits_per_sample != 1:
            raise ValueError(f"Expected 1-bit DSD, got {bits_per_sample}-bit")

        data_id = f.read(4)
        if data_id != b"data":
            raise ValueError(f"Missing 'data' chunk in DSF: {path}")
        data_size = struct.unpack("<Q", f.read(8))[0] - 12
        raw = f.read(data_size)

        tags: Dict[str, str] = {}
        if metadata_offset > 0:
            f.seek(metadata_offset)
            id3_raw = f.read()
            tags = _parse_id3v2(id3_raw)

    bit_rev = bytes(int(f"{b:08b}"[::-1], 2) for b in range(256))
    ch_bufs = [bytearray() for _ in range(channels)]
    stride = block_size_per_ch * channels
    for off in range(0, len(raw), stride):
        for ch in range(channels):
            start = off + ch * block_size_per_ch
            block = raw[start : start + block_size_per_ch]
            ch_bufs[ch].extend(block.translate(bit_rev))

    total_bytes_per_ch = (sample_count + 7) // 8
    channel_data = [bytes(buf[:total_bytes_per_ch]) for buf in ch_bufs]
    fallback_title = fallback_name or os.path.splitext(os.path.basename(path))[0]
    return DsdTrack(
        title=tags.get("title") or fallback_title,
        channels=channels,
        sample_rate=sample_rate,
        sample_count=sample_count,
        channel_data=channel_data,
        artist=tags.get("artist", ""),
        album=tags.get("album", ""),
        album_artist=tags.get("album_artist", ""),
        composer=tags.get("composer", ""),
        songwriter=tags.get("songwriter", ""),
        arranger=tags.get("arranger", ""),
        isrc=_normalize_isrc(tags.get("isrc", "")),
        year=_parse_year(tags.get("year", "")),
        genre=tags.get("genre", ""),
    )


def _read_dff(path: str, fallback_name: Optional[str] = None) -> DsdTrack:
    with open(path, "rb") as f:
        form_id = f.read(4)
        if form_id != b"FRM8":
            raise ValueError(f"Not a valid DFF (DSDIFF) file: {path}")
        _form_size = struct.unpack(">Q", f.read(8))[0]
        form_type = f.read(4)
        if form_type != b"DSD ":
            raise ValueError(f"Not a DSDIFF file: {path}")

        channels = 2
        sample_rate = 2822400
        raw_dsd = b""
        tags: Dict[str, str] = {}

        while True:
            hdr = f.read(12)
            if len(hdr) < 12:
                break
            ck_id = hdr[:4]
            ck_size = struct.unpack(">Q", hdr[4:12])[0]
            if ck_id == b"PROP":
                prop_end = f.tell() + ck_size
                _prop_type = f.read(4)
                while f.tell() < prop_end:
                    sub_hdr = f.read(12)
                    if len(sub_hdr) < 12:
                        break
                    sub_id = sub_hdr[:4]
                    sub_size = struct.unpack(">Q", sub_hdr[4:12])[0]
                    sub_data = f.read(sub_size)
                    if sub_size % 2 == 1:
                        f.read(1)
                    if sub_id == b"FS  ":
                        sample_rate = struct.unpack(">I", sub_data[:4])[0]
                    elif sub_id == b"CHNL":
                        channels = struct.unpack(">H", sub_data[:2])[0]
                    elif sub_id == b"CMPR":
                        if sub_data[:4] != b"DSD ":
                            raise ValueError("Compressed DST DFF is not supported; use uncompressed DSD.")
            elif ck_id == b"DSD ":
                raw_dsd = f.read(ck_size)
                if ck_size % 2 == 1:
                    f.read(1)
            elif ck_id == b"DIIN":
                diin_end = f.tell() + ck_size
                while f.tell() < diin_end:
                    sub_hdr = f.read(12)
                    if len(sub_hdr) < 12:
                        break
                    sub_id = sub_hdr[:4]
                    sub_size = struct.unpack(">Q", sub_hdr[4:12])[0]
                    sub_data = f.read(sub_size)
                    if sub_size % 2 == 1:
                        f.read(1)
                    if sub_id == b"DIAR" and len(sub_data) >= 4:
                        slen = struct.unpack(">I", sub_data[:4])[0]
                        tags.setdefault("artist", sub_data[4 : 4 + slen].decode("latin-1", errors="replace").strip("\x00 "))
                    elif sub_id == b"DITI" and len(sub_data) >= 4:
                        slen = struct.unpack(">I", sub_data[:4])[0]
                        tags.setdefault("title", sub_data[4 : 4 + slen].decode("latin-1", errors="replace").strip("\x00 "))
            elif ck_id == b"ID3 ":
                id3_data = f.read(ck_size)
                if ck_size % 2 == 1:
                    f.read(1)
                tags.update(_parse_id3v2(id3_data))
            else:
                f.seek(ck_size + (ck_size % 2), os.SEEK_CUR)

    if sample_rate not in _SUPPORTED_DSD_RATES:
        raise ValueError(f"Unsupported DSD sample rate {sample_rate} Hz (expected DSD64/128/256/512)")

    ch_bufs = [bytearray(raw_dsd[ch::channels]) for ch in range(channels)]
    sample_count = len(ch_bufs[0]) * 8
    fallback_title = fallback_name or os.path.splitext(os.path.basename(path))[0]
    return DsdTrack(
        title=tags.get("title") or fallback_title,
        channels=channels,
        sample_rate=sample_rate,
        sample_count=sample_count,
        channel_data=[bytes(b) for b in ch_bufs],
        artist=tags.get("artist", ""),
        album=tags.get("album", ""),
        album_artist=tags.get("album_artist", ""),
        composer=tags.get("composer", ""),
        songwriter=tags.get("songwriter", ""),
        arranger=tags.get("arranger", ""),
        isrc=_normalize_isrc(tags.get("isrc", "")),
        year=_parse_year(tags.get("year", "")),
        genre=tags.get("genre", ""),
    )


def _find_wvunpack() -> str:
    found = find_tool_binary("wvunpack")
    if found:
        return found
    raise FileNotFoundError(
        "wvunpack not found. Place wvunpack.exe in the 'bin' folder or add WavPack to PATH."
    )


def _read_wv(path: str) -> DsdTrack:
    """Unpack a WavPack DSD (.wv) file to a temporary DSF/DFF via wvunpack and read it."""
    wvunpack = _find_wvunpack()
    ape_tags = _parse_apev2_from_file(path)
    orig_stem = os.path.splitext(os.path.basename(path))[0]

    with tempfile.TemporaryDirectory(prefix="sacd_wv_") as tmpdir:
        out_dsf = os.path.join(tmpdir, "unpacked.dsf")
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(
            [wvunpack, "--dsf", "-y", "-q", path, "-o", out_dsf],
            capture_output=True,
            text=True,
            creationflags=creation_flags,
        )
        if res.returncode != 0 or not os.path.isfile(out_dsf):
            err = (res.stderr or res.stdout or "").strip()
            raise ValueError(
                f"Failed to unpack WavPack DSD '{os.path.basename(path)}' "
                f"(is it a DSD WavPack file, not PCM?): {err}"
            )
        trk = _read_dsf(out_dsf, fallback_name=orig_stem)

    # Merge APEv2 tags from the .wv container (preferring non-empty APEv2 if DSF had no ID3)
    if ape_tags.get("title") and trk.title == orig_stem:
        trk.title = ape_tags["title"]
    if not trk.artist and ape_tags.get("artist"):
        trk.artist = ape_tags["artist"]
    if not trk.album and ape_tags.get("album"):
        trk.album = ape_tags["album"]
    if not trk.album_artist and ape_tags.get("album_artist"):
        trk.album_artist = ape_tags["album_artist"]
    if not trk.composer and ape_tags.get("composer"):
        trk.composer = ape_tags["composer"]
    if not trk.songwriter and ape_tags.get("songwriter"):
        trk.songwriter = ape_tags["songwriter"]
    if not trk.arranger and ape_tags.get("arranger"):
        trk.arranger = ape_tags["arranger"]
    if not trk.isrc and ape_tags.get("isrc"):
        trk.isrc = _normalize_isrc(ape_tags["isrc"])
    if not trk.year and ape_tags.get("year"):
        trk.year = _parse_year(ape_tags["year"])
    if not trk.genre and ape_tags.get("genre"):
        trk.genre = ape_tags["genre"]
    return trk


def _probe_dsf(path: str) -> DsdTrack:
    """Fast header + ID3v2 probe for .dsf without reading audio bytes."""
    with open(path, "rb") as f:
        header = f.read(28)
        if header[:4] != b"DSD ":
            raise ValueError(f"Not a valid DSF file: {path}")
        _dsd_chunk_size, _file_size, metadata_offset = struct.unpack("<QQQ", header[4:28])
        if f.read(4) != b"fmt ":
            raise ValueError(f"Missing 'fmt ' chunk in DSF: {path}")
        fmt_size = struct.unpack("<Q", f.read(8))[0]
        fmt_data = f.read(fmt_size - 12)
        (_fv, _fi, _ct, channels, sample_rate, bits_per_sample, sample_count, _bs, _res) = struct.unpack("<IIIIIIQII", fmt_data[:40])
        if sample_rate not in _SUPPORTED_DSD_RATES:
            raise ValueError(f"Unsupported DSD sample rate {sample_rate} Hz (expected DSD64/128/256/512)")
        if bits_per_sample != 1:
            raise ValueError(f"Expected 1-bit DSD, got {bits_per_sample}-bit")
        tags: Dict[str, str] = {}
        if metadata_offset > 0:
            f.seek(metadata_offset)
            tags = _parse_id3v2(f.read())

    fallback_title = os.path.splitext(os.path.basename(path))[0]
    return DsdTrack(
        title=tags.get("title") or fallback_title,
        channels=channels,
        sample_rate=sample_rate,
        sample_count=sample_count,
        channel_data=[],
        artist=tags.get("artist", ""),
        album=tags.get("album", ""),
        album_artist=tags.get("album_artist", ""),
        composer=tags.get("composer", ""),
        songwriter=tags.get("songwriter", ""),
        arranger=tags.get("arranger", ""),
        isrc=_normalize_isrc(tags.get("isrc", "")),
        year=_parse_year(tags.get("year", "")),
        genre=tags.get("genre", ""),
        source_path=path,
    )


def _probe_dff(path: str) -> DsdTrack:
    """Fast header + DIIN/ID3 probe for .dff without reading audio bytes."""
    with open(path, "rb") as f:
        if f.read(4) != b"FRM8":
            raise ValueError(f"Not a valid DFF (DSDIFF) file: {path}")
        _form_size = struct.unpack(">Q", f.read(8))[0]
        if f.read(4) != b"DSD ":
            raise ValueError(f"Not a DSDIFF file: {path}")
        channels = 2
        sample_rate = 2822400
        dsd_bytes = 0
        tags: Dict[str, str] = {}

        while True:
            hdr = f.read(12)
            if len(hdr) < 12:
                break
            ck_id = hdr[:4]
            ck_size = struct.unpack(">Q", hdr[4:12])[0]
            if ck_id == b"PROP":
                prop_end = f.tell() + ck_size
                _prop_type = f.read(4)
                while f.tell() < prop_end:
                    sub_hdr = f.read(12)
                    if len(sub_hdr) < 12:
                        break
                    sub_id = sub_hdr[:4]
                    sub_size = struct.unpack(">Q", sub_hdr[4:12])[0]
                    sub_data = f.read(sub_size)
                    if sub_size % 2 == 1:
                        f.read(1)
                    if sub_id == b"FS  ":
                        sample_rate = struct.unpack(">I", sub_data[:4])[0]
                    elif sub_id == b"CHNL":
                        channels = struct.unpack(">H", sub_data[:2])[0]
                    elif sub_id == b"CMPR" and sub_data[:4] != b"DSD ":
                        raise ValueError("Compressed DST DFF is not supported; use uncompressed DSD.")
            elif ck_id == b"DSD ":
                dsd_bytes = ck_size
                f.seek(ck_size + (ck_size % 2), os.SEEK_CUR)
            elif ck_id == b"DIIN":
                diin_end = f.tell() + ck_size
                while f.tell() < diin_end:
                    sub_hdr = f.read(12)
                    if len(sub_hdr) < 12:
                        break
                    sub_id = sub_hdr[:4]
                    sub_size = struct.unpack(">Q", sub_hdr[4:12])[0]
                    sub_data = f.read(sub_size)
                    if sub_size % 2 == 1:
                        f.read(1)
                    if sub_id == b"DIAR" and len(sub_data) >= 4:
                        slen = struct.unpack(">I", sub_data[:4])[0]
                        tags.setdefault("artist", sub_data[4 : 4 + slen].decode("latin-1", errors="replace").strip("\x00 "))
                    elif sub_id == b"DITI" and len(sub_data) >= 4:
                        slen = struct.unpack(">I", sub_data[:4])[0]
                        tags.setdefault("title", sub_data[4 : 4 + slen].decode("latin-1", errors="replace").strip("\x00 "))
            elif ck_id == b"ID3 ":
                tags.update(_parse_id3v2(f.read(ck_size)))
                if ck_size % 2 == 1:
                    f.read(1)
            else:
                f.seek(ck_size + (ck_size % 2), os.SEEK_CUR)

    if sample_rate not in _SUPPORTED_DSD_RATES:
        raise ValueError(f"Unsupported DSD sample rate {sample_rate} Hz (expected DSD64/128/256/512)")
    sample_count = (dsd_bytes // max(1, channels)) * 8
    fallback_title = os.path.splitext(os.path.basename(path))[0]
    return DsdTrack(
        title=tags.get("title") or fallback_title,
        channels=channels,
        sample_rate=sample_rate,
        sample_count=sample_count,
        channel_data=[],
        artist=tags.get("artist", ""),
        album=tags.get("album", ""),
        album_artist=tags.get("album_artist", ""),
        composer=tags.get("composer", ""),
        songwriter=tags.get("songwriter", ""),
        arranger=tags.get("arranger", ""),
        isrc=_normalize_isrc(tags.get("isrc", "")),
        year=_parse_year(tags.get("year", "")),
        genre=tags.get("genre", ""),
        source_path=path,
    )


def _probe_wv(path: str) -> DsdTrack:
    """Fast header + APEv2 probe for WavPack DSD (.wv) via `wvunpack -s` (no audio decoding)."""
    wvunpack = _find_wvunpack()
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    res = subprocess.run(
        [wvunpack, "-s", path],
        capture_output=True,
        text=True,
        creationflags=creation_flags,
    )
    info = (res.stdout or "") + "\n" + (res.stderr or "")
    if res.returncode != 0:
        raise ValueError(f"Failed to read WavPack header for '{os.path.basename(path)}': {info.strip()}")

    m_src = re.search(r"source:\s+1-bit\s+DSD\s+at\s+(\d+)\s+Hz", info, re.IGNORECASE)
    if not m_src:
        raise ValueError(f"'{os.path.basename(path)}' is not a 1-bit DSD WavPack file (PCM .wv is not supported).")
    sample_rate = int(m_src.group(1))
    if sample_rate not in _SUPPORTED_DSD_RATES:
        raise ValueError(f"Unsupported DSD sample rate {sample_rate} Hz (expected DSD64/128/256/512)")

    m_ch = re.search(r"channels:\s+(\d+)", info, re.IGNORECASE)
    channels = int(m_ch.group(1)) if m_ch else 2

    duration_sec = 0.0
    m_dur = re.search(r"duration:\s+(\d+):(\d+):(\d+(?:\.\d+)?)", info, re.IGNORECASE)
    if m_dur:
        duration_sec = int(m_dur.group(1)) * 3600 + int(m_dur.group(2)) * 60 + float(m_dur.group(3))
    sample_count = int(round(duration_sec * sample_rate))

    tags = _parse_apev2_from_file(path)
    fallback_title = os.path.splitext(os.path.basename(path))[0]
    return DsdTrack(
        title=tags.get("title") or fallback_title,
        channels=channels,
        sample_rate=sample_rate,
        sample_count=sample_count,
        channel_data=[],
        artist=tags.get("artist", ""),
        album=tags.get("album", ""),
        album_artist=tags.get("album_artist", ""),
        composer=tags.get("composer", ""),
        songwriter=tags.get("songwriter", ""),
        arranger=tags.get("arranger", ""),
        isrc=_normalize_isrc(tags.get("isrc", "")),
        year=_parse_year(tags.get("year", "")),
        genre=tags.get("genre", ""),
        source_path=path,
    )


def _find_ffmpeg_tool(name: str) -> str:
    found = find_tool_binary(name)
    if found:
        return found
    raise FileNotFoundError(f"{name} not found. Install FFmpeg or use Tools & Settings -> Download FFmpeg.")


def _probe_pcm(path: str) -> DsdTrack:
    """Fast header + metadata probe for .flac / .wav using ffprobe."""
    ffprobe = _find_ffmpeg_tool("ffprobe")
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    res = subprocess.run(
        [ffprobe, "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", path],
        capture_output=True,
        text=True,
        creationflags=creation_flags,
    )
    if res.returncode != 0 or not res.stdout.strip():
        raise ValueError(f"Failed to probe PCM file '{os.path.basename(path)}'.")

    meta = json.loads(res.stdout)
    streams = [s for s in meta.get("streams", []) if s.get("codec_type") == "audio"]
    if not streams:
        raise ValueError(f"No audio stream found in '{os.path.basename(path)}'.")
    st = streams[0]
    channels = int(st.get("channels", 2))
    if channels == 1:
        channels = 2  # Mono PCM is automatically duplicated to 2.0 stereo
    if channels not in (2, 4, 5, 6):
        raise ValueError(f"Unsupported channel count {channels}ch in '{os.path.basename(path)}' (supported: 1, 2, 4, 5, 6).")

    dur = float(meta.get("format", {}).get("duration") or st.get("duration") or 0.0)
    sample_count = int(round(dur * 2822400))

    raw_tags: Dict[str, str] = {}
    for src in (meta.get("format", {}).get("tags", {}), st.get("tags", {})):
        for k, v in (src or {}).items():
            raw_tags[k.lower()] = str(v).strip()

    fallback_title = os.path.splitext(os.path.basename(path))[0]
    return DsdTrack(
        title=raw_tags.get("title") or fallback_title,
        channels=channels,
        sample_rate=2822400,
        sample_count=sample_count,
        channel_data=[],
        artist=raw_tags.get("artist", ""),
        album=raw_tags.get("album", ""),
        album_artist=raw_tags.get("album_artist") or raw_tags.get("albumartist", ""),
        composer=raw_tags.get("composer", ""),
        songwriter=raw_tags.get("songwriter") or raw_tags.get("lyricist", ""),
        arranger=raw_tags.get("arranger", ""),
        isrc=_normalize_isrc(raw_tags.get("isrc", "")),
        year=_parse_year(raw_tags.get("date") or raw_tags.get("year", "")),
        genre=raw_tags.get("genre", ""),
        source_path=path,
    )


def load_pcm_float32(
    path: str,
    channels: int,
    start_sec: float = 0.0,
    end_sec: Optional[float] = None,
    dsd_preset: str = "balanced",
) -> np.ndarray:
    """Decode any audio file (.flac/.wav/high-DSD) to 352.8 kHz float32 (N, channels) using preset resampler."""
    ffmpeg = _find_ffmpeg_tool("ffmpeg")
    preset_key = (dsd_preset or "balanced").strip().lower()
    preset = DSD_PRESETS.get(preset_key, DSD_PRESETS["balanced"])
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    cmd = [ffmpeg, "-v", "error"]
    if start_sec > 0:
        cmd += ["-ss", f"{start_sec:.6f}"]
    if end_sec is not None:
        cmd += ["-to", f"{end_sec:.6f}"]
    cmd += ["-i", path]

    if _ffmpeg_has_soxr(ffmpeg):
        af_res = f"aresample=resampler=soxr:precision={preset['soxr_prec']}:osr=352800"
    else:
        af_res = f"aresample=filter_size={preset['aresample_taps']}:phase_shift=10:cutoff=0.95:osr=352800"

    cmd += ["-af", af_res, "-ac", str(channels), "-ar", "352800", "-f", "f32le", "pipe:1"]

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=creation_flags)
    raw_f32, stderr_b = proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg decode failed for '{os.path.basename(path)}': {stderr_b.decode('utf-8', errors='replace').strip()}")

    samples = np.frombuffer(raw_f32, dtype="<f4")
    n_frames = len(samples) // channels
    if n_frames == 0:
        raise ValueError(f"Decoded 0 audio samples from '{os.path.basename(path)}'.")
    return samples[: n_frames * channels].reshape(n_frames, channels)


def modulate_pcm_to_dsd(
    samples: np.ndarray,
    sdm_order: str = "5th",
    sdm_dither: str = "tpdf",
    dsd_preset: str = "balanced",
    sdm_states: Optional[list] = None,
) -> Tuple[List[bytes], list]:
    """
    8x polyphase FIR upsample (352.8 kHz -> 2.8224 MHz) and sigma-delta modulate
    float32 PCM array `(n_frames, channels)` into MSB-first planar DSD bytes.
    Optionally carries `sdm_states` continuously across consecutive tracks.
    """
    n_frames, ch = samples.shape
    preset = DSD_PRESETS.get((dsd_preset or "balanced").strip().lower(), DSD_PRESETS["balanced"])
    order_mode = SDM_ORDER_MAP.get((sdm_order or "5th").strip().lower(), 0)
    dither_mode = SDM_DITHER_MAP.get((sdm_dither or "tpdf").strip().lower(), 0)

    channel_data: List[bytes] = []
    chunk_pcm = 352800  # 1-second chunks to keep RAM usage low
    sdm5 = _load_sdm5_dll()
    rng = np.random.default_rng(42)

    if sdm_states is None or len(sdm_states) != ch:
        if sdm5 is not None and _SDM_HAS_EX:
            sdm_states = []
            for c in range(ch):
                st = _SdmStateEx()
                sdm5.sdm_init(ctypes.byref(st), 42 + c)
                sdm_states.append(st)
        elif sdm5 is not None:
            sdm_states = []
            for c in range(ch):
                st = _Sdm5State()
                sdm5.sdm5_init(ctypes.byref(st), 42 + c)
                sdm_states.append(st)
        else:
            sdm_states = [0.0] * ch

    for c in range(ch):
        ch_sig = samples[:, c]
        out_buf = bytearray()
        if sdm5 is not None and _SDM_HAS_EX:
            st = sdm_states[c]
            for start in range(0, n_frames, chunk_pcm):
                seg = ch_sig[start : start + chunk_pcm]
                up = np.ascontiguousarray(
                    _polyphase_upsample_8x(seg, half_taps=preset["half_taps"], window=preset["window"], beta=preset["beta"]),
                    dtype=np.float64,
                )
                n_up = (len(up) // 8) * 8
                if n_up == 0:
                    continue
                out_arr = np.empty(n_up // 8, dtype=np.uint8)
                sdm5.sdm_modulate_ex(
                    ctypes.byref(st),
                    up.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
                    out_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
                    n_up,
                    order_mode,
                    dither_mode,
                )
                out_buf.extend(out_arr.tobytes())
        elif sdm5 is not None:
            st = sdm_states[c]
            for start in range(0, n_frames, chunk_pcm):
                seg = ch_sig[start : start + chunk_pcm]
                up = np.ascontiguousarray(
                    _polyphase_upsample_8x(seg, half_taps=preset["half_taps"], window=preset["window"], beta=preset["beta"]),
                    dtype=np.float64,
                )
                n_up = (len(up) // 8) * 8
                if n_up == 0:
                    continue
                out_arr = np.empty(n_up // 8, dtype=np.uint8)
                sdm5.sdm5_modulate(
                    ctypes.byref(st),
                    up.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
                    out_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
                    n_up,
                )
                out_buf.extend(out_arr.tobytes())
        else:
            carry = float(sdm_states[c])
            for start in range(0, n_frames, chunk_pcm):
                seg = ch_sig[start : start + chunk_pcm]
                up = _polyphase_upsample_8x(seg, half_taps=preset["half_taps"], window=preset["window"], beta=preset["beta"])
                if dither_mode == 3:
                    dither = 0.0
                elif dither_mode == 1:
                    dither = (rng.random(len(up)) - 0.5) * 0.0024
                else:
                    dither = (rng.random(len(up)) - rng.random(len(up))) * 0.002
                np.clip(up + dither, -0.5, 0.5, out=up)
                s = np.cumsum(up * 0.5 + 0.5) + carry
                fl = np.floor(s)
                prev_fl = np.empty_like(fl)
                prev_fl[0] = np.floor(carry)
                prev_fl[1:] = fl[:-1]
                bits = (fl > prev_fl).astype(np.uint8)
                carry = float(s[-1] - fl[-1])
                out_buf.extend(np.packbits(bits, bitorder="big").tobytes())
            sdm_states[c] = carry
        channel_data.append(bytes(out_buf))

    return channel_data, sdm_states


def _read_pcm(
    path: str,
    start_sec: float = 0.0,
    end_sec: Optional[float] = None,
    sdm_order: str = "5th",
    sdm_dither: str = "tpdf",
    dsd_preset: str = "balanced",
    sdm_states: Optional[list] = None,
) -> DsdTrack:
    """Decode .flac / .wav to 352.8 kHz float32 via ffmpeg, FIR-upsample 8x, and modulate to DSD64."""
    probed = _probe_pcm(path)
    samples = load_pcm_float32(path, probed.channels, start_sec=start_sec, end_sec=end_sec, dsd_preset=dsd_preset)
    channel_data, _ = modulate_pcm_to_dsd(
        samples, sdm_order=sdm_order, sdm_dither=sdm_dither, dsd_preset=dsd_preset, sdm_states=sdm_states
    )
    probed.channel_data = channel_data
    probed.sample_count = len(channel_data[0]) * 8
    return probed


def _downsample_high_dsd_to_dsd64(
    path: str,
    probed: DsdTrack,
    start_sec: float = 0.0,
    end_sec: Optional[float] = None,
    sdm_order: str = "5th",
    sdm_dither: str = "tpdf",
    dsd_preset: str = "balanced",
) -> DsdTrack:
    """Downsample DSD128/256/512 (.dsf/.dff/.wv) to DSD64 via FFmpeg DXD (352.8 kHz) + selectable SDM."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".wv":
        wvunpack = _find_wvunpack()
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        with tempfile.TemporaryDirectory(prefix="sacd_dsd_hi_") as tmpdir:
            tmp_dsf = os.path.join(tmpdir, "unpacked.dsf")
            res = subprocess.run([wvunpack, "--dsf", "-y", "-q", path, "-o", tmp_dsf], capture_output=True, text=True, creationflags=creation_flags)
            if res.returncode != 0 or not os.path.isfile(tmp_dsf):
                raise RuntimeError(f"Failed to unpack high-rate WavPack DSD: {(res.stderr or res.stdout).strip()}")
            samples = load_pcm_float32(tmp_dsf, probed.channels, start_sec=start_sec, end_sec=end_sec, dsd_preset=dsd_preset)
    else:
        samples = load_pcm_float32(path, probed.channels, start_sec=start_sec, end_sec=end_sec, dsd_preset=dsd_preset)

    channel_data, _ = modulate_pcm_to_dsd(samples, sdm_order=sdm_order, sdm_dither=sdm_dither, dsd_preset=dsd_preset)
    return DsdTrack(
        title=probed.title,
        channels=probed.channels,
        sample_rate=2822400,
        sample_count=len(channel_data[0]) * 8,
        channel_data=channel_data,
        artist=probed.artist,
        album=probed.album,
        album_artist=probed.album_artist,
        composer=probed.composer,
        songwriter=probed.songwriter,
        arranger=probed.arranger,
        isrc=probed.isrc,
        year=probed.year,
        genre=probed.genre,
        source_path=path,
        start_sec=start_sec,
        end_sec=end_sec,
        pregap_sec=probed.pregap_sec,
    )


def probe_cue_tracks(cue_path: str) -> List[DsdTrack]:
    """Parse a .cue sheet and return one probed DsdTrack per CUE track."""
    specs = parse_cue_sheet(cue_path)
    if not specs:
        raise ValueError(f"No tracks found in CUE sheet: {os.path.basename(cue_path)}")

    file_cache: Dict[str, DsdTrack] = {}
    tracks: List[DsdTrack] = []
    for sp in specs:
        if not os.path.isfile(sp.file_path):
            raise FileNotFoundError(f"Audio file referenced by CUE not found: {sp.file_path}")
        if sp.file_path not in file_cache:
            file_cache[sp.file_path] = probe_dsd_track(sp.file_path)
        base = file_cache[sp.file_path]
        total_dur = base.duration_seconds
        end_s = sp.end_sec if sp.end_sec is not None else total_dur
        dur_s = max(0.0, end_s - sp.start_sec)
        tracks.append(
            DsdTrack(
                title=sp.title,
                channels=base.channels,
                sample_rate=base.sample_rate,
                sample_count=int(round(dur_s * base.sample_rate)),
                channel_data=[],
                artist=sp.performer or base.artist,
                album=sp.album or base.album,
                album_artist=sp.album_artist or base.album_artist,
                composer=sp.composer or base.composer,
                songwriter=sp.songwriter or base.songwriter,
                arranger=base.arranger,
                isrc=_normalize_isrc(sp.isrc or base.isrc),
                year=sp.year or base.year,
                genre=sp.genre or base.genre,
                source_path=sp.file_path,
                start_sec=sp.start_sec,
                end_sec=sp.end_sec,
                pregap_sec=sp.pregap_sec,
            )
        )
    return tracks


def probe_dsd_track(path: str) -> DsdTrack:
    """Read only header & metadata (instant, low RAM) for UI tracklists."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".dsf":
        return _probe_dsf(path)
    elif ext == ".dff":
        return _probe_dff(path)
    elif ext == ".wv":
        return _probe_wv(path)
    elif ext in (".flac", ".wav"):
        return _probe_pcm(path)
    raise ValueError(f"Unsupported file extension '{ext}'. Use .dsf, .dff, .wv, .flac, .wav, or .cue.")


def load_dsd_track(
    path: str,
    start_sec: float = 0.0,
    end_sec: Optional[float] = None,
    sdm_order: str = "5th",
    sdm_dither: str = "tpdf",
    dsd_preset: str = "balanced",
) -> DsdTrack:
    ext = os.path.splitext(path)[1].lower()
    if ext in (".flac", ".wav"):
        trk = _read_pcm(
            path,
            start_sec=start_sec,
            end_sec=end_sec,
            sdm_order=sdm_order,
            sdm_dither=sdm_dither,
            dsd_preset=dsd_preset,
        )
        trk.source_path = path
        return trk

    # Check if high-rate DSD (DSD128/256/512) -> automatically downsample to DSD64 via selectable SDM & preset
    probed = probe_dsd_track(path)
    if probed.sample_rate > 2822400:
        return _downsample_high_dsd_to_dsd64(
            path,
            probed,
            start_sec=start_sec,
            end_sec=end_sec,
            sdm_order=sdm_order,
            sdm_dither=sdm_dither,
            dsd_preset=dsd_preset,
        )

    if ext == ".dsf":
        trk = _read_dsf(path)
    elif ext == ".dff":
        trk = _read_dff(path)
    elif ext == ".wv":
        trk = _read_wv(path)
    else:
        raise ValueError(f"Unsupported file extension '{ext}'. Use .dsf, .dff, .wv, .flac, or .wav.")

    # Slice DSD byte stream if loaded from a CUE sheet range
    if start_sec > 0.0 or end_sec is not None:
        b_start = int(round(start_sec * trk.sample_rate / 8.0))
        b_end = int(round(end_sec * trk.sample_rate / 8.0)) if end_sec is not None else None
        trk.channel_data = [ch[b_start:b_end] for ch in trk.channel_data]
        trk.sample_count = len(trk.channel_data[0]) * 8 if trk.channel_data else 0

    trk.source_path = path
    return trk
