#!/usr/bin/env python3
"""Compare decoded RGB frames at their original timestamps, without alignment or resizing.

python compare_frames.py reference.json frames.json --out compare/
python compare_frames.py reference.json frames.json --out compare/ --regions regions.json \
    --spec motion-spec.json --noise-floor
python compare_frames.py reference.json render-s2/frames.json --out compare-s2/     # partial render
python compare_frames.py reference.json frames.json --out compare-s2/ --frames 120:180

Adapted workflow and temporal-difference idea from Reanimate, copyright (c) 2026
Niaz Morshed, MIT. See ../references/licenses/Reanimate.txt. This implementation
adds strict manifest validation, complete coverage, region gates, a codec noise
floor estimate, SSIM, scene summaries, persistent error maps and bounded-memory
comparison. Passing provisional tolerances is not proof of perceptual equivalence.

--noise-floor re-encodes the compared reference frames through the delivery codec
(H.264, tagged BT.709) and measures how far that alone moves them. Gates then
become "limit + floor": an error a lossy codec pass would produce on the
reference itself is not counted against the reconstruction. The floor is an
estimate of compression noise, not of the unknown master; it is reported in full.

A partial comparison (partial candidate manifest or --frames) is for iteration
only. Its verdict is prefixed with "partial_" and can never be a final pass.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import math
import shutil
import subprocess
import sys
import tempfile
from fractions import Fraction
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from motion_common import (delivery_decode_filter, delivery_encode_args, luma, moving_edge_sharpness,
                           parse_index_range, sharpness_advice, sharpness_verdict, ssim_luma)


DEFAULT_THRESHOLDS = {
    "mean_mae": 0.02,
    "worst_mae": 0.05,
    "mean_changed_pixel_fraction": 0.05,
    "worst_changed_pixel_fraction": 0.15,
    "max_region_mean_mae": 0.03,
    "max_region_worst_mae": 0.05,
    "mean_motion_delta_error": 0.01,
    "worst_motion_delta_error": 0.03,
    "max_region_motion_delta_error": 0.03,
    "pixel_delta": 3 / 255,
    "time_tolerance_seconds": 0.00001,
}


def finite_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


def load_json(path):
    with Path(path).open("r", encoding="utf-8") as handle:
        return json.load(handle)


def normalized_thresholds(path):
    settings = dict(DEFAULT_THRESHOLDS)
    if path:
        custom = load_json(path)
        if not isinstance(custom, dict):
            raise ValueError("Thresholds must be a JSON object.")
        unknown = sorted(set(custom) - set(settings))
        if unknown:
            raise ValueError("Unknown threshold keys: " + ", ".join(unknown))
        settings.update(custom)
    for key, value in settings.items():
        if not finite_number(value) or value < 0 or value > 1:
            raise ValueError(f"Threshold {key} must be finite and between 0 and 1.")
    if settings["time_tolerance_seconds"] > 0.001:
        raise ValueError("Timestamp tolerance must be at most 0.001 seconds; do not hide frame delays.")
    return settings


def read_manifest(path, label, errors, tolerance, partial=False):
    """Validate a manifest. A partial manifest is a contiguous run of original indices."""
    path = Path(path).resolve()
    manifest = load_json(path)
    if not isinstance(manifest, dict):
        raise ValueError(f"{label} manifest must be an object.")
    if manifest.get("schema_version") != 1 or isinstance(manifest.get("schema_version"), bool):
        errors.append(f"{label}: schema_version must be 1.")
    for key in ("width", "height"):
        if not integer(manifest.get(key)) or manifest[key] <= 0:
            errors.append(f"{label}: {key} must be a positive integer.")
    if not finite_number(manifest.get("duration")) or manifest["duration"] <= 0:
        errors.append(f"{label}: duration must be a finite positive number.")
    try:
        if not isinstance(manifest.get("fps"), str):
            raise ValueError("fps must be a rational string")
        fps = Fraction(manifest["fps"])
        if fps <= 0:
            raise ValueError("fps must be positive")
        manifest["_fps_fraction"] = fps
    except (ValueError, ZeroDivisionError, TypeError) as exc:
        errors.append(f"{label}: invalid fps ({exc}).")
        manifest["_fps_fraction"] = None
    frames = manifest.get("frames")
    if not isinstance(frames, list) or not frames:
        errors.append(f"{label}: frames must be a nonempty array.")
        frames = []
        manifest["frames"] = frames
    first_index = frames[0].get("index") if frames and isinstance(frames[0], dict) and partial else 0
    if not integer(first_index) or first_index < 0:
        errors.append(f"{label}: first frame index must be a nonnegative integer.")
        first_index = 0
    prior = None
    for position, frame in enumerate(frames):
        prefix = f"{label} frame {position}"
        if not isinstance(frame, dict):
            errors.append(f"{prefix}: entry must be an object.")
            frames[position] = {"_valid": False}
            prior = None
            continue
        frame["_valid"] = True
        if not integer(frame.get("index")) or frame["index"] != first_index + position:
            errors.append(f"{prefix}: index must be {first_index + position} (contiguous original indices).")
            frame["_valid"] = False
        for key in ("time", "duration"):
            value = frame.get(key)
            if not finite_number(value) or (value < 0 if key == "time" else value <= 0):
                errors.append(f"{prefix}: invalid {key}.")
                frame["_valid"] = False
        name = frame.get("file")
        if not isinstance(name, str) or not name or Path(name).is_absolute():
            errors.append(f"{prefix}: file must be a nonempty relative path.")
            frame["_valid"] = False
        else:
            resolved = (path.parent / name).resolve()
            try:
                resolved.relative_to(path.parent)
            except ValueError:
                errors.append(f"{prefix}: file escapes the manifest directory.")
                frame["_valid"] = False
            frame["_path"] = resolved
            if not resolved.is_file():
                errors.append(f"{prefix}: missing frame file {name}.")
                frame["_valid"] = False
        if finite_number(frame.get("time")) and finite_number(frame.get("duration")):
            if position == 0 and not partial and abs(frame["time"]) > tolerance:
                errors.append(f"{label}: first timestamp must be zero for the selected clip.")
            if prior is not None:
                if frame["time"] <= prior["time"]:
                    errors.append(f"{prefix}: timestamps must strictly increase.")
                boundary = prior["time"] + prior["duration"]
                if abs(frame["time"] - boundary) > tolerance:
                    errors.append(f"{prefix}: previous frame duration does not cover the next timestamp.")
            prior = frame
        else:
            prior = None
    if frames and prior is not None and finite_number(manifest.get("duration")):
        last_end = prior["time"] + prior["duration"]
        if not partial and abs(last_end - manifest["duration"]) > tolerance:
            errors.append(f"{label}: final frame coverage {last_end:.9f}s differs from duration {manifest['duration']:.9f}s.")
        if partial and last_end > manifest["duration"] + tolerance:
            errors.append(f"{label}: partial frames extend beyond duration.")
    manifest["_path"] = path
    manifest["_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    return manifest


def read_regions(path, width, height, duration, tolerance):
    if not path:
        return []
    regions = load_json(path)
    if not isinstance(regions, list):
        raise ValueError("Regions must be a JSON list.")
    names = set()
    result = []
    for i, region in enumerate(regions):
        if not isinstance(region, dict):
            raise ValueError(f"Region {i} must be an object.")
        name = region.get("name")
        if not isinstance(name, str) or not name.strip() or name in names:
            raise ValueError(f"Region {i} needs a nonempty unique name.")
        names.add(name)
        box = region.get("box")
        if not isinstance(box, list) or len(box) != 4 or not all(integer(v) for v in box):
            raise ValueError(f"Region {name}: box must be [x,y,width,height] in integer source pixels.")
        x, y, w, h = box
        if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > width or y + h > height:
            raise ValueError(f"Region {name}: box is outside the source or has invalid dimensions.")
        start, end = region.get("start", 0.0), region.get("end", duration)
        if not finite_number(start) or not finite_number(end) or not 0 <= start < end or end > duration + tolerance:
            raise ValueError(f"Region {name}: active interval must lie within the source duration.")
        result.append({"name": name, "box": box, "start": start, "end": end, "samples": []})
    return result


def read_scenes(path, duration):
    if not path:
        return [{"id": "whole-clip", "start": 0.0, "end": duration}]
    spec = load_json(path)
    scenes = spec.get("scenes") if isinstance(spec, dict) else None
    if not isinstance(scenes, list) or not scenes:
        raise ValueError("--spec must contain a nonempty scenes list with id/start/end.")
    result = []
    for i, scene in enumerate(scenes):
        start, end = scene.get("start"), scene.get("end")
        if not finite_number(start) or not finite_number(end) or end <= start:
            raise ValueError(f"Scene {i}: start/end must be finite with end > start.")
        result.append({"id": str(scene.get("id", f"scene-{i}")), "start": float(start), "end": float(end)})
    return result


def rgb_frame(frame, width, height):
    with Image.open(frame["_path"]) as img:
        if img.size != (width, height):
            raise ValueError(f"actual image is {img.width}x{img.height}; expected {width}x{height}")
        return np.asarray(img.convert("RGB"), dtype=np.uint8).copy()


def scalar_metrics(difference, pixel_delta):
    return {
        "mae": float(np.mean(difference, dtype=np.float64) / 255),
        "changed_pixel_fraction": float(np.mean(np.any(difference > pixel_delta * 255, axis=2))),
        "exact_equal": bool(not np.any(difference)),
    }


def summarize(samples):
    if not samples:
        return {"compared_frames": 0, "mean_mae": None, "worst_mae": None, "p95_mae": None,
                "mean_changed_pixel_fraction": None, "worst_changed_pixel_fraction": None,
                "p95_changed_pixel_fraction": None, "exact_equal_frames": 0,
                "mean_motion_delta_error": None, "worst_motion_delta_error": None,
                "mean_ssim": None, "worst_ssim": None}
    maes = np.array([sample["mae"] for sample in samples])
    changed = np.array([sample["changed_pixel_fraction"] for sample in samples])
    temporal = [sample["motion_delta_error"] for sample in samples if sample.get("motion_delta_error") is not None]
    ssim = [sample["ssim"] for sample in samples if sample.get("ssim") is not None]
    durations = np.array([sample.get("duration", 1) for sample in samples])
    worst = samples[int(np.argmax(maes))]
    return {
        "compared_frames": len(samples),
        "mean_mae": float(maes.mean()),
        "duration_weighted_mean_mae": float(np.average(maes, weights=durations)),
        "worst_mae": float(maes.max()),
        "worst_mae_frame": worst["index"],
        "p95_mae": float(np.percentile(maes, 95)),
        "mean_changed_pixel_fraction": float(changed.mean()),
        "worst_changed_pixel_fraction": float(changed.max()),
        "p95_changed_pixel_fraction": float(np.percentile(changed, 95)),
        "exact_equal_frames": sum(sample["exact_equal"] for sample in samples),
        "mean_motion_delta_error": float(np.mean(temporal)) if temporal else None,
        "worst_motion_delta_error": float(np.max(temporal)) if temporal else None,
        "mean_ssim": float(np.mean(ssim)) if ssim else None,
        "worst_ssim": float(np.min(ssim)) if ssim else None,
    }


def noise_floor(pairs, width, height, fps, regions, pixel_delta, crf, pix_fmt):
    """Encode the compared reference frames through the delivery codec, decode, measure."""
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            raise RuntimeError(f"{tool} is required for --noise-floor")
    if pix_fmt == "yuv420p" and (width % 2 or height % 2):
        pix_fmt = "yuv444p"
    with tempfile.TemporaryDirectory(prefix=".noise-floor-") as tmp:
        encoded = Path(tmp) / "floor.mp4"
        encoder = subprocess.Popen(
            ["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "image2pipe", "-framerate", str(fps), "-i", "-",
             *delivery_encode_args(crf, pix_fmt), str(encoded)],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            for reference_frame, _ in pairs:
                encoder.stdin.write(Path(reference_frame["_path"]).read_bytes())
            encoder.stdin.close()
        except BrokenPipeError:
            pass
        stderr = encoder.stderr.read().decode(errors="replace")
        if encoder.wait():
            raise RuntimeError("noise-floor encode failed: " + stderr[-2000:])
        decoder = subprocess.Popen(
            ["ffmpeg", "-v", "error", "-nostdin", "-i", str(encoded), "-vf", delivery_decode_filter(),
             "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        size = width * height * 3
        samples, region_samples = [], {r["name"]: [] for r in regions}
        for reference_frame, _ in pairs:
            raw = decoder.stdout.read(size)
            if len(raw) != size:
                break
            decoded = np.frombuffer(raw, dtype=np.uint8).reshape(height, width, 3)
            original = rgb_frame(reference_frame, width, height)
            difference = np.abs(original.astype(np.int16) - decoded.astype(np.int16))
            samples.append({"index": reference_frame["index"], "time": reference_frame["time"],
                            "duration": reference_frame["duration"], **scalar_metrics(difference, pixel_delta)})
            for region in regions:
                if region["start"] <= reference_frame["time"] < region["end"]:
                    x, y, w, h = region["box"]
                    region_samples[region["name"]].append({"index": reference_frame["index"], "duration": reference_frame["duration"],
                                                           **scalar_metrics(difference[y:y + h, x:x + w], pixel_delta)})
        decoder.stdout.close()
        decoder.wait()
    if len(samples) != len(pairs):
        raise RuntimeError(f"noise-floor decode produced {len(samples)} of {len(pairs)} frames")
    return {
        "method": f"reference frames -> H.264 {pix_fmt} CRF {crf}, tagged BT.709 -> decoded RGB, versus reference",
        "meaning": "Estimated error that one lossy codec pass alone causes on this content. Not the unknown master's error.",
        "crf": crf, "pix_fmt": pix_fmt,
        "summary": summarize(samples),
        "regions": {name: summarize(items) for name, items in region_samples.items()},
        "by_index": {s["index"]: s for s in samples},
    }


def heat_image(error):
    """Black -> red -> yellow -> white heat map of a 0..255 float error image."""
    scaled = np.clip(error * 4, 0, 765)
    heat = np.zeros(error.shape + (3,), dtype=np.uint8)
    heat[..., 0] = np.clip(scaled, 0, 255)
    heat[..., 1] = np.clip(scaled - 255, 0, 255)
    heat[..., 2] = np.clip(scaled - 510, 0, 255)
    return heat


def evidence_images(reference, candidate_by_index, reference_by_index, worst, out):
    evidence = []
    target = out / "worst-frames"
    target.mkdir(parents=True, exist_ok=True)
    width, height = reference["width"], reference["height"]
    for sample in worst:
        i = sample["index"]
        a = rgb_frame(reference_by_index[i], width, height)
        b = rgb_frame(candidate_by_index[i], width, height)
        ia, ib = Image.fromarray(a), Image.fromarray(b)
        pair = Image.new("RGB", (width * 2, height + 32), (24, 25, 29))
        pair.paste(ia, (0, 32)); pair.paste(ib, (width, 32))
        draw = ImageDraw.Draw(pair)
        draw.text((8, 8), "REFERENCE", fill="white")
        draw.text((width + 8, 8), "CANDIDATE", fill="white")
        prefix = f"frame-{i:06d}"
        paths = {"pair": f"worst-frames/{prefix}-pair.png", "overlay": f"worst-frames/{prefix}-overlay.png",
                 "difference": f"worst-frames/{prefix}-difference.png"}
        pair.save(out / paths["pair"])
        Image.blend(ia, ib, 0.5).save(out / paths["overlay"])
        error = np.max(np.abs(a.astype(np.int16) - b.astype(np.int16)), axis=2).astype(np.float64)
        Image.fromarray(heat_image(error)).save(out / paths["difference"])
        evidence.append({"index": i, "time": sample["time"], "mae": sample["mae"], **paths})
    return evidence


def timeline_svg(samples, scenes, threshold, floor_by_index, evidence):
    if not samples:
        return ""
    w, h, pad, top_pad = 1000, 240, 48, 52
    t0, t1 = samples[0]["time"], samples[-1]["time"] + samples[-1]["duration"]
    span = max(t1 - t0, 1e-9)
    data_top = max([s["mae"] for s in samples] + [f["mae"] for f in floor_by_index.values()])
    top = (max(data_top, threshold) if threshold <= data_top * 3 else data_top) * 1.15 or 1
    def x(t): return pad + (t - t0) / span * (w - 2 * pad)
    def y(v): return h - pad - min(v, top) / top * (h - pad - top_pad)
    line = " ".join(f"{x(s['time']):.1f},{y(s['mae']):.1f}" for s in samples)
    parts = [f"<svg viewBox='0 0 {w} {h}' role='img' aria-label='Per-frame MAE over time' style='width:100%;height:auto;background:#0c0e13;border-radius:8px'>"]
    for scene in scenes:
        if t0 <= scene["start"] <= t1:
            parts.append(f"<line x1='{x(scene['start']):.1f}' x2='{x(scene['start']):.1f}' y1='{top_pad}' y2='{h - pad}' stroke='#3a4050'/>"
                         f"<text x='{x(scene['start']) + 3:.1f}' y='{top_pad + 12}' fill='#9aa4b8' font-size='11'>{html.escape(scene['id'])}</text>")
    if threshold <= top:
        parts.append(f"<line x1='{pad}' x2='{w - pad}' y1='{y(threshold):.1f}' y2='{y(threshold):.1f}' stroke='#d9a23b' stroke-dasharray='5 4'/>"
                     f"<text x='{w - pad - 120}' y='{y(threshold) - 4:.1f}' fill='#d9a23b' font-size='11'>worst_mae limit</text>")
    else:
        parts.append(f"<text x='{w - pad - 260}' y='{top_pad - 6}' fill='#d9a23b' font-size='11'>worst_mae limit {threshold:.3f} is above this scale</text>")
    parts.append(f"<text x='{pad - 4}' y='{top_pad + 4}' fill='#9aa4b8' font-size='10' text-anchor='end'>{top:.4f}</text>"
                 f"<text x='{pad - 4}' y='{h - pad}' fill='#9aa4b8' font-size='10' text-anchor='end'>0</text>")
    if floor_by_index:
        floor_line = " ".join(f"{x(s['time']):.1f},{y(floor_by_index[s['index']]['mae']):.1f}" for s in samples if s["index"] in floor_by_index)
        parts.append(f"<polyline points='{floor_line}' fill='none' stroke='#5f8f6a' stroke-width='1.5'/>")
    parts.append(f"<polyline points='{line}' fill='none' stroke='#7aa7ff' stroke-width='1.8'/>")
    for e in evidence:
        parts.append(f"<circle cx='{x(e['time']):.1f}' cy='{y(e['mae']):.1f}' r='4' fill='#ff6b6b'><title>frame {e['index']}</title></circle>")
    parts.append(f"<text x='{pad}' y='{h - 10}' fill='#9aa4b8' font-size='11'>{t0:.2f}s</text>"
                 f"<text x='{w - pad - 40}' y='{h - 10}' fill='#9aa4b8' font-size='11'>{t1:.2f}s</text>"
                 f"<text x='{pad}' y='18' fill='#9aa4b8' font-size='11'>MAE (blue)" + (", codec floor (green)" if floor_by_index else "") +
                 ", worst frames (red)</text></svg>")
    return "".join(parts)


def report_html(report, timeline):
    esc = html.escape
    def value(number):
        return "n/a" if number is None else f"{number:.6f}" if isinstance(number, float) else esc(str(number))
    def sharp(scene):
        verdict = scene.get("motion_sharpness") or {}
        if "ratio" not in verdict:
            return "n/a"
        flag = {"candidate-too-sharp": " ⚠ too sharp", "candidate-too-soft": " ⚠ too soft"}.get(verdict["status"], "")
        return f"{verdict['ratio']:.2f}×{flag}"
    def link(scene):
        return f"<a href='{esc(scene['error_map'], quote=True)}'>map</a>" if scene.get("error_map") else ""
    gates = "".join(f"<tr><td>{esc(g['name'])}</td><td>{value(g['value'])}</td><td>{value(g.get('floor'))}</td><td>{value(g['limit'])}</td><td>{'PASS' if g['pass'] else 'FAIL'}</td></tr>" for g in report.get("gates", []))
    errors = "".join(f"<li>{esc(error)}</li>" for error in report.get("validity_errors", [])) or "<li>No manifest or coverage errors.</li>"
    regions = "".join(f"<tr><td>{esc(r['name'])}</td><td>{r['summary']['compared_frames']}</td><td>{value(r['summary']['mean_mae'])}</td><td>{value(r['summary']['worst_mae'])}</td><td>{value(r['summary'].get('mean_ssim'))}</td></tr>" for r in report.get("regions", []))
    scenes = "".join(f"<tr><td>{esc(s['id'])}</td><td>{s['start']:.3f}–{s['end']:.3f}s</td><td>{s['summary']['compared_frames']}</td><td>{value(s['summary']['mean_mae'])}</td><td>{value(s['summary']['worst_mae'])}</td><td>{value(s['summary'].get('mean_ssim'))}</td><td>{sharp(s)}</td><td>{link(s)}</td></tr>" for s in report.get("scenes", []))
    maps = "".join(f"<figure><img src='{esc(s['error_map'], quote=True)}' alt='Mean error map for {esc(s['id'])}'><figcaption>{esc(s['id'])}: mean per-pixel error over the scene (left) on the scene's middle reference frame (right). Persistent bright areas are layout, colour or typography errors rather than timing.</figcaption></figure>" for s in report.get("scenes", []) if s.get("error_map"))
    images = "".join(f"<section><h3>Frame {e['index']} at {e['time']:.6f}s</h3><p>Raw MAE: {e['mae']:.6f}</p><img src='{esc(e['pair'], quote=True)}' alt='Reference and candidate at the same time'><div class='images'><figure><img src='{esc(e['overlay'], quote=True)}' alt='50 percent overlay'><figcaption>50% overlay</figcaption></figure><figure><img src='{esc(e['difference'], quote=True)}' alt='Absolute difference heat map'><figcaption>Maximum channel difference ×4 (red → yellow → white); black = equal.</figcaption></figure></div></section>" for e in report.get("evidence", []))
    floor = report.get("noise_floor")
    floor_text = (f"<p>Codec noise floor ({esc(floor['method'])}): mean MAE {value(floor['summary']['mean_mae'])}, mean changed fraction {value(floor['summary']['mean_changed_pixel_fraction'])}. Gates use <em>limit + floor</em>.</p>" if floor else "<p>No codec noise floor was measured (use <code>--noise-floor</code>); gates are absolute.</p>")
    partial = "<p><strong>Partial comparison for iteration only — not a final result.</strong></p>" if report.get("partial") else ""
    warning_items = "".join(f"<li>{esc(w)}</li>" for w in report.get("warnings", []))
    partial += f"<section><h2>Warnings</h2><ul>{warning_items}</ul></section>" if warning_items else ""
    return """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Motion reconstruction comparison</title><style>body{font:16px/1.6 system-ui,sans-serif;max-width:1200px;margin:40px auto;padding:0 24px;background:#101218;color:#edf0f6}h1,h2,h3{line-height:1.2}section{margin:32px 0;padding:20px;background:#181c25;border-radius:12px}table{border-collapse:collapse;width:100%;margin:16px 0}td,th{text-align:left;padding:10px;border-bottom:1px solid #3a4050}img{display:block;width:100%;height:auto;border:1px solid #3a4050}.images{display:grid;grid-template-columns:1fr 1fr;gap:12px}figure{margin:12px 0}small,figcaption{color:#bcc5d8}code{overflow-wrap:anywhere}a{color:#9cc0ff}@media(max-width:650px){.images{grid-template-columns:1fr}}</style>""" + f"""<h1>Motion reconstruction comparison</h1>{partial}<p><strong>{esc(report.get('verdict','invalid_comparison'))}</strong></p><p>Exact decoded RGB equality: <strong>{report.get('exact_rgb_match',False)}</strong>. Within declared tolerances: <strong>{report.get('within_tolerances',False)}</strong>.</p><p>Human review is required. Provisional tolerances are engineering defaults, not a calibrated perceptual score. No frames are resized, time-warped or automatically aligned.</p><p>Reference: <code>{esc(report.get('reference_path',''))}</code><br>Candidate: <code>{esc(report.get('candidate_path',''))}</code></p><h2>Error over time</h2>{timeline}<h2>Coverage and validity</h2><ul>{errors}</ul><p>Compared frames: {report.get('summary',{}).get('compared_frames',0)} / {report.get('reference_frame_count',0)} reference frames; candidate frame count: {report.get('candidate_frame_count',0)}.</p>{floor_text}<h2>Gates</h2><table><tr><th>Metric</th><th>Observed</th><th>Codec floor</th><th>Maximum</th><th>Result</th></tr>{gates}</table><p>MAE is mean absolute RGB channel error divided by 255. Changed fraction counts pixels exceeding the declared per-channel tolerance. SSIM is luma structural similarity (1 = identical), a diagnostic. Temporal difference error compares signed frame-to-frame changes and is divided by 510; it does not prove matching easing or object trajectories.</p><h2>Scenes</h2><table><tr><th>Scene</th><th>Time</th><th>Frames</th><th>Mean MAE</th><th>Worst MAE</th><th>Mean SSIM</th><th>Moving-edge sharpness (render / reference)</th><th>Error map</th></tr>{scenes}</table>{maps}<h2>Regions</h2><table><tr><th>Region</th><th>Frames</th><th>Mean MAE</th><th>Worst MAE</th><th>Mean SSIM</th></tr>{regions}</table><h2>Worst observed frames</h2>{images or '<p>No valid image pairs were available.</p>'}<p>Full measurements and thresholds: <a href="report.json">report.json</a>.</p></html>"""


def write_report(out, report, timeline=""):
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    (out / "report.html").write_text(report_html(report, timeline), encoding="utf-8")


def compare(args):
    out = Path(args.out).resolve()
    report = {"schema_version": 2, "reference_path": str(Path(args.reference).resolve()),
              "candidate_path": str(Path(args.candidate).resolve()), "human_review_required": True,
              "threshold_status": "provisional_engineering_defaults", "validity_errors": [],
              "exact_rgb_match": False, "within_tolerances": False, "verdict": "invalid_comparison"}
    errors = report["validity_errors"]
    timeline = ""
    try:
        thresholds = normalized_thresholds(args.thresholds)
        report["thresholds"] = thresholds
        if args.thresholds:
            report["threshold_status"] = "explicit_custom_thresholds_not_perceptually_calibrated"
        tolerance = thresholds["time_tolerance_seconds"]
        raw_candidate = load_json(args.candidate)
        candidate_partial = isinstance(raw_candidate, dict) and isinstance(raw_candidate.get("partial"), dict)
        reference = read_manifest(args.reference, "reference", errors, tolerance)
        candidate = read_manifest(args.candidate, "candidate", errors, tolerance, partial=candidate_partial)
        report.update(reference_frame_count=len(reference["frames"]), candidate_frame_count=len(candidate["frames"]),
                      reference_manifest_sha256=reference["_sha256"], candidate_manifest_sha256=candidate["_sha256"])
        for key in ("width", "height"):
            if reference.get(key) != candidate.get(key):
                errors.append(f"Manifest {key} mismatch: {reference.get(key)} versus {candidate.get(key)}; resizing is disabled.")
        if reference["_fps_fraction"] != candidate["_fps_fraction"]:
            errors.append("Manifest FPS mismatch.")
        if finite_number(reference.get("duration")) and finite_number(candidate.get("duration")):
            if abs(reference["duration"] - candidate["duration"]) > tolerance:
                errors.append("Manifest total duration mismatch.")
        dimensions_valid = all(integer(m.get(k)) and m[k] > 0 for m in (reference, candidate) for k in ("width", "height"))
        if not dimensions_valid or not finite_number(reference.get("duration")):
            raise ValueError("Cannot compute image metrics with invalid geometry or duration.")
        width, height = reference["width"], reference["height"]
        reference_by_index = {f.get("index"): f for f in reference["frames"] if isinstance(f, dict)}
        candidate_by_index = {f.get("index"): f for f in candidate["frames"] if isinstance(f, dict)}

        # Which reference indices take part in this comparison.
        if args.frames:
            first, last = parse_index_range(args.frames, len(reference["frames"]))
        elif candidate_partial:
            first = candidate["frames"][0].get("index", 0)
            last = first + len(candidate["frames"])
        else:
            first, last = 0, len(reference["frames"])
        partial = (first, last) != (0, len(reference["frames"]))
        report["partial"] = {"first_index": first, "end_index": last} if partial else None
        if not partial and len(reference["frames"]) != len(candidate["frames"]):
            errors.append(f"Frame count mismatch: {len(reference['frames'])} reference, {len(candidate['frames'])} candidate. Partial overlap cannot pass.")
        for i in range(first, last):
            if i not in candidate_by_index:
                errors.append(f"Frame {i}: candidate has no frame with this index.")

        regions = read_regions(args.regions, width, height, reference["duration"], tolerance)
        scenes = read_scenes(args.spec, reference["duration"])
        for scene in scenes:
            scene.update(samples=[], _accumulator=None, _count=0, _middle=None, _sharp_ref=[], _sharp_cand=[])
        previous_ref_luma = previous_cand_luma = None
        samples = []
        pairs = []
        previous_ref = previous_candidate = previous_error = None
        previous_index = -2
        for i in range(first, last):
            r, c = reference_by_index.get(i), candidate_by_index.get(i)
            if not r or not c or not r.get("_valid") or not c.get("_valid"):
                previous_ref = previous_candidate = previous_error = None
                continue
            if abs(r["time"] - c["time"]) > tolerance:
                errors.append(f"Frame {i}: timestamp mismatch {r['time']:.9f}s versus {c['time']:.9f}s.")
            if abs(r["duration"] - c["duration"]) > tolerance:
                errors.append(f"Frame {i}: duration mismatch {r['duration']:.9f}s versus {c['duration']:.9f}s.")
            try:
                a = rgb_frame(r, width, height)
                b = rgb_frame(c, width, height)
            except (OSError, ValueError, KeyError) as exc:
                errors.append(f"Frame {i}: {exc}")
                previous_ref = previous_candidate = previous_error = None
                previous_ref_luma = previous_cand_luma = None
                continue
            pairs.append((r, c))
            signed_error = a.astype(np.int16) - b.astype(np.int16)
            difference = np.abs(signed_error)
            sample = {"index": i, "time": r["time"], "candidate_time": c["time"], "duration": r["duration"],
                      **scalar_metrics(difference, thresholds["pixel_delta"]), "motion_delta_error": None,
                      "ssim": None if args.no_ssim else ssim_luma(a, b)}
            temporal_error = None
            ref_luma, cand_luma = luma(a), luma(b)
            if previous_ref_luma is not None and previous_index == i - 1:
                sample["moving_edge_sharpness_reference"] = moving_edge_sharpness(previous_ref_luma, ref_luma)
                sample["moving_edge_sharpness_candidate"] = moving_edge_sharpness(previous_cand_luma, cand_luma)
            previous_ref_luma, previous_cand_luma = ref_luma, cand_luma
            if previous_error is not None and previous_index == i - 1:
                temporal_error = np.abs(signed_error - previous_error)
                sample["motion_delta_error"] = float(np.mean(temporal_error, dtype=np.float64) / 510)
                sample["reference_change_energy"] = float(np.mean(np.abs(a.astype(np.int16) - previous_ref.astype(np.int16)), dtype=np.float64) / 255)
                sample["candidate_change_energy"] = float(np.mean(np.abs(b.astype(np.int16) - previous_candidate.astype(np.int16)), dtype=np.float64) / 255)
            samples.append(sample)
            for region in regions:
                if region["start"] <= r["time"] < region["end"]:
                    x, y, w, h = region["box"]
                    sub = {"index": i, "time": r["time"], "duration": r["duration"],
                           **scalar_metrics(difference[y:y+h, x:x+w], thresholds["pixel_delta"]),
                           "motion_delta_error": float(np.mean(temporal_error[y:y+h, x:x+w], dtype=np.float64) / 510) if temporal_error is not None else None,
                           "ssim": None if args.no_ssim else ssim_luma(a[y:y+h, x:x+w], b[y:y+h, x:x+w])}
                    region["samples"].append(sub)
            per_pixel = difference.max(axis=2).astype(np.float32)
            for scene in scenes:
                if scene["start"] <= r["time"] < scene["end"]:
                    scene["samples"].append(sample)
                    scene["_sharp_ref"].append(sample.get("moving_edge_sharpness_reference"))
                    scene["_sharp_cand"].append(sample.get("moving_edge_sharpness_candidate"))
                    scene["_accumulator"] = per_pixel.copy() if scene["_accumulator"] is None else scene["_accumulator"] + per_pixel
                    scene["_count"] += 1
            previous_ref, previous_candidate, previous_error, previous_index = a, b, signed_error, i
        summary = summarize(samples)
        report["summary"] = summary
        for region in regions:
            region["summary"] = summarize(region["samples"])
            if not region["samples"] and not partial:
                errors.append(f"Region {region['name']}: active interval contains no valid comparison samples.")
        report["regions"] = regions

        maps_dir = out / "error-maps"
        blur_samples = None
        try:
            blur_samples = (load_json(args.candidate).get("render") or {}).get("motion_blur", {}).get("samples")
        except (OSError, ValueError, AttributeError):
            pass
        warnings = report.setdefault("warnings", [])
        for scene in scenes:
            scene["summary"] = summarize(scene.pop("samples"))
            scene["motion_sharpness"] = sharpness_verdict(scene.pop("_sharp_ref"), scene.pop("_sharp_cand"))
            advice = sharpness_advice(scene["id"], scene["motion_sharpness"], blur_samples)
            if advice:
                scene["motion_sharpness"]["advice"] = advice
                if args.spec:
                    warnings.append(advice)
            accumulator, count = scene.pop("_accumulator"), scene.pop("_count")
            scene.pop("_middle", None)
            if accumulator is not None and count:
                maps_dir.mkdir(parents=True, exist_ok=True)
                mean_error = accumulator / count
                middle_time = (max(scene["start"], reference_by_index[first]["time"]) + min(scene["end"], reference_by_index[last - 1]["time"])) / 2
                middle = min((reference_by_index[i] for i in range(first, last)), key=lambda f: abs(f["time"] - middle_time))
                base = rgb_frame(middle, width, height)
                composite = Image.new("RGB", (width * 2, height))
                composite.paste(Image.fromarray(heat_image(mean_error)), (0, 0))
                composite.paste(Image.fromarray(base), (width, 0))
                name = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in scene["id"])
                scene["error_map"] = f"error-maps/{name}.png"
                composite.save(out / scene["error_map"])
                ys, xs = np.unravel_index(np.argsort(mean_error, axis=None)[-1:], mean_error.shape)
                scene["peak_mean_error"] = {"x": int(xs[0]), "y": int(ys[0]), "value_8bit": float(mean_error[ys[0], xs[0]])}
        report["scenes"] = scenes
        # Fixed one-second windows localise motion-sharpness problems inside long scenes.
        windows = {}
        for sample in samples:
            windows.setdefault(int(sample["time"] // 1.0), []).append(sample)
        sharpness_windows = []
        for key in sorted(windows):
            verdict = sharpness_verdict([x.get("moving_edge_sharpness_reference") for x in windows[key]],
                                        [x.get("moving_edge_sharpness_candidate") for x in windows[key]])
            sharpness_windows.append({"start": float(key), "end": float(key + 1), **verdict})
        report["motion_sharpness_windows"] = sharpness_windows
        if not args.spec:
            runs = []
            for window in sharpness_windows:
                if window["status"] in ("candidate-too-sharp", "candidate-too-soft"):
                    if runs and runs[-1]["status"] == window["status"] and runs[-1]["end"] == window["start"]:
                        runs[-1]["end"] = window["end"]
                        runs[-1]["ratios"].append(window["ratio"])
                    else:
                        runs.append({"status": window["status"], "start": window["start"], "end": window["end"], "ratios": [window["ratio"]]})
            for run in runs:
                ratio = max(run["ratios"]) if run["status"] == "candidate-too-sharp" else min(run["ratios"])
                advice = sharpness_advice(f"{run['start']:.0f}-{run['end']:.0f}s", {"status": run["status"], "ratio": ratio}, blur_samples)
                if advice:
                    warnings.append(advice)

        if len(samples) != last - first or (not partial and len(samples) != len(candidate["frames"])):
            errors.append(f"Incomplete decoded coverage: {len(samples)} valid pairs of {last - first}. Every frame is required.")

        floor = None
        if args.noise_floor and pairs:
            fps = reference["_fps_fraction"] or Fraction(30)
            floor = noise_floor(pairs, width, height, f"{fps.numerator}/{fps.denominator}", regions,
                                thresholds["pixel_delta"], args.floor_crf, args.floor_pix_fmt)
            floor_by_index = floor.pop("by_index")
            report["noise_floor"] = floor
            for sample in samples:
                f = floor_by_index.get(sample["index"])
                if f:
                    sample["floor_mae"] = f["mae"]
                    sample["floor_changed_pixel_fraction"] = f["changed_pixel_fraction"]
        else:
            floor_by_index = {}

        gates = []
        def gate(name, metric, limit, floor_value=None, optional=False):
            effective = limit + (floor_value or 0)
            passed = bool(metric is None or metric <= effective) if optional else bool(metric is not None and metric <= effective)
            gates.append({"name": name, "value": metric, "limit": limit, "floor": floor_value,
                          "effective_limit": effective, "pass": passed})
        floor_summary = floor["summary"] if floor else {}
        for key in ("mean_mae", "worst_mae", "mean_changed_pixel_fraction", "worst_changed_pixel_fraction"):
            gate(key, summary[key], thresholds[key], floor_summary.get(key))
        for key in ("mean_motion_delta_error", "worst_motion_delta_error"):
            gate(key, summary[key], thresholds[key], optional=len(samples) <= 1)
        for region in regions:
            if partial and not region["samples"]:
                continue
            region_floor = floor["regions"].get(region["name"], {}) if floor else {}
            gate(f"region:{region['name']}:mean_mae", region["summary"]["mean_mae"], thresholds["max_region_mean_mae"], region_floor.get("mean_mae"))
            gate(f"region:{region['name']}:worst_mae", region["summary"]["worst_mae"], thresholds["max_region_worst_mae"], region_floor.get("worst_mae"))
            gate(f"region:{region['name']}:worst_motion_delta_error", region["summary"]["worst_motion_delta_error"], thresholds["max_region_motion_delta_error"], optional=len(region["samples"]) <= 1)
        report["gate_mode"] = "limit_plus_codec_noise_floor" if floor else "absolute"
        report["gates"] = gates
        report["frames"] = samples
        report["setup_valid"] = not errors
        report["exact_rgb_match"] = bool(not errors and samples and all(s["exact_equal"] for s in samples))
        report["within_tolerances"] = bool(not errors and gates and all(g["pass"] for g in gates))
        verdict = "invalid_comparison" if errors else "exact_rgb_match" if report["exact_rgb_match"] else "within_declared_tolerances" if report["within_tolerances"] else "outside_declared_tolerances"
        report["verdict"] = ("partial_" + verdict) if partial else verdict
        report["final"] = not partial
        report["metric_definitions"] = {
            "mae": "Mean absolute decoded RGB channel difference divided by 255; frame means have equal weight.",
            "changed_pixel_fraction": "Fraction of RGB pixels with any channel delta greater than pixel_delta * 255; anti-aliasing is not excluded.",
            "exact_rgb_match": "All corresponding decoded RGB values match. This is not file-byte or alpha-channel equality.",
            "motion_delta_error": "Mean absolute difference between signed consecutive RGB changes divided by 510. Diagnostic temporal signal, not proof of true easing or object trajectories.",
            "ssim": "Mean structural similarity of BT.709 luma, 8x8 uniform window, 1 = identical. Diagnostic only; not gated.",
            "motion_sharpness": "Per scene: mean 90th-percentile luma edge step inside pixels that moved since the previous frame, candidate / reference. Above 1.3 the render's moving edges are much harder (missing motion blur or soft edges); below 0.75 they are blurrier. Diagnostic warning, not gated.",
            "noise_floor": "Same metrics between the reference and its own delivery-codec round trip; gates allow limit + floor when measured.",
            "scenes": "Summaries per motion-spec scene (start <= time < end) plus a mean per-pixel error map for each scene.",
            "regions": "Boxes stay in source pixel coordinates. Evaluate samples where start <= frame.time < end.",
            "alignment": "No automatic spatial scaling, offset search, timestamp shift or temporal warping is performed. Use diagnose_offsets.py for diagnosis only.",
        }
        severity = {s["index"]: max(s["mae"] / max(thresholds["worst_mae"], 1e-12),
                                  s["changed_pixel_fraction"] / max(thresholds["worst_changed_pixel_fraction"], 1e-12),
                                  (s.get("motion_delta_error") or 0) / max(thresholds["worst_motion_delta_error"], 1e-12)) for s in samples}
        for region in regions:
            for sample in region["samples"]:
                severity[sample["index"]] = max(severity[sample["index"]], sample["mae"] / max(thresholds["max_region_worst_mae"], 1e-12),
                                                (sample.get("motion_delta_error") or 0) / max(thresholds["max_region_motion_delta_error"], 1e-12))
        report["evidence_ranking"] = f"Maximum per-frame threshold ratio across full-frame, region and temporal errors. Up to {args.evidence_count} full-resolution image pairs, at least {max(1, args.evidence_count // 4)} frames apart."
        ranked = sorted(samples, key=lambda sample: (severity[sample["index"]], sample["mae"]), reverse=True)
        spacing = max(1, args.evidence_count // 4)
        worst = []
        for sample in ranked:
            if len(worst) >= args.evidence_count:
                break
            if all(abs(sample["index"] - w["index"]) >= spacing for w in worst):
                worst.append(sample)
        report["evidence"] = evidence_images(reference, candidate_by_index, reference_by_index, worst, out) if worst else []
        timeline = timeline_svg(samples, scenes, thresholds["worst_mae"], floor_by_index, report["evidence"])
    except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError, RuntimeError, json.JSONDecodeError) as exc:
        errors.append(str(exc))
        report["setup_valid"] = False
        report["exact_rgb_match"] = False
        report["within_tolerances"] = False
        report["verdict"] = "invalid_comparison"
    write_report(out, report, timeline)
    summary = report.get("summary", {})
    print(json.dumps({"verdict": report["verdict"], "report": str(out / "report.html"),
                      "exact_rgb_match": report["exact_rgb_match"], "within_tolerances": report["within_tolerances"],
                      "mean_mae": summary.get("mean_mae"), "worst_mae": summary.get("worst_mae"),
                      "worst_mae_frame": summary.get("worst_mae_frame"), "mean_ssim": summary.get("mean_ssim"),
                      "noise_floor_mean_mae": report.get("noise_floor", {}).get("summary", {}).get("mean_mae"),
                      "failed_gates": [g["name"] for g in report.get("gates", []) if not g["pass"]],
                      "worst_scenes": [s["id"] for s in sorted(report.get("scenes", []), key=lambda s: -(s["summary"]["mean_mae"] or 0))[:3]],
                      "warnings": report.get("warnings", []),
                      "validity_error_count": len(errors)}, indent=2))
    return 2 if errors else 0 if report["within_tolerances"] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("reference", help="Reference manifest JSON.")
    parser.add_argument("candidate", help="Candidate manifest JSON (complete or partial render).")
    parser.add_argument("--out", required=True, help="Evidence/report directory.")
    parser.add_argument("--regions", help="JSON list of named pixel regions with optional start/end seconds.")
    parser.add_argument("--spec", help="motion-spec.json; its scenes get summaries and mean error maps.")
    parser.add_argument("--thresholds", help="Explicit threshold overrides as a JSON object.")
    parser.add_argument("--frames", help="Compare only reference indices A:B (iteration; verdict is partial).")
    parser.add_argument("--noise-floor", action="store_true", help="Measure the delivery-codec floor on the reference and gate on limit + floor.")
    parser.add_argument("--floor-crf", type=int, default=16, help="CRF for the noise-floor round trip (default 16, as the renderer).")
    parser.add_argument("--floor-pix-fmt", choices=("yuv420p", "yuv444p"), default="yuv420p")
    parser.add_argument("--evidence-count", type=int, default=6, help="Number of worst-frame image sets (default 6).")
    parser.add_argument("--no-ssim", action="store_true", help="Skip SSIM (faster on long 4K clips).")
    args = parser.parse_args()
    if args.evidence_count < 0 or args.evidence_count > 100:
        parser.error("--evidence-count must be between 0 and 100")
    return compare(args)


if __name__ == "__main__":
    sys.exit(main())
