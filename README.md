# SACD Studio v1.30 — Mastering & Archival Suite

A modern dark-studio Windows application (GUI + CLI) for **SACD ISO authoring**, **extraction**, **loudness / TT-DR14 / spectrum analysis**, **Bit-Exact integrity & 2,064B EDC verification**, **in-place Scarlet Book metadata editing**, **DST shrinking / 2064B→2048B conversion**, **lossless ISO-to-ISO compilation**, and **unattended Watch Folder batch processing**.

## Basic Mode vs Expert Mode
- **Basic Mode (Default):** Clean, distraction-free UI focused on standard **Create SACD ISO** and **Extract SACD ISO** workflows (DSF/DFF/WV/FLAC/WAV + Gain/LPF).
- **Expert Mode (1-Click Sidebar Toggle):** Unlocks the full mastering & archival suite — **ISO Inspector / Verifier / Shrink**, **Batch Queue & Watch Folder**, **Direct DSD128+ Transcoder**, **Ultrasonic Spectrum + DR14 Analyzer**, **Online MusicBrainz + Cover Art Lookup**, **8th-Order CLANS & Custom SDM JSON**, **DXD / 32-bit float WAV / ALAC / AIFF**, **ITU BS.775 Downmix + DSP Filters**, **A/B Mastering Audition**, and **Multi-Core Worker Pool**.

## What's New in v1.30
- **Visual Spectrum & Dynamic Range Analyzer (`analyzer.py` / `loudness.py`):** Interactive `0–120 kHz` Welch FFT spectrum, dual waveform envelope + clip markers, `TT-DR / DR14` & crest factor metering, PNG chart export, and **SDM Noise-Shaping Curve Overlay** (`5th` vs `5th Gentle` vs `7th` vs `8th CLANS`).
- **8th-Order CLANS & Custom SDM JSON Profiles (`sdm5.dll`):** Selectable **8th-Order CLANS CRFB**, plus user-loadable JSON coefficient profiles (orders `3–8`) with zero-delay state feedback.
- **Mastering Codecs & PCM DSP:** Extract to **DXD (352.8 kHz / 24-bit WAV)**, **32-bit float WAV**, **Apple Lossless (`.m4a` ALAC)**, and **24-bit AIFF**; author from `.aiff`/`.m4a`; apply **ITU-R BS.775 `5.1/5.0/4.0 → 2.0` downmix** (extract & Auto Dual-Area build), **4 Hz DC Blocker**, **180° Phase Invert**, and **Channel Remap** (`Swap L/R`, `ITU → SMPTE`), plus automatic `DYNAMIC_RANGE` tags alongside ReplayGain 2.0.
- **Direct DSD128/256/512 → DSD64 Transcoder:** Dedicated dialog and CLI (`main.py transcode`) outputting `.dsf` or `.wv` directly.
- **Archival Verification, Fingerprinting & Linting:** Bit-exact canonical MSB-first DSD **SHA-256 & MD5 fingerprints** matching identically across `SACD ISO ↔ DSF ↔ DFF ↔ WV`, C-accelerated full **2,064B DVD-ROM EDC** verification, and deep **Scarlet Book Linter** (ISRC format, DST bitrate ceiling, and digital silence checks).
- **Lossless ISO-to-ISO Track Compilation & MusicBrainz Lookup:** Import tracks losslessly (including DST passthrough) from existing SACD ISOs to compile new ISOs, reorder by drag-and-drop, and auto-fill tags + front cover art from MusicBrainz / Cover Art Archive.
- **Multi-Core Pool, A/B Audition, Watch Folder & Verified Updater:** Multi-core worker pool, instant **A/B Master vs Raw** audition toggle, `.sacdbatch` queue persistence, auto-ingesting **Watch Folder**, keyboard shortcuts (`Space`, `Ctrl+O`, `Ctrl+S`, `Del`), and **1-click SHA-256 verified Windows self-updater**.

## CLI Usage
Run `SACD Studio` / `python main.py` with subcommands:
`build`, `extract`, `inspect`, `shrink`, `edit-meta`, `clean2048`, `transcode`, `analyze`, `lookup`, `watch`, `check-tools`.

## Running
- Launch portable `SACD Studio.exe` (`cladst.exe`, `sdm5.dll`, `wavpack.exe`, and `wvunpack.exe` are bundled inside).
- Use **Tools & Settings → Download FFmpeg (Win)** (or place `ffmpeg.exe` / `ffprobe.exe` / `ffplay.exe` in `bin\` or on `PATH`) for FLAC/WAV/DXD/ALAC/AIFF conversion, EBU R128/DR14 scanning, Spectrum PNG plots, and Quick Audition playback.
