# Third-Party Notices & Licenses

SACD Studio itself is released under the **MIT License** (see [LICENSE](LICENSE)).
The Python package dependencies listed in `requirements.txt` use permissive open-source licenses, while optional or external CLI audio binaries invoked as standalone subprocesses carry their own respective upstream licenses below.

---

## Python Dependencies (`requirements.txt`)

| Component | License | Upstream Project |
| :--- | :--- | :--- |
| **NumPy** | BSD-3-Clause | https://github.com/numpy/numpy |
| **CustomTkinter** | MIT | https://github.com/TomSchimansky/CustomTkinter |
| **Pillow** | MIT-CMU | https://github.com/python-pillow/Pillow |
| **windnd** | MIT | https://github.com/cilame/windnd |

---

## External CLI Binaries (Fetched at Build/Runtime, Invoked via Subprocess)

These tools are **not checked into the Git repository**. They are fetched directly from their official upstream GitHub releases with SHA-256 verification by `scripts/fetch_tools.py` or installed via your system package manager.

### 1. `cladst` v0.1.0 — Direct Stream Transfer (DST) Encoder / Decoder
- **License:** GNU General Public License v3.0 (`GPL-3.0`)
- **Upstream Repository:** https://github.com/KyokoMiki/cladst
- **Usage in SACD Studio:** Executed out-of-process as a standalone CLI binary (`cladst.exe` / `cladst`) for optional lossless DST compression/decompression of DSD64 streams. Source code and prebuilt releases are available from the upstream repository under GPL-3.0.

### 2. `WavPack` (`wavpack` / `wvunpack`) v5.9.0 — Hybrid Lossless DSD Compressor
- **License:** BSD-3-Clause
- **Upstream Repository:** https://github.com/dbry/WavPack
- **Usage in SACD Studio:** Executed out-of-process as standalone CLI binaries for reading and writing lossless WavPack DSD (`.wv`) files.

### 3. `FFmpeg` (`ffmpeg` / `ffprobe` / `ffplay`) — Optional Audio Decoder/Encoder
- **License:** LGPL-2.1+ / GPL-2.0+ (depending on build configuration; e.g. Gyan / BtbN Windows Essentials GPL builds)
- **Upstream Project:** https://ffmpeg.org/
- **Usage in SACD Studio:** Invoked out-of-process for PCM transcoding (FLAC, WAV, DXD, ALAC, AIFF), EBU R128 / ReplayGain loudness scanning, and fallback playback. Not bundled inside this source repository; install via system PATH or via Tools & Settings.
