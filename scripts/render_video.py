#!/usr/bin/env python3
"""Render an editable ad at every timestamp in a reference manifest.

python render_video.py index.html --reference reference.json --out render/
python render_video.py index.html --reference reference.json --out render/ --mp4 ad.mp4
python render_video.py index.html --reference reference.json --out render/ --mp4 ad.mp4 --audio soundtrack.wav
python render_video.py index.html --reference reference.json --out render-s2/ --frames 120:180   # iteration only
python render_video.py index.html --reference reference.json --out render/ --workers 4 --motion-blur-samples 8

Requires Python 3.10+, Playwright, Pillow, numpy and a Chromium browser. MP4 export
also requires FFmpeg/ffprobe, a truly CFR reference and, for yuv420p, an even-sized
stage. VFR references are supported as timestamped PNGs; omit --mp4 rather than
resampling. --audio explicitly takes the first audio stream, trimmed/padded to the
ad's duration. Audio synchronization requires separate review.

The page exposes window.anim = {width, height, duration, seek(t), pause()} and
sets document.documentElement.dataset.ready = '1' after loading fonts/assets.
seek(t) may return a Promise. The entire viewport is the stage; no looping.
Use a new output directory for each render; existing results are never deleted.

Pixel pipeline: Chromium runs with a forced sRGB profile, no font hinting and
grayscale antialiasing (override with --no-default-chromium-args). Optional
--supersample K renders at K x device scale and box-filters down; optional
--motion-blur-samples N averages N seeks inside the shutter interval, like a
compositor's motion blur. Every text node's actual platform font is audited, so a
silent fallback is reported (or fails with --strict-fonts). MP4 export converts
RGB to tagged BT.709 limited-range YUV explicitly.

Adapted from Motion2Code's localhost/Playwright/seek-render workflow.
Copyright (c) 2026 Lovis Odin. See references/licenses/Motion2Code.txt.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import functools
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from fractions import Fraction
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

from motion_common import delivery_decode_filter, delivery_encode_args

TIME_TOLERANCE = 0.000002
DEFAULT_CHROMIUM_ARGS = [
    "--force-color-profile=srgb",
    "--font-render-hinting=none",
    "--disable-lcd-text",
    "--hide-scrollbars",
]
GENERIC_FAMILIES = {"serif", "sans-serif", "monospace", "cursive", "fantasy", "system-ui", "math", "emoji",
                    "fangsong", "ui-serif", "ui-sans-serif", "ui-monospace", "ui-rounded", "-apple-system",
                    "blinkmacsystemfont"}


def finite_number(value, label: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a finite number")
    value = float(value)
    if not math.isfinite(value) or (positive and value <= 0):
        raise ValueError(f"{label} must be {'positive and ' if positive else ''}finite")
    return value


def load_reference(path: Path) -> tuple[dict, Fraction]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise ValueError("reference must be a schema_version: 1 manifest")
    for key in ("width", "height"):
        if isinstance(data.get(key), bool) or not isinstance(data.get(key), int) or data[key] <= 0:
            raise ValueError(f"reference.{key} must be a positive integer")
    try:
        fps = Fraction(str(data["fps"]))
    except (KeyError, ValueError, ZeroDivisionError) as exc:
        raise ValueError("reference.fps must be a positive rational such as '30000/1001'") from exc
    if fps <= 0:
        raise ValueError("reference.fps must be positive")
    duration = finite_number(data.get("duration"), "reference.duration", positive=True)
    frames = data.get("frames")
    if not isinstance(frames, list) or not frames:
        raise ValueError("reference.frames must contain every source frame")
    previous = None
    for index, frame in enumerate(frames):
        if (not isinstance(frame, dict) or isinstance(frame.get("index"), bool)
                or not isinstance(frame.get("index"), int) or frame.get("index") != index):
            raise ValueError(f"reference frame {index} must have sequential index {index}")
        time = finite_number(frame.get("time"), f"frame {index}.time")
        length = finite_number(frame.get("duration"), f"frame {index}.duration", positive=True)
        if time < 0 or (previous is not None and time <= previous["time"]):
            raise ValueError("frame times must be nonnegative and strictly increasing")
        if previous is not None and abs(previous["time"] + previous["duration"] - time) > TIME_TOLERANCE:
            raise ValueError(f"frame {index - 1} duration does not reach frame {index}'s timestamp")
        if time >= duration + TIME_TOLERANCE or time + length > duration + TIME_TOLERANCE:
            raise ValueError(f"frame {index} extends beyond reference.duration")
        previous = {"time": time, "duration": length}
    if abs(float(frames[0]["time"])) > TIME_TOLERANCE:
        raise ValueError("reference timestamps must be normalized to start at zero")
    if abs(previous["time"] + previous["duration"] - duration) > TIME_TOLERANCE:
        raise ValueError("last frame end must match reference.duration")
    return data, fps


def is_cfr(reference: dict, fps: Fraction) -> bool:
    step = float(1 / fps)
    for index, frame in enumerate(reference["frames"]):
        if abs(float(frame["time"]) - float(Fraction(index, 1) / fps)) > TIME_TOLERANCE:
            return False
        if abs(float(frame["duration"]) - step) > TIME_TOLERANCE:
            return False
    return abs(float(reference["duration"]) - float(Fraction(len(reference["frames"]), 1) / fps)) <= TIME_TOLERANCE


class LocalHandler(SimpleHTTPRequestHandler):
    """Quiet localhost file server with byte ranges for declared video assets."""

    _remaining: int | None = None

    def log_message(self, *args):
        pass

    def send_head(self):
        self._remaining = None
        range_header = self.headers.get("Range")
        path = Path(self.translate_path(self.path))
        if not range_header or not path.is_file():
            return super().send_head()
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
        if not match or (not match[1] and not match[2]):
            self.send_error(416, "Unsupported byte range")
            return None
        try:
            handle = path.open("rb")
            size = path.stat().st_size
            if match[1]:
                start = int(match[1])
                end = min(int(match[2]) if match[2] else size - 1, size - 1)
            else:
                start = max(0, size - int(match[2]))
                end = size - 1
            if start >= size or start > end:
                handle.close()
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return None
            handle.seek(start)
            self._remaining = end - start + 1
            self.send_response(206)
            self.send_header("Content-type", self.guess_type(str(path)))
            self.send_header("Content-Length", str(self._remaining))
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            return handle
        except OSError:
            self.send_error(404, "File not found")
            return None

    def copyfile(self, source, outputfile):
        if self._remaining is None:
            return super().copyfile(source, outputfile)
        remaining = self._remaining
        while remaining:
            block = source.read(min(65536, remaining))
            if not block:
                break
            outputfile.write(block)
            remaining -= len(block)


@contextlib.contextmanager
def serve(directory: Path):
    handler = functools.partial(LocalHandler, directory=str(directory))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def launch_browser(playwright, explicit: str | None, chromium_args: list[str]):
    configured = explicit or os.environ.get("MOTION_BROWSER") or os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
    candidates = []
    if configured:
        resolved = shutil.which(configured) or configured
        if not Path(resolved).is_file():
            raise ValueError(f"Chromium executable not found: {configured}")
        candidates.append({"executable_path": resolved})
    else:
        for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "msedge"):
            found = shutil.which(name)
            if found:
                candidates.append({"executable_path": found})
        candidates.extend([{}, {"channel": "chrome"}, {"channel": "msedge"}])
    failures = []
    for candidate in candidates:
        try:
            return playwright.chromium.launch(headless=True, args=chromium_args, **candidate)
        except Exception as exc:
            lines = str(exc).splitlines() or [repr(exc)]
            detail = next((line for line in lines if "[err]" in line and "not found" in line), lines[0])
            failures.append(detail[:300])
    raise RuntimeError(
        "Could not launch Chromium. Use --browser PATH, set MOTION_BROWSER, or run "
        "'python -m playwright install chromium'. " + " / ".join(failures[:3])
    )


def check_page_errors(errors: list[str]):
    if errors:
        unique = list(dict.fromkeys(errors))
        raise RuntimeError("Page or asset errors:\n" + "\n".join(unique[:12]))


def open_page(browser, base: str, html_name: str, width: int, height: int, scale: int, errors: list[str]):
    page = browser.new_page(
        viewport={"width": width, "height": height},
        device_scale_factor=scale,
        color_scheme="light",
        reduced_motion="no-preference",
        locale="en-US",
        timezone_id="UTC",
    )
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
    page.on("requestfailed", lambda request: errors.append(f"Failed asset: {request.url}: {request.failure}"))
    page.on("response", lambda response: errors.append(f"HTTP {response.status}: {response.url}") if response.status >= 400 else None)
    try:
        page.goto(f"{base}/{quote(html_name)}?external=1", wait_until="load", timeout=30000)
        page.wait_for_function("document.documentElement.dataset.ready === '1'", timeout=30000)
    except Exception as exc:
        check_page_errors(errors)
        raise RuntimeError("Page did not become ready within 30 seconds: " + str(exc).splitlines()[0]) from exc
    check_page_errors(errors)
    failed_fonts = page.evaluate("() => [...document.fonts].filter(f => f.status === 'error').map(f => f.family)")
    if failed_fonts:
        raise RuntimeError("Declared @font-face failed to load: " + ", ".join(dict.fromkeys(failed_fonts)))
    return page


def seek_settled(page, time: float, errors: list[str]):
    page.evaluate(
        """async (t) => {
            let timeout;
            const work = async () => {
                await window.anim.pause();
                await window.anim.seek(t);
                await document.fonts.ready;
                await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
            };
            try {
                await Promise.race([work(), new Promise((_, reject) => {
                    timeout = setTimeout(() => reject(new Error('seek/fonts did not settle in 30 seconds')), 30000);
                })]);
            } finally { clearTimeout(timeout); }
        }""",
        time,
    )
    check_page_errors(errors)
    missing = page.evaluate(
        """() => [...document.images]
            .filter(img => !img.complete || img.naturalWidth === 0)
            .map(img => img.currentSrc || img.src)"""
    )
    if missing:
        raise RuntimeError("Images failed to load: " + ", ".join(missing[:8]))


def screenshot(page, errors: list[str]) -> bytes:
    result = page.screenshot(type="png", animations="allow", caret="hide")
    check_page_errors(errors)
    return result


def sample_times(time: float, frame_duration: float, total: float, opts: dict) -> list[float]:
    samples = opts["motion_blur_samples"]
    if samples <= 1:
        return [time]
    angle = opts["shutter_angle"]
    phase = opts["shutter_phase"] if opts["shutter_phase"] is not None else -angle / 2
    opened = time + phase / 360 * frame_duration
    length = angle / 360 * frame_duration
    return [min(total, max(0.0, opened + (k + 0.5) / samples * length)) for k in range(samples)]


def capture(page, time: float, frame_duration: float, total: float, errors: list[str], opts: dict) -> bytes:
    """Return the final PNG for one output frame (with optional blur/supersampling)."""
    times = sample_times(time, frame_duration, total, opts)
    scale = opts["supersample"]
    if len(times) == 1 and scale == 1:
        seek_settled(page, time, errors)
        return screenshot(page, errors)
    import numpy as np
    from PIL import Image
    accumulator = None
    for t in times:
        seek_settled(page, t, errors)
        with Image.open(io.BytesIO(screenshot(page, errors))) as image:
            pixels = np.asarray(image.convert("RGB"), dtype=np.float64)
        accumulator = pixels if accumulator is None else accumulator + pixels
    pixels = accumulator / len(times)
    if scale > 1:
        h, w = pixels.shape[0] // scale, pixels.shape[1] // scale
        pixels = pixels[:h * scale, :w * scale].reshape(h, scale, w, scale, 3).mean(axis=(1, 3))
    buffer = io.BytesIO()
    Image.fromarray(np.clip(np.rint(pixels), 0, 255).astype(np.uint8)).save(buffer, format="PNG", compress_level=3)
    return buffer.getvalue()


def same_pixels(left: bytes, right: bytes) -> bool:
    from PIL import Image, ImageChops
    with Image.open(io.BytesIO(left)) as a, Image.open(io.BytesIO(right)) as b:
        return a.size == b.size and ImageChops.difference(a.convert("RGB"), b.convert("RGB")).getbbox() is None


FONT_NODE_SCRIPT = """(node) => {
    const style = getComputedStyle(node);
    const rect = node.getBoundingClientRect();
    return {family: style.fontFamily, weight: style.fontWeight, style: style.fontStyle,
            visible: style.visibility !== 'hidden' && style.display !== 'none' && rect.width > 0 && rect.height > 0};
}"""


def _text_elements(node: dict, found: list[dict]):
    children = node.get("children") or []
    own_text = "".join(c.get("nodeValue", "") for c in children if c.get("nodeType") == 3).strip()
    if node.get("nodeType") == 1 and own_text and node.get("nodeName", "").upper() not in ("SCRIPT", "STYLE", "TITLE", "NOSCRIPT"):
        found.append({"nodeId": node["nodeId"], "backendNodeId": node.get("backendNodeId"),
                      "tag": node.get("localName") or node.get("nodeName"),
                      "attributes": node.get("attributes") or [], "text": own_text})
    for child in children:
        _text_elements(child, found)
    for key in ("shadowRoots", "contentDocument"):
        value = node.get(key)
        for child in (value if isinstance(value, list) else [value] if value else []):
            _text_elements(child, found)


def primary_family(css_family: str) -> str:
    first = css_family.split(",")[0].strip()
    return first.strip("'\"").strip()


def audit_fonts(page, times: list[float], errors: list[str], opts: dict) -> dict:
    """Ask Chromium which platform font rendered each text node at sampled times."""
    session = page.context.new_cdp_session(page)
    session.send("DOM.enable")
    session.send("CSS.enable")
    used: dict[str, dict] = {}
    issues: dict[tuple, dict] = {}
    nodes_checked = 0
    for t in times:
        seek_settled(page, t, errors)
        document = session.send("DOM.getDocument", {"depth": -1, "pierce": True})
        elements: list[dict] = []
        _text_elements(document["root"], elements)
        for element in elements:
            try:
                fonts = session.send("CSS.getPlatformFontsForNode", {"nodeId": element["nodeId"]}).get("fonts", [])
                resolved = session.send("DOM.resolveNode", {"nodeId": element["nodeId"]})
                info = session.send("Runtime.callFunctionOn", {
                    "functionDeclaration": FONT_NODE_SCRIPT, "objectId": resolved["object"]["objectId"],
                    "returnByValue": True, "arguments": [{"objectId": resolved["object"]["objectId"]}],
                })["result"]["value"]
            except Exception:
                continue
            if not fonts:
                continue
            nodes_checked += 1
            declared = primary_family(info["family"])
            names = set()
            for font in fonts:
                key = font.get("familyName", "?")
                entry = used.setdefault(key, {"family": key, "postscript": font.get("postScriptName"),
                                              "custom_webfont": font.get("isCustomFont", False), "glyphs": 0})  # summed over audit samples
                entry["glyphs"] += int(font.get("glyphCount", 0))
                names.update({str(font.get("familyName", "")).lower(), str(font.get("postScriptName", "")).lower()})
            attrs = element["attributes"]
            node_id = attrs[attrs.index("id") + 1] if "id" in attrs[::2] else None
            problem = None
            if declared.lower() in GENERIC_FAMILIES:
                problem = "generic-family"
            elif declared.lower() not in names and not any(declared.lower() in n for n in names):
                problem = "fallback"
            else:
                other = [f for f in fonts if declared.lower() not in str(f.get("familyName", "")).lower()
                         and declared.lower() not in str(f.get("postScriptName", "")).lower()]
                if other:
                    problem = "partial-fallback"
            if problem:
                issue_key = (problem, declared, element["tag"], node_id, element["text"][:60])
                issues.setdefault(issue_key, {
                    "problem": problem, "declared_family": declared, "css_font_family": info["family"],
                    "weight": info["weight"], "style": info["style"], "element": element["tag"], "id": node_id,
                    "text": element["text"][:60],
                    "rendered_with": [{"family": f.get("familyName"), "postscript": f.get("postScriptName"),
                                       "glyphs": f.get("glyphCount")} for f in fonts],
                    "first_seen_time": t,
                })
    session.detach()
    return {
        "checked_times": times,
        "text_nodes_checked": nodes_checked,
        "fonts_used": sorted(used.values(), key=lambda item: -item["glyphs"]),
        "issues": list(issues.values()),
        "passed": not issues,
        "method": "Chromium CDP CSS.getPlatformFontsForNode per text element versus its computed font-family.",
    }


def chunks(items: list, count: int) -> list[list]:
    size = math.ceil(len(items) / count)
    return [items[i:i + size] for i in range(0, len(items), size)]


def render_worker(job: dict) -> int:
    """Render a contiguous list of frames in a separate browser process."""
    from playwright.sync_api import sync_playwright
    errors: list[str] = []
    destination = Path(job["destination"])
    with sync_playwright() as pw:
        browser = launch_browser(pw, job["browser"], job["chromium_args"])
        try:
            page = open_page(browser, job["base"], job["html_name"], job["width"], job["height"],
                             job["opts"]["supersample"], errors)
            for index, time, length in job["frames"]:
                png = capture(page, time, length, job["total"], errors, job["opts"])
                (destination / f"{index:06d}.png").write_bytes(png)
            check_page_errors(errors)
        finally:
            browser.close()
    return len(job["frames"])


def render_frames(html: Path, reference: dict, selected: list[dict], destination: Path, browser_path: str | None,
                  opts: dict, workers: int, chromium_args: list[str], font_audit: bool) -> dict:
    try:
        from playwright.sync_api import sync_playwright
        from PIL import Image  # noqa: F401
        import numpy  # noqa: F401
    except ImportError as exc:
        raise RuntimeError("Install dependencies: python -m pip install -r scripts/requirements.txt") from exc
    errors: list[str] = []
    total = float(reference["duration"])
    jobs = [(int(f["index"]), float(f["time"]), float(f["duration"])) for f in selected]
    with serve(html.parent) as base, sync_playwright() as pw:
        browser = launch_browser(pw, browser_path, chromium_args)
        try:
            page = open_page(browser, base, html.name, reference["width"], reference["height"], opts["supersample"], errors)
            metadata = page.evaluate(
                """() => {
                    const a = window.anim;
                    if (!a) return null;
                    return {width: a.width, height: a.height, duration: a.duration,
                            seek: typeof a.seek, pause: typeof a.pause, loop: a.loop};
                }"""
            )
            if not metadata or metadata["seek"] != "function" or metadata["pause"] != "function":
                raise ValueError("HTML must expose window.anim with seek(t), pause(), width, height and duration")
            for dimension in ("width", "height"):
                if metadata.get(dimension) != reference[dimension]:
                    raise ValueError(f"HTML {dimension}={metadata.get(dimension)} does not match reference {reference[dimension]}")
            duration = finite_number(metadata.get("duration"), "window.anim.duration", positive=True)
            if abs(duration - total) > TIME_TOLERANCE:
                raise ValueError(f"HTML duration={duration} does not match reference duration={reference['duration']}; do not retime")
            if metadata.get("loop") is True:
                raise ValueError("window.anim.loop must be false for a finite reference ad")
            all_frames = reference["frames"]
            first, mid, last = all_frames[0], all_frames[len(all_frames) // 2], all_frames[-1]
            quarter = all_frames[len(all_frames) // 4]

            def shot(frame):
                return capture(page, float(frame["time"]), float(frame["duration"]), total, errors, opts)

            initial, middle = shot(first), shot(mid)
            shot(last)
            shot(quarter)
            if not same_pixels(middle, shot(mid)) or not same_pixels(initial, shot(first)):
                raise RuntimeError(
                    "Non-deterministic seek: native pixels differ at the same timestamp after out-of-order seeks. "
                    "Reset each shot's state, seed randomness and pause every independent animation."
                )
            fonts = None
            if font_audit:
                audit_frames = [all_frames[round(i * (len(all_frames) - 1) / 8)] for i in range(9)] if len(all_frames) > 9 else all_frames
                fonts = audit_fonts(page, sorted({float(f["time"]) for f in audit_frames}), errors, opts)
                for issue in fonts["issues"][:10]:
                    used = ", ".join(f"{f['family']} ({f['glyphs']} glyphs)" for f in issue["rendered_with"])
                    print(f"font {issue['problem']}: <{issue['element']}{' #' + issue['id'] if issue['id'] else ''}> "
                          f"{issue['text']!r} declares {issue['declared_family']!r} but renders with {used}",
                          file=sys.stderr)
                if len(fonts["issues"]) > 10:
                    print(f"... {len(fonts['issues']) - 10} more font issues in frames.json", file=sys.stderr)
            count = len(jobs)
            workers = max(1, min(workers, count))
            if workers == 1:
                step = max(1, count // 10)
                for position, (index, time, length) in enumerate(jobs):
                    png = capture(page, time, length, total, errors, opts)
                    (destination / f"{index:06d}.png").write_bytes(png)
                    if position % step == 0 or position == count - 1:
                        print(f"Rendered {position + 1}/{count} at {time} s", flush=True)
                check_page_errors(errors)
                version = browser.version
            else:
                version = browser.version
                browser.close()
                browser = None
                payloads = [{"base": base, "html_name": html.name, "width": reference["width"], "height": reference["height"],
                             "total": total, "frames": part, "destination": str(destination), "browser": browser_path,
                             "chromium_args": chromium_args, "opts": opts} for part in chunks(jobs, workers)]
                import multiprocessing
                done = 0
                with concurrent.futures.ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn")) as pool:
                    for finished in concurrent.futures.as_completed([pool.submit(render_worker, p) for p in payloads]):
                        done += finished.result()
                        print(f"Rendered {done}/{count} frames ({workers} workers)", flush=True)
            return {
                "engine": "chromium-playwright",
                "browser_version": version,
                "chromium_args": chromium_args,
                "viewport": [reference["width"], reference["height"]],
                "device_scale_factor": opts["supersample"],
                "supersample": opts["supersample"],
                "motion_blur": {
                    "samples": opts["motion_blur_samples"],
                    "shutter_angle": opts["shutter_angle"] if opts["motion_blur_samples"] > 1 else None,
                    "shutter_phase": (opts["shutter_phase"] if opts["shutter_phase"] is not None else -opts["shutter_angle"] / 2)
                                     if opts["motion_blur_samples"] > 1 else None,
                    "averaging": "gamma-encoded sRGB mean of evenly spaced seeks" if opts["motion_blur_samples"] > 1 else None,
                },
                "workers": workers,
                "determinism": {
                    "passed": True,
                    "comparison": "native-resolution RGB equality after out-of-order seeks",
                    "checked_times": [float(first["time"]), float(mid["time"])],
                },
                "fonts": fonts,
                "asset_errors": [],
                "audio_reviewed": False,
            }
        finally:
            if browser is not None:
                browser.close()


def run_checked(command: list[str]) -> str:
    completed = subprocess.run(command, capture_output=True, text=True)
    if completed.returncode:
        raise RuntimeError(f"{Path(command[0]).name} failed:\n{completed.stderr[-4000:]}")
    return completed.stdout


def export_mp4(frames: Path, reference: dict, fps: Fraction, path: Path, audio: Path | None, crf: int, pix_fmt: str) -> dict:
    for name in ("ffmpeg", "ffprobe"):
        if not shutil.which(name):
            raise RuntimeError(f"{name} is required for MP4 export")
    if audio:
        audio_info = json.loads(run_checked([
            "ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
            "stream=index", "-of", "json", str(audio),
        ]))
        if not audio_info.get("streams"):
            raise ValueError(f"No audio stream found in {audio}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fps_string = f"{fps.numerator}/{fps.denominator}"
    length = format(float(reference["duration"]), ".12f").rstrip("0").rstrip(".")
    with tempfile.TemporaryDirectory(prefix=".motion-encode-", dir=str(path.parent)) as tmp:
        encoded = Path(tmp) / "video.mp4"
        command = [
            "ffmpeg", "-v", "error", "-nostdin", "-y", "-framerate", fps_string,
            "-start_number", "0", "-i", str(frames / "%06d.png"),
        ]
        if audio:
            command.extend(["-i", str(audio)])
        command.extend(["-map", "0:v:0", "-frames:v", str(len(reference["frames"]))])
        if audio:
            command.extend([
                "-map", "1:a:0", "-af", f"apad,atrim=duration={length},asetpts=PTS-STARTPTS",
                "-c:a", "aac", "-b:a", "192k",
            ])
        else:
            command.append("-an")
        command.extend([
            *delivery_encode_args(crf, pix_fmt),
            "-video_track_timescale", str(fps.numerator), "-movflags", "+faststart",
            "-t", length, str(encoded),
        ])
        run_checked(command)
        probe = json.loads(run_checked([
            "ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
            "-show_entries", "stream=width,height,avg_frame_rate,nb_read_frames,duration,color_space,color_range,color_transfer,color_primaries",
            "-of", "json", str(encoded),
        ]))
        stream = probe["streams"][0]
        if int(stream["nb_read_frames"]) != len(reference["frames"]):
            raise RuntimeError("Encoded MP4 frame count differs from the reference")
        if Fraction(stream["avg_frame_rate"]) != fps:
            raise RuntimeError("Encoded MP4 frame rate differs from the reference")
        if abs(float(stream["duration"]) - float(reference["duration"])) > TIME_TOLERANCE:
            raise RuntimeError("Encoded MP4 video duration differs from the reference")
        if (stream["width"], stream["height"]) != (reference["width"], reference["height"]):
            raise RuntimeError("Encoded MP4 dimensions differ from the reference")
        if stream.get("color_space") != "bt709" or stream.get("color_range") != "tv":
            raise RuntimeError(f"Encoded MP4 colour tags are wrong: {stream.get('color_space')}/{stream.get('color_range')}")
        if path.exists():
            raise FileExistsError(f"Refusing to overwrite MP4: {path}")
        shutil.move(str(encoded), str(path))
    return {
        "path": str(path),
        "fps": fps_string,
        "frames": len(reference["frames"]),
        "video_duration": float(stream["duration"]),
        "codec": f"H.264, {pix_fmt}, CRF {crf}",
        "color": "explicit RGB->BT.709 limited-range conversion; tagged bt709/bt709/bt709/tv",
        "decode_filter_for_verification": delivery_decode_filter(),
        "comparison_source": "PNG frames before lossy MP4 encoding",
        "audio_source": str(audio) if audio else None,
        "audio_processing": "first audio stream, padded/trimmed to duration" if audio else None,
        "audio_reviewed": False,
    }


def select_frames(reference: dict, frames_spec: str | None, start: float | None, end: float | None) -> list[dict] | None:
    """Return the selected subset, or None for the complete clip."""
    frames = reference["frames"]
    if frames_spec is None and start is None and end is None:
        return None
    if frames_spec is not None and (start is not None or end is not None):
        raise ValueError("use either --frames or --start/--end")
    if frames_spec is not None:
        text = frames_spec.strip()
        a, _, b = text.partition(":")
        first = int(a) if a.strip() else 0
        last = (int(b) if b.strip() else len(frames)) if ":" in text else first + 1
        if not 0 <= first < last <= len(frames):
            raise ValueError(f"--frames must satisfy 0 <= start < end <= {len(frames)}")
        subset = frames[first:last]
    else:
        lo = 0.0 if start is None else start
        hi = float(reference["duration"]) if end is None else end
        subset = [f for f in frames if lo - TIME_TOLERANCE <= float(f["time"]) < hi - TIME_TOLERANCE]
        if not subset:
            raise ValueError("--start/--end selects no frames")
    return None if len(subset) == len(frames) else subset


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("html", type=Path)
    parser.add_argument("--reference", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--browser", help="Chromium executable; otherwise MOTION_BROWSER, system Chromium or Playwright")
    parser.add_argument("--mp4", type=Path, help="optional CFR MP4 destination; existing files are not overwritten")
    parser.add_argument("--audio", type=Path, help="explicit first audio stream for --mp4; may be a source video")
    parser.add_argument("--crf", type=int, default=16, help="libx264 CRF for --mp4 (default 16; 0 = lossless luma)")
    parser.add_argument("--pix-fmt", choices=("yuv420p", "yuv444p"), default="yuv420p",
                        help="MP4 chroma format (yuv420p for delivery compatibility; yuv444p keeps coloured edges)")
    parser.add_argument("--frames", help="iteration only: render reference frame indices A:B (end exclusive)")
    parser.add_argument("--start", type=float, help="iteration only: first time in seconds (inclusive)")
    parser.add_argument("--end", type=float, help="iteration only: last time in seconds (exclusive)")
    parser.add_argument("--workers", type=int, default=1, help="parallel browser processes (default 1)")
    parser.add_argument("--supersample", type=int, default=1, choices=(1, 2, 3, 4),
                        help="render at K x device scale and box-filter down (closer to compositor antialiasing)")
    parser.add_argument("--motion-blur-samples", type=int, default=1,
                        help="average N seeks inside the shutter interval per frame (1 = off)")
    parser.add_argument("--shutter-angle", type=float, default=180.0, help="motion-blur shutter angle in degrees (default 180)")
    parser.add_argument("--shutter-phase", type=float, help="shutter phase in degrees (default -angle/2, i.e. centred)")
    parser.add_argument("--strict-fonts", action="store_true", help="fail when any text renders with a fallback font")
    parser.add_argument("--no-font-audit", action="store_true", help="skip the platform-font audit")
    parser.add_argument("--no-default-chromium-args", action="store_true",
                        help="do not add " + " ".join(DEFAULT_CHROMIUM_ARGS))
    parser.add_argument("--chromium-arg", action="append", default=[], help="extra Chromium switch (repeatable)")
    args = parser.parse_args()
    html, reference_path, out = args.html.resolve(), args.reference.resolve(), args.out.resolve()
    if not html.is_file():
        raise FileNotFoundError(f"HTML file not found: {html}")
    reference, fps = load_reference(reference_path)
    if args.workers < 1:
        raise ValueError("--workers must be at least 1")
    if args.motion_blur_samples < 1 or args.motion_blur_samples > 64:
        raise ValueError("--motion-blur-samples must be between 1 and 64")
    if not 0 < args.shutter_angle <= 720:
        raise ValueError("--shutter-angle must be in (0, 720]")
    subset = select_frames(reference, args.frames, args.start, args.end)
    if subset is not None and args.mp4:
        raise ValueError("--mp4 requires the complete clip; a partial render is for iteration only")
    if args.audio and not args.mp4:
        raise ValueError("--audio requires --mp4; PNG frames contain no audio")
    if args.audio and not args.audio.is_file():
        raise FileNotFoundError(f"Audio source not found: {args.audio}")
    if args.mp4:
        if not is_cfr(reference, fps):
            raise ValueError(
                "VFR or irregular timestamps cannot be exported by this CFR MP4 encoder without retiming. "
                "Run without --mp4 to preserve every original timestamp in PNGs/frames.json."
            )
        if args.pix_fmt == "yuv420p" and (reference["width"] % 2 or reference["height"] % 2):
            raise ValueError("H.264 yuv420p export requires even dimensions. Use --pix-fmt yuv444p or render PNGs only; no padding is applied.")
        if args.mp4.exists():
            raise FileExistsError(f"Refusing to overwrite MP4: {args.mp4}")
    if (out / "frames").exists() or (out / "frames.json").exists():
        raise FileExistsError(f"Render already exists at {out}; choose a new output directory")
    chromium_args = ([] if args.no_default_chromium_args else list(DEFAULT_CHROMIUM_ARGS)) + list(args.chromium_arg)
    opts = {"supersample": args.supersample, "motion_blur_samples": args.motion_blur_samples,
            "shutter_angle": args.shutter_angle, "shutter_phase": args.shutter_phase}
    selected = subset if subset is not None else reference["frames"]
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".motion-render-", dir=str(out)) as tmp:
        staged = Path(tmp) / "frames"
        staged.mkdir()
        metadata = render_frames(html, reference, selected, staged, args.browser, opts, args.workers,
                                 chromium_args, not args.no_font_audit)
        manifest = {
            "schema_version": 1,
            "source": str(html),
            "reference": str(reference_path),
            "width": reference["width"],
            "height": reference["height"],
            "fps": reference["fps"],
            "duration": reference["duration"],
            "frames": [
                {**frame, "file": f"frames/{int(frame['index']):06d}.png"}
                for frame in selected
            ],
            "render": metadata,
        }
        if subset is not None:
            manifest["partial"] = {"first_index": int(subset[0]["index"]), "end_index": int(subset[-1]["index"]) + 1,
                                   "note": "iteration render; a final comparison needs the complete clip"}
        staged_manifest = Path(tmp) / "frames.json"
        staged_manifest.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        staged.rename(out / "frames")
        staged_manifest.replace(out / "frames.json")
    kind = "partial iteration" if subset is not None else "exact timestamp"
    print(f"Saved {len(selected)} {kind} frames and {out / 'frames.json'}")
    fonts = metadata.get("fonts")
    if fonts and not fonts["passed"]:
        message = f"{len(fonts['issues'])} text node(s) do not render with their declared font (see render.fonts in frames.json)"
        if args.strict_fonts:
            raise RuntimeError(message)
        print("warning: " + message, file=sys.stderr)
    if args.mp4:
        try:
            manifest["render"]["mp4"] = export_mp4(
                out / "frames", reference, fps, args.mp4.resolve(), args.audio.resolve() if args.audio else None,
                args.crf, args.pix_fmt,
            )
        except (RuntimeError, ValueError, OSError) as exc:
            manifest["render"]["mp4_error"] = str(exc)
            (out / "frames.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            raise RuntimeError(f"MP4 export failed; valid PNGs and frames.json remain at {out}: {exc}") from exc
        (out / "frames.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Saved MP4: {args.mp4.resolve()}")
    if args.audio:
        print("Audio was muxed; synchronization and sound quality still require review.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError, OSError, KeyError, json.JSONDecodeError) as error:
        print(f"error: {error}", file=sys.stderr)
        sys.exit(1)
