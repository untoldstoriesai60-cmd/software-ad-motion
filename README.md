# Software Ad Motion

**Turn a software ad — or any motion design — into editable motion code, then verify it against the reference frame by frame.**

An open-source agent skill for reconstructing product launch videos, SaaS commercials, UI motion and kinetic typography as editable HTML/SVG. The agent measures colours, positions, timing and easing from the frames instead of guessing, renders deterministically and compares every frame with the original. Built on the ideas of Motion2Code and Reanimate, with a workflow specifically for video.

[Português](README.pt-BR.md) · [Skill](SKILL.md) · [Benchmark](examples/glass/README.md) · [MIT License](LICENSE)

## Side-by-side demo

![Glass by Ramp original on the left; Software Ad Motion reconstruction on the right](examples/glass/glass-comparison.gif)

*Three one-second excerpts, sampled at identical source timestamps. Left: original by Ramp. Right: independent editable reconstruction. The GIF is a preview at 10 fps; the [silent comparison MP4](examples/glass/glass-comparison.mp4) retains all 90 frames of these excerpts at 30 fps.*

[Watch the original launch on X](https://x.com/rampglass/status/2124885462921904233) · [Benchmark and residual differences](examples/glass/README.md)

This technical comparison uses selected excerpts to illustrate motion, typography and remaining errors. It is not an endorsed or pixel-perfect reproduction. Third-party media is not covered by the MIT license.

## What it does

- Decodes every source frame at its presentation timestamp with an explicit, recorded colour conversion (BT.709/BT.601, tagged or assumed), preserving geometry and duration.
- Gives the agent measuring instruments instead of eyeballing: native-resolution zoom with pixel rulers, exact colour sampling, subpixel element tracking, easing and spring fitting.
- Reconstructs editable HTML/DOM/SVG scenes with a deterministic seek contract.
- Renders at the source timestamps — whole clip or one scene, in parallel, with optional motion blur and supersampling — audits which font actually rendered each text node, and exports a tagged BT.709 MP4 for constant-frame-rate references.
- Compares every frame and named regions against a codec noise floor; the HTML report has an error timeline, per-scene error maps and worst-frame differences.
- Diagnoses *why* a scene is off: how many frames early or late, how many pixels shifted, and whether moving objects lack the source's motion blur.
- Iterates on the largest measured discrepancies rather than promising a pixel-perfect result.

## Install

Clone the repository:

```bash
git clone https://github.com/untoldstoriesai60-cmd/software-ad-motion.git
cd software-ad-motion
python -m pip install -r scripts/requirements.txt
python -m playwright install chromium
```

Install FFmpeg and ffprobe and ensure both are on PATH, then check the toolchain (about one minute):

```bash
python scripts/selftest.py
```

Make the folder available to your agent as a skill. For Claude Code, clone or copy it to `~/.claude/skills/software-ad-motion` (all projects) or `.claude/skills/software-ad-motion` (one project). Other agents: follow their skill installation instructions; `agents/openai.yaml` holds the OpenAI/Codex metadata. The entrypoint is [SKILL.md](SKILL.md).

Example prompt:

> Use Software Ad Motion to reconstruct this reference MP4 as editable animation. Preserve its composition, text, motion and timing. Compare every frame and report remaining differences.

## Workflow

```text
Reference video
      |
      v
Native frames + timestamps (explicit colour decoding)
      |
      v
Measure: zoom, exact colours, element tracking, easing/spring fits
      |
      v
Motion specification (per scene, per property)
      |
      v
Editable scenes -> deterministic render (scene or full clip)
      |                       |
      +------- compare <------+   every frame, regions, codec noise floor
                  |
            diagnose: frames early/late, pixels shifted, font fallback
                  |
            correct + repeat, scene by scene
```

The agent builds the scene source. The scripts support the workflow; they are not a fully automatic video-to-code model.

```bash
python scripts/analyze_video.py reference.mp4 --out work/study
python scripts/inspect_frame.py work/study/reference.json --frame 120 --box 40,30,260,60 --out work/look/logo.png
python scripts/sample_color.py work/study/reference.json --frame 120 --box 600,300,40,20
python scripts/track_element.py work/study/reference.json --template-frame 140 --box 610,380,300,90 \
  --frames 100:160 --out work/track/card.json --series-dir work/series/card
python scripts/fit_easing.py work/series/card/cy.json --out work/easing/card-y.json
python scripts/render_video.py project/index.html --reference work/study/reference.json --out work/render --workers 4
python scripts/compare_frames.py work/study/reference.json work/render/frames.json \
  --spec motion-spec.json --regions regions.json --noise-floor --out work/compare
python scripts/diagnose_offsets.py work/study/reference.json work/render/frames.json --spec motion-spec.json --out work/offsets.json
python scripts/render_video.py project/index.html --reference work/study/reference.json --out work/final --mp4 output/ad.mp4
```

| Script | Purpose |
|---|---|
| `analyze_video.py` | Every frame at its timestamp, explicit colour decoding, contact sheets, cut candidates |
| `inspect_frame.py` | Zoom with pixel rulers; reference / render / difference side by side |
| `sample_color.py` | Exact colours; luma or opacity series for fades |
| `track_element.py` | Subpixel position/scale per frame; series for easing; render-vs-reference px error |
| `fit_easing.py` | Cubic-Bezier (incl. After Effects Easy Ease) and damped-spring fits |
| `render_video.py` | Deterministic render: partial ranges, workers, motion blur, supersampling, font audit, tagged MP4 |
| `compare_frames.py` | Strict comparison, codec noise floor, SSIM, scene error maps, timeline, worst frames, missing/excess motion-blur warnings |
| `diagnose_offsets.py` | Frames early/late, pixel shift and moving-edge sharpness per scene and region |
| `selftest.py` | End-to-end check of all tools on the starter with known answers |

Start with [the editable starter](assets/starter/index.html); open it with `?ref=path/to/reference.json` to overlay the reference in difference mode while tuning. See [runtime and verification contracts](references/runtime-and-verification.md), [the reconstruction workflow](references/software-ad-workflow.md) and [After Effects → web](references/after-effects-to-web.md).

## Real-ad benchmark: Glass

An independent technical reconstruction test on a 33.633 s reference. All **1,009 frames** were compared at 910 × 512, 30 fps. Final decoded MP4 mean RGB absolute error: **0.040269** (normalized to 0–1); not a fidelity percentage. The comparison did not pass the declared fidelity thresholds. Glass materials and typography remain visibly approximate.

These figures were recorded before the current colour pipeline, noise floor, motion blur and measurement tools existed; the benchmark has not been re-run with them.

[Full benchmark notes and methodology](examples/glass/README.md).

## Limitations

No automatic recovery of hidden fonts, 3D models or original timelines; no OCR or font identification (the agent reads zoomed frames and the renderer audits which font was actually used). Raster crops, missing assets and approximations must be disclosed. A render can be deterministic without visually matching the reference. Motion blur is approximated by temporal supersampling. Text rasterization differs between operating systems; the tools are exercised on Linux. VFR sources retain timestamped frames; the bundled MP4 encoder supports CFR only.

## Credits and licensing

Adapted from [Motion2Code](https://github.com/lovisdotio/motion2code) by Lovis Odin and [Reanimate](https://github.com/NiazMorshed2007/reanimate) by Niaz Morshed. See [upstream revisions and retained contributions](references/upstream.md) and [original MIT notices](references/licenses/).

The software is MIT-licensed. Third-party video, artwork, brands, and audio are not licensed by this repository. Use references you are authorized to process and distribute. This project is independent and is not endorsed by upstream authors or the companies featured in benchmark references.
