#!/usr/bin/env python3
"""Render an editable ad at every timestamp in a reference manifest.

python render_video.py index.html --reference reference.json --out render/
python render_video.py index.html --reference reference.json --out render/ --mp4 ad.mp4
python render_video.py index.html --reference reference.json --out render/ --mp4 ad.mp4 --audio soundtrack.wav

Requires Python 3.10+, Playwright, Pillow and a Chromium browser. MP4 export also
requires FFmpeg/ffprobe, an even-sized stage and a truly CFR reference. VFR
references are supported as timestamped PNGs; omit --mp4 rather than resampling.
--audio explicitly takes the first audio stream, trimmed/padded to the ad's
duration. Audio synchronization requires separate review.

The page exposes window.anim = {width, height, duration, seek(t), pause()} and
sets document.documentElement.dataset.ready = '1' after loading fonts/assets.
seek(t) may return a Promise. The entire viewport is the stage; no looping.
Use a new output directory for each render; existing results are never deleted.

Adapted from Motion2Code's localhost/Playwright/seek-render workflow.
Copyright (c) 2026 Lovis Odin. See references/licenses/Motion2Code.txt.
"""
from __future__ import annotations

import argparse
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

TIME_TOLERANCE = 0.000002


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


def launch_browser(playwright, explicit: str | None):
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
            return playwright.chromium.launch(headless=True, **candidate)
        except Exception as exc:
            lines = str(exc).splitlines()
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


def capture(page, time: float, errors: list[str]) -> bytes:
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
    result = page.screenshot(type="png", animations="allow", caret="hide")
    check_page_errors(errors)
    return result


def same_pixels(left: bytes, right: bytes) -> bool:
    from PIL import Image, ImageChops
    with Image.open(io.BytesIO(left)) as a, Image.open(io.BytesIO(right)) as b:
        return a.size == b.size and ImageChops.difference(a.convert("RGB"), b.convert("RGB")).getbbox() is None


