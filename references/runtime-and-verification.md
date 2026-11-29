# Runtime and verification contracts

## Dependencies

Use Python 3.10+, FFmpeg and ffprobe on PATH, numpy, Pillow and Playwright. The renderer accepts `--browser /path/to/chromium` and can use an installed Chromium. All commands use Python argument lists internally; source paths are never interpolated into shell commands.

If required dependencies are absent and package access is available:

```bash
python -m pip install -r "$SKILL_DIR/scripts/requirements.txt"
python -m playwright install chromium
```

Run the browser installation only if no usable system/browser runtime is available. On Windows, `python` can replace `python3`; install FFmpeg/ffprobe and Chromium, and quote paths containing spaces. The tools use portable Python APIs, but Linux is the initially exercised environment; do not claim Windows/macOS were tested without actually running them.

## Frame manifests

The analyzer writes `reference.json`; the renderer writes `frames.json`. Each frame path is relative to its manifest. Times are seconds after the first video presentation timestamp, not invented from nominal FPS.

```json
{
  "schema_version": 1,
  "width": 640,
  "height": 360,
  "fps": "30/1",
  "duration": 3.0,
  "frames": [
    {"index": 0, "time": 0.0, "duration": 0.0333333333, "file": "frames/000000.png"}
  ]
}
```

The abbreviated example is a schema illustration, not a complete three-second manifest. Actual files contain every frame, consecutive zero-based indices, strictly increasing timestamps, the real duration of each displayed frame, and consistent geometry. Preserve first-source-PTS and source-color metadata where available. Frame width/height refer to decoded display orientation after FFmpeg autorotation.

`analyze_video.py --probe-only` writes `probe.json` without extracting images. Do not pass a probe-only manifest off as extracted evidence. Use a new output directory for each analysis/render/compare round, preserving earlier evidence.

The analyzer stores every full-resolution PNG, which can take substantial space for long 4K sources. Use a short source range when requested. Low-resolution working previews must be labeled and cannot substitute for final native-resolution coverage. Contact sheets and the cut/color heuristics use downscaled thumbnails only for inspection.

## Browser contract

Expose width, height, exact duration, `seek(seconds)` and `pause()` on `window.anim`. Match the reference metadata. Make `?external=1` disable preview playback. Finish asset/font loads, draw the first frame and then set `data-ready="1"` on the document root. Let missing assets or fonts fail visibly rather than silently choosing a fallback.

The renderer serves the project on localhost, fixes the viewport and device scale, calls seek at each source timestamp and screenshots the resulting image. It tests out-of-order seeks before the full render. One passing determinism check covers only those sampled states; the full final comparison still matters.

Use a paused GSAP timeline with absolute positions if GSAP is already installed. Drive it through `seek(t)` and set procedural effects from the same timestamp. Keep local assets and pinned dependencies with the project for reproducibility. The starter runs without GSAP/CDNs and demonstrates the contract using pure functions. It does not prohibit GSAP.

For a real footage layer, map global time to that layer's local time, pause its native clock, seek, wait for its decoded frame and only then resolve `seek`. Supply genuine product footage as an asset; do not play the entire reference to fake reconstruction.

## Comparison

The comparator:

- Requires matching dimensions, frame indices, counts, timestamps and durations.
- Reads original-resolution RGB pairs. Does not resize, crop, shift time or ignore missing frames.
- Computes normalized mean absolute channel error (MAE), changed-pixel fraction at a stated channel threshold, exact RGB equality and frame-change diagnostics.
- Reports frame-level mean/worst/percentile statistics and named-region errors.
- Writes review images of the worst frames plus a machine-readable report and HTML report.
- Returns a failing exit code when setup/coverage or declared tolerance gates fail.

Read `compare_frames.py --help` for threshold names/defaults and `report.json` for the values actually used. Configure thresholds in advance using `--thresholds`, with a reason tied to the source and purpose. Defaults are provisional engineering tolerances, not a validated perceptual-quality guarantee. Keep raw metrics visible alongside tolerant verdicts.

An MAE of 0.02 means average absolute RGB-channel difference divided by 255 is 0.02. It does not mean two percent of pixels differ or that fidelity is 98%. The changed-pixel fraction is a separate metric and depends on its explicit threshold. Large uniform backgrounds can hide errors in small text; named regions and worst-frame review are required for ads with detailed UI.

Do not use automatic temporal alignment to pass a delayed animation. An optional diagnosis of offset can help identify a bug, but final evaluation must use the original time mapping. Timing/easing checks from the motion spec are separate from a pixel mean or frame-change-energy signal.

## Encoded video and sound

PNG comparison evaluates the renderer before MP4 compression. Encode changes can alter pixels. For a final fidelity claim, analyze the final encoded MP4 in a new directory and compare its decoded frames with the working reference too. If encoding introduces unavoidable differences, report both pre-encode and post-encode errors.

The bundled MP4 path accepts supported constant-frame-rate manifests and preserves rational FPS. It refuses VFR export rather than inventing an FPS and silently retiming the source. VFR input can still be studied, rendered at every original timestamp and compared. Use a separately verified VFR exporter or an explicitly disclosed CFR working reference when required.

Audio is opt-in through `--audio`, including audio taken from a supplied video. The renderer uses explicit stream mapping. Inspect sound duration, stream offset, beat/cut sync, levels and end-of-track behavior. A visual comparison cannot certify sound fidelity, and muxing the reference soundtrack does not establish correct sync if the source audio starts at a different timestamp.

## Honest completion criteria

Deliver the project and a report even when a bounded iteration budget is exhausted. Name the remaining scene, timestamp/region, measured error and probable cause. Reserve exactness claims for precisely scoped decoded-pixel checks that actually showed equality. Never translate a synthetic test, a runtime pass or a tolerated numeric error into a promise about arbitrary videos.
