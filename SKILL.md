---
name: software-ad-motion
description: Reconstruct software advertisements and product demos from reference videos into editable motion code and MP4; preserve composition, visible copy, exact timing, and motion, and compare all reference frames with the reconstruction. Use for software ad recreation, frame-by-frame matching, editable motion, and brand adaptation only when requested.
---
# Software Ad Motion

Rebuild the supplied software advertisement as editable scenes. Combine Motion2Code's visual reconstruction and deterministic timeline with Reanimate's measured property specification, easing fitting and correction loop. Treat the actual reference frames and timestamps as the primary evidence.

Use the bundled tools, not promises of visual perfection. A skill coordinates the agent and render tools; it does not recover hidden source layers, fonts, 3D models or audio stems automatically.

## Defaults

- **Input:** a local MP4/MOV/WebM/GIF or an accessible reference the user supplies. Resolve a named file through the user's file tools. If a link cannot be obtained, request the actual video while preparing the project.
- **Mode:** faithful reconstruction. Preserve visible copy, layout, branding, scene order, duration, opening, pauses and CTA unless the user asks to change them.
- **Output:** editable motion source, rendered MP4 when supported, timestamped frame evidence and a comparison report. Do not build or deploy a website unless requested. An HTML animation is a renderable video scene, not a landing-page deliverable.
- **Engine:** HTML/DOM + SVG with one deterministic `window.anim.seek(t)`. Use a paused GSAP timeline when available in the project; use pure frame-time functions when it is not. Preserve an established Remotion/Canvas/Three.js stack and provide a deterministic adapter if necessary. The bundled renderer directly supports the HTML contract only.
- **Loop:** off. Reproduce an existing loop only if present or requested. Never invent an outro-to-intro transition or round away the last fraction of a second.
- **Assets:** allow declared logos, fonts, screenshots, product recordings and textures. Keep their provenance and editability explicit. Never embed the full reference video, a full-frame PNG sequence, or a dense frame trace as a substitute for reconstructing motion.
- **Audio:** preserve supplied/reference audio when the user requests matching audio; use an explicit audio input. Record what was copied, synthesized or replaced. Visual comparison does not verify music, voiceover, mix or sync.
- **Iterations:** fix and recheck the largest evidenced divergence, up to five substantive rounds by default. Stop earlier when valid checks and visual review pass. At the limit, deliver the best result and list remaining differences; never lower tolerances silently.

Do not ask for confirmation of routine implementation choices. Ask only for missing information that materially changes the task, such as the missing reference video or an ambiguous requested product replacement. Continue all independent work first.

## 1. Establish the reference and destination

Read the destination project's instructions, assets and installed animation libraries. Record in `motion-spec.json`:

1. Source file, requested time range, dimensions, frame timestamps and duration.
2. Mode: `faithful` or `adapted`, plus the exact intentional changes.
3. Required deliverables and the existing stack.
4. Asset inventory: supplied / extracted static crop / reconstructed / approximate / unavailable.
5. Missing fonts, unreadable text or unavailable source assets, with their effect on fidelity.

For a selected time range, retain the mapping to the original video's time. Decode before trimming or use frame-accurate filtering; do not rely on keyframe-only stream-copy trimming. Keep the original unchanged. If no reference is supplied, prepare the project and request a clip; do not claim a reconstruction has been performed.

Read `references/software-ad-workflow.md` for software-specific shot decomposition and the motion-spec structure. Read `references/runtime-and-verification.md` for command contracts and fidelity checks.

## 2. Inspect the video

Set `SKILL_DIR` to the absolute directory containing this file, wherever the skill is installed. Use Python 3.10+, FFmpeg/ffprobe, numpy, Pillow and Playwright. See `scripts/requirements.txt`. Prefer already installed dependencies and a system Chromium; avoid downloading a second browser unnecessarily.

```bash
python "$SKILL_DIR/scripts/analyze_video.py" reference.mp4 --out work/study
```

This creates `reference.json`, every source PNG at its original presentation timestamp, paginated contact sheets, candidate cuts and estimated colors. It does not perform OCR, identify fonts, infer layers or track objects automatically.

- Open every contact-sheet page. Inspect the native PNGs for text, icons, spacing and color samples.
- Treat cut and palette results as hints. Review rapid transitions and pauses; flashes can resemble cuts.
- Measure each motion at its first changed frame, intermediate positions, overshoot and settled frame. Inspect all transition frames and all frames highlighted by comparison.
- Preserve the source frame rate as a rational value and preserve actual timestamps for variable-frame-rate video. Do not treat index divided by nominal FPS as the source timeline when it is not.
- Do not silently crop, resize, tone-map, omit a cursor, discard source frames or normalize audio offsets. Record intentional normalization as a separate working reference.

The analyzer refuses HDR and non-square-pixel sources until a declared normalization is provided. It does not silently overwrite an existing study directory.

## 3. Write the measured motion specification

Complete `motion-spec.json` before substantial animation work. Use one entry per scene and one entry per animated property:

- Scene start/end, transition overlap, camera transform and background.
- Element ID, layer, type, text/asset, bounding box, transform origin and clipping.
- Property, from/to values, start time, duration, easing, stagger and evidence frame indices.
- Whether a value is measured, estimated, supplied or an intentional change.
- Expected visible events: pointer click, tab change, panel arrival, number update, logo reveal, CTA entry.
- Regions to verify separately: product UI, small text, logo, cursor and CTA.
- Audio cues and their measured time, when audio is in scope.

Mark unresolved observations instead of inventing legible text or fonts. Never replace small UI labels with decorative bars unless the source itself does so or the user requests simplification.

