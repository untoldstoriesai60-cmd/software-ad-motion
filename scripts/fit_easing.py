#!/usr/bin/env python3
"""Estimate an easing curve from measured [time_ms, property_value] samples.

Candidates: named cubic-Bezier curves (CSS, Material, Penner-style and After
Effects Easy Ease variants), a custom refined cubic, and a damped spring (mass 1,
reported as stiffness/damping for Framer Motion or GSAP plus a CSS linear()
approximation). Input: [[time_ms, value], ...], e.g. from track_element.py or
sample_color.py series.

Adapted from Reanimate's easing.ts, copyright (c) 2026 Niaz Morshed, MIT.
See ../references/licenses/Reanimate.txt. A fitted curve is an estimate, not
recovered source keyframes. The input timeline is never shifted or rewritten.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np


# Keep the measured cubic parameters; similarly named GSAP presets are not exact equivalents.
CURVES = {
    "linear": None,
    "css-ease": [0.25, 0.1, 0.25, 1.0],
    "css-ease-in": [0.42, 0.0, 1.0, 1.0],
    "css-ease-out": [0.0, 0.0, 0.58, 1.0],
    "css-ease-in-out": [0.42, 0.0, 0.58, 1.0],
    "material-standard": [0.4, 0.0, 0.2, 1.0],
    "material-emphasized": [0.2, 0.0, 0.0, 1.0],
    "out-expo-bezier": [0.16, 1.0, 0.3, 1.0],
    "out-quint-bezier": [0.22, 1.0, 0.36, 1.0],
    "out-cubic-bezier": [0.33, 1.0, 0.68, 1.0],
    "out-quart-bezier": [0.25, 1.0, 0.5, 1.0],
    "out-quad-bezier": [0.5, 1.0, 0.89, 1.0],
    "in-out-cubic-bezier": [0.65, 0.0, 0.35, 1.0],
    "in-out-quint-bezier": [0.83, 0.0, 0.17, 1.0],
    "in-out-expo-bezier": [0.87, 0.0, 0.13, 1.0],
    "in-out-quart-bezier": [0.76, 0.0, 0.24, 1.0],
    "in-out-quad-bezier": [0.45, 0.0, 0.55, 1.0],
    "in-cubic-bezier": [0.32, 0.0, 0.67, 0.0],
    "in-expo-bezier": [0.7, 0.0, 0.84, 0.0],
    "out-back-bezier": [0.34, 1.56, 0.64, 1.0],
    "in-out-back-bezier": [0.68, -0.6, 0.32, 1.6],
    "out-circ-bezier": [0.075, 0.82, 0.165, 1.0],
    # After Effects keyframe interpolation at default influence (33.33 %, speed 0).
    "ae-easy-ease": [0.333, 0.0, 0.667, 1.0],
    "ae-easy-ease-in": [0.167, 0.167, 0.667, 1.0],
    "ae-easy-ease-out": [0.333, 0.0, 0.833, 0.833],
}


def cubic_bezier(progress, controls):
    """Invert x(u) by bisection, then evaluate y(u). Array input is deterministic."""
    x1, y1, x2, y2 = controls
    progress = np.clip(np.asarray(progress, dtype=float), 0.0, 1.0)
    lo, hi = np.zeros_like(progress), np.ones_like(progress)
    for _ in range(30):
        u = (lo + hi) / 2
        x = 3 * (1-u)**2 * u * x1 + 3 * (1-u) * u**2 * x2 + u**3
        lo, hi = np.where(x < progress, u, lo), np.where(x < progress, hi, u)
    u = (lo + hi) / 2
    y = 3 * (1-u)**2 * u * y1 + 3 * (1-u) * u**2 * y2 + u**3
    return np.where(progress <= 0, 0.0, np.where(progress >= 1, 1.0, y))


def predict(times, start, duration, controls):
    progress = np.clip((times-start) / duration, 0, 1)
    return progress if controls is None else cubic_bezier(progress, controls)


def spring_response(times_ms, start_ms, omega, zeta):
    """Unit step response of a damped spring (mass 1) starting at rest at start_ms."""
    tau = np.maximum(0.0, (np.asarray(times_ms, dtype=float) - start_ms) / 1000.0)
    if zeta < 1 - 1e-6:
        wd = omega * math.sqrt(1 - zeta * zeta)
        y = 1 - np.exp(-zeta * omega * tau) * (np.cos(wd * tau) + zeta * omega / wd * np.sin(wd * tau))
    elif zeta <= 1 + 1e-6:
        y = 1 - (1 + omega * tau) * np.exp(-omega * tau)
    else:
        root = math.sqrt(zeta * zeta - 1)
        r1, r2 = -omega * (zeta - root), -omega * (zeta + root)
        y = 1 - (r2 * np.exp(r1 * tau) - r1 * np.exp(r2 * tau)) / (r2 - r1)
    return np.where(tau <= 0, 0.0, y)


def predict_item(times, item):
    if item.get("model") == "spring":
        return spring_response(times, item["start_ms"], item["spring"]["omega"], item["spring"]["zeta"])
    return predict(times, item["start_ms"], item["duration_ms"], item["cubic_bezier"])


def spring_settle_ms(omega, zeta, tolerance=0.001):
    grid = np.linspace(0, 20000, 40001)
    response = spring_response(grid, 0.0, omega, zeta)
    outside = np.flatnonzero(np.abs(response - 1) > tolerance)
    return float(grid[outside[-1] + 1]) if outside.size and outside[-1] + 1 < grid.size else float(grid[-1])


def fit_spring(times, normalized, starts, start_low, start_high):
    def score(start, omega, zeta):
        return float(np.sqrt(np.mean((spring_response(times, start, omega, zeta) - normalized) ** 2)))
    best = None
    for zeta in np.linspace(0.15, 1.6, 30):
        for omega in np.geomspace(2.0, 120.0, 40):
            for start in starts:
                error = score(start, omega, zeta)
                if best is None or error < best[0]:
                    best = (error, start, float(omega), float(zeta))
    error, start, omega, zeta = best
    for step in (0.1, 0.03, 0.01, 0.003):
        for _ in range(6):
            improved = False
            for name in ("start", "omega", "zeta"):
                for direction in (-1, 1):
                    s2, o2, z2 = start, omega, zeta
                    if name == "start":
                        s2 = min(start_high, max(start_low, start + direction * step * 100))
                    elif name == "omega":
                        o2 = max(0.5, omega * (1 + direction * step))
                    else:
                        z2 = min(3.0, max(0.05, zeta + direction * step))
                    candidate = score(s2, o2, z2)
                    if candidate < error:
                        error, start, omega, zeta, improved = candidate, s2, o2, z2, True
            if not improved:
                break
    settle = spring_settle_ms(omega, zeta)
    samples = spring_response(np.linspace(0, settle, 41), 0.0, omega, zeta)
    return {
        "name": "damped-spring", "model": "spring", "cubic_bezier": None,
        "start_ms": float(start), "duration_ms": settle, "rmse": error,
        "spring": {
            "omega": omega, "zeta": zeta, "mass": 1.0,
            "stiffness": omega * omega, "damping": 2 * zeta * omega,
            "settle_ms_0_1pct": settle,
            "framer_motion": {"type": "spring", "stiffness": round(omega * omega, 3),
                              "damping": round(2 * zeta * omega, 3), "mass": 1},
        },
        "css_linear": "linear(" + ", ".join(f"{v:.4f}" for v in samples) + ")",
    }


def validate_series(raw):
    if not isinstance(raw, list) or len(raw) < 4:
        raise ValueError("Provide at least four [time_ms,value] samples.")
    for pair in raw:
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError("Every sample must be exactly [time_ms,value].")
        if any(isinstance(v, bool) or not isinstance(v, (int,float)) or not math.isfinite(v) for v in pair):
            raise ValueError("All sample times and values must be finite numbers.")
    array = np.asarray(raw, dtype=float)
    if np.any(np.diff(array[:,0]) <= 0):
        raise ValueError("Sample timestamps must be distinct and strictly increasing; input is not sorted automatically.")
    return array[:,0], array[:,1]


def fit(raw):
    times, values = validate_series(raw)
    start_value, end_value = float(values[0]), float(values[-1])
    change = end_value-start_value
    span = float(np.ptp(values))
    result = {
        "schema_version": 1,
        "estimation_only": True,
        "input_timeline_modified": False,
        "samples": len(values),
        "observed_start_ms": float(times[0]),
        "observed_end_ms": float(times[-1]),
        "start_value": start_value,
        "end_value": end_value,
        "change": change,
        "warnings": [],
        "best_fits": [],
        "method": "Named cubic-Bezier candidates (incl. After Effects Easy Ease), bounded start/duration grid, local coordinate refinement, plus a damped-spring fit. Equal sample weights; no claim to recover original keyframes.",
    }
    if span < 1e-12:
        result.update(status="no_observed_motion", visible_duration_ms=0.0, overshoot_pct=0.0)
        return result
    if abs(change) < max(1e-12, span * 0.01):
        result.update(status="returning_or_oscillating_motion_requires_segments", visible_duration_ms=float(times[-1]-times[0]))
        result["warnings"].append("The first and final values are nearly equal despite intermediate movement. Split into motion phases; a single normalized easing fit is inappropriate.")
        return result
    normalized = (values-start_value) / change
    epsilon = max(abs(change) * 0.01, 1e-9)
    moving = np.flatnonzero(np.abs(values-start_value) > epsilon)
    first = int(moving[0]) if moving.size else 1
    first = max(1, first)
    before_end = np.flatnonzero(np.abs(values-end_value) > epsilon)
    last = min(len(values)-1, int(before_end[-1])+1) if before_end.size else len(values)-1
    base = float(times[first-1])
    visible = max(float(times[last]-base), float(np.min(np.diff(times))))
    overshoot = max(0.0, float(np.max(normalized)-1))
    undershoot = max(0.0, float(-np.min(normalized)))
    result.update(status="estimated", visible_start_ms=base, visible_end_ms=float(times[last]),
                  visible_duration_ms=visible, overshoot_pct=overshoot*100, undershoot_pct=undershoot*100)
    if abs(values[-1]-values[-2]) > epsilon:
        result["warnings"].append("The final samples are still moving; the observed endpoint may truncate the true animation.")
    if overshoot > 0.02 or undershoot > 0.02:
        result["warnings"].append("Overshoot is present. Compare the damped-spring and back-easing candidates; a spring fit is an estimate, not recovered physics.")
    if first == 1:
        result["warnings"].append("The samples do not establish a long pre-motion hold; start time is only locally constrained.")
    # Slow-in curves stay within 1 % of the start for a while, so allow the true start
    # to precede the first visibly moving sample by up to a quarter of the motion.
    start_low = max(float(times[0]), min(float(times[max(0,first-2)]), base - 0.25*visible))
    start_high = float(times[first])
    starts = sorted(set([base, *np.linspace(start_low,start_high,9).tolist()]))
    durations = sorted(set([visible, *np.linspace(visible*0.8,visible*2.2,29).tolist()]))

    def objective(start, duration, controls):
        predicted = predict(times,start,duration,controls)
        residuals = predicted-normalized
        return float(np.sqrt(np.mean(residuals**2)))

    candidates = []
    for name, controls in CURVES.items():
        best = None
        for start in starts:
            for duration in durations:
                error = objective(start,duration,controls)
                if best is None or error < best["rmse"]:
                    best = {"name":name,"cubic_bezier":controls,"start_ms":float(start),"duration_ms":float(duration),"rmse":error}
        candidates.append(best)
    candidates.sort(key=lambda item:item["rmse"])

    # Refine local duration/start only for each candidate; this changes fitted parameters,
    # never the evidence timestamps or video. Bounds remain tied to observed samples.
    for item in candidates:
        for scale in (0.02,0.005,0.001):
            step = visible*scale
            for _ in range(3):
                improved = False
                for name, low, high in (("start_ms",start_low,start_high),("duration_ms",visible*0.75,visible*2.3)):
                    for direction in (-1,1):
                        proposed = min(high,max(low,item[name]+step*direction))
                        start = proposed if name=="start_ms" else item["start_ms"]
                        duration = proposed if name=="duration_ms" else item["duration_ms"]
                        score = objective(start,duration,item["cubic_bezier"])
                        if score < item["rmse"]:
                            item.update({name:proposed,"rmse":score}); improved = True
                if not improved:
                    break
    candidates.sort(key=lambda item:item["rmse"])
    seed = next((item for item in candidates if item["cubic_bezier"] is not None),None)
    if seed is not None:
        custom = {**seed,"name":"estimated-custom-cubic","cubic_bezier":list(seed["cubic_bezier"])}
        for step in (0.05,0.02,0.005):
            for _ in range(3):
                improved = False
                for i in range(4):
                    low,high = (0.0,1.0) if i in (0,2) else (-1.0,2.0)
                    for direction in (-1,1):
                        controls = list(custom["cubic_bezier"])
                        controls[i] = min(high,max(low,controls[i]+step*direction))
                        score = objective(custom["start_ms"],custom["duration_ms"],controls)
                        if score < custom["rmse"]:
                            custom.update(cubic_bezier=controls,rmse=score); improved=True
                if not improved:
                    break
        candidates.append(custom)
    candidates.append(fit_spring(times, normalized, starts, start_low, start_high))
    candidates.sort(key=lambda item:item["rmse"])
    for item in candidates[:8]:
        predicted = predict_item(times,item)
        item["max_normalized_error"] = float(np.max(np.abs(predicted-normalized)))
        item["estimated_end_ms"] = item["start_ms"]+item["duration_ms"]
        if item.get("model") == "spring":
            item["css"] = item["css_linear"]
        else:
            item["css"] = "linear" if item["cubic_bezier"] is None else "cubic-bezier("+", ".join(f"{v:.6g}" for v in item["cubic_bezier"])+")"
    result["best_fits"] = candidates[:8]
    best = candidates[0]
    result["fit_description"] = "low residual on supplied samples" if best["rmse"]<0.03 else "approximate fit" if best["rmse"]<0.08 else "poor single-curve fit; inspect segmented motion or spring dynamics"
    result["warnings"].append("RMSE is measured in normalized displacement, not pixels or probability. Sparse or noisy measurements may fit multiple curves.")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("series", help="JSON file containing [[time_ms,value],...].")
    parser.add_argument("--out", required=True, help="Write estimated fit JSON.")
    args = parser.parse_args()
    path = Path(args.out)
    try:
        raw = json.loads(Path(args.series).read_text(encoding="utf-8"))
        result = fit(raw)
        exit_code = 0
    except (OSError,ValueError,TypeError,IndexError,json.JSONDecodeError) as exc:
        result = {"schema_version":1,"status":"invalid_input","estimation_only":True,"error":str(exc),"best_fits":[]}
        exit_code = 2
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(result,indent=2,allow_nan=False)+"\n",encoding="utf-8")
    print(json.dumps({"status":result["status"],"output":str(path.resolve()),"best_fit":result.get("best_fits",[])[:1]},indent=2))
    return exit_code


if __name__=="__main__":
    sys.exit(main())
