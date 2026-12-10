# SACD Studio v1.20 — Mastering & Archival Suite

A modern dark-studio Windows application (GUI + CLI) for **SACD ISO authoring**, **extraction**, **loudness / true-peak mastering**, **inspection & verification**, **in-place Scarlet Book metadata editing**, **DST shrinking / 2064B→2048B conversion**, and **unattended batch queue processing**.

## What's New in v1.20
- **Create SACD ISO:**
  - Supports **Stereo (2.0)** (`TWOCHTOC`), **Multichannel (4.0 / 5.0 / 5.1)** (`MULCHTOC`), and **Dual-Area (Stereo + Multichannel)** SACD ISOs from `.dsf`, `.dff`, `.wv`, `.flac`, `.wav`, and `.cue` sheets.
  - **Multi-Order DSD Modulator & Dither (`sdm5.dll`):** Selectable **5th-Order CRFB**, **5th-Order Gentle Rolloff**, and **7th-Order CRFB Mastering** modulators paired with **TPDF**, **RPDF**, **Shaped TPDF**, or **None** dither.
  - **DSD128/256/512 Downsampling Quality Presets:** Choose **Fast**, **Balanced (SoXR / Blackman FIR)**, or **Archival (Maximum Precision SoXR / Kaiser FIR)**.
  - **Gapless Authoring, Equal-Power Crossfade & `INDEX 00` Pre-Gaps:** Sample-accurate gapless frame/SDM continuity across tracks, optional equal-power PCM crossfades, and per-track pre-gap support (from `.cue` `PREGAP`/`INDEX 00` or Track Editor).
  - Full Scarlet Book metadata including **per-track ISRC codes** (`SACD_IGL`), **Songwriter** (`0x03`), and **Arranger** (`0x05`) in `SACDTTxt`, plus **DST Lossless Compression** via bundled `cladst.exe`.
- **Extract SACD ISO:**
  - Extracts any SACD ISO (**2,048B** or **2,064B** sectors, **Plain DSD** or **DST-compressed**, Stereo or Multichannel) to **`.dsf`**, **`.dff`**, **`.wv`**, **24-bit `.flac`**, or **24-bit `.wav`**.
  - **EBU R128 Loudness, True-Peak Scanner & Clip Guard:** Per-track LUFS & dBTP scanning, selectable **+0 / +3 / +6 dB** gain, **24 / 30 / 40 kHz** (or Off) ultrasonic LPF, plus **`-0.1 dBFS Limiter`** or **`Auto-Safe Gain`** clip protection.
  - **ReplayGain 2.0 Tagging:** Automatic Track + Album `REPLAYGAIN_*` Vorbis comments (`.flac`) and APEv2 tags (`.wv`).
  - **Dynamic Filename & Folder Templates** (`{album_artist} - {album} ({year})/{track:02d} - {title}`) with traversal protection and self-contained subfolder `.cue` placement.
  - **Embedded FLAC CUE Sheets & Single-File Gapless Album Mode:** Embed RFC 9639 `METADATA_BLOCK_CUESHEET` + `CUESHEET` Vorbis comment and extract an entire area as a single gapless image + CUE.
  - **Quick Audition Player:** Integrated track preview player inside Extractor and Inspector views.
- **ISO Inspector, In-Place Editor, Verifier & Converter (3rd Tab):**
  - Inspects Scarlet Book version, `2048B`/`2064B` sector layout, DST vs Plain DSD average bitrate, pre-gaps, ISRC map, integrity verification across all sectors/frames, and archival `info.txt` export (with optional loudness summary).
  - **In-Place Metadata & Cover Art Editor:** Update Disc & Track Scarlet Book tags (`SACDMTOC`, `SACDText`, `SACD_IGL`, `SACDTTxt`) directly inside `2048B` or `2064B` ISOs (with automatic DVD-ROM EDC checksum updates) without touching audio sectors.
  - **1-Click `2,064B → 2,048B` Raw ISO Cleaner** and **1-Click DST Compress / Area Strip**.
- **Batch Queue, Portable Toolchain & Auto-Updates:**
  - Queue Author, Extract, Shrink, and `2064→2048` jobs unattended with full DSP/Clip-Guard/ReplayGain options.
  - **Tools & Settings (`settings.json`):** Binary diagnostics, **1-click Windows FFmpeg Downloader** into `bin/`, portable defaults, and GitHub Release update checker.

## Running
- Launch portable `SACD Studio.exe` (`cladst.exe`, `sdm5.dll`, `wavpack.exe`, and `wvunpack.exe` are bundled inside).
- Use **Tools & Settings → Download FFmpeg (Win)** (or place `ffmpeg.exe` / `ffprobe.exe` / `ffplay.exe` in `bin\` or on `PATH`) for FLAC/WAV conversion, EBU R128/ReplayGain scanning, and Quick Audition playback.

