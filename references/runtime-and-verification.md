# Runtime and verification contracts

## Dependencies

Use Python 3.10+, FFmpeg and ffprobe on PATH, numpy, Pillow and Playwright. The renderer accepts `--browser /path/to/chromium` (or `MOTION_BROWSER`) and can use an installed Chromium. All commands use Python argument lists internally; source paths are never interpolated into shell commands.

If required dependencies are absent and package access is available:

```bash
python -m pip install -r "$SKILL_DIR/scripts/requirements.txt"
python -m playwright install chromium
```

Run the browser installation only if no usable system/browser runtime is available. Then run `python "$SKILL_DIR/scripts/selftest.py"`: it checks colour decoding, the render/compare loop, diagnosis and measurement on the starter with known answers (about a minute). Linux is the exercised environment; do not claim Windows/macOS were tested without running them there. Text rasterization differs between operating systems, so keep reference renders and final renders on the same machine.

## Colour pipeline

Pixel-level matching fails silently when colours are decoded or encoded with the wrong matrix, so every conversion is explicit:

- **Decoding the reference** (`analyze_video.py`): YUV is converted to RGB with the stream's tagged matrix and range. An untagged stream uses the player convention (BT.709 when height ≥ 720, BT.601 below), prints a warning and records `decode_color.matrix_assumed: true`. Verify with a known colour (`sample_color.py` on white UI or a brand colour) and override with `--assume-matrix bt709|bt601|...` / `--assume-range tv|pc`. Decoding an untagged BT.709 clip as BT.601 shifts a typical brand blue by about 7 levels per channel.
- **Decoded PNGs** are labelled sRGB. FFmpeg otherwise copies the BT.709 transfer into `cICP`/`gAMA` chunks and browsers display the frames darker (report pages, preview overlays). The stored RGB values are the display values a video player shows.
- **Rendering**: Chromium runs with `--force-color-profile=srgb`, `--font-render-hinting=none`, `--disable-lcd-text` and `--hide-scrollbars` (disable with `--no-default-chromium-args`, add switches with `--chromium-arg`).
- **Encoding the MP4** (`render_video.py --mp4`): RGB is converted to BT.709 limited range with accurate rounding and full-chroma interpolation and the stream is tagged `bt709/bt709/bt709/tv`; the renderer verifies the tags. Untagged BT.601 output (FFmpeg's default) shifts colours by about 9 levels in BT.709 players.
- HDR and non-square-pixel sources are refused until a declared SDR/square-pixel working reference exists.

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

The abbreviated example is a schema illustration. Actual files contain every frame, consecutive zero-based indices, strictly increasing timestamps, the real duration of each displayed frame and consistent geometry. `reference.json` also records `source_color` (stream tags) and `decode_color` (the conversion used). A partial render's `frames.json` contains a contiguous run of the original indices and a `partial` object; it is never a final deliverable.

`analyze_video.py --probe-only` writes `probe.json` without extracting images. Use a new output directory for each analysis/render/compare round. The analyzer stores every full-resolution PNG, which can take substantial space for long 4K sources; contact sheets and cut/colour heuristics use downscaled thumbnails only for inspection.

## Browser contract

Expose width, height, exact duration, `seek(seconds)` and `pause()` on `window.anim`. Match the reference metadata. Make `?external=1` disable preview playback. Finish asset/font loads, draw the first frame and then set `data-ready="1"` on the document root. Let missing assets or fonts fail visibly; a declared `@font-face` that fails to load stops the render.

The renderer serves the project on localhost, fixes the viewport and device scale, calls seek at each source timestamp and screenshots the result. It tests out-of-order seeks before rendering. One passing determinism check covers only the sampled states; the full comparison still matters.

For a real footage layer, map global time to that layer's local time, pause its native clock, seek, wait for the decoded frame and only then resolve `seek`. Supply genuine product footage as an asset; do not play the entire reference to fake reconstruction.

## Renderer options

| Option | Effect |
|---|---|
| `--frames A:B` / `--start S --end E` | Render a subset of reference frames for fast iteration. Not allowed with `--mp4`. |
| `--workers N` | N browser processes on contiguous chunks; output is pixel-identical to one worker. |
| `--motion-blur-samples N`, `--shutter-angle`, `--shutter-phase` | Average N seeks across the shutter interval (default 180°, centred), like compositor motion blur. |
| `--supersample K` | Render at device scale K and box-filter to native size. |
| `--strict-fonts` / `--no-font-audit` | Fail on font fallback / skip the audit. |
| `--crf`, `--pix-fmt yuv420p|yuv444p` | MP4 quality and chroma format (yuv444p keeps coloured text edges sharp; yuv420p is the compatible default). |

**Font audit.** At nine sampled times the renderer asks Chromium (DevTools `CSS.getPlatformFontsForNode`) which font file drew each text element and compares it with the element's first declared `font-family`. Issues are `fallback` (declared face not used), `partial-fallback` (some glyphs from another font) and `generic-family` (only a generic family declared). Results are stored in `render.fonts`. On Linux, `Arial` typically renders as Liberation Sans — that is a substitution.

## Comparison

`compare_frames.py`:

- Requires matching dimensions, frame indices, counts, timestamps and durations. Does not resize, crop, shift time or ignore missing frames.
- Computes MAE (mean absolute RGB channel error / 255), the changed-pixel fraction at a stated channel threshold, exact RGB equality, temporal-difference error and luma SSIM (diagnostic, not gated).
- Reports frame-level mean/worst/percentile statistics, named-region errors and, with `--spec`, per-scene summaries plus a **mean error map per scene** (`error-maps/<scene>.png`, heat map beside the scene's middle reference frame).
- Draws an error-over-time chart and writes the worst frames (pair, 50 % overlay, difference heat map), spread across the clip; `--evidence-count` sets how many.
- Measures **moving-edge sharpness**: in each frame, the 90th-percentile luma edge step among pixels that moved since the previous frame, for reference and candidate. Per scene and per second it reports candidate / reference; above 1.3 it warns that the render is too sharp in motion (missing motion blur or edges harder than soft/translucent source shapes), below 0.75 that it is too blurred. Warnings appear at the top of `report.html`, in `report.json` (`warnings`, `scenes[].motion_sharpness`, `motion_sharpness_windows`) and in the command output. It is a diagnostic, not a gate; windows with too little motion report `not-enough-motion`.
- `--frames A:B` or a partial candidate gives a `partial_*` verdict that is never final.
- Returns exit code 2 for setup/coverage errors, 1 for outside tolerances, 0 within tolerances.

Configure thresholds in advance using `--thresholds`, with a reason tied to the source and purpose. Defaults are provisional engineering tolerances, not a validated perceptual guarantee. Keep raw metrics visible alongside verdicts.

**Codec noise floor.** The reference is itself lossy video. Even the exact source design, rendered and encoded once, does not reproduce its compression artifacts: the bundled starter compared against its own H.264 encode measures about 4–5 % of pixels over a 3/255 threshold. `--noise-floor` encodes the compared reference frames through the delivery codec (H.264 CRF 16, tagged BT.709; configurable with `--floor-crf`/`--floor-pix-fmt`), decodes them and measures the same metrics. Gates then pass when `value ≤ limit + floor`; `report.json` records `gate_mode`, the floor summary and per-frame floor values. Re-encoding already-compressed frames perturbs them less than the original encode did, so the floor is a lower estimate; state that the gates were floor-adjusted when reporting.

An MAE of 0.02 means the average absolute RGB-channel difference divided by 255 is 0.02. It does not mean two percent of pixels differ or that fidelity is 98 %. Large uniform backgrounds can hide errors in small text; named regions, scene error maps and worst-frame review are required for ads with detailed UI.

## Diagnosis

`diagnose_offsets.py` estimates, per scene or window, the frame shift that best explains the candidate (searching ±`--max-shift` frames on thumbnails) and the residual pixel shift of the whole frame and of each active region (phase correlation at the best-matching pair). Static windows report `static-timing-undetermined`; a low phase-correlation peak means the content differs by more than a translation. It also reports moving-edge sharpness per window (same metric as the comparator, on up to 12 full-resolution frame pairs). `track_element.py --candidate` gives a per-frame pixel/scale error for a single element. Neither changes the comparison, which always uses the original time mapping and geometry.

## Encoded video and sound

PNG comparison evaluates the renderer before MP4 compression. For a final fidelity claim, analyze the final encoded MP4 in a new directory and compare its decoded frames with the reference too; report both pre-encode and post-encode errors.

The bundled MP4 path accepts constant-frame-rate manifests and preserves rational FPS. It refuses VFR export rather than inventing an FPS. VFR input can still be studied, rendered at every original timestamp and compared.

Audio is opt-in through `--audio`, including audio taken from a supplied video, with explicit stream mapping. Inspect sound duration, stream offset, beat/cut sync, levels and end-of-track behaviour. Visual comparison cannot certify sound, and muxing the reference soundtrack does not establish correct sync if the source audio starts at a different timestamp.

## Honest completion criteria

Deliver the project and a report even when the iteration budget is exhausted. Name the remaining scene, timestamp/region, measured error and probable cause. Reserve exactness claims for precisely scoped decoded-pixel checks that actually showed equality. Never translate a synthetic test, a runtime pass or a tolerated numeric error into a promise about arbitrary videos.
