"""
CLI entry point for SACD Studio v1.20 (Build + Extract + Inspect/Verify + Shrink + Edit-Meta + Clean2048).

Build Usage:
    python main.py -o output.iso [--dst] [--sdm-order 7th] [--sdm-dither shaped] [--dsd-preset archival] track1.dsf track2.wav
    python main.py -o output.iso album.cue
    python main.py -o hybrid.iso stereo1.flac --mch mch1.wv

Extract Usage:
    python main.py extract album.iso -o output_dir --format dsf --cue
    python main.py extract album.iso -o output_dir --format flac --rate 88200 --gain 6 --lpf 30000 --limiter limiter --replaygain --embed-cue --single-file

Inspect / Verify Usage:
    python main.py inspect album.iso --verify --loudness --report info.txt

Edit Metadata In-Place Usage:
    python main.py edit-meta album.iso --title "New Album" --artist "Artist" --year 2026

Clean Raw 2064B ISO -> 2048B Usage:
    python main.py clean2048 raw_2064.iso -o clean_2048.iso

Shrink / Re-author Usage:
    python main.py shrink album.iso -o album_dst.iso --dst
    python main.py shrink album.iso -o album_stereo.iso --strip-mch

Toolchain Check Usage:
    python main.py check-tools
"""

import argparse
import os
import sys

from dsd_reader import probe_cue_tracks, probe_dsd_track
from sacd_builder import build_sacd_iso
from sacd_editor import convert_2064_to_2048_iso, patch_sacd_iso_metadata
from sacd_extractor import (
    DEFAULT_FILENAME_TEMPLATE,
    extract_sacd_tracks,
    format_iso_info_report,
    inspect_sacd_iso,
    scan_sacd_area_loudness,
    verify_sacd_iso,
)
from sacd_reauthor import reauthor_sacd_iso
from tools_manager import APP_VERSION, check_tools_status


def _probe_list(paths):
    tracks = []
    for path in paths:
        if not os.path.isfile(path):
            print(f"Error: File not found: {path}", file=sys.stderr)
            sys.exit(1)
        if os.path.splitext(path)[1].lower() == ".cue":
            cue_trks = probe_cue_tracks(path)
            for t in cue_trks:
                print(f"CUE {os.path.basename(path)} ({t.channels}ch) -> {t.title}")
            tracks.extend(cue_trks)
        else:
            trk = probe_dsd_track(path)
            meta_info = f"{trk.title}" + (f" - {trk.artist}" if trk.artist else "")
            print(f"Loaded {os.path.basename(path)} ({trk.channels}ch) -> {meta_info}")
            tracks.append(trk)
    return tracks


