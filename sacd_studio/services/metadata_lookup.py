"""
Online Metadata & Cover Art Lookup via MusicBrainz & Cover Art Archive (stdlib urllib).
"""

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Dict, List, Optional

from sacd_studio.core.sacd_builder import GENRE_CHOICES
from sacd_studio.services.tools_manager import APP_VERSION

USER_AGENT = f"SACD-Studio/{APP_VERSION} (https://github.com/zgiachi2005/SACD-Studio)"


def _mb_get_json(url: str, timeout: int = 10) -> dict:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _join_artist_credit(credits: list) -> str:
    parts: List[str] = []
    for c in credits or []:
        if isinstance(c, dict):
            name = c.get("name") or c.get("artist", {}).get("name", "")
            parts.append(str(name))
            if c.get("joinphrase"):
                parts.append(str(c["joinphrase"]))
    return "".join(parts).strip()


def _parse_year_str(date_str: str) -> int:
    s = (date_str or "").strip()
    if len(s) >= 4 and s[:4].isdigit():
        return int(s[:4])
    return 0


def _map_genre(raw_tags: list) -> str:
    sorted_tags = sorted(
        (t for t in (raw_tags or []) if isinstance(t, dict) and t.get("name")),
        key=lambda t: int(t.get("count", 0) or 0),
        reverse=True,
    )
    low_choices = {g.lower(): g for g in GENRE_CHOICES}
    for t in sorted_tags:
        nm = str(t["name"]).strip().lower()
        if nm in low_choices:
            return low_choices[nm]
        for gk, orig in low_choices.items():
            if gk != "not specified" and gk in nm:
                return orig
    return ""


def parse_mb_search_response(data: dict) -> List[Dict]:
    """Normalize MusicBrainz `/ws/2/release` JSON search output into display dicts."""
    out: List[Dict] = []
    for rel in data.get("releases") or []:
        if not isinstance(rel, dict):
            continue
        mbid = str(rel.get("id") or "")
        if not mbid:
            continue
        title = str(rel.get("title") or "").strip()
        artist = _join_artist_credit(rel.get("artist-credit") or [])
        date_str = str(rel.get("date") or "").strip()
        year = _parse_year_str(date_str)
        country = str(rel.get("country") or "").strip()

        catalog = ""
        label = ""
        for li in rel.get("label-info") or []:
            if isinstance(li, dict):
                if not catalog and li.get("catalog-number"):
                    catalog = str(li["catalog-number"]).strip()
                lbl = li.get("label") or {}
                if not label and isinstance(lbl, dict) and lbl.get("name"):
                    label = str(lbl["name"]).strip()

        track_count = int(rel.get("track-count") or 0)
        if not track_count:
            for m in rel.get("media") or []:
                track_count += int((m or {}).get("track-count") or 0)

        out.append(
            {
                "mbid": mbid,
                "title": title,
                "artist": artist,
                "date": date_str,
                "year": year,
                "country": country,
                "catalog": catalog,
                "label": label,
                "barcode": str(rel.get("barcode") or "").strip(),
                "track_count": track_count,
                "score": int(rel.get("score") or 0),
            }
        )
    return out


def search_musicbrainz_releases(
    album: str = "",
    artist: str = "",
    catalog: str = "",
    isrc: str = "",
    limit: int = 12,
) -> List[Dict]:
    """Query MusicBrainz releases by album, artist, catalog number, or ISRC."""
    terms: List[str] = []
    if album.strip():
        terms.append(f'release:"{album.strip()}"')
    if artist.strip():
        terms.append(f'artist:"{artist.strip()}"')
    if catalog.strip():
        terms.append(f'catno:"{catalog.strip()}"')
    if isrc.strip():
        terms.append(f'isrc:"{isrc.strip().upper()}"')

    if not terms:
        raise ValueError("Enter at least one search field (Album, Artist, Catalog No., or ISRC).")

    query = " AND ".join(terms)
    params = urllib.parse.urlencode({"query": query, "limit": str(limit), "fmt": "json"})
    url = f"https://musicbrainz.org/ws/2/release?{params}"
    data = _mb_get_json(url)
    return parse_mb_search_response(data)


def parse_mb_release_details(data: dict) -> Dict:
    """Normalize a MusicBrainz release lookup JSON response (`inc=artists+recordings+isrcs+labels+genres+tags`)."""
    mbid = str(data.get("id") or "")
    title = str(data.get("title") or "").strip()
    artist = _join_artist_credit(data.get("artist-credit") or [])
    date_str = str(data.get("date") or "").strip()
    year = _parse_year_str(date_str) or 2026

    catalog = ""
    publisher = ""
    for li in data.get("label-info") or []:
        if isinstance(li, dict):
            if not catalog and li.get("catalog-number"):
                catalog = str(li["catalog-number"]).strip()
            lbl = li.get("label") or {}
            if not publisher and isinstance(lbl, dict) and lbl.get("name"):
                publisher = str(lbl["name"]).strip()

    genre = _map_genre((data.get("genres") or []) + (data.get("tags") or []))
    tracks: List[Dict] = []
    t_idx = 0
    for medium in data.get("media") or []:
        for trk in (medium or {}).get("tracks") or []:
            if not isinstance(trk, dict):
                continue
            t_idx += 1
            rec = trk.get("recording") or {}
            trk_title = str(trk.get("title") or rec.get("title") or f"Track {t_idx}").strip()
            trk_artist = _join_artist_credit(trk.get("artist-credit") or rec.get("artist-credit") or []) or artist
            isrcs = rec.get("isrcs") or []
            isrc_val = str(isrcs[0]).strip().upper() if isrcs else ""
            length_ms = trk.get("length") or rec.get("length") or 0
            tracks.append(
                {
                    "index": t_idx,
                    "title": trk_title,
                    "performer": trk_artist,
                    "isrc": isrc_val,
                    "duration_sec": (float(length_ms) / 1000.0) if length_ms else 0.0,
                }
            )

    return {
        "mbid": mbid,
        "title": title,
        "artist": artist,
        "date": date_str,
        "year": year,
        "catalog": catalog,
        "publisher": publisher,
        "genre": genre,
        "tracks": tracks,
    }


def fetch_musicbrainz_release_details(mbid: str) -> Dict:
    """Fetch complete release & track metadata (including ISRCs and labels) from MusicBrainz."""
    mbid_clean = (mbid or "").strip()
    if not mbid_clean:
        raise ValueError("MusicBrainz Release ID is required.")
    url = f"https://musicbrainz.org/ws/2/release/{mbid_clean}?inc=artists+recordings+isrcs+labels+genres+tags&fmt=json"
    data = _mb_get_json(url)
    return parse_mb_release_details(data)


def download_cover_art_archive(mbid: str, dest_dir: str) -> Optional[str]:
    """Download front cover art from Cover Art Archive into `dest_dir` if available."""
    mbid_clean = (mbid or "").strip()
    if not mbid_clean:
        return None
    os.makedirs(dest_dir, exist_ok=True)
    for suffix in ("front-500", "front"):
        url = f"https://coverartarchive.org/release/{mbid_clean}/{suffix}"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw = resp.read()
                if not raw:
                    continue
                ext = ".png" if raw[:8] == b"\x89PNG\r\n\x1a\n" else ".jpg"
                out_path = os.path.join(dest_dir, f"Cover{ext}")
                with open(out_path, "wb") as f:
                    f.write(raw)
                return out_path
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                continue
            return None
        except Exception:
            return None
    return None
