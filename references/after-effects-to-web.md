# After Effects and compositor output → web reconstruction

Most software ads are animated in After Effects (or Cavalry, Motion, Rive, Jitter, Figma/Framer prototypes) and exported through a lossy codec. These are the recurring differences between what a compositor renders and what Chromium renders, and how to close each one. Always confirm against the measured frames; these are starting points, not recovered source settings.

## Keyframe easing

| Source behaviour | Web equivalent | Notes |
|---|---|---|
| Linear keyframes | `linear` | Constant velocity between keyframes. |
| Easy Ease (F9), both keyframes, 33.33 % influence | `cubic-bezier(0.333, 0, 0.667, 1)` | `fit_easing.py` candidate `ae-easy-ease`. |
| Easy Ease In only (on the arriving keyframe) | `cubic-bezier(0.167, 0.167, 0.667, 1)` | Candidate `ae-easy-ease-in`. |
| Easy Ease Out only (on the leaving keyframe) | `cubic-bezier(0.333, 0, 0.833, 0.833)` | Candidate `ae-easy-ease-out`. |
| Graph-editor influence *i* % with speed 0 | `cubic-bezier(i/100, 0, 1 - j/100, 1)` (outgoing *i*, incoming *j*) | Heavy "expo-like" curves often use 70–95 % influence. Non-zero speeds change the y values: fit instead of guessing. |
| Several keyframes on one property | One segment per keyframe pair | Fit each phase separately; a single curve over a multi-stop move is wrong. |
| Separate dimensions (X and Y keyed independently) | Animate x and y with separate easings | Track `cx` and `cy` series and fit both. |
| Spatial bezier paths (curved motion) | SVG path + progress, or x/y as separate fitted functions | Check the tracked path shape, not just endpoints. |

Fitted custom curves in the spec should keep the measured parameters (`estimated-custom-cubic`) even when a named preset is close.

## Overshoot, bounce, springs

- Product UI made in Framer/Figma/SwiftUI or AE expressions often uses springs. When `fit_easing.py` ranks `damped-spring` first, use its `stiffness`/`damping` (mass 1) in Framer Motion or GSAP, or paste its `css_linear` string as a CSS `linear()` easing over `settle_ms_0_1pct`.
- AE "inertial bounce" expressions produce `amp · sin(2π·freq·t) / e^(decay·t)`. As a damped oscillator: ω_d = 2π·freq, ζω = decay → ω = √(ω_d² + decay²), ζ = decay / ω.
- `out-back-bezier` reproduces a single overshoot only; it cannot produce a second oscillation.

## Motion blur

AE's comp defaults are shutter angle 180°, shutter phase −90° (centred on the frame time), 16 samples. Chromium renders no motion blur, so fast moves look sharp and the per-frame error spikes along their path.

```bash
python "$SKILL_DIR/scripts/render_video.py" project/index.html --reference work/study/reference.json \
  --out work/render-mb --motion-blur-samples 12 --shutter-angle 180
```

- Decide from measurements, not by eye: `compare_frames.py` (per scene and per second) and `diagnose_offsets.py` (per window) report the render's moving-edge sharpness relative to the reference. Above 1.3× the render is missing blur (or its edges are too hard); below 0.75× it is over-blurred. Large shapes moving several pixels per frame with crisp edges read as stepping/judder at 30 fps even with exact timing — that is the most common "the original feels smoother" complaint.
- Start with 12 samples at 180°; raise the shutter angle (up to 360°) if the ratio stays above 1.3 after blur, lower it if it drops under 0.75.
- Cost grows linearly with samples; combine with `--workers` and render only the affected scenes while tuning.
- If only some layers are blurred in the source, apply blur per layer in the scene code instead (render that layer at sub-frame times or use a directional CSS/SVG blur).

## Glass, translucent and soft shapes

Product launch ads often float large glass/frosted or gradient "pebble" shapes. Two reconstruction mistakes make them look wrong and move harshly:

- **Geometry.** These shapes are usually continuous-curvature blobs or superellipses ("squircles"), not polygons with small rounded corners. Trace the outline from a settled, zoomed frame with several points per side and build an SVG path with smooth cubic segments (or a superellipse with the measured exponent). A triangle or rectangle with `border-radius` reads as angular, especially while rotating. Check the silhouette with `inspect_frame.py --candidate` at the shape's widest frame; the difference map should not show bright corners.
- **Edges.** Glass edges are soft: a thin light rim, a gradient falloff and refraction/blur of what is behind (`backdrop-filter: blur()` on HTML, or a blurred copy of the background clipped to the shape), not a dark 1 px stroke. Sample the rim and interior with `sample_color.py` along a line across the edge to get its width and colours. Hard dark strokes double the apparent edge contrast and make motion look stepped.
- **Shading.** Use layered gradients measured at several points (rim highlight, body tint, inner shadow) rather than one flat tint; most of the "material" is in the first 10–20 px from the edge.
- **Motion.** These shapes usually drift, rotate and scale slowly with motion blur on fast entrances. Track their centre and scale (`track_element.py --scales`) and fit the easing per phase; then run the motion-blur check above.
- **Clipping/masks.** If a shape is clipped by a mask that is animated, verify the mask path is defined at every frame; a mask that fails or resets shows up as the shape's bounding box (a square/rectangle) for a few frames.

