#!/usr/bin/env python3
"""Measure an element's trajectory by template matching, frame by frame.

Crop the element from one frame, then find it in every frame of a range with
normalized cross-correlation (subpixel peak), optionally across scales. The
result is a measured position/scale per frame plus [[time_ms, value], ...] series
for fit_easing.py, replacing eyeballed measurements.

python track_element.py work/study/reference.json --template-frame 40 --box 239,216,162,43 \
    --frames 30:75 --out work/track/cta.json --series-dir work/series/cta --preview work/track/cta.png
python track_element.py work/study/reference.json --template-frame 40 --box 239,216,162,43 \
    --frames 30:75 --scales 0.85:1.15:0.01 --out work/track/cta-scale.json
python track_element.py work/study/reference.json --template-frame 40 --box 239,216,162,43 \
    --frames 30:75 --candidate work/render-02/frames.json --out work/track/cta-vs.json

With --candidate the same reference template is tracked in the render and the
per-frame position/scale differences are reported (positive dx = candidate is to
the right). Matching uses luma, so it ignores small colour shifts, is invariant to
uniform brightness/contrast changes (fades over black) and is not reliable when
the element changes shape, is heavily blurred or is occluded: read the score.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from motion_common import box_sum, clip_box, find_frame, frames_in_range, load_manifest, luma, parse_box, read_rgb


def parse_scales(text: str | None) -> list[float]:
    if not text:
        return [1.0]
    parts = [float(v) for v in text.split(":")]
    if len(parts) == 1:
        return parts
    if len(parts) != 3 or parts[2] <= 0 or parts[1] < parts[0]:
        raise ValueError("--scales must be MIN:MAX:STEP, e.g. 0.8:1.2:0.02")
    count = int(round((parts[1] - parts[0]) / parts[2])) + 1
    values = [round(parts[0] + i * parts[2], 6) for i in range(count)]
    if 1.0 not in values and parts[0] <= 1 <= parts[1]:
        values.append(1.0)
    return sorted(values)


def ncc(search: np.ndarray, template: np.ndarray) -> np.ndarray:
    """Normalized cross-correlation over every valid template position."""
    th, tw = template.shape
    sh, sw = search.shape
    t = template - template.mean()
    t_norm = np.sqrt(np.sum(t * t))
    if t_norm < 1e-6:
        raise ValueError("template has no contrast; choose a box with visible detail")
    shape = (sh, sw)
    padded = np.zeros(shape)
    padded[:th, :tw] = t
    numerator = np.fft.irfft2(np.fft.rfft2(search) * np.conj(np.fft.rfft2(padded)), s=shape)[:sh - th + 1, :sw - tw + 1]
    n = th * tw
    s1 = box_sum(search, th, tw)
    s2 = box_sum(search * search, th, tw)
    variance = np.maximum(s2 - s1 * s1 / n, 0)
    denominator = np.sqrt(variance) * t_norm
    return np.where(denominator > 1e-6 * t_norm * np.sqrt(n), numerator / np.maximum(denominator, 1e-12), 0.0)


def subpixel(values: np.ndarray, y: int, x: int) -> tuple[float, float]:
    def offset(l, c, r):
        d = l - 2 * c + r
        return 0.0 if abs(d) < 1e-12 else float(np.clip(0.5 * (l - r) / d, -0.5, 0.5))
    dy = offset(values[y - 1, x], values[y, x], values[y + 1, x]) if 0 < y < values.shape[0] - 1 else 0.0
    dx = offset(values[y, x - 1], values[y, x], values[y, x + 1]) if 0 < x < values.shape[1] - 1 else 0.0
    return dy, dx


def resized(template_rgb: np.ndarray, scale: float) -> np.ndarray:
    if scale == 1.0:
        return luma(template_rgb)
    h, w = template_rgb.shape[:2]
    size = (max(4, int(round(w * scale))), max(4, int(round(h * scale))))
    return luma(np.asarray(Image.fromarray(template_rgb).resize(size, Image.Resampling.LANCZOS)))


def locate(frame_luma, templates, center, margin, base_size):
    height, width = frame_luma.shape
    best = None
    for scale, template in templates:
        th, tw = template.shape
        if margin is None:
            x0, y0, x1, y1 = 0, 0, width, height
        else:
            x0 = int(max(0, np.floor(center[0] - tw / 2 - margin)))
            y0 = int(max(0, np.floor(center[1] - th / 2 - margin)))
            x1 = int(min(width, np.ceil(center[0] + tw / 2 + margin)))
            y1 = int(min(height, np.ceil(center[1] + th / 2 + margin)))
        if x1 - x0 < tw or y1 - y0 < th:
            continue
        scores = ncc(frame_luma[y0:y1, x0:x1], template)
        y, x = np.unravel_index(int(np.argmax(scores)), scores.shape)
        score = float(scores[y, x])
        if best is None or score > best["score"]:
            dy, dx = subpixel(scores, y, x)
            effective = (tw / base_size[0] + th / base_size[1]) / 2
            best = {"score": score, "x": x0 + x + dx, "y": y0 + y + dy, "w": tw, "h": th, "scale": effective,
                    "_nominal": scale}
    if best is None:
        return None
    # Parabolic refinement across neighbouring scales.
    scales = [s for s, _ in templates]
    if len(scales) > 2 and best["_nominal"] not in (scales[0], scales[-1]):
        i = scales.index(best["_nominal"])
        neighbours = []
        for j in (i - 1, i + 1):
            th, tw = templates[j][1].shape
            cx, cy = best["x"] + best["w"] / 2, best["y"] + best["h"] / 2
            x0 = int(max(0, cx - tw / 2 - 3)); y0 = int(max(0, cy - th / 2 - 3))
            x1 = int(min(width, cx + tw / 2 + 3)); y1 = int(min(height, cy + th / 2 + 3))
            neighbours.append(float(ncc(frame_luma[y0:y1, x0:x1], templates[j][1]).max()) if x1 - x0 >= tw and y1 - y0 >= th else None)
        if None not in neighbours:
            l, r, c = neighbours[0], neighbours[1], best["score"]
            d = l - 2 * c + r
            if abs(d) > 1e-12:
                step = (scales[i + 1] - scales[i - 1]) / 2
                best["scale"] = best["scale"] + float(np.clip(0.5 * (l - r) / d, -0.5, 0.5)) * step
    best.pop("_nominal")
    best["cx"] = best["x"] + best["w"] / 2
    best["cy"] = best["y"] + best["h"] / 2
    return best


def track(frames, template_rgb, start_center, scales, margin, base_size, template_index):
    """Track outward from the template frame: forward for later frames, backward for earlier ones."""
    templates = [(s, resized(template_rgb, s)) for s in scales]
    ordered = sorted(frames, key=lambda f: f["index"])
    after = [f for f in ordered if f["index"] >= template_index]
    before = [f for f in reversed(ordered) if f["index"] < template_index]
    results = {}
    for side in (after, before):
        center = start_center
        for frame in side:
            found = locate(luma(read_rgb(frame["_path"])), templates, center, margin, base_size)
            if found:
                center = (found["cx"], found["cy"])
                found.update(index=frame["index"], time=frame["time"])
            results[frame["index"]] = found
    return [results[f["index"]] for f in ordered]


def rounded(item):
    return {k: (round(v, 3) if isinstance(v, float) else v) for k, v in item.items()} if item else None


def preview(manifest, rows, box, out_path, candidate=None, candidate_rows=None):
    valid = [r for r in rows if r]
    if not valid:
        return
    picks = [valid[round(i * (len(valid) - 1) / 11)] for i in range(12)] if len(valid) > 12 else valid
    pad = 24
    w, h = box[2], box[3]
    tile_w = int(min(360, (w * 1.6 + 2 * pad)))
    tile_h = int(tile_w * (h + 2 * pad) / (w + 2 * pad)) + 18
    columns = 4 if candidate is None else 2
    tiles = []
    for row in picks:
        sources = [(manifest, row, (60, 230, 120))]
        if candidate is not None:
            other = next((c for c in candidate_rows if c and c["index"] == row["index"]), None)
            sources.append((candidate, other, (255, 80, 220)))
        for source, item, color in sources:
            frame = source["_by_index"][row["index"]]
            image = Image.open(frame["_path"]).convert("RGB")
            cx, cy = row["cx"], row["cy"]
            half_w, half_h = row["w"] / 2 + pad, row["h"] / 2 + pad
            crop_box = (int(cx - half_w), int(cy - half_h), int(cx + half_w), int(cy + half_h))
            crop = image.crop(crop_box)
            draw = ImageDraw.Draw(crop)
            if item:
                draw.rectangle([item["x"] - crop_box[0], item["y"] - crop_box[1],
                                item["x"] + item["w"] - crop_box[0], item["y"] + item["h"] - crop_box[1]], outline=color, width=2)
            crop = crop.resize((tile_w, tile_h - 18), Image.Resampling.LANCZOS)
            tile = Image.new("RGB", (tile_w, tile_h), (18, 20, 26))
            tile.paste(crop, (0, 18))
            score = f"{item['score']:.2f}" if item else "lost"
            ImageDraw.Draw(tile).text((4, 3), f"#{row['index']} {row['time']:.3f}s ncc {score}", fill="white")
            tiles.append(tile)
    columns = min(columns * (1 if candidate is None else 2), len(tiles))
    rows_count = (len(tiles) + columns - 1) // columns
    sheet = Image.new("RGB", (columns * tile_w, rows_count * tile_h), (10, 11, 14))
    for i, tile in enumerate(tiles):
        sheet.paste(tile, ((i % columns) * tile_w, (i // columns) * tile_h))
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("manifest", help="reference.json (or any frame manifest)")
    parser.add_argument("--template-frame", type=int, help="frame index the template is cut from")
    parser.add_argument("--template-time", type=float, help="alternative: time of the template frame")
    parser.add_argument("--box", required=True, help="x,y,width,height of the element in the template frame")
    parser.add_argument("--frames", default="all", help="indices A:B to track (end exclusive; default all)")
    parser.add_argument("--scales", help="MIN:MAX:STEP scale search, e.g. 0.8:1.2:0.02 (default 1 only)")
    parser.add_argument("--search", default="96", help="search margin in px around the previous position, or 'full'")
    parser.add_argument("--min-score", type=float, default=0.7, help="frames below this NCC are reported as unreliable")
    parser.add_argument("--candidate", help="also track the reference template in this render manifest")
    parser.add_argument("--series-dir", help="write cx/cy/x/y/scale series JSON files for fit_easing.py")
    parser.add_argument("--preview", help="PNG sheet with tracked boxes drawn on sampled frames")
    parser.add_argument("--out", required=True, help="tracking result JSON")
    args = parser.parse_args()
    try:
        manifest = load_manifest(args.manifest)
        if args.template_frame is None and args.template_time is None:
            raise ValueError("give --template-frame or --template-time")
        template_frame = find_frame(manifest, index=args.template_frame, time=args.template_time)
        rgb = read_rgb(template_frame["_path"])
        box = clip_box(parse_box(args.box), rgb.shape[1], rgb.shape[0])
        x, y, w, h = box
        if w < 4 or h < 4:
            raise ValueError("box must be at least 4x4 pixels")
        template = rgb[y:y + h, x:x + w]
        margin = None if args.search == "full" else float(args.search)
        scales = parse_scales(args.scales)
        frames = frames_in_range(manifest, args.frames)
        center = (x + w / 2, y + h / 2)
        rows = track(frames, template, center, scales, margin, (w, h), template_frame["index"])
        unreliable = [f["index"] for f, r in zip(frames, rows) if not r or r["score"] < args.min_score]
        good = [r for r in rows if r and r["score"] >= args.min_score]
        result = {
            "schema_version": 1, "method": "luma normalized cross-correlation, FFT, parabolic subpixel peak"
                                           + (", multi-scale" if len(scales) > 1 else ""),
            "manifest": str(manifest["_path"]), "template": {"index": template_frame["index"], "box": list(box)},
            "scales_searched": [scales[0], scales[-1], len(scales)], "search_margin": args.search,
            "coordinates": "x,y = top-left of the matched box; cx,cy = its centre; source pixels",
            "frames": [rounded(r) if r else {"index": f["index"], "time": f["time"], "lost": True} for f, r in zip(frames, rows)],
            "unreliable_frames": unreliable,
            "warnings": [],
        }
        if unreliable:
            result["warnings"].append(f"{len(unreliable)} frame(s) scored below {args.min_score}: the element may be hidden, "
                                      "blurred, reshaped or out of the search window. Exclude them or use a better template.")
        if good:
            result["range"] = {"cx": [min(r["cx"] for r in good), max(r["cx"] for r in good)],
                               "cy": [min(r["cy"] for r in good), max(r["cy"] for r in good)],
                               "scale": [min(r["scale"] for r in good), max(r["scale"] for r in good)]}
        if args.series_dir:
            target = Path(args.series_dir)
            target.mkdir(parents=True, exist_ok=True)
            keys = ["cx", "cy", "x", "y"] + (["scale"] if len(scales) > 1 else [])
            for key in keys:
                (target / f"{key}.json").write_text(json.dumps([[round(r["time"] * 1000, 6), round(r[key], 4)] for r in good]) + "\n",
                                                    encoding="utf-8")
            result["series_files"] = {key: str((target / f"{key}.json").resolve()) for key in keys}
        candidate = candidate_rows = None
        if args.candidate:
            candidate = load_manifest(args.candidate)
            cand_frames = [candidate["_by_index"][f["index"]] for f in frames if f["index"] in candidate["_by_index"]]
            if not cand_frames:
                raise ValueError("candidate has none of the tracked frame indices")
            candidate_rows = track(cand_frames, template, center, scales, margin, (w, h), template_frame["index"])
            by_index = {r["index"]: r for r in candidate_rows if r}
            deltas = []
            for r in rows:
                c = by_index.get(r["index"]) if r else None
                if r and c and r["score"] >= args.min_score and c["score"] >= args.min_score:
                    deltas.append({"index": r["index"], "time": r["time"], "dx": c["cx"] - r["cx"], "dy": c["cy"] - r["cy"],
                                   "dscale": c["scale"] - r["scale"], "candidate_score": c["score"]})
            result["candidate"] = {
                "manifest": str(candidate["_path"]),
                "frames": [rounded(r) for r in candidate_rows],
                "deltas": [rounded(d) for d in deltas],
                "summary": {
                    "compared_frames": len(deltas),
                    "mean_abs_dx": float(np.mean([abs(d["dx"]) for d in deltas])) if deltas else None,
                    "mean_abs_dy": float(np.mean([abs(d["dy"]) for d in deltas])) if deltas else None,
                    "max_abs_dx": float(max(abs(d["dx"]) for d in deltas)) if deltas else None,
                    "max_abs_dy": float(max(abs(d["dy"]) for d in deltas)) if deltas else None,
                    "max_abs_dscale": float(max(abs(d["dscale"]) for d in deltas)) if deltas else None,
                    "frames_off_by_more_than_1px": [d["index"] for d in deltas if max(abs(d["dx"]), abs(d["dy"])) > 1],
                },
                "sign": "dx/dy/dscale = candidate minus reference; positive dx = candidate is right of the reference",
            }
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        if args.preview:
            preview(manifest, rows, box, args.preview, candidate, candidate_rows)
        brief = {"output": str(out.resolve()), "tracked": len(good), "unreliable": len(unreliable),
                 "range": result.get("range"), "series_files": result.get("series_files")}
        if candidate is not None:
            brief["candidate_summary"] = result["candidate"]["summary"]
            brief["candidate_summary"]["frames_off_by_more_than_1px"] = brief["candidate_summary"]["frames_off_by_more_than_1px"][:20]
        print(json.dumps(brief, indent=2))
    except (ValueError, OSError, KeyError) as error:
        print(f"error: {error}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
