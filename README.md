# SACD Studio (SACD ISO Builder & Extractor)

A modern dark-studio Windows application (GUI + CLI) for **SACD ISO authoring** and **SACD ISO extraction**.

## Features
- **Create SACD ISO:**
  - Supports **Stereo (2.0)** (`TWOCHTOC`), **Multichannel (4.0 / 5.0 / 5.1)** (`MULCHTOC`), and **Dual-Area (Stereo + Multichannel)** SACD ISOs.
  - Accepts **DSD64** (`.dsf`, `.dff`, WavPack `.wv`) and **PCM** (`.flac`, `.wav` — automatically resampled to 2.8224 MHz and sigma-delta modulated to 1-bit DSD64).
  - Automatic metadata import (ID3v2, DSDIFF `DIIN`, APEv2, Vorbis/FLAC/WAV tags) with per-track metadata editor.
  - Optional **DST Lossless Compression** (powered by bundled `cladst.exe`).
- **Extract SACD ISO:**
  - Inspects and extracts any SACD ISO (**2,048-byte** or **2,064-byte** sectors, **Plain DSD** or **DST-compressed**, Stereo or Multichannel).
  - Exports to **`.dsf`** (with ID3v2 tags), **`.dff`**, **24-bit `.flac`**, or **24-bit `.wav`** (selectable 44.1 / 88.2 / 96 / 176.4 kHz).

## Running
- Launch `SACD ISO Builder.exe` (self-contained with Python, CustomTkinter, `wvunpack.exe`, and `cladst.exe` bundled inside).
- For `.flac` / `.wav` PCM input or output, install **FFmpeg** on your `PATH` (or place `ffmpeg.exe` & `ffprobe.exe` in a `bin\` folder next to the `.exe`).