def _run_extract(argv):
    parser = argparse.ArgumentParser(prog="main.py extract", description="Extract tracks from an SACD ISO image.")
    parser.add_argument("iso", help="Input SACD .iso file")
    parser.add_argument("-o", "--output", required=True, help="Output directory")
    parser.add_argument("-f", "--format", choices=["dsf", "dff", "wv", "flac", "wav"], default="dsf", help="Output format")
    parser.add_argument("--area", choices=["auto", "stereo", "mch"], default="auto", help="Which SACD area to extract")
    parser.add_argument("--rate", type=int, default=88200, help="PCM sample rate for flac/wav (default: 88200)")
    parser.add_argument("--gain", type=float, choices=[0, 3, 6], default=0, help="PCM gain boost in dB (+0/+3/+6) for flac/wav")
    parser.add_argument("--lpf", type=int, choices=[0, 24000, 30000, 40000], default=0, help="Ultrasonic LPF cutoff in Hz (0=off, 24000, 30000, 40000)")
    parser.add_argument("--limiter", choices=["off", "limiter", "auto_safe"], default="off", help="True-peak clip protection for flac/wav")
    parser.add_argument("--template", default=DEFAULT_FILENAME_TEMPLATE, help="Dynamic output filename/subfolder template")
    parser.add_argument("--replaygain", action="store_true", help="Write ReplayGain 2.0 track + album tags (.flac/.wv)")
    parser.add_argument("--cue", action="store_true", help="Generate a .cue sheet in the output directory")
    parser.add_argument("--embed-cue", action="store_true", help="Embed CUESHEET metadata in extracted .flac files")
    parser.add_argument("--single-file", action="store_true", help="Extract entire area as a single gapless image + CUE")
    args = parser.parse_args(argv)

    disc = inspect_sacd_iso(args.iso)
    print(f"ISO: {disc.album_title} — {disc.album_artist} ({disc.sector_size}B/sector, {len(disc.areas)} area(s))")
    if not disc.areas:
        print("Error: No playable audio areas found in ISO.", file=sys.stderr)
        sys.exit(1)

    area = disc.areas[0]
    if args.area == "stereo":
        area = next((a for a in disc.areas if not a.is_multichannel), area)
    elif args.area == "mch":
        area = next((a for a in disc.areas if a.is_multichannel), area)

    print(f"Extracting {area.name} ({'DST' if area.is_dst else 'Plain DSD'}, {len(area.tracks)} track(s)) -> .{args.format}")
    extract_sacd_tracks(
        disc=disc,
        area=area,
        tracks=area.tracks,
        output_dir=args.output,
        fmt=args.format,
        pcm_rate=args.rate,
        generate_cue=args.cue,
        progress_cb=lambda i, tot, msg: print(f"  [{i}/{tot}] {msg}"),
        pcm_gain_db=args.gain,
        pcm_lpf_hz=(args.lpf or None),
        limiter_mode=args.limiter,
        filename_template=args.template,
        write_replaygain=args.replaygain,
        embed_cue=args.embed_cue,
        single_file_album=args.single_file,
    )
    print("Done.")


def _run_inspect(argv):
    parser = argparse.ArgumentParser(prog="main.py inspect", description="Inspect and optionally verify an SACD ISO image.")
    parser.add_argument("iso", help="Input SACD .iso file")
    parser.add_argument("--verify", action="store_true", help="Verify sector and frame integrity across all areas")
    parser.add_argument("--loudness", action="store_true", help="Scan EBU R128 loudness and True Peak across all areas")
    parser.add_argument("--report", default=None, help="Export full info.txt report to this path")
    args = parser.parse_args(argv)

    disc = inspect_sacd_iso(args.iso)
    report = None
    if args.verify:
        report = verify_sacd_iso(disc, progress_cb=lambda i, tot, msg: print(f"  [{i}/{tot}] {msg}"))
    loudness_results = None
    if args.loudness:
        loudness_results = {}
        for a_idx, area in enumerate(disc.areas):
            stats, _alb_g, _alb_p = scan_sacd_area_loudness(
                disc, area, area.tracks,
                progress_cb=lambda i, tot, msg: print(f"  [{i}/{tot}] {msg}"),
            )
            for trk, li in zip(area.tracks, stats):
                loudness_results[(a_idx, trk.index)] = li
    text = format_iso_info_report(disc, verify_report=report, loudness_results=loudness_results)
    print(text)
    if args.report:
        with open(args.report, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"Saved report to {args.report}")
    if report is not None and not report.passed:
        sys.exit(2)


