"""
FLAC Metadata (Vorbis Comment + RFC 9639 METADATA_BLOCK_CUESHEET) and APEv2 Tag Updater.
Allows adding/updating ReplayGain tags and embedded CUE sheets losslessly without re-encoding audio.
"""

import os
import struct
import tempfile
from typing import Dict, List, Optional, Tuple


def read_flac_streaminfo(flac_path: str) -> Tuple[int, int, int, int]:
    """Parse FLAC STREAMINFO block -> (sample_rate, channels, bits_per_sample, total_samples)."""
    with open(flac_path, "rb") as f:
        if f.read(4) != b"fLaC":
            raise ValueError(f"Not a valid FLAC file: {flac_path}")
        hdr = f.read(4)
        if len(hdr) < 4:
            raise ValueError("Truncated FLAC metadata header.")
        btype = hdr[0] & 0x7F
        blen = int.from_bytes(hdr[1:4], "big")
        if btype != 0 or blen < 34:
            raise ValueError("Missing FLAC STREAMINFO block.")
        info = f.read(34)
        packed = int.from_bytes(info[10:18], "big")
        sample_rate = (packed >> 44) & 0xFFFFF
        channels = ((packed >> 41) & 0x07) + 1
        bits_per_sample = ((packed >> 36) & 0x1F) + 1
        total_samples = packed & 0xFFFFFFFFF
        return sample_rate, channels, bits_per_sample, total_samples


def _parse_vorbis_comment(payload: bytes) -> Tuple[str, List[Tuple[str, str]]]:
    pos = 0
    if len(payload) < 8:
        return "SACD Studio", []
    vlen = struct.unpack("<I", payload[pos : pos + 4])[0]
    pos += 4
    vendor = payload[pos : pos + vlen].decode("utf-8", errors="replace")
    pos += vlen
    if pos + 4 > len(payload):
        return vendor, []
    count = struct.unpack("<I", payload[pos : pos + 4])[0]
    pos += 4
    comments: List[Tuple[str, str]] = []
    for _ in range(count):
        if pos + 4 > len(payload):
            break
        clen = struct.unpack("<I", payload[pos : pos + 4])[0]
        pos += 4
        raw = payload[pos : pos + clen].decode("utf-8", errors="replace")
        pos += clen
        if "=" in raw:
            k, v = raw.split("=", 1)
            comments.append((k, v))
    return vendor, comments


def _build_vorbis_comment(vendor: str, comments: List[Tuple[str, str]]) -> bytes:
    vb = vendor.encode("utf-8", errors="replace")
    out = bytearray(struct.pack("<I", len(vb)) + vb + struct.pack("<I", len(comments)))
    for k, v in comments:
        item = f"{k}={v}".encode("utf-8", errors="replace")
        out.extend(struct.pack("<I", len(item)) + item)
    return bytes(out)


