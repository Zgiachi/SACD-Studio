"""
Download and SHA-256 verify external CLI dependencies (`cladst` and `wavpack` / `wvunpack`).

Usage:
    python scripts/fetch_tools.py
    python scripts/fetch_tools.py --platform win32 --out-dir bin
"""

import argparse
import os
import sys
from typing import List, Optional

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from sacd_studio.services.tools_manager import ensure_external_tools, get_app_bin_dir


def main(argv: Optional[List[str]] = None) -> None:
    parser = argparse.ArgumentParser(description="Fetch and SHA-256 verify external tools for SACD Studio.")
    parser.add_argument(
        "--out-dir",
        default=get_app_bin_dir(),
        help="Destination binary directory (default: bin/).",
    )
    parser.add_argument(
        "--platform",
        choices=("win32", "linux", "darwin_arm64", "darwin_x64"),
        default=None,
        help="Override target platform key (default: auto-detect host).",
    )
    parser.add_argument("--force", action="store_true", help="Re-download even if binaries already exist.")
    args = parser.parse_args(argv)

    installed = ensure_external_tools(
        target_bin_dir=args.out_dir,
        platform_key=args.platform,
        force=args.force,
        progress_cb=lambda _cur, _tot, msg: print(f"  {msg}"),
    )
    for name, path in sorted(installed.items()):
        print(f"Verified {name} -> {path}")


if __name__ == "__main__":
    main()
