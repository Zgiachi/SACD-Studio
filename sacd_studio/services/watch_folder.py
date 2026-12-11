"""
Watch-Folder Background Service for SACD Studio v1.30.
Monitors a directory for newly dropped SACD ISOs or album folders and triggers callbacks
only after file/folder byte sizes remain stable across consecutive checks.
"""

import os
import threading
import time
from typing import Callable, Dict, Optional, Tuple

SUPPORTED_EXTS = (".dsf", ".dff", ".wv", ".flac", ".wav", ".aiff", ".aif", ".m4a", ".cue")


def _entry_signature(path: str) -> Optional[Tuple[int, int]]:
    """Return `(file_count, total_bytes)` snapshot for an ISO or album folder."""
    try:
        if os.path.isfile(path):
            if not path.lower().endswith(".iso"):
                return None
            return (1, os.path.getsize(path))
        if os.path.isdir(path):
            total_sz = 0
            audio_cnt = 0
            for name in os.listdir(path):
                fp = os.path.join(path, name)
                if os.path.isfile(fp) and os.path.splitext(name)[1].lower() in SUPPORTED_EXTS:
                    audio_cnt += 1
                    total_sz += os.path.getsize(fp)
            if audio_cnt == 0:
                return None
            return (audio_cnt, total_sz)
    except OSError:
        return None
    return None


class WatchFolderService:
    def __init__(
        self,
        watch_dir: str,
        on_item_ready: Callable[[str, str], None],
        poll_interval: float = 2.0,
        settle_checks: int = 2,
    ):
        self.watch_dir = os.path.abspath(watch_dir)
        self.on_item_ready = on_item_ready
        self.poll_interval = max(0.05, float(poll_interval))
        self.settle_checks = max(1, int(settle_checks))
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._seen: set = set()
        self._pending: Dict[str, Tuple[Tuple[int, int], int]] = {}

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def scan_once(self) -> int:
        """Execute a single scan pass; returns count of newly dispatched items."""
        if not os.path.isdir(self.watch_dir):
            return 0
        dispatched = 0
        try:
            names = sorted(os.listdir(self.watch_dir))
        except OSError:
            return 0

        for name in names:
            if name.startswith(".") or name.endswith(("_extracted", "_dst.iso", "_stereo.iso", "_mch.iso", "_2048.iso")):
                continue
            fp = os.path.join(self.watch_dir, name)
            abs_fp = os.path.abspath(fp)
            if abs_fp in self._seen:
                continue

            sig = _entry_signature(abs_fp)
            if sig is None:
                continue

            prev = self._pending.get(abs_fp)
            if prev is not None and prev[0] == sig:
                cnt = prev[1] + 1
            else:
                cnt = 1
            self._pending[abs_fp] = (sig, cnt)

            if cnt >= self.settle_checks:
                self._pending.pop(abs_fp, None)
                self._seen.add(abs_fp)
                kind = "iso" if os.path.isfile(abs_fp) else "album_folder"
                self.on_item_ready(abs_fp, kind)
                dispatched += 1
        return dispatched

    def _run_loop(self) -> None:
        while not self._stop_evt.is_set():
            try:
                self.scan_once()
            except Exception:
                pass
            self._stop_evt.wait(self.poll_interval)

    def start(self) -> None:
        if self.running:
            return
        os.makedirs(self.watch_dir, exist_ok=True)
        self._stop_evt.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_evt.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None
