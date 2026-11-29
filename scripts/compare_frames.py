#!/usr/bin/env python3
"""Compare decoded RGB frames at their original timestamps, without alignment or resizing.

Adapted workflow and temporal-difference idea from Reanimate, copyright (c) 2026
Niaz Morshed, MIT. See ../references/licenses/Reanimate.txt. This implementation
adds strict manifest validation, complete coverage, region gates and bounded-memory
comparison. Passing provisional tolerances is not proof of perceptual equivalence.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import math
import sys
from fractions import Fraction
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw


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


def read_manifest(path, label, errors, tolerance):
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
    prior = None
    for position, frame in enumerate(frames):
        prefix = f"{label} frame {position}"
        if not isinstance(frame, dict):
            errors.append(f"{prefix}: entry must be an object.")
            frames[position] = {"_valid": False}
            prior = None
            continue
        frame["_valid"] = True
        if not integer(frame.get("index")) or frame["index"] != position:
            errors.append(f"{prefix}: index must equal its zero-based position.")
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
            if position == 0 and abs(frame["time"]) > tolerance:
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
        if abs(last_end - manifest["duration"]) > tolerance:
            errors.append(f"{label}: final frame coverage {last_end:.9f}s differs from duration {manifest['duration']:.9f}s.")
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
                "mean_motion_delta_error": None, "worst_motion_delta_error": None}
    maes = np.array([sample["mae"] for sample in samples])
    changed = np.array([sample["changed_pixel_fraction"] for sample in samples])
    temporal = [sample["motion_delta_error"] for sample in samples if sample.get("motion_delta_error") is not None]
    durations = np.array([sample.get("duration", 1) for sample in samples])
    return {
        "compared_frames": len(samples),
        "mean_mae": float(maes.mean()),
        "duration_weighted_mean_mae": float(np.average(maes, weights=durations)),
        "worst_mae": float(maes.max()),
        "p95_mae": float(np.percentile(maes, 95)),
        "mean_changed_pixel_fraction": float(changed.mean()),
        "worst_changed_pixel_fraction": float(changed.max()),
        "p95_changed_pixel_fraction": float(np.percentile(changed, 95)),
        "exact_equal_frames": sum(sample["exact_equal"] for sample in samples),
        "mean_motion_delta_error": float(np.mean(temporal)) if temporal else None,
        "worst_motion_delta_error": float(np.max(temporal)) if temporal else None,
    }


def evidence_images(reference, candidate, worst, out):
    evidence = []
    target = out / "worst-frames"
    target.mkdir(parents=True, exist_ok=True)
    width, height = reference["width"], reference["height"]
    for sample in worst:
        i = sample["index"]
        a = rgb_frame(reference["frames"][i], width, height)
        b = rgb_frame(candidate["frames"][i], width, height)
        ia, ib = Image.fromarray(a), Image.fromarray(b)
        pair = Image.new("RGB", (width * 2, height + 32), (24, 25, 29))
        pair.paste(ia, (0, 32)); pair.paste(ib, (width, 32))
        draw = ImageDraw.Draw(pair)
        # Full timestamps live in the HTML caption; short labels also fit small source clips.
        draw.text((8, 8), "REFERENCE", fill="white")
        draw.text((width + 8, 8), "CANDIDATE", fill="white")
        prefix = f"frame-{i:06d}"
        paths = {"pair": f"worst-frames/{prefix}-pair.png", "overlay": f"worst-frames/{prefix}-overlay.png",
                 "difference": f"worst-frames/{prefix}-difference.png"}
        pair.save(out / paths["pair"])
        Image.blend(ia, ib, 0.5).save(out / paths["overlay"])
        error = np.max(np.abs(a.astype(np.int16) - b.astype(np.int16)), axis=2)
        heat = np.zeros_like(a)
        heat[:, :, 0] = np.minimum(255, error * 4).astype(np.uint8)
        Image.fromarray(heat).save(out / paths["difference"])
        evidence.append({"index": i, "time": sample["time"], "mae": sample["mae"], **paths})
    return evidence


def report_html(report):
    esc = html.escape
    def value(number):
        return "n/a" if number is None else f"{number:.6f}" if isinstance(number, float) else esc(str(number))
    gates = "".join(f"<tr><td>{esc(g['name'])}</td><td>{value(g['value'])}</td><td>{value(g['limit'])}</td><td>{'PASS' if g['pass'] else 'FAIL'}</td></tr>" for g in report.get("gates", []))
    errors = "".join(f"<li>{esc(error)}</li>" for error in report.get("validity_errors", [])) or "<li>No manifest or coverage errors.</li>"
    regions = "".join(f"<tr><td>{esc(r['name'])}</td><td>{r['summary']['compared_frames']}</td><td>{value(r['summary']['mean_mae'])}</td><td>{value(r['summary']['worst_mae'])}</td></tr>" for r in report.get("regions", []))
    images = "".join(f"<section><h3>Frame {e['index']} at {e['time']:.6f}s</h3><p>Raw MAE: {e['mae']:.6f}</p><img src='{esc(e['pair'], quote=True)}' alt='Reference and candidate at the same time'><div class='images'><figure><img src='{esc(e['overlay'], quote=True)}' alt='50 percent overlay'><figcaption>50% overlay</figcaption></figure><figure><img src='{esc(e['difference'], quote=True)}' alt='Absolute difference heat map'><figcaption>Maximum channel difference, red gain 4×; black = equal.</figcaption></figure></div></section>" for e in report.get("evidence", []))
    return """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Motion reconstruction comparison</title><style>body{font:16px/1.6 system-ui,sans-serif;max-width:1200px;margin:40px auto;padding:0 24px;background:#101218;color:#edf0f6}h1,h2,h3{line-height:1.2}section{margin:32px 0;padding:20px;background:#181c25;border-radius:12px}table{border-collapse:collapse;width:100%;margin:16px 0}td,th{text-align:left;padding:10px;border-bottom:1px solid #3a4050}img{display:block;width:100%;height:auto;border:1px solid #3a4050}.images{display:grid;grid-template-columns:1fr 1fr;gap:12px}figure{margin:12px 0}small,figcaption{color:#bcc5d8}code{overflow-wrap:anywhere}@media(max-width:650px){.images{grid-template-columns:1fr}}</style>""" + f"""<h1>Motion reconstruction comparison</h1><p><strong>{esc(report.get('verdict','invalid_comparison'))}</strong></p><p>Exact decoded RGB equality: <strong>{report.get('exact_rgb_match',False)}</strong>. Within declared tolerances: <strong>{report.get('within_tolerances',False)}</strong>.</p><p>Human review is required. Provisional tolerances are engineering defaults, not a calibrated perceptual score. No frames are resized, time-warped or automatically aligned.</p><p>Reference: <code>{esc(report.get('reference_path',''))}</code><br>Candidate: <code>{esc(report.get('candidate_path',''))}</code></p><h2>Coverage and validity</h2><ul>{errors}</ul><p>Compared frames: {report.get('summary',{}).get('compared_frames',0)} / {report.get('reference_frame_count',0)} reference frames; candidate frame count: {report.get('candidate_frame_count',0)}.</p><h2>Gates</h2><table><tr><th>Metric</th><th>Observed</th><th>Maximum</th><th>Result</th></tr>{gates}</table><p>MAE is mean absolute RGB channel error divided by 255. Changed fraction counts pixels exceeding the declared per-channel tolerance. Temporal difference error compares signed frame-to-frame changes and is divided by 510; it does not prove matching easing or object trajectories.</p><h2>Regions</h2><table><tr><th>Region</th><th>Frames</th><th>Mean MAE</th><th>Worst MAE</th></tr>{regions}</table><h2>Worst observed frames</h2>{images or '<p>No valid image pairs were available.</p>'}<p>Full measurements and thresholds: <a href="report.json">report.json</a>.</p></html>"""


def write_report(out, report):
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    (out / "report.html").write_text(report_html(report), encoding="utf-8")


def compare(args):
    out = Path(args.out).resolve()
    report = {"schema_version": 1, "reference_path": str(Path(args.reference).resolve()),
              "candidate_path": str(Path(args.candidate).resolve()), "human_review_required": True,
              "threshold_status": "provisional_engineering_defaults", "validity_errors": [],
              "exact_rgb_match": False, "within_tolerances": False, "verdict": "invalid_comparison"}
    errors = report["validity_errors"]
    try:
        thresholds = normalized_thresholds(args.thresholds)
        report["thresholds"] = thresholds
        if args.thresholds:
            report["threshold_status"] = "explicit_custom_thresholds_not_perceptually_calibrated"
        tolerance = thresholds["time_tolerance_seconds"]
        reference = read_manifest(args.reference, "reference", errors, tolerance)
        candidate = read_manifest(args.candidate, "candidate", errors, tolerance)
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
        if len(reference["frames"]) != len(candidate["frames"]):
            errors.append(f"Frame count mismatch: {len(reference['frames'])} reference, {len(candidate['frames'])} candidate. Partial overlap cannot pass.")
        dimensions_valid = all(integer(m.get(k)) and m[k] > 0 for m in (reference, candidate) for k in ("width", "height"))
        if not dimensions_valid or not finite_number(reference.get("duration")):
            raise ValueError("Cannot compute image metrics with invalid geometry or duration.")
        width, height = reference["width"], reference["height"]
        regions = read_regions(args.regions, width, height, reference["duration"], tolerance)
        samples = []
        previous_ref = previous_candidate = previous_error = None
        previous_index = -2
        for i in range(max(len(reference["frames"]), len(candidate["frames"]))):
            if i >= len(reference["frames"]) or i >= len(candidate["frames"]):
                previous_ref = previous_candidate = previous_error = None
                continue
            r, c = reference["frames"][i], candidate["frames"][i]
            if not r.get("_valid") or not c.get("_valid"):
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
                continue
            signed_error = a.astype(np.int16) - b.astype(np.int16)
            difference = np.abs(signed_error)
            sample = {"index": i, "time": r["time"], "candidate_time": c["time"], "duration": r["duration"],
                      **scalar_metrics(difference, thresholds["pixel_delta"]), "motion_delta_error": None}
            temporal_error = None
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
                           "motion_delta_error": float(np.mean(temporal_error[y:y+h, x:x+w], dtype=np.float64) / 510) if temporal_error is not None else None}
                    region["samples"].append(sub)
            previous_ref, previous_candidate, previous_error, previous_index = a, b, signed_error, i
        summary = summarize(samples)
        report["summary"] = summary
        for region in regions:
            region["summary"] = summarize(region["samples"])
            if not region["samples"]:
                errors.append(f"Region {region['name']}: active interval contains no valid comparison samples.")
        report["regions"] = regions
        if len(samples) != len(reference["frames"]) or len(samples) != len(candidate["frames"]):
            errors.append(f"Incomplete decoded coverage: {len(samples)} valid pairs. Every frame is required.")
        gates = []
        def gate(name, metric, limit, optional=False):
            gates.append({"name": name, "value": metric, "limit": limit,
                          "pass": bool(metric is not None and metric <= limit) if not optional else bool(metric is None or metric <= limit)})
        for key in ("mean_mae", "worst_mae", "mean_changed_pixel_fraction", "worst_changed_pixel_fraction"):
            gate(key, summary[key], thresholds[key])
        for key in ("mean_motion_delta_error", "worst_motion_delta_error"):
            gate(key, summary[key], thresholds[key], optional=len(reference["frames"]) == 1)
        for region in regions:
            gate(f"region:{region['name']}:mean_mae", region["summary"]["mean_mae"], thresholds["max_region_mean_mae"])
            gate(f"region:{region['name']}:worst_mae", region["summary"]["worst_mae"], thresholds["max_region_worst_mae"])
            gate(f"region:{region['name']}:worst_motion_delta_error", region["summary"]["worst_motion_delta_error"], thresholds["max_region_motion_delta_error"], optional=len(region["samples"]) == 1)
        report["gates"] = gates
        report["frames"] = samples
        report["setup_valid"] = not errors
        report["exact_rgb_match"] = bool(not errors and samples and all(s["exact_equal"] for s in samples))
        report["within_tolerances"] = bool(not errors and gates and all(g["pass"] for g in gates))
        report["verdict"] = "invalid_comparison" if errors else "exact_rgb_match" if report["exact_rgb_match"] else "within_declared_tolerances" if report["within_tolerances"] else "outside_declared_tolerances"
        report["metric_definitions"] = {
            "mae": "Mean absolute decoded RGB channel difference divided by 255; frame means have equal weight.",
            "changed_pixel_fraction": "Fraction of RGB pixels with any channel delta greater than pixel_delta * 255; anti-aliasing is not excluded.",
            "exact_rgb_match": "All corresponding decoded RGB values match. This is not file-byte or alpha-channel equality.",
            "motion_delta_error": "Mean absolute difference between signed consecutive RGB changes divided by 510. Diagnostic temporal signal, not proof of true easing or object trajectories.",
            "regions": "Boxes stay in source pixel coordinates. Evaluate samples where start <= frame.time < end.",
            "alignment": "No automatic spatial scaling, offset search, timestamp shift or temporal warping is performed.",
        }
        # Include localized failures in the six-image evidence budget. A tiny incorrect
        # UI label must not disappear behind larger but tolerable full-frame changes.
        severity = {s["index"]: max(s["mae"] / max(thresholds["worst_mae"], 1e-12),
                                  s["changed_pixel_fraction"] / max(thresholds["worst_changed_pixel_fraction"], 1e-12),
                                  (s.get("motion_delta_error") or 0) / max(thresholds["worst_motion_delta_error"], 1e-12)) for s in samples}
        for region in regions:
            for sample in region["samples"]:
                severity[sample["index"]] = max(severity[sample["index"]], sample["mae"] / max(thresholds["max_region_worst_mae"], 1e-12),
                                                (sample.get("motion_delta_error") or 0) / max(thresholds["max_region_motion_delta_error"], 1e-12))
        report["evidence_ranking"] = "Maximum per-frame threshold ratio across full-frame, region and temporal errors. Up to six full-resolution image pairs."
        worst = sorted(samples, key=lambda sample: (severity[sample["index"]], sample["mae"]), reverse=True)[:6]
        report["evidence"] = evidence_images(reference, candidate, worst, out) if worst else []
    except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError, json.JSONDecodeError) as exc:
        errors.append(str(exc))
        report["setup_valid"] = False
        report["exact_rgb_match"] = False
        report["within_tolerances"] = False
        report["verdict"] = "invalid_comparison"
    write_report(out, report)
    print(json.dumps({"verdict": report["verdict"], "report": str(out / "report.html"),
                      "exact_rgb_match": report["exact_rgb_match"], "within_tolerances": report["within_tolerances"],
                      "validity_error_count": len(errors)}, indent=2))
    return 2 if errors else 0 if report["within_tolerances"] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", help="Reference manifest JSON.")
    parser.add_argument("candidate", help="Candidate manifest JSON.")
    parser.add_argument("--out", required=True, help="Evidence/report directory.")
    parser.add_argument("--regions", help="JSON list of named pixel regions with optional start/end seconds.")
    parser.add_argument("--thresholds", help="Explicit threshold overrides as a JSON object.")
    return compare(parser.parse_args())


if __name__ == "__main__":
    sys.exit(main())
