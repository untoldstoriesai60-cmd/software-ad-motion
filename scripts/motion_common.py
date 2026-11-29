"""Shared helpers for the Software Ad Motion scripts.

Colour handling, delivery-encoder arguments, frame-manifest lookup and small
argument parsers live here so every tool decodes and encodes pixels the same way.
Import it from sibling scripts; it is not a command-line tool.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

# Accurate rounding and full chroma interpolation for every explicit colour conversion.
SWS_FLAGS = "accurate_rnd+full_chroma_int+full_chroma_inp"
# Decoded frames hold display-referred values meant to be shown as-is on an sRGB screen
# (what video players do). Label PNGs sRGB; otherwise FFmpeg copies the BT.709 transfer
# into cICP/gAMA chunks and browsers darken the images (report.html, overlays).
PNG_LABEL = "setparams=color_primaries=bt709:color_trc=iec61966-2-1"

# ffprobe colour_space -> vf_scale in/out_color_matrix value.
MATRIX_FROM_PROBE = {
    "bt709": "bt709",
    "smpte170m": "bt601",
    "bt470bg": "bt601",
    "bt2020nc": "bt2020",
    "bt2020c": "bt2020",
    "smpte240m": "smpte240m",
    "fcc": "fcc",
}
MATRIX_CHOICES = ("bt709", "bt601", "bt2020", "smpte240m", "fcc")
RANGE_CHOICES = ("tv", "pc")

DELIVERY_COLOR = {
    "matrix": "bt709",
    "range": "tv",
    "tags": ["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv"],
}


def is_yuv(pix_fmt: str | None) -> bool:
    return bool(pix_fmt) and pix_fmt.startswith(("yuv", "yuvj", "nv", "p01", "p21", "y210", "ayuv", "uyvy", "yuyv"))


def decode_color_plan(stream: dict, assume_matrix: str | None = None, assume_range: str | None = None) -> dict:
    """Choose the YUV->RGB conversion for a probed video stream.

    Tagged streams use their tags. Untagged streams follow the common player
    convention (BT.709 when height >= 720, otherwise BT.601) unless overridden.
    The choice is always recorded, never silent.
    """
    pix_fmt = stream.get("pix_fmt")
    if not is_yuv(pix_fmt):
        return {"pix_fmt": pix_fmt, "conversion": "rgb-source-no-matrix", "matrix": None, "range": None,
                "matrix_assumed": False, "range_assumed": False,
                "filter": f"format=rgb24,{PNG_LABEL}"}
    tagged_matrix = MATRIX_FROM_PROBE.get(stream.get("color_space") or "")
    height = int(stream.get("height") or 0)
    if assume_matrix:
        matrix, matrix_assumed, matrix_reason = assume_matrix, True, "explicit --assume-matrix override"
    elif tagged_matrix:
        matrix, matrix_assumed, matrix_reason = tagged_matrix, False, f"stream tag color_space={stream.get('color_space')}"
    else:
        matrix = "bt709" if height >= 720 else "bt601"
        matrix_assumed = True
        matrix_reason = f"untagged stream; player convention for height {height}"
    tagged_range = stream.get("color_range")
    if assume_range:
        color_range, range_assumed = assume_range, True
    elif tagged_range in RANGE_CHOICES:
        color_range, range_assumed = tagged_range, False
    elif pix_fmt and pix_fmt.startswith("yuvj"):
        color_range, range_assumed = "pc", False
    else:
        color_range, range_assumed = "tv", True
    return {
        "pix_fmt": pix_fmt,
        "conversion": "explicit-yuv-to-rgb24",
        "matrix": matrix,
        "range": color_range,
        "matrix_assumed": matrix_assumed,
        "matrix_reason": matrix_reason,
        "range_assumed": range_assumed,
        "filter": f"scale=in_color_matrix={matrix}:in_range={color_range}:flags={SWS_FLAGS},format=rgb24,{PNG_LABEL}",
    }


def delivery_decode_filter() -> str:
    """Filter that decodes an MP4 produced by delivery_encode_args back to RGB."""
    return (f"scale=in_color_matrix={DELIVERY_COLOR['matrix']}:in_range={DELIVERY_COLOR['range']}"
            f":flags={SWS_FLAGS},format=rgb24,{PNG_LABEL}")


def delivery_encode_args(crf: int = 16, pix_fmt: str = "yuv420p", preset: str = "medium") -> list[str]:
    """libx264 arguments with an explicit, tagged BT.709 limited-range conversion."""
    if pix_fmt not in ("yuv420p", "yuv444p"):
        raise ValueError("pix_fmt must be yuv420p or yuv444p")
    if not 0 <= crf <= 51:
        raise ValueError("crf must be between 0 and 51")
    return [
        "-vf", f"scale=out_color_matrix={DELIVERY_COLOR['matrix']}:out_range={DELIVERY_COLOR['range']}"
               f":flags={SWS_FLAGS},format={pix_fmt}",
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", pix_fmt,
        *DELIVERY_COLOR["tags"],
    ]


def load_manifest(path: str | Path) -> dict:
    """Load a reference.json / frames.json manifest and resolve frame paths."""
    path = Path(path).resolve()
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("frames"), list) or not data["frames"]:
        raise ValueError(f"{path} is not a frame manifest with a nonempty frames list")
    by_index = {}
    for frame in data["frames"]:
        frame["_path"] = (path.parent / frame["file"]).resolve()
        by_index[frame["index"]] = frame
    data["_path"] = path
    data["_by_index"] = by_index
    return data


def find_frame(manifest: dict, *, index: int | None = None, time: float | None = None) -> dict:
    """Return the frame with this index, or the frame displayed at this time."""
    if index is not None:
        frame = manifest["_by_index"].get(index)
        if frame is None:
            raise ValueError(f"frame {index} is not in {manifest['_path']}")
        return frame
    if time is None:
        raise ValueError("give a frame index or a time")
    frames = manifest["frames"]
    for frame in frames:
        if frame["time"] - 1e-9 <= time < frame["time"] + frame["duration"] - 1e-9:
            return frame
    if time >= frames[-1]["time"]:
        return frames[-1]
    raise ValueError(f"time {time} is outside {manifest['_path']}")


def frames_in_range(manifest: dict, spec: str | None) -> list[dict]:
    """Select frames from 'A:B' (indices, end exclusive) or 'A' or 'all'/None."""
    frames = manifest["frames"]
    if not spec or spec == "all":
        return list(frames)
    first, last = parse_index_range(spec, frames[-1]["index"] + 1)
    return [f for f in frames if first <= f["index"] < last]


def parse_index_range(spec: str, count: int) -> tuple[int, int]:
    text = str(spec).strip()
    if ":" in text:
        a, b = text.split(":", 1)
        first = int(a) if a.strip() else 0
        last = int(b) if b.strip() else count
    else:
        first = int(text)
        last = first + 1
    if first < 0 or last > count or first >= last:
        raise ValueError(f"frame range {spec!r} must satisfy 0 <= start < end <= {count}")
    return first, last


def parse_box(text: str) -> tuple[int, int, int, int]:
    parts = [int(round(float(v))) for v in str(text).replace(" ", "").split(",")]
    if len(parts) != 4 or parts[2] <= 0 or parts[3] <= 0:
        raise ValueError("box must be x,y,width,height with positive size")
    return tuple(parts)  # type: ignore[return-value]


def parse_point(text: str) -> tuple[int, int]:
    parts = [int(round(float(v))) for v in str(text).replace(" ", "").split(",")]
    if len(parts) != 2:
        raise ValueError("point must be x,y")
    return parts[0], parts[1]


def clip_box(box, width: int, height: int):
    x, y, w, h = box
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(width, x + w), min(height, y + h)
    if x1 <= x0 or y1 <= y0:
        raise ValueError(f"box {box} does not overlap the {width}x{height} frame")
    return x0, y0, x1 - x0, y1 - y0


def read_rgb(path: str | Path) -> np.ndarray:
    from PIL import Image
    with Image.open(path) as image:
        return np.asarray(image.convert("RGB"), dtype=np.uint8).copy()


def luma(rgb: np.ndarray) -> np.ndarray:
    """BT.709 luma of gamma-encoded sRGB values, float64 in 0..255."""
    rgb = rgb.astype(np.float64)
    return rgb[..., 0] * 0.2126 + rgb[..., 1] * 0.7152 + rgb[..., 2] * 0.0722


def hex_color(rgb) -> str:
    return "#%02x%02x%02x" % tuple(int(max(0, min(255, round(float(v))))) for v in rgb[:3])


def box_sum(image: np.ndarray, h: int, w: int) -> np.ndarray:
    """Sum of every h x w window ('valid' positions) using an integral image."""
    integral = np.pad(image, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    return integral[h:, w:] - integral[:-h, w:] - integral[h:, :-w] + integral[:-h, :-w]


def ssim_luma(a: np.ndarray, b: np.ndarray, window: int = 8) -> float:
    """Mean SSIM of two RGB uint8 images on BT.709 luma, uniform window."""
    x, y = luma(a), luma(b)
    if min(x.shape) < window:
        window = max(1, min(x.shape))
    n = window * window
    mx, my = box_sum(x, window, window) / n, box_sum(y, window, window) / n
    vx = np.maximum(box_sum(x * x, window, window) / n - mx * mx, 0)
    vy = np.maximum(box_sum(y * y, window, window) / n - my * my, 0)
    cov = box_sum(x * y, window, window) / n - mx * my
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    ssim = ((2 * mx * my + c1) * (2 * cov + c2)) / ((mx * mx + my * my + c1) * (vx + vy + c2))
    return float(np.mean(ssim))


def finite(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


# Motion-sharpness check: a compositor's motion blur and soft translucent edges make
# moving edges in the reference much shallower than in a frame-by-frame browser render.
MOVING_PIXEL_DELTA = 10.0      # 8-bit luma change that marks a pixel as moving
MOVING_MIN_FRACTION = 0.005    # ignore frame pairs where less than 0.5 % of pixels move
SHARPNESS_TOO_SHARP = 1.3      # candidate / reference above this: missing blur or hard edges
SHARPNESS_TOO_SOFT = 0.75      # below this: candidate is blurrier than the reference


def edge_strength(luma_image: np.ndarray) -> np.ndarray:
    """Per-pixel max of horizontal/vertical luma steps (same shape minus one row/column)."""
    gx = np.abs(np.diff(luma_image, axis=1))[:-1, :]
    gy = np.abs(np.diff(luma_image, axis=0))[:, :-1]
    return np.maximum(gx, gy)


def moving_edge_sharpness(previous: np.ndarray, current: np.ndarray) -> float | None:
    """90th-percentile edge strength inside the pixels that moved since the previous frame.

    Inputs are RGB uint8 or luma float arrays. Returns None when too little moves.
    """
    a = luma(previous) if previous.ndim == 3 else previous.astype(np.float64)
    b = luma(current) if current.ndim == 3 else current.astype(np.float64)
    moving = (np.abs(b - a) > MOVING_PIXEL_DELTA)[:-1, :-1]
    if moving.mean() < MOVING_MIN_FRACTION:
        return None
    return float(np.percentile(edge_strength(b)[moving], 90))


def sharpness_verdict(reference_values: list[float], candidate_values: list[float], min_frames: int = 5) -> dict:
    """Compare moving-edge sharpness over paired frames of one scene/window."""
    pairs = [(r, c) for r, c in zip(reference_values, candidate_values) if r is not None and c is not None and r > 1e-6]
    if len(pairs) < min_frames:
        return {"frames": len(pairs), "status": "not-enough-motion"}
    reference = float(np.mean([r for r, _ in pairs]))
    candidate = float(np.mean([c for _, c in pairs]))
    ratio = candidate / max(reference, 1e-6)
    status = ("candidate-too-sharp" if ratio > SHARPNESS_TOO_SHARP
              else "candidate-too-soft" if ratio < SHARPNESS_TOO_SOFT else "ok")
    return {"frames": len(pairs), "reference": round(reference, 2), "candidate": round(candidate, 2),
            "ratio": round(ratio, 3), "status": status}


def sharpness_advice(scene_id: str, verdict: dict, motion_blur_samples: int | None = None) -> str | None:
    if verdict.get("status") == "candidate-too-sharp":
        tip = ("increase --motion-blur-samples or --shutter-angle" if motion_blur_samples and motion_blur_samples > 1
               else "try render_video.py --motion-blur-samples 12 --shutter-angle 180")
        return (f"{scene_id}: render is {verdict['ratio']:.1f}x sharper than the reference on moving edges "
                f"-> probably missing motion blur or edges harder than the source (soft/translucent shapes); {tip}")
    if verdict.get("status") == "candidate-too-soft":
        return (f"{scene_id}: render is {1 / verdict['ratio']:.1f}x softer than the reference on moving edges "
                f"-> too much motion blur/shutter angle or blurred layers; reduce them")
    return None
