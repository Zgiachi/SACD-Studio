"""
Build SACD Studio's native C shared libraries (`sdm5` and Windows `audio_out`) from source.

Usage:
    python scripts/build_native.py                      # Build native library for current host OS into bin/
    python scripts/build_native.py --target windows     # Cross-compile Windows x64 DLLs (via MinGW) into bin/
    python scripts/build_native.py --only sdm5          # Build only the Sigma-Delta Modulator library
"""

import argparse
import os
import shutil
import subprocess
import sys
from typing import List, Optional, Tuple


REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SDM5_SRC = os.path.join(REPO_ROOT, "sacd_studio", "dsp", "sdm5.c")
AUDIO_OUT_SRC = os.path.join(REPO_ROOT, "sacd_studio", "services", "audio_out.c")


def _find_compiler(target: str) -> Tuple[str, str]:
    """Return `(compiler_kind, compiler_exe)` where kind is `'gcc'`, `'clang'`, or `'msvc'`."""
    env_cc = os.environ.get("CC", "").strip()
    if env_cc:
        resolved = shutil.which(env_cc) or (env_cc if os.path.isfile(env_cc) else None)
        if resolved:
            base = os.path.basename(resolved).lower()
            if "cl.exe" in base or base == "cl":
                return "msvc", resolved
            if "clang" in base:
                return "clang", resolved
            return "gcc", resolved

    if target == "windows":
        if sys.platform != "win32":
            mingw = shutil.which("x86_64-w64-mingw32-gcc")
            if mingw:
                return "gcc", mingw
            raise RuntimeError(
                "Cross-compiling Windows DLLs requires `x86_64-w64-mingw32-gcc` on PATH."
            )

        for exe_name, kind in (
            ("gcc", "gcc"),
            ("x86_64-w64-mingw32-gcc", "gcc"),
            ("clang", "clang"),
            ("cl", "msvc"),
        ):
            found = shutil.which(exe_name)
            if found:
                return kind, found

        for cand in (
            r"C:\msys64\ucrt64\bin\gcc.exe",
            r"C:\msys64\mingw64\bin\gcc.exe",
            r"C:\mingw64\bin\gcc.exe",
            r"C:\ProgramData\mingw64\mingw64\bin\gcc.exe",
        ):
            if os.path.isfile(cand):
                return "gcc", cand

        raise RuntimeError(
            "No C compiler found on Windows. Install MinGW-w64 (gcc), LLVM (clang), or MSVC Build Tools."
        )

    for exe_name, kind in (("gcc", "gcc"), ("cc", "gcc"), ("clang", "clang")):
        found = shutil.which(exe_name)
        if found:
            return kind, found
    raise RuntimeError("No C compiler found on PATH (expected gcc, cc, or clang).")


def _sdm5_filename(target: str) -> str:
    if target == "windows":
        return "sdm5.dll"
    if sys.platform == "darwin":
        return "libsdm5.dylib"
    return "libsdm5.so"


def _run_compile(cmd: List[str], cc_exe: str) -> None:
    env = os.environ.copy()
    cc_dir = os.path.dirname(os.path.abspath(cc_exe))
    if cc_dir:
        env["PATH"] = cc_dir + os.pathsep + env.get("PATH", "")
    print("+", " ".join(cmd))
    res = subprocess.run(cmd, cwd=REPO_ROOT, env=env, capture_output=True, text=True)
    if res.stdout:
        print(res.stdout.rstrip())
    if res.stderr:
        print(res.stderr.rstrip(), file=sys.stderr)
    if res.returncode != 0:
        raise RuntimeError(f"Compilation failed with exit code {res.returncode}: {' '.join(cmd)}")


def build_sdm5(target: str, out_dir: str) -> str:
    os.makedirs(out_dir, exist_ok=True)
    kind, cc = _find_compiler(target)
    out_path = os.path.join(out_dir, _sdm5_filename(target))
    if kind == "msvc":
        cmd = [cc, "/nologo", "/O2", "/W3", "/LD", SDM5_SRC, f"/Fe:{out_path}"]
    else:
        cmd = [cc, "-O3", "-Wall", "-Wextra", "-shared"]
        if target != "windows":
            cmd.append("-fPIC")
        else:
            cmd.append("-static-libgcc")
        cmd.extend(["-o", out_path, SDM5_SRC])
    _run_compile(cmd, cc)
    return out_path


def build_audio_out(target: str, out_dir: str) -> Optional[str]:
    if target != "windows":
        print("Skipping audio_out.dll (Windows-only WASAPI/DoP/ASIO backend).")
        return None
    os.makedirs(out_dir, exist_ok=True)
    kind, cc = _find_compiler("windows")
    out_path = os.path.join(out_dir, "audio_out.dll")
    if kind == "msvc":
        cmd = [
            cc,
            "/nologo",
            "/O2",
            "/W3",
            "/LD",
            AUDIO_OUT_SRC,
            f"/Fe:{out_path}",
            "ole32.lib",
            "uuid.lib",
            "advapi32.lib",
            "avrt.lib",
            "winmm.lib",
        ]
    else:
        cmd = [
            cc,
            "-O2",
            "-Wall",
            "-Wextra",
            "-shared",
            "-static-libgcc",
            "-o",
            out_path,
            AUDIO_OUT_SRC,
            "-lole32",
            "-luuid",
            "-ladvapi32",
            "-lavrt",
            "-lwinmm",
        ]
    _run_compile(cmd, cc)
    return out_path


def main(argv: Optional[List[str]] = None) -> List[str]:
    parser = argparse.ArgumentParser(description="Compile native C shared libraries for SACD Studio.")
    parser.add_argument(
        "--target",
        choices=("host", "windows"),
        default="host",
        help="Target OS binary format (default: host).",
    )
    parser.add_argument(
        "--only",
        choices=("all", "sdm5", "audio_out"),
        default="all",
        help="Build only a specific native component.",
    )
    parser.add_argument(
        "--out-dir",
        default=os.path.join(REPO_ROOT, "bin"),
        help="Destination directory for compiled libraries (default: bin/).",
    )
    args = parser.parse_args(argv)
    eff_target = "windows" if (args.target == "windows" or sys.platform == "win32") else "host"

    built: List[str] = []
    if args.only in ("all", "sdm5"):
        built.append(build_sdm5(eff_target, args.out_dir))
    if args.only in ("all", "audio_out"):
        ao = build_audio_out(eff_target, args.out_dir)
        if ao:
            built.append(ao)
        elif args.only == "audio_out":
            raise RuntimeError("`--only audio_out` requires `--target windows` (or Windows host).")
    print("Built native libraries:", ", ".join(built))
    return built


if __name__ == "__main__":
    main()
