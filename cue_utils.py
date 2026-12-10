"""
CUE sheet parser (for splitting single-file album images into SACD tracks)
and CUE sheet generator (for extracted SACD albums).
"""

import os
import re
from dataclasses import dataclass
from typing import List, Optional


@dataclass
class CueTrackSpec:
    index: int
    file_path: str
    title: str
    performer: str
    composer: str
    album: str
    album_artist: str
    genre: str
    year: Optional[int]
    start_sec: float
    end_sec: Optional[float]  # None means until end of audio file
    isrc: str = ""
    songwriter: str = ""


def _parse_cue_time(ts: str) -> float:
    """Parse MM:SS:FF (75 fps CD/SACD frames) to seconds."""
    m, s, f = (int(x) for x in ts.strip().split(":"))
    return m * 60.0 + s + f / 75.0


def _unquote(s: str) -> str:
    s = s.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return s[1:-1]
    return s


def parse_cue_sheet(cue_path: str) -> List[CueTrackSpec]:
    base_dir = os.path.dirname(os.path.abspath(cue_path))
    with open(cue_path, "r", encoding="utf-8-sig", errors="replace") as f:
        lines = f.readlines()

    album_title = ""
    album_performer = ""
    genre = ""
    year: Optional[int] = None
    cur_file = ""

    raw_tracks = []
    cur_trk = None

    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        upper = line.upper()

        if upper.startswith("REM "):
            rem = line[4:].strip()
            rem_u = rem.upper()
            if rem_u.startswith("GENRE "):
                genre = _unquote(rem[6:])
            elif rem_u.startswith("DATE "):
                m = re.search(r"\b(19\d{2}|20\d{2})\b", rem[5:])
                if m:
                    year = int(m.group(1))
        elif upper.startswith("FILE "):
            m = re.match(r'FILE\s+"([^"]+)"', line, re.IGNORECASE) or re.match(r"FILE\s+(\S+)", line, re.IGNORECASE)
            if m:
                fname = m.group(1)
                cur_file = fname if os.path.isabs(fname) else os.path.join(base_dir, fname)
        elif upper.startswith("TRACK "):
            if cur_trk is not None:
                raw_tracks.append(cur_trk)
            m = re.match(r"TRACK\s+(\d+)", line, re.IGNORECASE)
            tnum = int(m.group(1)) if m else (len(raw_tracks) + 1)
            cur_trk = {
                "index": tnum,
                "file": cur_file,
                "title": f"Track {tnum:02d}",
                "performer": "",
                "composer": "",
                "songwriter": "",
                "isrc": "",
                "start_sec": 0.0,
            }
        elif upper.startswith("TITLE "):
            val = _unquote(line[6:])
            if cur_trk is None:
                album_title = val
            else:
                cur_trk["title"] = val
        elif upper.startswith("PERFORMER "):
            val = _unquote(line[10:])
            if cur_trk is None:
                album_performer = val
            else:
                cur_trk["performer"] = val
        elif upper.startswith("SONGWRITER "):
            val = _unquote(line[11:])
            if cur_trk is not None:
                cur_trk["songwriter"] = val
                if not cur_trk["composer"]:
                    cur_trk["composer"] = val
        elif upper.startswith("ISRC ") and cur_trk is not None:
            cur_trk["isrc"] = _unquote(line[5:]).replace("-", "").strip()[:12].upper()
        elif upper.startswith("INDEX 01 ") and cur_trk is not None:
            cur_trk["start_sec"] = _parse_cue_time(line[9:])

    if cur_trk is not None:
        raw_tracks.append(cur_trk)

    specs: List[CueTrackSpec] = []
    for i, trk in enumerate(raw_tracks):
        end_sec: Optional[float] = None
        if i + 1 < len(raw_tracks) and raw_tracks[i + 1]["file"] == trk["file"]:
            end_sec = raw_tracks[i + 1]["start_sec"]
        specs.append(
            CueTrackSpec(
                index=trk["index"],
                file_path=trk["file"],
                title=trk["title"],
                performer=trk["performer"] or album_performer,
                composer=trk["composer"],
                album=album_title,
                album_artist=album_performer,
                genre=genre,
                year=year,
                start_sec=trk["start_sec"],
                end_sec=end_sec,
                isrc=trk["isrc"],
                songwriter=trk["songwriter"],
            )
        )
    return specs


def write_cue_sheet(
    cue_path: str,
    album_title: str,
    album_artist: str,
    year: int,
    track_files: List[tuple],  # list of (filename, track_index, title, performer[, isrc[, songwriter]])
    genre: str = "",
) -> str:
    """Write a standard multi-file CUE sheet for extracted tracks."""
    lines = []
    if genre:
        lines.append(f'REM GENRE "{genre}"')
    if year:
        lines.append(f"REM DATE {year}")
    lines.append(f'PERFORMER "{album_artist or "Unknown Artist"}"')
    lines.append(f'TITLE "{album_title or "SACD Album"}"')

    for entry in track_files:
        fname, idx, title, performer = entry[0], entry[1], entry[2], entry[3]
        isrc = entry[4] if len(entry) > 4 else ""
        songwriter = entry[5] if len(entry) > 5 else ""
        ext = os.path.splitext(fname)[1].lower()
        ftype = "WAVE" if ext == ".wav" else "BINARY"
        lines.append(f'FILE "{fname}" {ftype}')
        lines.append(f"  TRACK {idx:02d} AUDIO")
        lines.append(f'    TITLE "{title}"')
        if performer:
            lines.append(f'    PERFORMER "{performer}"')
        if songwriter:
            lines.append(f'    SONGWRITER "{songwriter}"')
        if isrc:
            lines.append(f"    ISRC {isrc}")
        lines.append("    INDEX 01 00:00:00")

    with open(cue_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return cue_path
