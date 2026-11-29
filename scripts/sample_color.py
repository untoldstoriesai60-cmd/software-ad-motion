#!/usr/bin/env python3
"""Read exact colours from native-resolution frames, once or as a time series.

python sample_color.py work/study/reference.json --frame 40 --point 320,180
python sample_color.py work/study/reference.json --frame 40 --box 239,216,162,43 --top 6
python sample_color.py work/study/reference.json --frames 30:70 --box 300,170,8,8 \
    --channel luma --series work/series/title-fade.json
python sample_color.py work/study/reference.json --frames 30:70 --box 300,170,8,8 \
    --opacity-between "#0b1124" "#f5f7ff" --series work/series/title-opacity.json

A box reports its median (robust to antialiased edges and codec noise), mean,
spread and most frequent exact colours. A series writes [[time_ms, value], ...],
directly usable by fit_easing.py. --opacity-between projects each sample onto the
line from a background to a foreground colour, which estimates layer opacity for
fades over a flat background (not valid over gradients or moving backgrounds).
Values come from the decoded reference: check reference.json decode_color first.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

from motion_common import clip_box, find_frame, frames_in_range, hex_color, load_manifest, parse_box, parse_point, read_rgb


def parse_hex(text: str) -> np.ndarray:
    value = text.strip().lstrip("#")
    if len(value) == 3:
        value = "".join(c * 2 for c in value)
    if len(value) != 6:
        raise ValueError(f"colour {text!r} must be #rrggbb")
    return np.array([int(value[i:i + 2], 16) for i in (0, 2, 4)], dtype=np.float64)


def pixels(rgb: np.ndarray, point, box) -> np.ndarray:
    height, width = rgb.shape[:2]
    if point:
        x, y = point
        if not (0 <= x < width and 0 <= y < height):
            raise ValueError(f"point {point} is outside {width}x{height}")
        return rgb[y:y + 1, x:x + 1].reshape(-1, 3)
    x, y, w, h = clip_box(box, width, height)
    return rgb[y:y + h, x:x + w].reshape(-1, 3)


def describe(values: np.ndarray, top: int) -> dict:
    median = np.median(values, axis=0)
    mean = values.mean(axis=0)
    std = values.std(axis=0)
    colors, counts = np.unique(values, axis=0, return_counts=True)
    order = np.argsort(-counts)[:top]
    return {
        "pixels": int(len(values)),
        "median": {"hex": hex_color(median), "rgb": [int(round(v)) for v in median]},
        "mean": {"hex": hex_color(mean), "rgb": [round(float(v), 2) for v in mean]},
        "std": [round(float(v), 2) for v in std],
        "min": [int(v) for v in values.min(axis=0)],
        "max": [int(v) for v in values.max(axis=0)],
        "uniform": bool(np.all(std < 1.5)),
        "most_frequent": [{"hex": hex_color(colors[i]), "rgb": [int(v) for v in colors[i]],
                           "fraction": round(float(counts[i] / len(values)), 4)} for i in order],
    }


def channel_value(color: np.ndarray, channel: str, bg=None, fg=None) -> float:
    if bg is not None:
        axis = fg - bg
        return float(np.dot(color - bg, axis) / max(np.dot(axis, axis), 1e-9))
    if channel == "luma":
        return float(color[0] * 0.2126 + color[1] * 0.7152 + color[2] * 0.0722)
    return float(color["rgb".index(channel)])


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("manifest", help="reference.json or frames.json")
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--point", help="x,y source pixel")
    where.add_argument("--box", help="x,y,width,height source pixels")
    when = parser.add_mutually_exclusive_group(required=True)
    when.add_argument("--frame", type=int)
    when.add_argument("--time", type=float)
    when.add_argument("--frames", help="series over indices A:B (end exclusive) or 'all'")
    parser.add_argument("--top", type=int, default=5, help="number of most frequent exact colours")
    parser.add_argument("--channel", choices=("luma", "r", "g", "b"), default="luma", help="series value (default luma)")
    parser.add_argument("--opacity-between", nargs=2, metavar=("BG", "FG"), help="series value = opacity between two colours")
    parser.add_argument("--series", help="write [[time_ms, value], ...] for fit_easing.py")
    parser.add_argument("--out", help="write the full JSON result here as well")
    args = parser.parse_args()
    try:
        manifest = load_manifest(args.manifest)
        point = parse_point(args.point) if args.point else None
        box = parse_box(args.box) if args.box else None
        if args.frames:
            bg = fg = None
            if args.opacity_between:
                bg, fg = parse_hex(args.opacity_between[0]), parse_hex(args.opacity_between[1])
            rows, series = [], []
            for frame in frames_in_range(manifest, args.frames):
                values = pixels(read_rgb(frame["_path"]), point, box)
                median = np.median(values, axis=0)
                value = channel_value(median, args.channel, bg, fg)
                rows.append({"index": frame["index"], "time": frame["time"], "hex": hex_color(median),
                             "rgb": [int(round(v)) for v in median], "value": value})
                series.append([round(frame["time"] * 1000, 6), value])
            result = {"kind": "series", "where": args.point or args.box,
                      "value": "opacity" if bg is not None else args.channel, "frames": rows}
            if args.series:
                Path(args.series).parent.mkdir(parents=True, exist_ok=True)
                Path(args.series).write_text(json.dumps(series) + "\n", encoding="utf-8")
                result["series_file"] = str(Path(args.series).resolve())
            if bg is not None:
                result["note"] = "Opacity estimate assumes a flat background and an opaque foreground colour."
        else:
            frame = find_frame(manifest, index=args.frame, time=args.time)
            result = {"kind": "sample", "index": frame["index"], "time": frame["time"], "where": args.point or args.box,
                      **describe(pixels(read_rgb(frame["_path"]), point, box), args.top)}
            decode = manifest.get("decode_color")
            if decode:
                result["decode_color"] = {k: decode.get(k) for k in ("matrix", "range", "matrix_assumed")}
        text = json.dumps(result, indent=2)
        if args.out:
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.out).write_text(text + "\n", encoding="utf-8")
        if result["kind"] == "series" and len(result["frames"]) > 12:
            brief = {**result, "frames": result["frames"][:3] + [{"...": len(result["frames"]) - 6}] + result["frames"][-3:]}
            print(json.dumps(brief, indent=2))
        else:
            print(text)
    except (ValueError, OSError, KeyError) as error:
        print(f"error: {error}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
