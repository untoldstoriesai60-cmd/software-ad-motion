#!/usr/bin/env python3
"""Decode a reference ad without resampling its presentation timestamps.

Usage: python analyze_video.py reference.mp4 --out study
Writes reference.json, every decoded PNG, contact-sheet pages, an estimated
palette, and candidate cut boundaries. Requires FFmpeg/ffprobe, Pillow, numpy.
The shot/asset/property specification is completed by the agent from the images;
cut and palette heuristics are not recovered source design values.

Workflow adapted from Motion2Code (MIT, 2026 Lovis Odin); see
../references/licenses/Motion2Code.txt and ../references/upstream.md.
"""
from __future__ import annotations

import argparse
from collections import Counter
from fractions import Fraction
import json
import math
from pathlib import Path
import shutil
import statistics
import subprocess
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from motion_common import MATRIX_CHOICES, RANGE_CHOICES, decode_color_plan


def command(args: list[str]) -> str:
    result = subprocess.run(args, capture_output=True, text=True, check=False)
    if result.returncode:
        raise RuntimeError(f"{args[0]} failed: {result.stderr[-4000:]}")
    return result.stdout


def number(value, default=None):
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except (ValueError, TypeError):
        return default


def ratio(value):
    try:
        result = Fraction(str(value).replace(":", "/"))
        return result if result > 0 else None
    except (ValueError, ZeroDivisionError):
        return None


def inspect_video(path: Path, assume_matrix: str | None = None, assume_range: str | None = None) -> tuple[dict, list[dict]]:
    data = json.loads(command([
        "ffprobe", "-v", "error", "-show_streams", "-show_format",
        "-of", "json", str(path),
    ]))
    video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    if video is None:
        raise ValueError("The source has no video stream.")
    if video.get("color_transfer") in {"smpte2084", "arib-std-b67"}:
        raise ValueError("HDR source detected. Produce a declared SDR working reference first; do not silently tone-map.")
    sar = ratio(video.get("sample_aspect_ratio", "1:1")) or Fraction(1)
    if sar != 1:
        raise ValueError(f"Non-square pixels ({sar}). Normalize display geometry explicitly before strict comparison.")
    raw = json.loads(command([
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_frames",
        "-show_entries", "frame=best_effort_timestamp_time,pts_time,pkt_duration_time,duration_time",
        "-of", "json", str(path),
    ])).get("frames", [])
    if not raw:
        raise ValueError("No decoded video frames were found.")
    times = []
    for index, frame in enumerate(raw):
        t = number(frame.get("best_effort_timestamp_time"), number(frame.get("pts_time")))
        if t is None:
            raise ValueError(f"Frame {index} has no usable presentation timestamp; cannot claim full temporal coverage.")
        times.append(t)
    start = times[0]
    times = [t - start for t in times]
    deltas = [b - a for a, b in zip(times, times[1:])]
    if any(dt <= 0 for dt in deltas):
        raise ValueError("Repeated or decreasing frame timestamps. Normalize and document the reference explicitly.")
    fps = ratio(video.get("avg_frame_rate")) or ratio(video.get("r_frame_rate"))
    if fps is None and deltas:
        fps = Fraction(1 / statistics.median(deltas)).limit_denominator(100000)
    if fps is None:
        raise ValueError("Cannot infer a valid nominal frame rate.")
    tick = float(ratio(video.get("time_base")) or Fraction(1, 1000000))
    last_duration = number(raw[-1].get("duration_time"), number(raw[-1].get("pkt_duration_time")))
    last_duration_estimated = not last_duration or last_duration <= 0
    if last_duration_estimated:
        stream_duration = number(video.get("duration"))
        remainder = stream_duration - times[-1] if stream_duration is not None else None
        median = statistics.median(deltas) if deltas else float(1 / fps)
        last_duration = remainder if remainder and 0 < remainder <= median * 4 else median
    duration = times[-1] + last_duration
    tolerance = max(2e-6, tick * 1.1)
    cfr = all(abs(t - i / float(fps)) <= tolerance for i, t in enumerate(times))
    color_plan = decode_color_plan(video, assume_matrix, assume_range)
    frames = [
        {"index": i, "time": t, "duration": deltas[i] if i < len(deltas) else last_duration,
         "file": f"frames/{i:06d}.png"}
        for i, t in enumerate(times)
    ]
    info = {
        "schema_version": 1, "kind": "decoded-reference", "source": path.name,
        "fps": str(fps), "duration": duration, "frame_count": len(frames),
        "original_start_time": start, "variable_frame_rate": not cfr,
        "timestamp_tolerance": tolerance,
        "last_frame_duration_estimated": last_duration_estimated,
        "coded_width": video.get("width"), "coded_height": video.get("height"),
        "codec": video.get("codec_name"),
        "source_color": {k: video.get(k) for k in ("pix_fmt", "color_space", "color_transfer", "color_primaries", "color_range")},
        "decode_color": color_plan,
        "audio": [
            {k: s.get(k) for k in ("index", "codec_name", "sample_rate", "channels", "start_time", "duration")}
            for s in data.get("streams", []) if s.get("codec_type") == "audio"
        ],
        "normalization": {
            "timestamps": "first video PTS becomes zero; all relative PTS retained",
            "geometry": "FFmpeg autorotation; square pixels; no crop or resize",
            "pixels": "FFmpeg RGB24 PNG through the explicit decode_color conversion; source compression can affect comparison",
            "resampled": False,
        },
        "frames": frames,
    }
    return info, raw


