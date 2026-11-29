# Software Ad Motion

**Turn a software ad into editable motion code, then verify it against the reference frame by frame.**

An open-source agent skill for reconstructing product launch videos, SaaS commercials and UI motion. Built on the ideas of Motion2Code and Reanimate, with a workflow specifically for video.

[Português](README.pt-BR.md) · [Skill](SKILL.md) · [Benchmark](examples/glass/README.md) · [MIT License](LICENSE)

## Side-by-side demo

![Glass by Ramp original on the left; Software Ad Motion reconstruction on the right](examples/glass/glass-comparison.gif)

*Three one-second excerpts, sampled at identical source timestamps. Left: original by Ramp. Right: independent editable reconstruction. The GIF is a preview at 10 fps; the [silent comparison MP4](examples/glass/glass-comparison.mp4) retains all 90 frames of these excerpts at 30 fps.*

[Watch the original launch on X](https://x.com/rampglass/status/2124885462921904233) · [Benchmark and residual differences](examples/glass/README.md)

This technical comparison uses selected excerpts to illustrate motion, typography and remaining errors. It is not an endorsed or pixel-perfect reproduction. Third-party media is not covered by the MIT license.

## What it does

- Decodes every source frame at its presentation timestamp, preserving geometry and duration.
- Guides an agent through measured shot decomposition, text, UI layers, camera motion and easing.
- Reconstructs editable HTML/DOM/SVG scenes with a deterministic seek contract.
- Renders the reconstruction at the source timestamps, with MP4 export for constant-frame-rate references.
- Measures RGB errors for the whole frame and named regions; produces an HTML report and worst-frame difference images.
- Iterates on the largest measured discrepancies rather than promising a pixel-perfect result.

## Install

Clone the repository:

```bash
git clone https://github.com/untoldstoriesai60-cmd/software-ad-motion.git
cd software-ad-motion
python -m pip install -r scripts/requirements.txt
python -m playwright install chromium
```

Install FFmpeg and ffprobe and ensure both are on PATH. Make the cloned folder available to your agent as a skill (or copy it into your agent's skills directory, according to its installation instructions). The entrypoint is [SKILL.md](SKILL.md).

Example prompt:

> Use Software Ad Motion to reconstruct this reference MP4 as editable animation. Preserve its composition, text, motion and timing. Compare every frame and report remaining differences.

## Workflow

```text
Reference video
      |
      v
Native frames + timestamps
      |
      v
Measured motion specification
      |
      v
Editable scenes -> deterministic render
      |                  |
      +---- compare <----+
               |
         correct + repeat
```

The agent builds the scene source. The scripts support the workflow; they are not a fully automatic video-to-code model.

```bash
python scripts/analyze_video.py reference.mp4 --out work/study
python scripts/render_video.py project/index.html --reference work/study/reference.json --out work/render --mp4 output/ad.mp4
python scripts/compare_frames.py work/study/reference.json work/render/frames.json --out work/compare
```

Start with [the editable starter](assets/starter/index.html). See [runtime and verification contracts](references/runtime-and-verification.md) and [the reconstruction workflow](references/software-ad-workflow.md).

## Real-ad benchmark: Glass

An independent technical reconstruction test on a 33.633 s reference. All **1,009 frames** were compared at 910 × 512, 30 fps. Final decoded MP4 mean RGB absolute error: **0.040269** (normalized to 0–1); not a fidelity percentage. The comparison did not pass the declared fidelity thresholds. Glass materials and typography remain visibly approximate.

[Full benchmark notes and methodology](examples/glass/README.md).

## Limitations

No automatic recovery of hidden fonts, 3D models or original timelines. Raster crops, missing assets and approximations must be disclosed. A render can be deterministic without visually matching the reference. VFR sources retain timestamped frames; the bundled MP4 encoder supports CFR only.

## Credits and licensing

Adapted from [Motion2Code](https://github.com/lovisdotio/motion2code) by Lovis Odin and [Reanimate](https://github.com/NiazMorshed2007/reanimate) by Niaz Morshed. See [upstream revisions and retained contributions](references/upstream.md) and [original MIT notices](references/licenses/).

The software is MIT-licensed. Third-party video, artwork, brands, and audio are not licensed by this repository. Use references you are authorized to process and distribute. This project is independent and is not endorsed by upstream authors or the companies featured in benchmark references.