For a measured one-dimensional trajectory, estimate an easing:

```bash
python "$SKILL_DIR/scripts/fit_easing.py" measurements.json --out work/easing.json
```

Supply at least four ordered `[time_ms, value]` samples. Fit one property/event at a time. Keep the actual curve parameters, fit error and evidence. A close fit does not prove the original easing implementation or spring parameters. Do not replace a fitted curve with a similarly named library preset without checking the trajectory.

## 4. Rebuild editable scenes

Start from `assets/starter/index.html` or adapt the destination project. The starter is a small working example, not a design to impose on every ad.

- Give UI panels, typography, logos, pointers, effects and cameras separate named groups/components.
- Keep source content, assets, palette, dimensions and animation parameters easy to change.
- Place each scene and property at an absolute timestamp. Preserve overlaps and holds.
- Reset state and derive each visual property from `t`; seeking backward or in arbitrary order must produce the same frame.
- Use one clock. Pause GSAP and call its seek from the contract; explicitly seek any permitted video layer and await decoded readiness. Avoid wall-clock timers, uncontrolled CSS animation, real-time physics and unseeded randomness.
- Load the exact available font and required assets before declaring readiness. Treat failed assets as errors. Disclose a font substitution rather than accepting fallback silently.
- Rebuild UI content as editable elements when feasible. Mark any product footage or static crops as raster content; do not claim those internals are editable.
- For original 3D or simulation-heavy effects, use source assets when available or document approximation. Do not assert the source shader/model has been recovered from pixels.

Expose:

```js
window.anim = {
  width, height, duration,
  seek(t) { /* every visible state is a pure function of seconds */ },
  pause() { /* stop preview playback */ }
};
// Set only after fonts, images, media and first-frame state are ready:
document.documentElement.dataset.ready = "1";
```

Allow `seek` to return a promise for deterministic media decoding. With `?external=1`, disable preview playback completely. Keep playback controls outside the captured stage.

## 5. Render and compare

```bash
python "$SKILL_DIR/scripts/render_video.py" project/index.html \
  --reference work/study/reference.json --out work/render-01 --mp4 output/ad.mp4

python "$SKILL_DIR/scripts/compare_frames.py" \
  work/study/reference.json work/render-01/frames.json \
  --regions project/regions.json --out work/compare-01
```

For audio, pass `--audio path/to/audio-or-reference-video` to the renderer. Confirm source audio alignment and inspect the encoded output; the visual report does not score sound.

The renderer checks the animation contract and seek determinism, then captures every reference timestamp. It rejects dimension or duration mismatches. The bundled MP4 encoder handles constant-frame-rate timelines; for a variable-frame-rate source, retain timestamped frames and report the export limitation instead of silently resampling. Use a separately verified exporter if exact VFR delivery is required.

The comparator checks **native-resolution pairs at the same timestamps**, with no automatic shift, resizing or missing-frame exclusion. Its numeric gate uses explicitly stated tolerances and coverage checks. It outputs `report.json`, `report.html` and images of the worst differences. Read the report and view the images, including small important regions.

Distinguish all of these:

1. **Coverage valid:** every expected frame and timestamp is present with matching geometry.
2. **Byte/pixel equality of decoded RGB:** exact equality of the compared frame data only, in the stated environment.
3. **Within declared tolerances:** aggregate and regional error below chosen limits.
4. **Human visual review:** typography, layout, motion character, transitions and product claims checked against the spec.
5. **Encoded delivery:** final MP4 duration/frame count and audio checked separately from pre-encode PNGs.

Never call an error metric a percentage of fidelity. An MAE of 0.02 is not "98% identical pixels." Motion-difference statistics are diagnostics, not proof that every easing or event matches.

## 6. Correct the worst causes

For each round, retain the prior source/version and evidence. Fix one or a small group of related causes:

1. Missing/wrong assets, fonts, scene boundaries or layer ordering.
2. Geometry, clipping, camera framing and alignment.
3. Event timing, stagger, trajectory and easing.
4. Colors, shadows, blur, grain and other effects.

Re-render affected portions while iterating if useful, but perform the final comparison across the complete selected clip. Use full-frame diagnostics and named regions; a large matching background must not hide an incorrect icon, CTA or small text.

For **adapted** mode, record changed words, branding, assets and aspect ratio. Evaluate preserved motion and layout separately. Report expected visual differences as intentional; do not report a whole-frame pixel-fidelity pass against a different brand.

## 7. Deliver

Save the editable project, final video and evidence in the destination requested by the user, using the environment's persistent artifact workflow when appropriate. Keep repository-backed projects in their existing repository.

Report, in the user's language:

- What was reconstructed and any intentional adaptation.
- Source/output duration, dimensions, frame rate and compared frame coverage.
- What actually ran: deterministic render, complete comparison, region checks, visual review, encoded-output checks and audio checks.
- Residual differences and unavailable assets with clear reasons.
- How to edit the key content and animation parameters.

Do not claim "pixel perfect" from a screenshot, an averaged metric, a contact sheet or a green runtime check. Do not imply a test on a synthetic fixture proves fidelity on a real customer ad.

## Supporting files

- `references/software-ad-workflow.md`: scene/property spec, assets, camera, typography, UI and adaptation.
- `references/runtime-and-verification.md`: dependencies, manifest, region format, strict comparison, exports and limits.
- `references/upstream.md`: exact upstream revisions, retained ideas and intentional changes.
- `references/licenses/`: original MIT notices for adapted upstream material.
- `assets/starter/index.html`: deterministic, editable software-ad example with no CDN dependency.
- `scripts/`: analysis, rendering, strict comparison and easing fitting.
