"""
Tools Manager, Portable Settings, FFmpeg Auto-Downloader, and GitHub Release Checker.
"""

import ctypes
import json
import os
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from typing import Dict, List, Optional, Tuple

APP_VERSION = "1.20"
GITHUB_REPO = "Zgiachi/SACD-Studio"

FFMPEG_DOWNLOAD_URLS = [
    "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
    "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
]


def get_app_root_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def get_app_bin_dir() -> str:
    return os.path.join(get_app_root_dir(), "bin")


def get_settings_path() -> str:
    portable_path = os.path.join(get_app_root_dir(), "settings.json")
    try:
        test_dir = os.path.dirname(portable_path)
        if os.access(test_dir, os.W_OK):
            return portable_path
    except OSError:
        pass
    cfg_dir = os.path.join(os.path.expanduser("~"), ".sacd_studio")
    os.makedirs(cfg_dir, exist_ok=True)
    return os.path.join(cfg_dir, "settings.json")


def load_settings() -> dict:
    path = get_settings_path()
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_settings(data: dict) -> str:
    path = get_settings_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    return path


def find_tool_binary(name: str, extra_dirs: Optional[List[str]] = None) -> Optional[str]:
    """Locate an external CLI binary (ffmpeg, ffprobe, ffplay, wavpack, wvunpack, cladst)."""
    candidates: List[str] = []
    names = [f"{name}.exe", name] if sys.platform == "win32" else [name]

    def _add_dir(d: Optional[str]) -> None:
        if not d:
            return
        for fn in names:
            candidates.append(os.path.join(d, fn))

    if extra_dirs:
        for d in extra_dirs:
            _add_dir(d)

    if name in ("ffmpeg", "ffprobe", "ffplay"):
        custom_dir = load_settings().get("custom_ffmpeg_dir", "")
        if custom_dir:
            _add_dir(custom_dir)

    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        _add_dir(os.path.join(exe_dir, "bin"))
        _add_dir(exe_dir)
        if hasattr(sys, "_MEIPASS"):
            _add_dir(os.path.join(sys._MEIPASS, "bin"))
            _add_dir(sys._MEIPASS)

    here = os.path.dirname(os.path.abspath(__file__))
    _add_dir(os.path.join(here, "bin"))
    _add_dir(here)

    if sys.platform == "win32":
        _add_dir(r"C:\ffmpeg\bin")

    for c in candidates:
        if os.path.isfile(c):
            return c

    found = shutil.which(name)
    if found:
        return found
    return None


def find_sdm_library() -> Optional[str]:
    env_lib = os.environ.get("SACD_SDM_LIB")
    if env_lib and os.path.isfile(env_lib):
        return env_lib
    ext = ".dll" if sys.platform == "win32" else ".so"
    candidates: List[str] = []
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        candidates.append(os.path.join(exe_dir, "bin", f"sdm5{ext}"))
        if hasattr(sys, "_MEIPASS"):
            candidates.append(os.path.join(sys._MEIPASS, "bin", f"sdm5{ext}"))
    here = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.join(here, "bin", f"sdm5{ext}"))
    for c in candidates:
        if os.path.isfile(c):
            return c
    return None


def _sdm_supports_extended(lib_path: str) -> bool:
    try:
        lib = ctypes.CDLL(lib_path)
        return hasattr(lib, "sdm_modulate_ex")
    except Exception:
        return False


def check_tools_status() -> List[Dict[str, str]]:
    """Return status dicts for all external binaries and native SDM library."""
    results: List[Dict[str, str]] = []
    tool_Specs = [
        ("cladst", "DST Encoder / Decoder", True),
        ("wavpack", "WavPack DSD Encoder", False),
        ("wvunpack", "WavPack DSD Unpacker", True),
        ("ffmpeg", "FFmpeg (PCM / ReplayGain / Player)", False),
        ("ffprobe", "FFprobe (Audio Tag Probe)", False),
        ("ffplay", "FFplay (Fallback Audition)", False),
    ]
    for name, desc, bundled in tool_Specs:
        p = find_tool_binary(name)
        results.append(
            {
                "name": name,
                "description": desc,
                "status": "Available" if p else "Missing",
                "path": p or "—",
                "bundled": "Yes" if bundled else "External / bin",
            }
        )

    sdm_path = find_sdm_library()
    if sdm_path:
        multi = _sdm_supports_extended(sdm_path)
        status = "Available (Multi-Order 5th/7th)" if multi else "Available (Legacy 5th-Order)"
    else:
        status = "NumPy Fallback"
    results.append(
        {
            "name": "sdm5",
            "description": "Sigma-Delta Modulator C Library",
            "status": status,
            "path": sdm_path or "—",
            "bundled": "Yes",
        }
    )
    return results