def make_sheet(items: list[dict], out: Path, name: str, columns: int = 4):
    tile_w, tile_h, caption = 280, 180, 26
    rows = math.ceil(len(items) / columns)
    sheet = Image.new("RGB", (columns * tile_w, rows * (tile_h + caption)), "#141820")
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default()
    for index, item in enumerate(items):
        x, y = (index % columns) * tile_w, (index // columns) * (tile_h + caption)
        with Image.open(out / item["file"]) as frame:
            thumb = frame.convert("RGB")
            thumb.thumbnail((tile_w - 8, tile_h - 8), Image.Resampling.LANCZOS)
            sheet.paste(thumb, (x + (tile_w - thumb.width) // 2, y + (tile_h - thumb.height) // 2))
        draw.text((x + 8, y + tile_h + 4), f"#{item['index']}  {item['time']:.6f}s", fill="white", font=font)
    sheet.save(out / name, quality=90)


def study(manifest: dict, out: Path, interval: float, cut_threshold: float):
    frames = manifest["frames"]
    selected = {0, len(frames) - 1}
    cuts, motion = [], []
    palette: Counter = Counter()
    previous = None
    next_sample = 0.0
    sample_count = 0
    for frame in frames:
        with Image.open(out / frame["file"]) as image:
            # Downscaling is confined to analysis heuristics. Comparison uses native PNGs.
            small = image.convert("RGB")
            small.thumbnail((192, 192), Image.Resampling.BOX)
            arr = np.asarray(small, dtype=np.float32)
            if previous is not None:
                delta = float(np.abs(arr - previous).mean() / 255)
                motion.append({"index": frame["index"], "time": frame["time"], "mean_change": delta})
                if delta >= cut_threshold:
                    i = frame["index"]
                    cuts.append({"index": i, "time": frame["time"], "score": delta, "status": "candidate-needs-visual-review"})
                    selected.update(range(max(0, i - 2), min(len(frames), i + 3)))
            previous = arr
            if frame["time"] + 1e-9 >= next_sample:
                selected.add(frame["index"])
                next_sample = frame["time"] + interval
                quantized = ((arr.astype(np.uint16) // 16) * 16 + 8).clip(0, 255).astype(np.uint8)
                colors, counts = np.unique(quantized.reshape(-1, 3), axis=0, return_counts=True)
                palette.update({tuple(int(v) for v in color): int(count) for color, count in zip(colors, counts)})
                sample_count += arr.shape[0] * arr.shape[1]
    # Avoid an unreadable giant contact sheet; preserve every selected sample across pages.
    entries = [frames[i] for i in sorted(selected)]
    sheets = []
    for start in range(0, len(entries), 24):
        filename = f"contact-sheet-{start // 24 + 1:03d}.jpg"
        make_sheet(entries[start:start + 24], out, filename)
        sheets.append(filename)
    return {
        "schema_version": 1, "status": "analysis-heuristics-not-a-motion-spec",
        "sample_interval_seconds": interval, "full_resolution_frames_preserved": len(frames),
        "contact_sheets": sheets, "sampled_indices": sorted(selected),
        "cut_candidates": cuts, "frame_change_signal": motion,
        "palette_estimates": [{"hex": "#%02x%02x%02x" % color, "sample_fraction": count / max(1, sample_count)}
                              for color, count in palette.most_common(16)],
        "notes": ["Fast movement, flashes and dissolves can resemble cuts.",
                  "Palette bins are 16-level estimates; use sample_color.py for exact colours.",
                  "Use inspect_frame.py to zoom; contact-sheet thumbnails hide small text and pixel offsets.",
                  "Inspect all scene boundaries and motion intervals at native frame rate.",
                  "No OCR, object tracking or font identification is claimed by this script."],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("video", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--sample-interval", type=float, default=0.25)
    parser.add_argument("--cut-threshold", type=float, default=0.18)
    parser.add_argument("--probe-only", action="store_true", help="write timing metadata only, no images")
    parser.add_argument("--assume-matrix", choices=MATRIX_CHOICES,
                        help="YUV matrix for an untagged or mistagged source (default: stream tag, else BT.709 for >=720p, BT.601 below)")
    parser.add_argument("--assume-range", choices=RANGE_CHOICES, help="YUV range for an untagged source (default: tag, else tv/limited)")
    args = parser.parse_args()
    if args.sample_interval <= 0 or not 0 < args.cut_threshold <= 1:
        parser.error("sample interval must be positive and cut threshold in (0, 1].")
    for tool in ["ffmpeg", "ffprobe"]:
        if not shutil.which(tool):
            parser.error(f"{tool} is required on PATH.")
    source = args.video.resolve()
    if not source.is_file():
        parser.error(f"Source is not a local file: {source}")
    out = args.out.resolve()
    if out.exists() and any(out.iterdir()):
        parser.error("Output directory is not empty. Use a new directory to preserve earlier evidence.")
    out.mkdir(parents=True, exist_ok=True)
    info, _ = inspect_video(source, args.assume_matrix, args.assume_range)
    plan = info["decode_color"]
    if plan.get("matrix_assumed") or plan.get("range_assumed"):
        print(f"warning: colour conversion assumed ({plan.get('matrix_reason', 'range')}: matrix={plan['matrix']}, "
              f"range={plan['range']}). Verify a known brand/UI colour; override with --assume-matrix/--assume-range.",
              file=sys.stderr)
    if args.probe_only:
        info["status"] = "probe-only-no-frames"
        (out / "probe.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
        print(json.dumps({"probe": str(out / "probe.json"), "frames": info["frame_count"], "duration": info["duration"]}))
        return
    frame_dir = out / "frames"
    frame_dir.mkdir()
    print(f"Decoding {info['frame_count']} frames; native timestamps retained.", flush=True)
    command([
        "ffmpeg", "-v", "error", "-nostdin", "-i", str(source), "-map", "0:v:0",
        "-vf", info["decode_color"]["filter"],
        "-fps_mode", "passthrough", "-start_number", "0", "-threads", "1",
        str(frame_dir / "%06d.png"),
    ])
    files = sorted(frame_dir.glob("*.png"))
    if len(files) != info["frame_count"]:
        raise RuntimeError(f"Probe found {info['frame_count']} frames, decoder wrote {len(files)}. Comparison would be incomplete.")
    with Image.open(files[0]) as first:
        info["width"], info["height"] = first.size
    for file in files:
        with Image.open(file) as image:
            if image.size != (info["width"], info["height"]):
                raise ValueError("Video changes resolution; split into explicitly normalized scenes first.")
    (out / "reference.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    analysis = study(info, out, args.sample_interval, args.cut_threshold)
    (out / "analysis.json").write_text(json.dumps(analysis, indent=2), encoding="utf-8")
    print(json.dumps({"manifest": str(out / "reference.json"), "frames": len(files),
                      "duration": info["duration"], "fps": info["fps"], "variable_frame_rate": info["variable_frame_rate"],
                      "decode_color": {k: info["decode_color"].get(k) for k in ("matrix", "range", "matrix_assumed", "range_assumed")},
                      "sheets": analysis["contact_sheets"], "cut_candidates": len(analysis["cut_candidates"])}, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        sys.exit(1)