## Antialiasing and text rasterization

- Compositors antialias with many samples per pixel and render text with their own rasterizer. `--supersample 2` (render at 2× and box-filter down) often gets closer on thin strokes, small text and rotated shapes. Measure with region MAE/SSIM; keep whichever is closer.
- The renderer disables font hinting and LCD subpixel text by default, which is nearer to compositor output than default Linux text rendering.
- Remaining one-pixel fringes around text after the font, size, weight, tracking and position match are rasterizer differences; report them instead of distorting geometry to chase them.

## Text units

| AE / design-tool value | CSS |
|---|---|
| Tracking *n* (thousandths of an em) | `letter-spacing: calc(n / 1000 * 1em)` |
| Leading in px | `line-height` in px |
| Font size in px at 100 % layer scale | `font-size` in px (multiply by any parent layer scale) |
| Faux Bold / Faux Italic | Avoid unless the reference clearly uses them; prefer the real weight file |
| All Caps / Small Caps | `text-transform: uppercase` / `font-variant-caps` |
| Per-character animators (range selectors) | Split text into spans; stagger = measured delay per character/word |

## Layers, anchors and transforms

- AE `Position` is where the layer's `Anchor Point` sits in comp coordinates; `Scale` and `Rotation` pivot on the anchor. Set `transform-origin` to the anchor and translate so the anchor lands on the position.
- Parenting multiplies transforms; mirror it with nested groups rather than baking world-space values.
- 3D layers with a camera: measure the projected corners of a rectangle over time (track four corner templates) before choosing perspective values. For layers at z = 0 seen by a camera at its default position, the AE camera's Zoom (px) corresponds to CSS `perspective`; Zoom = comp width / (2·tan(angle of view / 2)).

## Mattes, masks and blend modes

| Source | Web |
|---|---|
| Alpha / luma track matte | CSS `mask-image` (alpha or luminance), or SVG `<mask>` |
| Rectangle/rounded masks with feather | `clip-path` (no feather) or `mask-image` with a blurred gradient (feather) |
| Mask expansion animations (wipes) | Animate the clip/mask geometry from measured edge positions |
| Add / Linear Dodge | `mix-blend-mode: plus-lighter` |
| Screen, Multiply, Overlay, Soft Light, Color Dodge, Difference | Same-named `mix-blend-mode` values |

## Effects

- **Gaussian blur:** CSS `blur(r)` uses a standard deviation of *r* px; AE "Blurriness" is not the same unit. Fit by comparing a blurred edge's profile with `inspect_frame.py --candidate` at a few values.
- **Drop shadow:** AE Direction θ and Distance d → offset `x = d·sin θ`, `y = −d·cos θ` (θ = 135° is down-right). Softness is not the CSS blur radius; fit it the same way as blur. Opacity maps directly.
- **Glow:** usually a blurred copy in Add/Screen mode above the layer; rebuild as a duplicate with `filter: blur()` and `mix-blend-mode: plus-lighter`.
- **Gradient ramps and noise/grain:** sample colours at several points with `sample_color.py`; seed any noise and derive it from the frame index.

## Colour

- AE comps for web ads are normally 8-bit sRGB without colour management; values in the decoded reference are what to match.
- Fades over a flat background: measure opacity with `sample_color.py --opacity-between BG FG`.
- Additive glows and blend modes clip differently at 8 bits; when an area saturates, check that the reconstruction saturates in the same place rather than matching averages.

## Frame rate and timing

- Keep the comp frame rate (often 30, 60, 29.97 = 30000/1001, 23.976). Keyframes in AE sit on frame boundaries: measured starts usually round to a whole frame, which is a useful sanity check on fitted `start_ms`.
- Easing time in a sped-up or time-remapped precomp is scaled: fit on the measured output, not on assumed keyframes.

## Lottie and source files

If the user can supply the AE project, a Lottie/Bodymovin JSON, a Rive file or Figma frames, use them: exact keyframes, curves, fonts and layer geometry beat any measurement. Record which values came from source files and still run the full comparison, because exporters and players differ.