def render_frames(html: Path, reference: dict, destination: Path, browser_path: str | None) -> dict:
    try:
        from playwright.sync_api import sync_playwright
        from PIL import Image  # noqa: F401
    except ImportError as exc:
        raise RuntimeError("Install dependencies: python -m pip install playwright pillow") from exc
    errors: list[str] = []
    count = len(reference["frames"])
    with serve(html.parent) as base, sync_playwright() as pw:
        browser = launch_browser(pw, browser_path)
        try:
            page = browser.new_page(
                viewport={"width": reference["width"], "height": reference["height"]},
                device_scale_factor=1,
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
                page.goto(f"{base}/{quote(html.name)}?external=1", wait_until="load", timeout=30000)
                page.wait_for_function("document.documentElement.dataset.ready === '1'", timeout=30000)
            except Exception as exc:
                check_page_errors(errors)
                raise RuntimeError("Page did not become ready within 30 seconds: " + str(exc).splitlines()[0]) from exc
            check_page_errors(errors)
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
            if abs(duration - float(reference["duration"])) > TIME_TOLERANCE:
                raise ValueError(f"HTML duration={duration} does not match reference duration={reference['duration']}; do not retime")
            if metadata.get("loop") is True:
                raise ValueError("window.anim.loop must be false for a finite reference ad")
            times = [float(frame["time"]) for frame in reference["frames"]]
            mid = times[len(times) // 2]
            initial = capture(page, times[0], errors)
            middle = capture(page, mid, errors)
            capture(page, times[-1], errors)
            capture(page, times[min(len(times) - 1, len(times) // 4)], errors)
            repeated_middle = capture(page, mid, errors)
            repeated_initial = capture(page, times[0], errors)
            if not same_pixels(middle, repeated_middle) or not same_pixels(initial, repeated_initial):
                raise RuntimeError(
                    "Non-deterministic seek: native pixels differ at the same timestamp after out-of-order seeks. "
                    "Reset each shot's state, seed randomness and pause every independent animation."
                )
            step = max(1, count // 10)
            for index, frame in enumerate(reference["frames"]):
                png = capture(page, float(frame["time"]), errors)
                (destination / f"{index:06d}.png").write_bytes(png)
                if index % step == 0 or index == count - 1:
                    print(f"Rendered {index + 1}/{count} at {frame['time']} s", flush=True)
            check_page_errors(errors)
            return {
                "engine": "chromium-playwright",
                "browser_version": browser.version,
                "viewport": [reference["width"], reference["height"]],
                "device_scale_factor": 1,
                "determinism": {
                    "passed": True,
                    "comparison": "native-resolution RGB equality after out-of-order seeks",
                    "checked_times": [times[0], mid],
                },
                "asset_errors": [],
                "audio_reviewed": False,
            }
        finally:
            browser.close()


def run_checked(command: list[str]) -> str:
    completed = subprocess.run(command, capture_output=True, text=True)
    if completed.returncode:
        raise RuntimeError(f"{Path(command[0]).name} failed:\n{completed.stderr[-4000:]}")
    return completed.stdout


def export_mp4(frames: Path, reference: dict, fps: Fraction, path: Path, audio: Path | None) -> dict:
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
            "-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p",
            "-video_track_timescale", str(fps.numerator), "-movflags", "+faststart",
            "-t", length, str(encoded),
        ])
        run_checked(command)
        probe = json.loads(run_checked([
            "ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
            "-show_entries", "stream=width,height,avg_frame_rate,nb_read_frames,duration",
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
        if path.exists():
            raise FileExistsError(f"Refusing to overwrite MP4: {path}")
        shutil.move(str(encoded), str(path))
    return {
        "path": str(path),
        "fps": fps_string,
        "frames": len(reference["frames"]),
        "video_duration": float(stream["duration"]),
        "codec": "H.264, yuv420p, CRF 16",
        "comparison_source": "PNG frames before lossy MP4 encoding",
        "audio_source": str(audio) if audio else None,
        "audio_processing": "first audio stream, padded/trimmed to duration" if audio else None,
        "audio_reviewed": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("html", type=Path)
    parser.add_argument("--reference", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--browser", help="Chromium executable; otherwise MOTION_BROWSER, system Chromium or Playwright")
    parser.add_argument("--mp4", type=Path, help="optional CFR MP4 destination; existing files are not overwritten")
    parser.add_argument("--audio", type=Path, help="explicit first audio stream for --mp4; may be a source video")
    args = parser.parse_args()
    html, reference_path, out = args.html.resolve(), args.reference.resolve(), args.out.resolve()
    if not html.is_file():
        raise FileNotFoundError(f"HTML file not found: {html}")
    reference, fps = load_reference(reference_path)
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
        if reference["width"] % 2 or reference["height"] % 2:
            raise ValueError("H.264 yuv420p export requires even dimensions. Render PNGs without --mp4; no padding is applied.")
        if args.mp4.exists():
            raise FileExistsError(f"Refusing to overwrite MP4: {args.mp4}")
    if (out / "frames").exists() or (out / "frames.json").exists():
        raise FileExistsError(f"Render already exists at {out}; choose a new output directory")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".motion-render-", dir=str(out)) as tmp:
        staged = Path(tmp) / "frames"
        staged.mkdir()
        metadata = render_frames(html, reference, staged, args.browser)
        manifest = {
            "schema_version": 1,
            "source": str(html),
            "reference": str(reference_path),
            "width": reference["width"],
            "height": reference["height"],
            "fps": reference["fps"],
            "duration": reference["duration"],
            "frames": [
                {**frame, "file": f"frames/{index:06d}.png"}
                for index, frame in enumerate(reference["frames"])
            ],
            "render": metadata,
        }
        staged_manifest = Path(tmp) / "frames.json"
        staged_manifest.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        staged.rename(out / "frames")
        staged_manifest.replace(out / "frames.json")
    print(f"Saved {len(reference['frames'])} exact timestamp frames and {out / 'frames.json'}")
    if args.mp4:
        try:
            manifest["render"]["mp4"] = export_mp4(
                out / "frames", reference, fps, args.mp4.resolve(), args.audio.resolve() if args.audio else None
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

