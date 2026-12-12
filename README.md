# SACD Studio v1.40 — Mastering & Archival Suite

[![Support on Ko-fi](https://img.shields.io/badge/Ko--fi-Support%20SACD%20Studio-FF5E5B?style=for-the-badge&logo=ko-fi&logoColor=white)](https://ko-fi.com/zgiachi)

A dark-studio desktop application (CustomTkinter GUI + full CLI) for legitimate **SACD ISO authoring**, **track extraction**, **ultrasonic spectrum / TT-DR14 / EBU R128 analysis**, **lossless DST shrinking & re-authoring**, **bit-exact DSD SHA-256 verification**, **2,064B DVD-ROM EDC validation**, and **bit-exact DoP v1.1 / WASAPI Exclusive / ASIO playback**.

---

## Core Capabilities
- **Authoring & Mastering DSP:** Create 2.0 Stereo, 4.0/5.0/5.1 Multichannel, or Dual-Area Scarlet Book SACD ISOs from `.dsf`, `.dff`, `.wv`, `.flac`, `.wav`, `.aiff`, `.m4a`, `.cue`, or lossless ISO track selections. Built-in C Sigma-Delta Modulator (`5th CRFB`, `5th Gentle`, `7th CRFB`, `8th CLANS`, plus custom JSON profiles) with FTZ/DAZ denormal protection and Mastering DSP controls: **Pre-SDM Lookahead Limiter & Soft-Clipper**, **HDCD 16-bit/44.1 kHz Auto-Decode Gate**, **IEC 60908 (50/15 us) CD De-Emphasis + CUE `FLAGS PRE`**, and **EBU R128 Target LUFS** normalization (`Album LUFS` or `Track LUFS`).
- **Workspace DSD Transcoder:** Dedicated Expert Workspace tab (`⇄ DSD Transcoder`) for batch transcoding DSD128/256/512 and hi-res PCM / HDCD / Pre-Emphasis sources into SACD-compliant DSD64 (`.dsf` or `.wv`).
- **Extraction & DSP:** Extract SACD ISOs to `.dsf`, `.dff`, `.wv`, `FLAC`, `WAV` (24-bit or 32-bit float), `DXD (352.8 kHz/24)`, `ALAC (.m4a)`, or `AIFF`, with selectable gain (`+0/+3/+6 dB`), ultrasonic LPF (`24/30/40 kHz`), true-peak Clip Guard & Soft-Clipper (`-0.1 dBFS`), Target LUFS (`Album`/`Track`), IEC 60908 de-emphasis, ITU BS.775 downmix, DC block, phase invert, CUE sheets, and ReplayGain 2.0 + `DYNAMIC_RANGE` tags.
- **Single-Instance Audition Player:** Thread-safe global single-instance playback engine (preventing overlapping concurrent playback streams across tracks and restarts) supporting **WASAPI Shared**, **WASAPI Exclusive**, **WASAPI DoP v1.1 (bit-exact DSD over PCM with unity gain lock)**, and native **Windows ASIO** (`audio_out.c`), plus Expert **A/B Master vs Raw** auditioning.
- **Archival Inspector & Batch Workflow:** ISO verification, canonical MSB-first DSD SHA-256/MD5 fingerprinting (`ISO == DSF == DFF == WV`), in-place Scarlet Book tag editor (`ISRC`, `Songwriter`, `Arranger`, `Cover Art`), DST shrink, 2064B→2048B conversion, unattended `.sacdbatch` queue, and auto-ingesting Watch Folder.

---

## Repository Architecture

```text
SACD-Studio/
├── main.py                        # CLI & desktop GUI entry point
├── gui.py                         # Compatibility launcher for sacd_studio.ui.main_window
├── sacd_studio/
│   ├── core/                      # ISO builder, extractor, reauthor, editor, DSD/DST/CUE/FLAC engines
│   ├── dsp/                       # C sigma-delta & EDC source (sdm5.c), mastering DSP, analyzer, loudness
│   ├── services/                  # Single-instance audio player + WASAPI/ASIO C backend (audio_out.c), MusicBrainz, settings, Watch Folder
│   └── ui/                        # CustomTkinter palette, tabs (Create, Extract, Inspect, Batch, Transcoder), dialogs, widgets, main window
├── scripts/
│   ├── build_native.py            # Build C shared libraries (sdm5 + Windows audio_out.dll)
│   └── fetch_tools.py             # Download & SHA-256 verify cladst and WavPack binaries
├── tests/                         # Automated verification suites (test_v120, test_v130, test_v140)
├── LICENSE                        # MIT License
└── THIRD_PARTY_LICENSES.md        # Upstream licenses (cladst GPL-3.0, WavPack BSD-3-Clause, FFmpeg, etc.)
```

*(Root compatibility shims are kept at top level so existing imports and scripts resolve cleanly while source code lives inside `sacd_studio/`.)*

---

## Building from Source & Development Setup

This repository intentionally stores **no precompiled binaries** (`.exe`, `.dll`, `.so`, `.dylib`). Build the native C libraries and fetch optional CLI dependencies cleanly in two steps:

### 1. Install Python Dependencies
```bash
pip install -r requirements.txt
pip install pytest   # for running tests
```

### 2. Compile Native C Libraries (`sdm5` + Windows `audio_out.dll`)
Requires GCC (`gcc` / MinGW-w64), Clang, or MSVC Build Tools:
```bash
python scripts/build_native.py
```
Outputs go into the gitignored `bin/` directory (`libsdm5.so` on Linux, `libsdm5.dylib` on macOS, `sdm5.dll` + `audio_out.dll` on Windows). If the native SDM library is not built yet, SACD Studio automatically falls back to pure-Python NumPy modulation.

### 3. Fetch Verified External CLI Tools (`cladst`, `wavpack`/`wvunpack`)
```bash
python scripts/fetch_tools.py
```
Downloads official release archives into `bin/` and enforces SHA-256 verification prior to extraction.
On Linux/macOS you can alternatively install `wavpack`, `wvunpack`, and `ffmpeg`/`ffprobe`/`ffplay` via your OS package manager (`apt install wavpack ffmpeg` or `brew install wavpack ffmpeg`). On Windows, `FFmpeg` can also be installed directly from **Tools & Settings → Download FFmpeg**.

### 4. Run Application & Tests
```bash
# Launch Desktop GUI
python main.py

# CLI Help / Toolchain Diagnostics
python main.py check-tools

# Run full pytest suite
pytest -v
```

---

## Windows SmartScreen & Checksum Verification

The portable `SACD.Studio.exe` distributed on GitHub Releases is built directly from this repository via GitHub Actions, but is not signed with a paid Authenticode certificate. As a result, Windows Defender SmartScreen may show **"Windows protected your PC"** on first launch.

1. **Verify the file hash** against `SACD.Studio.exe.sha256` from the GitHub Release:
   ```powershell
   Get-FileHash .\SACD.Studio.exe -Algorithm SHA256
   ```
2. **Allow execution:**
   - In the SmartScreen prompt: click **More info** → **Run anyway**, **or**
   - Right-click `SACD.Studio.exe` → **Properties** → check **Unblock** → **Apply / OK**, **or**
   - In PowerShell: `Unblock-File -Path ".\SACD.Studio.exe"`
3. *(Optional)* You can also inspect the source and run directly via `python main.py`.

---

## Disclaimer & Intended Use

**SACD Studio** is intended strictly for **legitimate Super Audio CD authoring from user-owned masters (PCM/DSD)** and **personal archival / format preservation**.
It contains **no copy-protection circumvention, DRM bypass, cryptography keys, or hardware/console exploit mechanisms** (such as PS3/Blu-ray dumping or proprietary decryption routines), and works exclusively with unencrypted Scarlet Book `.iso` images and standard audio formats. Users are responsible for complying with applicable copyright laws.

---

## Support the Project

If you find SACD Studio useful, you can support its development on Ko-fi:

- **Ko-fi:** [https://ko-fi.com/zgiachi](https://ko-fi.com/zgiachi)

---

## License

- SACD Studio source code: **MIT License** — see [LICENSE](LICENSE).
- External third-party tools and libraries: see [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).