def download_ffmpeg_windows(
    target_bin_dir: Optional[str] = None,
    progress_cb=None,
    cancel_event=None,
) -> Dict[str, str]:
    """
    Download portable Windows FFmpeg essentials zip and extract
    ffmpeg.exe, ffprobe.exe, and ffplay.exe into `target_bin_dir` (default: bin/).
    """
    dest_dir = target_bin_dir or get_app_bin_dir()
    os.makedirs(dest_dir, exist_ok=True)
    needed = {"ffmpeg.exe", "ffprobe.exe", "ffplay.exe"}
    last_err: Optional[Exception] = None

    with tempfile.TemporaryDirectory(prefix="sacd_ffmpeg_dl_") as tmp:
        zip_path = os.path.join(tmp, "ffmpeg.zip")
        downloaded_ok = False

        for url in FFMPEG_DOWNLOAD_URLS:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Download cancelled.")
            try:
                if progress_cb:
                    progress_cb(0, 1, f"Connecting to {url.split('/')[2]}...")
                req = urllib.request.Request(url, headers={"User-Agent": f"SACD-Studio/{APP_VERSION}"})
                with urllib.request.urlopen(req, timeout=30) as resp:
                    total = int(resp.headers.get("Content-Length") or 0)
                    done = 0
                    with open(zip_path, "wb") as out:
                        while True:
                            if cancel_event is not None and cancel_event.is_set():
                                raise InterruptedError("Download cancelled.")
                            chunk = resp.read(65536)
                            if not chunk:
                                break
                            out.write(chunk)
                            done += len(chunk)
                            if progress_cb:
                                mb_done = done / (1024 * 1024)
                                mb_tot = total / (1024 * 1024) if total > 0 else 0.0
                                msg = (
                                    f"Downloading FFmpeg: {mb_done:.1f} / {mb_tot:.1f} MB"
                                    if mb_tot > 0
                                    else f"Downloading FFmpeg: {mb_done:.1f} MB"
                                )
                                progress_cb(done, total or max(done, 1), msg)
                downloaded_ok = True
                break
            except InterruptedError:
                raise
            except Exception as exc:
                last_err = exc

        if not downloaded_ok:
            raise RuntimeError(f"Failed to download FFmpeg: {last_err}")

        if progress_cb:
            progress_cb(1, 1, "Extracting ffmpeg.exe, ffprobe.exe, ffplay.exe...")

        extracted: Dict[str, str] = {}
        with zipfile.ZipFile(zip_path, "r") as zf:
            for member in zf.infolist():
                if member.is_dir():
                    continue
                base = os.path.basename(member.filename).lower()
                if base in needed and "/bin/" in member.filename.replace("\\", "/").lower():
                    target_path = os.path.join(dest_dir, base)
                    with zf.open(member, "r") as src, open(target_path, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    extracted[base] = target_path

        if "ffmpeg.exe" not in extracted:
            raise RuntimeError("Downloaded archive did not contain bin/ffmpeg.exe.")

    return extracted


def _parse_ver_tuple(ver_str: str) -> Tuple[int, ...]:
    cleaned = (ver_str or "").strip().lstrip("vV")
    parts: List[int] = []
    for p in cleaned.split("."):
        digits = "".join(ch for ch in p if ch.isdigit())
        if digits:
            parts.append(int(digits))
    return tuple(parts) or (0,)


def check_for_github_update(current_version: str = APP_VERSION) -> Dict[str, object]:
    """Query GitHub Releases API for newer SACD Studio builds."""
    url = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"SACD-Studio/{current_version}",
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {
                "latest_version": current_version,
                "update_available": False,
                "release_url": f"https://github.com/{GITHUB_REPO}/releases",
                "download_url": "",
                "notes": "No published GitHub releases found yet.",
            }
        raise RuntimeError(f"GitHub API HTTP {exc.code}: {exc.reason}")
    except Exception as exc:
        raise RuntimeError(f"Update check failed: {exc}")

    tag = str(data.get("tag_name") or current_version)
    latest_clean = tag.lstrip("vV")
    cur_t = _parse_ver_tuple(current_version)
    lat_t = _parse_ver_tuple(latest_clean)
    # Pad tuples for fair comparison (e.g., 1.20 vs 1.2.0 -> wait normalize 2-part vs 3-part if needed)
    # Note: treat "1.20" and "1.2.0" carefully: if 1.20 -> (1, 20), 1.2.0 -> (1, 2, 0)
    # Map 2-digit minor like "1.20" -> (1, 2, 0) when comparing with 3-part semver tags like v1.2.0
    def _norm(v: str) -> Tuple[int, int, int]:
        t = _parse_ver_tuple(v)
        if len(t) == 2 and t[1] >= 10 and t[1] % 10 == 0:
            return (t[0], t[1] // 10, 0)
        if len(t) == 2:
            return (t[0], t[1], 0)
        if len(t) >= 3:
            return (t[0], t[1], t[2])
        return (t[0], 0, 0)

    update_avail = _norm(latest_clean) > _norm(current_version)
    download_url = ""
    for asset in data.get("assets", []) or []:
        aname = str(asset.get("name") or "").lower()
        if aname.endswith(".exe"):
            download_url = str(asset.get("browser_download_url") or "")
            break

    return {
        "latest_version": tag,
        "update_available": update_avail,
        "release_url": str(data.get("html_url") or f"https://github.com/{GITHUB_REPO}/releases"),
        "download_url": download_url,
        "notes": str(data.get("body") or "").strip(),
    }
