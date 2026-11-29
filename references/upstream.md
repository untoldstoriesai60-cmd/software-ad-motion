# Upstream origins and integration decisions

This skill adapts workflows and portions of the following MIT-licensed projects. Keep their complete notices in `references/licenses/` when redistributing adapted material.

| Project | Source revision inspected | Preserved contribution |
|---|---|---|
| [Motion2Code](https://github.com/lovisdotio/motion2code) by Lovis Odin | `0f003288997604487df04c1b7a0586900d3e36bb` | Source study, measured scene reconstruction, one deterministic seek clock, localhost/Playwright rendering pattern, editable visual groups and visual comparisons. |
| [Reanimate](https://github.com/NiazMorshed2007/reanimate) by Niaz Morshed | `3f7a55a2986a84ca2173e86ee9127eefe31d046d` | Per-element/per-property motion specifications, measured easing candidates, repeated capture/compare/correct workflow and explicit residual reports. |

Motion2Code source: `skills/motion2code/`. Reanimate source: `skills/reanimate/` in the inspected upstream revision. The merged skill is a video-oriented adaptation, not an unchanged distribution of either upstream suite and not endorsed by their authors.

## Intentional changes

- Preserve the exact video ending and duration; remove forced seamless looping and duration rounding.
- Keep observed text as evidence; remove automatic correction from an original generation prompt and replacement of UI text by decorative bars.
- Permit declared raster logos, screenshots, product footage and textures, while forbidding full-reference playback as fake reconstruction.
- Make full visual fidelity the default, with intentional brand/product adaptation only when requested.
- Preserve actual presentation timestamps and rational nominal FPS; avoid the source scripts' fixed/default sampling FPS for final checks.
- Compare at original geometry without auto-resizing or auto-shifting time.
- Treat incomplete frame coverage as failure; report worst-frame and regional errors, not only whole-frame averages.
- Use portable Python, FFmpeg and Playwright without requiring the upstream Bun/site-capture machinery.
- Keep rendering independent of a live website. Do not imply an MP4 contains inspectable CSS, a DOM, source shaders or source easing definitions.
- Use explicit asset readiness and an offline-capable starter; avoid silent font fallback and mandatory CDN loads.
- Support original-timestamp PNG reconstruction/verification for VFR, with an explicit limitation on the bundled MP4 export path.
- Add explicit, recorded YUV<->RGB colour conversion (tagged BT.709 output) instead of FFmpeg's implicit BT.601 defaults.
- Add measurement tools the upstream suites leave to visual estimation: native-resolution zoom with rulers, exact colour sampling, template tracking, timing/position offset diagnosis, spring fitting and After Effects easing presets.
- Add a codec noise-floor estimate, partial iteration renders/comparisons, per-scene error maps, a font-fallback audit, motion blur by temporal supersampling and parallel rendering.

The analysis and verification helpers are adapted/reimplemented for this contract. Metric limits and rendering limitations are documented in `runtime-and-verification.md`. Do not inherit upstream performance claims without reproducing them on the user's clip.
