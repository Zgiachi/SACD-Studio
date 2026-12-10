# SACD Studio v1.10 — Mastering & Archival Suite

A modern dark-studio Windows application (GUI + CLI) for **SACD ISO authoring**, **extraction**, **inspection/verification**, **1-click DST shrinking / area stripping**, and **batch queue processing**.

## Features
- **Create SACD ISO:**
  - Supports **Stereo (2.0)** (`TWOCHTOC`), **Multichannel (4.0 / 5.0 / 5.1)** (`MULCHTOC`), and **Dual-Area (Stereo + Multichannel)** SACD ISOs.
  - Accepts **DSD64/128/256/512** (`.dsf`, `.dff`, WavPack `.wv`), **PCM** (`.flac`, `.wav`), and **`.cue`** sheets.
  - Full Scarlet Book metadata including **per-track ISRC codes** (`SACD_IGL`), **Songwriter** (`0x03`), and **Arranger** (`0x05`) in `SACDTTxt`, plus ID3v2/DIIN/APEv2/FFprobe tag import.
  - Optional **DST Lossless Compression** (powered by bundled `cladst.exe`).
- **Extract SACD ISO:**
  - Inspects and extracts any SACD ISO (**2,048-byte** or **2,064-byte** sectors, **Plain DSD** or **DST-compressed**, Stereo or Multichannel).
  - Exports to **`.dsf`** (with ID3v2 tags including ISRC/Songwriter/Arranger), **`.dff`**, **`.wv`**, **24-bit `.flac`**, or **24-bit `.wav`** (44.1 / 88.2 / 96 / 176.4 kHz).
  - **DSD → PCM Mastering Controls:** Selectable **+0 / +3 / +6 dB** gain boost and **24 / 30 / 40 kHz** (or Off) ultrasonic low-pass filter.
- **ISO Inspector, Integrity Verifier & Shrink (3rd Tab):**
  - Inspects Scarlet Book version, 2048B/2064B sector layout, DST vs Plain DSD average bitrate, and full Track LSN + ISRC map.
  - Verifies sector and audio frame integrity across all areas and exports an archival `info.txt` report.
  - **1-Click ISO Shrink / Re-authoring:** Losslessly DST-compress uncompressed ISOs (~50% smaller) or strip Stereo / Multichannel areas while preserving all metadata and ISRC codes.
- **Batch Queue (4th Tab):**
  - Queue multiple album folders or ISOs to author, extract, or shrink unattended in a single run.

## Running
- Launch `SACD Studio.exe` (self-contained portable Windows executable with Python, CustomTkinter, `wvunpack.exe`, `wavpack.exe`, `sdm5.dll`, and `cladst.exe` bundled inside).
- For `.flac` / `.wav` PCM input or output, install **FFmpeg** on your `PATH` (or place `ffmpeg.exe` & `ffprobe.exe` in a `bin\` folder next to the `.exe`).