def _run_shrink(argv):
    parser = argparse.ArgumentParser(prog="main.py shrink", description="Shrink (DST compress) or strip areas of an SACD ISO.")
    parser.add_argument("iso", help="Input SACD .iso file")
    parser.add_argument("-o", "--output", required=True, help="Output .iso file path")
    parser.add_argument("--dst", dest="use_dst", action="store_true", default=True, help="Apply DST lossless compression (default)")
    parser.add_argument("--no-dst", dest="use_dst", action="store_false", help="Output uncompressed Plain DSD")
    parser.add_argument("--strip-mch", action="store_true", help="Strip Multichannel area (keep Stereo 2.0 only)")
    parser.add_argument("--strip-stereo", action="store_true", help="Strip Stereo 2.0 area (keep Multichannel only)")
    args = parser.parse_args(argv)

    if args.strip_mch and args.strip_stereo:
        parser.error("Cannot specify both --strip-mch and --strip-stereo.")

    summary = reauthor_sacd_iso(
        src_iso_path=args.iso,
        out_iso_path=args.output,
        keep_stereo=not args.strip_stereo,
        keep_mch=not args.strip_mch,
        use_dst=args.use_dst,
        progress_cb=lambda i, tot, msg: print(f"  [{i}/{tot}] {msg}"),
    )
    src_mb = summary["src_size"] / (1024 * 1024)
    out_mb = summary["out_size"] / (1024 * 1024)
    print(f"Done: {args.output} ({src_mb:.2f} MB -> {out_mb:.2f} MB, {summary['saved_pct']:.1f}% saved)")


def _run_edit_meta(argv):
    parser = argparse.ArgumentParser(prog="main.py edit-meta", description="Patch Scarlet Book metadata in-place in a 2048B or 2064B SACD ISO.")
    parser.add_argument("iso", help="SACD .iso file to edit in-place")
    parser.add_argument("--title", default=None, help="New album title")
    parser.add_argument("--artist", default=None, help="New album artist")
    parser.add_argument("--catalog", default=None, help="New catalog number (max 16 chars)")
    parser.add_argument("--year", type=int, default=None, help="New release year")
    parser.add_argument("--genre", default=None, help="New album genre")
    parser.add_argument("--publisher", default=None, help="New publisher")
    parser.add_argument("--copyright", dest="copyright_str", default=None, help="New copyright notice")
    parser.add_argument("--cover", default=None, help="Optional cover image path to save beside the ISO")
    args = parser.parse_args(argv)

    updated = patch_sacd_iso_metadata(
        iso_path=args.iso,
        album_title=args.title,
        album_artist=args.artist,
        catalog=args.catalog,
        year=args.year,
        genre=args.genre,
        publisher=args.publisher,
        copyright_str=args.copyright_str,
        cover_path=args.cover,
    )
    print(f"Updated in-place: '{updated.album_title}' by '{updated.album_artist}' ({updated.year}) [{updated.sector_size}B/sector]")


def _run_clean2048(argv):
    parser = argparse.ArgumentParser(prog="main.py clean2048", description="Convert a raw 2,064-byte SACD ISO to a clean 2,048-byte Scarlet Book ISO.")
    parser.add_argument("iso", help="Input raw 2,064-byte/sector .iso file")
    parser.add_argument("-o", "--output", required=True, help="Output clean 2,048-byte/sector .iso file")
    args = parser.parse_args(argv)

    res = convert_2064_to_2048_iso(
        src_iso_path=args.iso,
        out_iso_path=args.output,
        progress_cb=lambda i, tot, msg: print(f"  [{i}/{tot}] {msg}"),
    )
    saved_mb = res["saved_bytes"] / (1024 * 1024)
    print(f"Done: {args.output} ({res['sectors_converted']:,} sectors converted, {saved_mb:.2f} MB stripped)")


def _run_check_tools(_argv):
    print(f"SACD Studio v{APP_VERSION} — Toolchain Diagnostics")
    print("-" * 78)
    for item in check_tools_status():
        print(f"  {item['name']:10s} | {item['status']:28s} | {item['path']}")


