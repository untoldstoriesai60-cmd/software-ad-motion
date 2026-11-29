# Software advertisement reconstruction

Use the supplied video to set the design. A cinematic launch film, a dashboard demo and kinetic typography require different scene models. Preserve the reference rather than forcing a reusable visual style on it.

## Scene decomposition

Identify what is actually present: hook, product reveal, feature demonstrations, proof, transition beats and CTA. These are descriptive labels, not a mandatory narrative to invent. Record scene boundaries, transition overlap, held frames, camera movement and the last visible state. Distinguish an editorial cut from a product UI state change.

Treat camera motion and object motion separately. If an entire dashboard scales, move its containing camera/group. If one card moves relative to the dashboard, animate the card in dashboard coordinates. Preserve transform origins and clipping. Measure pointer paths in the same coordinate system as the UI.

For typography, record exact words, line breaks, font file, weight, letter spacing, line height, alignment, reveal mask, per-word/per-letter timing and whether motion blur is present. Font substitution can change layout in every frame. Record missing font evidence rather than guessing its identity as fact.

### Identifying and matching a font

1. Zoom the largest clean sample of each typeface at native resolution: `inspect_frame.py --box ... --scale 6`. Note distinguishing glyphs (`a g R Q G y t f 1 3 7`, `@`, `&`), x-height to cap-height ratio, terminals (flat/angled/rounded), aperture and numeral style.
2. Build candidates from evidence: fonts the user supplies; the brand's website stylesheet (`font-family` / `@font-face`) when the user can share it; then common product/SaaS faces (Inter, SF Pro, Geist, Söhne, GT America/Walsheim, Circular, Manrope, Satoshi, General Sans, DM Sans, Plus Jakarta Sans, IBM Plex Sans, Roboto). Only use font files the user may legally use.
3. Make a scratch scene that renders the exact reference string with each candidate at the measured cap height, render one frame (`render_video.py --frames N:N+1`) and compare the text box with `inspect_frame.py --candidate` and region MAE. Keep the lowest error, then tune size, weight, letter spacing and baseline in that order.
4. Load it with `@font-face` from a local file and wait for `document.fonts`. The renderer's font audit (`render.fonts` in `frames.json`) must show that face rendering the text; use `--strict-fonts` once settled.
5. If no candidate matches, use the closest one and report the substitution and its measured region error.

Sizes: measure cap height or x-height in pixels from the zoomed ruler and convert with the candidate's metrics (cap height ≈ 0.7 em for most grotesques; check the actual font) rather than guessing `font-size`.

For product interfaces, record real screen state: tabs, rows, cards, chart shapes, numbers, icons, focus, selection, cursor, tooltips and transitions. Do not replace legible UI with generic placeholders. If a small item cannot be read, mark uncertainty and inspect neighboring frames at original resolution. A static crop can preserve a complex panel, but makes that panel's internal contents raster rather than semantically editable.

## Motion specification

Use this structure, adapting the example values to measured evidence:

```json
{
  "mode": "faithful",
  "source": "reference.mp4",
  "source_offset_seconds": 0,
  "width": 1920,
  "height": 1080,
  "duration": 12.4,
  "fps": "30/1",
  "intentional_changes": [],
  "assets": [
    {"id": "brand-logo", "file": "assets/logo.svg", "origin": "user-supplied", "editable": "vector"},
    {"id": "product-panel", "file": "assets/panel.png", "origin": "static-crop", "editable": "raster", "evidence_frame": 90}
  ],
  "scenes": [
    {
      "id": "product-reveal", "start": 0, "end": 2.8,
      "transition_out": {"type": "mask-wipe", "start": 2.5, "end": 2.8},
      "camera": {"origin": [960, 540], "notes": "measure scale independently from card movement"},
      "elements": [
        {"id": "panel", "type": "ui-group", "layer": 2, "box": [240, 180, 1440, 720], "origin": [720, 360], "clip": "rounded-panel"}
      ],
      "motion": [
        {"element": "panel", "property": "translateY", "from": 80, "to": 0,
         "start": 0.2, "duration": 0.7, "easing": [0.16, 1, 0.3, 1],
         "status": "estimated", "evidence_frames": [6, 12, 18, 27], "fit_rmse": null}
      ],
      "events": [
        {"id": "panel-settled", "time": 0.9, "evidence_frame": 27, "tolerance_frames": 1}
      ]
    }
  ],
  "audio_cues": [],
  "uncertainties": []
}
```

Include each important animated property: position, scale, rotation, opacity, mask, blur, text reveal, camera or screen state. Use frame indices and source timestamps as evidence. A measured value is distinct from an estimated easing. Update the spec when better evidence changes an estimate; do not rewrite it just to match a poor implementation.

## Regions and motion checks

Create `regions.json` as a JSON array. Boxes use output pixels and must fit inside the stage. Start is inclusive and end exclusive. Use different entries for different shot locations. For a moving small element, use a tight union of its path or several time windows, not the whole frame.

```json
[
  {"name": "product-ui", "box": [240, 180, 1440, 720], "start": 0, "end": 2.8},
  {"name": "cta", "box": [600, 780, 720, 180], "start": 10.5, "end": 12.4}
]
```

Measure event timing from actual frames. A side-by-side temporal difference does not automatically identify each event's timestamp. Compare the motion-spec event table explicitly, and use trajectory samples where the easing matters.

Measurement tools and what they actually do:

- `track_element.py`: normalized cross-correlation of one template crop; subpixel position and optional scale. It does not segment objects, read text or follow shape changes; its score says how much to trust each frame.
- `sample_color.py`: exact decoded pixel values (median for boxes) and opacity estimates over a flat background.
- `diagnose_offsets.py`: best frame shift per scene (thumbnail MAE) and phase-correlation pixel shift per region. Diagnostic only.
- No tool performs OCR or font identification; say when text or fonts were read by viewing zoomed frames.

Use the spec's scenes with `compare_frames.py --spec` and `diagnose_offsets.py --spec` so reports and diagnoses line up with the scenes you edit.

## Easing and effects

Fit one scalar property at a time from at least four ordered `[milliseconds, value]` samples, ideally every frame of the move from `track_element.py` or `sample_color.py` series. For overshooting motion, include the peak and the settle; the first and last frame alone are insufficient. The fitter tries named cubic curves (including After Effects Easy Ease), a refined custom cubic and a damped spring. Multi-stage moves need one fit per stage. If a fit is still poor, implement a physically defined or piecewise curve and compare the complete sampled trajectory with `track_element.py --candidate`. Preserve seeded noise and deterministic particles.

Match gradients, shadows, blur and film grain only when observed. Fix geometry and timing before attempting to reduce high-frequency noise. Compression artifacts are a reason to report the metric's limits, not a reason to erase real details.

## Requested adaptations

When the user asks for their own product or brand, list exactly what changes. Preserve the requested choreography, composition and pacing. Substitute UI with genuine product assets or reconstructed product components. When text length changes, record layout adjustments. Evaluate unchanged regions and motion separately from changed content.

Changing aspect ratio requires a reframed composition; do not describe a cropped/scaled result as pixel-identical to the original. Produce separate shot/region specs for different aspect ratios. Keep a faithful baseline only if it is useful and within the requested work.
