#!/usr/bin/env python3
"""Diagnose timing and position offsets between a reconstruction and its reference.

python diagnose_offsets.py work/study/reference.json work/render-02/frames.json \
    --spec motion-spec.json --regions regions.json --out work/offsets-02.json

For each scene (motion-spec scenes, otherwise fixed windows) it finds the frame
shift that best explains the candidate: "candidate_early_by_frames = 2" means the
candidate shows at frame i what the reference shows at frame i+2, so that scene's
keyframes should move 2 frames later. It then measures the residual spatial shift
of the whole frame and of each active region with phase correlation, at the
best-matching frame pair: "dx = +3" means candidate content sits 3 px right of the
reference, so move it 3 px left.

It also compares how sharp moving edges are (90th-percentile edge step inside moving
pixels, render / reference). A render much sharper than the reference on moving
edges usually lacks motion blur or has harder edges than soft/translucent source
shapes; a much softer one has too much blur.

This is a diagnosis to direct the next fix. It never changes the comparison:
compare_frames.py still evaluates every frame at the original timestamps.
Static windows have no measurable timing; low peak values mean the content
differs by more than a shift (wrong layout, missing element, different scale).
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
from PIL import Image

from motion_common import load_manifest, luma, moving_edge_sharpness, read_rgb, sharpness_advice, sharpness_verdict


def thumbnail_luma(path, width_limit):
    with Image.open(path) as image:
        image = image.convert("RGB")
        if image.width > width_limit:
            height = max(1, round(image.height * width_limit / image.width))
            image = image.resize((width_limit, height), Image.Resampling.BOX)
        return luma(np.asarray(image)).astype(np.float32)


def phase_correlation(a: np.ndarray, b: np.ndarray):
    """Return (dx, dy, peak): shift of b relative to a in pixels, and peak strength."""
    h, w = a.shape
    if h < 8 or w < 8:
        return None
    window = np.outer(np.hanning(h), np.hanning(w))
    fa = np.fft.fft2((a - a.mean()) * window)
    fb = np.fft.fft2((b - b.mean()) * window)
    cross = fb * np.conj(fa)
    magnitude = np.abs(cross)
    if magnitude.max() < 1e-9:
        return None
    response = np.real(np.fft.ifft2(cross / np.maximum(magnitude, 1e-9)))
    y, x = np.unravel_index(int(np.argmax(response)), response.shape)
    peak = float(response[y, x])

    def refine(values, index, size):
        left, centre, right = values[(index - 1) % size], values[index], values[(index + 1) % size]
        d = left - 2 * centre + right
        return 0.0 if abs(d) < 1e-12 else float(np.clip(0.5 * (left - right) / d, -0.5, 0.5))

    dx = x + refine(response[y, :], x, w)
    dy = y + refine(response[:, x], y, h)
    if dx > w / 2:
        dx -= w
    if dy > h / 2:
        dy -= h
    return float(dx), float(dy), peak


def windows(reference, spec_path, window_seconds):
    if spec_path:
        spec = json.loads(Path(spec_path).read_text(encoding="utf-8"))
        scenes = spec.get("scenes") or []
        if not scenes:
            raise ValueError("--spec has no scenes")
        return [{"id": str(s.get("id", f"scene-{i}")), "start": float(s["start"]), "end": float(s["end"])} for i, s in enumerate(scenes)]
    duration = float(reference["duration"])
    count = max(1, math.ceil(duration / window_seconds - 1e-9))
    return [{"id": f"window-{i:03d}", "start": i * window_seconds, "end": min(duration, (i + 1) * window_seconds)} for i in range(count)]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("reference")
    parser.add_argument("candidate")
    parser.add_argument("--spec", help="motion-spec.json with scenes (id/start/end)")
    parser.add_argument("--window", type=float, default=1.0, help="window length in seconds when no --spec (default 1)")
    parser.add_argument("--regions", help="regions.json (named boxes with optional start/end)")
    parser.add_argument("--max-shift", type=int, default=8, help="largest frame shift searched (default 8)")
    parser.add_argument("--thumb-width", type=int, default=320, help="width of the timing-search thumbnails")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    try:
        reference = load_manifest(args.reference)
        candidate = load_manifest(args.candidate)
        if (reference.get("width"), reference.get("height")) != (candidate.get("width"), candidate.get("height")):
            raise ValueError("reference and candidate dimensions differ; this tool never resizes")
        regions = json.loads(Path(args.regions).read_text(encoding="utf-8")) if args.regions else []
        ref_by, cand_by = reference["_by_index"], candidate["_by_index"]
        ref_thumbs: dict[int, np.ndarray] = {}

        def ref_thumb(i):
            if i not in ref_thumbs:
                ref_thumbs[i] = thumbnail_luma(ref_by[i]["_path"], args.thumb_width)
            return ref_thumbs[i]

        blur_samples = (candidate.get("render") or {}).get("motion_blur", {}).get("samples")
        results = []
        for win in windows(reference, args.spec, args.window):
            indices = [f["index"] for f in candidate["frames"] if win["start"] <= f["time"] < win["end"] and f["index"] in ref_by]
            entry = {"id": win["id"], "start": win["start"], "end": win["end"], "frames": len(indices)}
            if len(indices) < 2:
                entry["status"] = "too-few-frames"
                results.append(entry)
                continue
            cand_thumbs = {i: thumbnail_luma(cand_by[i]["_path"], args.thumb_width) for i in indices}
            motion = float(np.mean([np.mean(np.abs(ref_thumb(i) - ref_thumb(i - 1))) for i in indices if i - 1 in ref_by] or [0]) / 255)
            errors = {}
            for k in range(-args.max_shift, args.max_shift + 1):
                values = [float(np.mean(np.abs(cand_thumbs[i] - ref_thumb(i + k)))) / 255 for i in indices if (i + k) in ref_by]
                if len(values) >= max(2, len(indices) // 2):
                    errors[k] = float(np.mean(values))
            best = min(errors, key=lambda k: (errors[k], abs(k)))
            entry.update(reference_motion_energy=motion, mae_at_zero=errors.get(0), mae_at_best=errors[best],
                         mae_by_shift={str(k): round(v, 6) for k, v in errors.items()})
            if motion < 0.001:
                entry["status"] = "static-timing-undetermined"
                best = 0
            else:
                gain = (errors.get(0, errors[best]) - errors[best]) / max(errors.get(0, errors[best]), 1e-12)
                entry["status"] = "timing-offset" if best != 0 and gain > 0.05 else "timing-ok"
                entry["improvement_fraction"] = gain
            entry["candidate_early_by_frames"] = best
            if best:
                fps_like = 1 / np.median([ref_by[i]["duration"] for i in indices])
                entry["suggestion"] = (f"candidate is {abs(best)} frame(s) {'early' if best > 0 else 'late'}: move this scene's "
                                       f"animation {abs(best) / fps_like:.4f}s {'later' if best > 0 else 'earlier'}")
            # Spatial shift at the best pair, middle of the window.
            middle = indices[len(indices) // 2]
            if middle + best not in ref_by:
                middle = next((i for i in indices if i + best in ref_by), middle)
            a, b = luma(read_rgb(ref_by[middle + best]["_path"])), luma(read_rgb(cand_by[middle]["_path"]))
            shift = phase_correlation(a, b)
            entry["spatial"] = {"candidate_frame": middle, "reference_frame": middle + best}
            if shift:
                entry["spatial"]["full_frame"] = {"dx": round(shift[0], 2), "dy": round(shift[1], 2), "peak": round(shift[2], 3)}
            time = ref_by[middle + best]["time"]
            region_shifts = []
            for region in regions:
                if not region.get("start", 0) <= time < region.get("end", float("inf")):
                    continue
                x, y, w, h = region["box"]
                found = phase_correlation(a[y:y + h, x:x + w], b[y:y + h, x:x + w])
                if found:
                    region_shifts.append({"name": region["name"], "dx": round(found[0], 2), "dy": round(found[1], 2),
                                          "peak": round(found[2], 3),
                                          "reliable": found[2] > 0.15})
            if region_shifts:
                entry["spatial"]["regions"] = region_shifts
            # Moving-edge sharpness on up to 12 consecutive full-resolution pairs.
            consecutive = [i for i in indices if i - 1 in cand_by and i - 1 in ref_by]
            picks = consecutive if len(consecutive) <= 12 else [consecutive[round(k * (len(consecutive) - 1) / 11)] for k in range(12)]
            ref_values, cand_values = [], []
            for i in picks:
                ref_values.append(moving_edge_sharpness(luma(read_rgb(ref_by[i - 1]["_path"])), luma(read_rgb(ref_by[i]["_path"]))))
                cand_values.append(moving_edge_sharpness(luma(read_rgb(cand_by[i - 1]["_path"])), luma(read_rgb(cand_by[i]["_path"]))))
            entry["motion_sharpness"] = sharpness_verdict(ref_values, cand_values, min_frames=4)
            advice = sharpness_advice(win["id"], entry["motion_sharpness"], blur_samples)
            if advice:
                entry["motion_sharpness"]["advice"] = advice
            results.append(entry)
        report = {
            "schema_version": 1,
            "reference": str(reference["_path"]), "candidate": str(candidate["_path"]),
            "conventions": {
                "candidate_early_by_frames": "k > 0: candidate frame i matches reference frame i+k (move animation later); k < 0: candidate is late",
                "dx_dy": "candidate content position minus reference, in source pixels; move the candidate by (-dx, -dy)",
"peak": "phase-correlation peak in 0..1; below about 0.15 the shift is unreliable (content differs, not just moved)",
                "motion_sharpness.ratio": "render / reference moving-edge sharpness; > 1.3 missing motion blur or edges too hard, < 0.75 too blurred",
            },
            "diagnostic_only": True,
            "windows": results,
        }
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        for entry in results:
            spatial = entry.get("spatial", {}).get("full_frame")
            where = f" frame shift dx={spatial['dx']:+.2f} dy={spatial['dy']:+.2f} (peak {spatial['peak']:.2f})" if spatial else ""
            print(f"{entry['id']:<24} {entry.get('status', ''):<28} early_by={entry.get('candidate_early_by_frames', 0):+d}{where}")
            sharp = entry.get("motion_sharpness", {})
            if sharp.get("advice"):
                print("    " + sharp["advice"])
            for region in entry.get("spatial", {}).get("regions", []):
                print(f"    region {region['name']}: dx={region['dx']:+.2f} dy={region['dy']:+.2f} peak={region['peak']:.2f}")
        print(f"wrote {out.resolve()}")
    except (ValueError, OSError, KeyError) as error:
        print(f"error: {error}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