def build_flac_cuesheet_block(
    catalog: str,
    sample_rate: int,
    total_samples: int,
    track_specs: List[dict],
) -> bytes:
    """
    Build an RFC 9639 METADATA_BLOCK_CUESHEET (block type 5) payload.
    `track_specs`: list of {"number": int, "offset_samples": int, "isrc": str, "pregap_samples": int}.
    Note: track offset_samples is the INDEX 00 start if pregap_samples > 0, else INDEX 01 start.
    """
    is_cd = 1 if sample_rate == 44100 else 0
    lead_in = 88200 if is_cd else max(sample_rate * 2, 1)

    def _snap(val: int) -> int:
        if is_cd:
            return (val // 588) * 588
        return val

    buf = bytearray()
    cat_b = (catalog or "").encode("ascii", errors="ignore")[:128].ljust(128, b"\x00")
    buf.extend(cat_b)
    buf.extend(struct.pack(">Q", lead_in))
    buf.append(0x80 if is_cd else 0x00)
    buf.extend(b"\x00" * 258)
    buf.append(len(track_specs) + 1)  # audio tracks + lead-out track

    for idx, sp in enumerate(track_specs):
        tnum = int(sp.get("number", idx + 1))
        track_off = _snap(max(0, int(sp.get("offset_samples", 0))))
        pregap = _snap(max(0, int(sp.get("pregap_samples", 0))))
        isrc = (sp.get("isrc") or "").encode("ascii", errors="ignore")[:12].ljust(12, b"\x00")

        indices: List[Tuple[int, int]] = []
        if pregap > 0:
            indices.append((0, 0))
            indices.append((pregap, 1))
        else:
            indices.append((0, 1))

        buf.extend(struct.pack(">Q", track_off))
        buf.append(tnum & 0xFF)
        buf.extend(isrc)
        buf.append(0x00)  # AUDIO, non-preemphasis
        buf.extend(b"\x00" * 13)
        buf.append(len(indices))
        for rel_off, ipnt in indices:
            buf.extend(struct.pack(">Q", rel_off))
            buf.append(ipnt & 0xFF)
            buf.extend(b"\x00" * 3)

    # Lead-out track
    leadout_num = 170 if is_cd else 255
    buf.extend(struct.pack(">Q", max(0, total_samples)))
    buf.append(leadout_num)
    buf.extend(b"\x00" * 12)  # no ISRC
    buf.append(0x00)
    buf.extend(b"\x00" * 13)
    buf.append(0)  # num index points = 0
    return bytes(buf)


def update_flac_metadata(
    flac_path: str,
    extra_vorbis_tags: Optional[Dict[str, str]] = None,
    cuesheet_block: Optional[bytes] = None,
) -> None:
    """
    Losslessly update VORBIS_COMMENT and/or METADATA_BLOCK_CUESHEET blocks in a FLAC file.
    """
    if not extra_vorbis_tags and cuesheet_block is None:
        return

    with open(flac_path, "rb") as f:
        if f.read(4) != b"fLaC":
            raise ValueError(f"Not a valid FLAC file: {flac_path}")

        blocks: List[Tuple[int, bytes]] = []
        while True:
            hdr = f.read(4)
            if len(hdr) < 4:
                break
            is_last = bool(hdr[0] & 0x80)
            btype = hdr[0] & 0x7F
            blen = int.from_bytes(hdr[1:4], "big")
            payload = f.read(blen)
            if btype != 1:  # skip PADDING; we'll add clean padding at the end if desired
                blocks.append((btype, payload))
            if is_last:
                break

        audio_offset = f.tell()

        if extra_vorbis_tags:
            vc_idx = next((i for i, (bt, _) in enumerate(blocks) if bt == 4), None)
            if vc_idx is not None:
                vendor, comments = _parse_vorbis_comment(blocks[vc_idx][1])
            else:
                vendor, comments = "SACD Studio", []
            replace_keys = {k.upper(): str(v) for k, v in extra_vorbis_tags.items()}
            merged = [(k, v) for k, v in comments if k.upper() not in replace_keys]
            for k, v in extra_vorbis_tags.items():
                if v is not None and str(v) != "":
                    merged.append((k, str(v)))
            new_vc = _build_vorbis_comment(vendor, merged)
            if vc_idx is not None:
                blocks[vc_idx] = (4, new_vc)
            else:
                blocks.append((4, new_vc))

        if cuesheet_block is not None:
            cs_idx = next((i for i, (bt, _) in enumerate(blocks) if bt == 5), None)
            if cs_idx is not None:
                blocks[cs_idx] = (5, cuesheet_block)
            else:
                blocks.append((5, cuesheet_block))

        # Keep STREAMINFO first, add small padding block (512B) at end
        blocks.append((1, b"\x00" * 512))

        parent_dir = os.path.dirname(os.path.abspath(flac_path))
        fd, tmp_path = tempfile.mkstemp(prefix=".flac_meta_", suffix=".flac", dir=parent_dir)
        os.close(fd)
        try:
            with open(tmp_path, "wb") as out:
                out.write(b"fLaC")
                for idx, (btype, payload) in enumerate(blocks):
                    last_flag = 0x80 if idx == len(blocks) - 1 else 0x00
                    out.write(bytes([last_flag | (btype & 0x7F)]) + len(payload).to_bytes(3, "big"))
                    out.write(payload)
                f.seek(audio_offset)
                while True:
                    chunk = f.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
        except Exception:
            if os.path.isfile(tmp_path):
                os.remove(tmp_path)
            raise

    os.replace(tmp_path, flac_path)


def update_apev2_tags(file_path: str, extra_tags: Dict[str, str]) -> None:
    """
    Losslessly merge or append UTF-8 APEv2 tags (such as ReplayGain) on a WavPack (.wv) file.
    Preserves any existing APEv2 items and optional trailing 128-byte ID3v1 tag.
    """
    if not extra_tags:
        return
    size = os.path.getsize(file_path)
    id3v1_tail = b""
    existing_items: List[Tuple[str, int, bytes]] = []
    audio_end = size

    with open(file_path, "rb") as f:
        if size >= 128:
            f.seek(size - 128)
            cand = f.read(128)
            if cand[:3] == b"TAG":
                id3v1_tail = cand
                audio_end = size - 128

        footer_pos = audio_end - 32
        if footer_pos >= 0:
            f.seek(footer_pos)
            footer = f.read(32)
            if footer[:8] == b"APETAGEX":
                _magic, _ver, tag_size, item_count, _flags = struct.unpack("<8sIIII", footer[:24])
                items_start = footer_pos + 32 - tag_size
                if items_start >= 0 and tag_size >= 32:
                    f.seek(items_start)
                    raw_items = f.read(tag_size - 32)
                    pos = 0
                    for _ in range(item_count):
                        if pos + 8 > len(raw_items):
                            break
                        vlen, iflags = struct.unpack("<II", raw_items[pos : pos + 8])
                        pos += 8
                        nul = raw_items.find(b"\x00", pos)
                        if nul == -1:
                            break
                        key = raw_items[pos:nul].decode("utf-8", errors="replace")
                        pos = nul + 1
                        val = raw_items[pos : pos + vlen]
                        pos += vlen
                        existing_items.append((key, iflags, val))
                    # Check if a 32-byte APEv2 header precedes items_start
                    audio_end = items_start
                    if items_start >= 32:
                        f.seek(items_start - 32)
                        if f.read(8) == b"APETAGEX":
                            audio_end = items_start - 32

    replace_lower = {k.lower(): str(v) for k, v in extra_tags.items()}
    merged: List[Tuple[str, int, bytes]] = [
        (k, fl, val) for (k, fl, val) in existing_items if k.lower() not in replace_lower
    ]
    for k, v in extra_tags.items():
        if v is not None and str(v) != "":
            merged.append((k, 0, str(v).encode("utf-8", errors="replace")))

    items_buf = bytearray()
    for k, fl, val in merged:
        kb = k.encode("utf-8", errors="replace")
        items_buf.extend(struct.pack("<II", len(val), fl) + kb + b"\x00" + val)

    tag_size = 32 + len(items_buf)
    item_count = len(merged)
    # Header flags: bit 31 = contains header, bit 29 = this is the header
    hdr_flags = (1 << 31) | (1 << 29)
    # Footer flags: bit 31 = contains header, bit 29 = 0 (footer)
    ftr_flags = (1 << 31)
    ape_header = struct.pack("<8sIIIIQ", b"APETAGEX", 2000, tag_size, item_count, hdr_flags, 0)
    ape_footer = struct.pack("<8sIIIIQ", b"APETAGEX", 2000, tag_size, item_count, ftr_flags, 0)

    with open(file_path, "r+b") as f:
        f.seek(audio_end)
        f.truncate(audio_end)
        f.write(ape_header)
        f.write(items_buf)
        f.write(ape_footer)
        if id3v1_tail:
            f.write(id3v1_tail)