def _run_build(argv):
    parser = argparse.ArgumentParser(
        description="Build a Stereo, Multichannel, or Dual-Area SACD ISO from .dsf, .dff, .wv, .flac, .wav, or .cue files."
    )
    parser.add_argument("inputs", nargs="*", help="Input audio or .cue files (auto-routed to Stereo or Multichannel)")
    parser.add_argument("--mch", nargs="+", default=[], help="Explicit Multichannel (4/5/6ch) input files for Area 2")
    parser.add_argument("-o", "--output", required=True, help="Output .iso file path")
    parser.add_argument("--title", default=None, help="Album title (defaults to embedded metadata)")
    parser.add_argument("--artist", default=None, help="Album artist (defaults to embedded metadata)")
    parser.add_argument("--year", type=int, default=None, help="Release year (defaults to embedded metadata)")
    parser.add_argument("--genre", default=None, help="Album genre (defaults to embedded metadata)")
    parser.add_argument("--publisher", default="", help="Album publisher")
    parser.add_argument("--copyright", dest="copyright_str", default="", help="Album copyright")
    parser.add_argument("--catalog", default="SACD-0001", help="Catalog number (max 16 chars)")
    parser.add_argument("--dst", action="store_true", help="Enable lossless DST compression (via cladst)")
    parser.add_argument("--sdm-order", choices=["5th", "5th_gentle", "7th"], default="5th", help="DSD sigma-delta modulator order")
    parser.add_argument("--sdm-dither", choices=["tpdf", "rpdf", "shaped", "none"], default="tpdf", help="SDM dither mode")
    parser.add_argument("--dsd-preset", choices=["fast", "balanced", "archival"], default="balanced", help="PCM/DSD128+ mastering filter quality")
    parser.add_argument("--no-gapless", dest="gapless", action="store_false", default=True, help="Disable gapless frame/SDM continuity")
    parser.add_argument("--crossfade", type=float, default=0.0, help="Equal-power PCM crossfade duration in seconds")
    args = parser.parse_args(argv)

    if not args.inputs and not args.mch:
        parser.error("Provide at least one input file (positional or via --mch).")

    primary_tracks = _probe_list(args.inputs)
    mch_tracks = _probe_list(args.mch)

    all_tracks = primary_tracks + mch_tracks
    album_title = args.title or next((t.album for t in all_tracks if t.album), "SACD Album")
    album_artist = args.artist or next((t.album_artist or t.artist for t in all_tracks if t.album_artist or t.artist), "Unknown Artist")
    year = args.year or next((t.year for t in all_tracks if t.year), 2026)
    genre = args.genre if args.genre is not None else next((t.genre for t in all_tracks if t.genre), "")

    mode_str = "DST-compressed" if args.dst else "Uncompressed DSD64"
    print(
        f"Building {mode_str} SACD ISO ({args.sdm_order}/{args.sdm_dither}, {args.dsd_preset}): "
        f"'{album_title}' by '{album_artist}' ({year}) -> {args.output}"
    )
    build_sacd_iso(
        tracks=primary_tracks if primary_tracks else None,
        mch_tracks=mch_tracks if mch_tracks else None,
        output_iso_path=args.output,
        album_title=album_title,
        album_artist=album_artist,
        catalog=args.catalog,
        year=year,
        genre=genre,
        publisher=args.publisher,
        copyright_str=args.copyright_str,
        use_dst=args.dst,
        progress_cb=lambda i, tot, msg: print(f"  [{i}/{tot}] {msg}"),
        gapless=args.gapless,
        crossfade_sec=args.crossfade,
        sdm_order=args.sdm_order,
        sdm_dither=args.sdm_dither,
        dsd_preset=args.dsd_preset,
    )
    print("Done.")


def main():
    cmd = sys.argv[1].lower() if len(sys.argv) > 1 else ""
    if cmd == "extract":
        _run_extract(sys.argv[2:])
    elif cmd == "inspect":
        _run_inspect(sys.argv[2:])
    elif cmd == "shrink":
        _run_shrink(sys.argv[2:])
    elif cmd == "edit-meta":
        _run_edit_meta(sys.argv[2:])
    elif cmd == "clean2048":
        _run_clean2048(sys.argv[2:])
    elif cmd == "check-tools":
        _run_check_tools(sys.argv[2:])
    elif cmd == "build":
        _run_build(sys.argv[2:])
    else:
        _run_build(sys.argv[1:])


if __name__ == "__main__":
    main()
