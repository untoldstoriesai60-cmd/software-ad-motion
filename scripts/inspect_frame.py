#!/usr/bin/env python3
"""Zoom into a frame with a pixel ruler, so small text and exact positions are readable.

Vision models downscale large images; a 1920x1080 frame loses small UI text and
single-pixel offsets. This tool crops at native resolution, enlarges with
nearest-neighbour (no smoothing), and draws source-pixel coordinates on rulers.

python inspect_frame.py work/study/reference.json --frame 86 --box 120,40,220,90 --out work/zoom.png
python inspect_frame.py work/study/reference.json --time 2.5 --grid 100 --out work/grid.png
python inspect_frame.py work/study/reference.json --frame 86 --box 120,40,220,90 \
    --candidate work/render-03/frames.json --out work/zoom-vs.png      # reference | candidate | difference

The first argument may also be a plain PNG/JPEG. Coordinates are always source
pixels of the uncropped frame. Prints a JSON summary of what was written.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from motion_common import clip_box, find_frame, load_manifest, parse_box, read_rgb

RULER = 34
HEADER = 22
NICE_STEPS = (1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000)


def load_source(path: str, frame: int | None, time: float | None):
    p = Path(path)
    if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
        return read_rgb(p), {"file": str(p.resolve())}
    manifest = load_manifest(p)
    if frame is None and time is None:
        raise ValueError("give --frame or --time for a manifest")
    entry = find_frame(manifest, index=frame, time=time)
    return read_rgb(entry["_path"]), {"manifest": str(manifest["_path"]), "index": entry["index"], "time": entry["time"]}


def choose_tick(span_px: int, scale: int, requested: int | None) -> int:
    if requested:
        return requested
    for step in NICE_STEPS:
        if span_px / step <= 12 and step * scale >= 40:
            return step
    return NICE_STEPS[-1]


def font(size: int):
    for name in ("DejaVuSans.ttf", "Arial.ttf", "LiberationSans-Regular.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def panel(rgb: np.ndarray, box, scale: int, tick: int, title: str, pixel_grid: bool) -> Image.Image:
    x0, y0, w, h = box
    crop = Image.fromarray(rgb[y0:y0 + h, x0:x0 + w]).resize((w * scale, h * scale), Image.Resampling.NEAREST)
    canvas = Image.new("RGB", (crop.width + RULER, crop.height + RULER + HEADER), (18, 20, 26))
    canvas.paste(crop, (RULER, RULER + HEADER))
    draw = ImageDraw.Draw(canvas, "RGBA")
    small = font(11)
    draw.text((4, 4), title, fill=(235, 238, 245), font=font(12))
    ox, oy = RULER, RULER + HEADER
    if pixel_grid and scale >= 6:
        for i in range(w + 1):
            draw.line([(ox + i * scale, oy), (ox + i * scale, oy + h * scale)], fill=(0, 0, 0, 70))
        for j in range(h + 1):
            draw.line([(ox, oy + j * scale), (ox + w * scale, oy + j * scale)], fill=(0, 0, 0, 70))
    first_x = math.ceil(x0 / tick) * tick
    for value in range(first_x, x0 + w + 1, tick):
        px = ox + (value - x0) * scale
        draw.line([(px, oy), (px, oy + h * scale)], fill=(0, 220, 255, 110))
        draw.line([(px, oy - 8), (px, oy)], fill=(200, 205, 215))
        draw.text((px + 2, oy - 22), str(value), fill=(200, 205, 215), font=small)
    first_y = math.ceil(y0 / tick) * tick
    for value in range(first_y, y0 + h + 1, tick):
        py = oy + (value - y0) * scale
        draw.line([(ox, py), (ox + w * scale, py)], fill=(0, 220, 255, 110))
        draw.line([(ox - 8, py), (ox, py)], fill=(200, 205, 215))
        draw.text((2, py + 1), str(value), fill=(200, 205, 215), font=small)
    return canvas


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source", help="reference.json / frames.json manifest, or an image file")
    parser.add_argument("--frame", type=int, help="frame index")
    parser.add_argument("--time", type=float, help="time in seconds (frame displayed at that time)")
    parser.add_argument("--box", help="x,y,width,height in source pixels (default: whole frame)")
    parser.add_argument("--scale", type=int, help="integer nearest-neighbour zoom (default: fit about 1800 px total width)")
    parser.add_argument("--grid", type=int, help="ruler/grid step in source pixels (default: automatic)")
    parser.add_argument("--no-pixel-grid", action="store_true", help="hide the 1-pixel grid drawn at zoom >= 6")
    parser.add_argument("--candidate", help="second manifest/image at the same frame: writes reference | candidate | difference")
    parser.add_argument("--out", required=True, help="output PNG")
    args = parser.parse_args()
    try:
        ref, ref_meta = load_source(args.source, args.frame, args.time)
        height, width = ref.shape[:2]
        box = clip_box(parse_box(args.box), width, height) if args.box else (0, 0, width, height)
        images = [(ref, "REFERENCE", ref_meta)]
        if args.candidate:
            cand, cand_meta = load_source(args.candidate, ref_meta.get("index", args.frame), None if "index" in ref_meta else args.time)
            if cand.shape != ref.shape:
                raise ValueError(f"candidate is {cand.shape[1]}x{cand.shape[0]}, reference {width}x{height}; no resizing is done")
            diff = np.abs(ref.astype(np.int16) - cand.astype(np.int16)).max(axis=2).astype(np.float64)
            heat = np.zeros_like(ref)
            scaled = np.clip(diff * 4, 0, 765)
            heat[..., 0] = np.clip(scaled, 0, 255)
            heat[..., 1] = np.clip(scaled - 255, 0, 255)
            heat[..., 2] = np.clip(scaled - 510, 0, 255)
            images += [(cand, "CANDIDATE", cand_meta), (heat, "DIFFERENCE x4", {})]
        _, _, w, h = box
        scale = args.scale or max(1, min(24, (1800 // len(images) - RULER) // max(w, 1), 1400 // max(h, 1)))
        tick = choose_tick(max(w, h), scale, args.grid)
        label_time = f" t={ref_meta['time']:.6f}s" if "time" in ref_meta else ""
        label_index = f" #{ref_meta['index']}" if "index" in ref_meta else ""
        panels = [panel(img, box, scale, tick, f"{name}{label_index}{label_time} box {box[0]},{box[1]},{w},{h} x{scale}",
                        not args.no_pixel_grid) for img, name, _ in images]
        sheet = Image.new("RGB", (sum(p.width for p in panels) + 8 * (len(panels) - 1), panels[0].height), (10, 11, 14))
        x = 0
        for p in panels:
            sheet.paste(p, (x, 0))
            x += p.width + 8
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(out)
        result = {"output": str(out.resolve()), "box": list(box), "scale": scale, "grid_step_px": tick,
                  "size": list(sheet.size), "reference": ref_meta}
        if args.candidate:
            x0, y0 = box[0], box[1]
            region = diff[y0:y0 + h, x0:x0 + w]
            result["difference"] = {"mae": float(region.mean() / 255), "max_channel_delta": int(region.max()),
                                    "pixels_over_3": float(np.mean(region > 3))}
        print(json.dumps(result, indent=2))
    except (ValueError, OSError, KeyError) as error:
        print(f"error: {error}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
