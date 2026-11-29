#!/usr/bin/env python3
"""End-to-end self-test of the toolchain on the bundled starter (about one minute).

python scripts/selftest.py                 # temporary directory, removed afterwards
python scripts/selftest.py --keep work/selftest --browser /path/to/chromium

Checks, with known answers:
  1. colour: a BT.709 clip (tagged and untagged) decodes to the source sRGB colour;
     decoded PNGs are labelled sRGB so browsers show them unchanged;
  2. pipeline: starter -> MP4 -> analyze -> render (2 workers) -> compare with codec
     noise floor passes; a partial render compares as partial; the font audit runs;
  3. diagnosis: a starter with a 3 px shift and a 2-frame delay is diagnosed as such;
  4. measurement: tracking the CTA title recovers its 13 px rise; colour sampling,
     zoom sheets and easing fits run;
  5. motion sharpness: a fast-moving shape rendered without motion blur is flagged
     as too sharp against a motion-blurred reference (and the reverse as too soft).
This verifies the tools on a synthetic fixture only; it says nothing about the
fidelity of any particular reconstruction.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
STARTER = ROOT / "assets" / "starter" / "index.html"
PY = sys.executable
FAILURES: list[str] = []


def run(*args, expect=(0,), cwd=None):
    completed = subprocess.run([PY, *map(str, args)], capture_output=True, text=True, cwd=cwd)
    if completed.returncode not in expect:
        raise RuntimeError(f"{Path(str(args[0])).name} exited {completed.returncode}:\n{completed.stdout[-1500:]}\n{completed.stderr[-2500:]}")
    return completed


def check(name, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + name + (f"  ({detail})" if detail else ""), flush=True)
    if not condition:
        FAILURES.append(name)


def json_tail(text):
    return json.loads(text[text.index("{"):])


def png_chunks(path):
    data = Path(path).read_bytes()
    position, names = 8, []
    while position < len(data):
        length = struct.unpack(">I", data[position:position + 4])[0]
        names.append(data[position + 4:position + 8].decode())
        position += 12 + length
    return names


def colour_test(work):
    from PIL import Image
    sys.path.insert(0, str(SCRIPTS))
    from motion_common import delivery_encode_args
    target = (37, 99, 235)
    Image.new("RGB", (1280, 720), target).save(work / "solid.png")
    tagged = work / "solid-709.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-loop", "1", "-framerate", "30", "-i", str(work / "solid.png"), "-t", "0.2",
                    *delivery_encode_args(0, "yuv444p"), str(tagged)], check=True)
    untagged = work / "solid-untagged.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(tagged), "-c", "copy", "-bsf:v",
                    "h264_metadata=matrix_coefficients=2:colour_primaries=2:transfer_characteristics=2", str(untagged)], check=True)
    for label, clip in (("tagged", tagged), ("untagged", untagged)):
        out = work / f"colour-{label}"
        run(SCRIPTS / "analyze_video.py", clip, "--out", out)
        sample = json_tail(run(SCRIPTS / "sample_color.py", out / "reference.json", "--frame", "0", "--box", "600,340,80,40").stdout)
        got = sample["median"]["rgb"]
        error = max(abs(a - b) for a, b in zip(got, target))
        check(f"colour: {label} BT.709 clip decodes to the source colour", error <= 2, f"{got} vs {list(target)}")
        chunks = png_chunks(out / "frames" / "000000.png")
        check(f"colour: {label} PNG labelled sRGB, no BT.709 transfer chunk", "sRGB" in chunks and "cICP" not in chunks, ",".join(chunks))


def pipeline_test(work, browser):
    env_browser = ["--browser", browser] if browser else []
    frames = [{"index": i, "time": i / 30, "duration": 1 / 30, "file": f"frames/{i:06d}.png"} for i in range(90)]
    (work / "synthetic.json").write_text(json.dumps({"schema_version": 1, "width": 640, "height": 360, "fps": "30/1",
                                                     "duration": 3.0, "frames": frames}))
    run(SCRIPTS / "render_video.py", STARTER, "--reference", work / "synthetic.json", "--out", work / "master",
        "--mp4", work / "reference.mp4", *env_browser)
    master = json.loads((work / "master" / "frames.json").read_text())
    fonts = master["render"].get("fonts") or {}
    check("render: font audit inspected text nodes", fonts.get("text_nodes_checked", 0) > 0,
          f"{fonts.get('text_nodes_checked')} nodes, fonts {[f['family'] for f in fonts.get('fonts_used', [])]}")
    check("render: MP4 tagged BT.709", "bt709" in master["render"]["mp4"]["color"])
    run(SCRIPTS / "analyze_video.py", work / "reference.mp4", "--out", work / "study")
    reference = work / "study" / "reference.json"
    run(SCRIPTS / "render_video.py", STARTER, "--reference", reference, "--out", work / "render", "--workers", "2", *env_browser)
    spec = work / "spec.json"
    spec.write_text(json.dumps({"scenes": [{"id": "hook", "start": 0, "end": 1}, {"id": "product", "start": 1, "end": 2},
                                           {"id": "cta", "start": 2, "end": 3}]}))
    regions = work / "regions.json"
    regions.write_text(json.dumps([{"name": "hook-title", "box": [150, 160, 340, 50], "start": 0.3, "end": 0.84},
                                   {"name": "cta-title", "box": [60, 150, 520, 50], "start": 2.0, "end": 3.0}]))
    result = json_tail(run(SCRIPTS / "compare_frames.py", reference, work / "render" / "frames.json", "--out", work / "compare",
                           "--spec", spec, "--regions", regions, "--noise-floor", expect=(0, 1)).stdout)
    check("compare: identical source vs its own MP4 is within tolerances (with codec floor)",
          result["verdict"] == "within_declared_tolerances", f"mean MAE {result['mean_mae']:.5f}, failed {result['failed_gates']}")
    check("compare: no motion-sharpness warning for the same source", not result["warnings"], "; ".join(result["warnings"])[:160])
    check("compare: scene error maps written", all((work / "compare" / "error-maps" / f"{s}.png").is_file() for s in ("hook", "product", "cta")))
    run(SCRIPTS / "render_video.py", STARTER, "--reference", reference, "--out", work / "render-partial", "--frames", "60:75",
        "--motion-blur-samples", "4", "--no-font-audit", *env_browser)
    partial = json_tail(run(SCRIPTS / "compare_frames.py", reference, work / "render-partial" / "frames.json",
                            "--out", work / "compare-partial", expect=(0, 1)).stdout)
    check("compare: partial render gives a partial verdict", partial["verdict"].startswith("partial_"), partial["verdict"])
    return reference, spec, regions, env_browser


def diagnosis_test(work, reference, spec, regions, env_browser):
    source = STARTER.read_text(encoding="utf-8")
    broken = source.replace('const ctaIn = easeOut(progress(t, 2, 2.35));',
                            'const ctaIn = easeOut(progress(t, 2 + 2/30, 2.35 + 2/30));')
    broken = broken.replace('transform: "translate(0 " + (16 * (1 - hookIn) - 10 * hookOut) + ")"',
                            'transform: "translate(3 " + (16 * (1 - hookIn) - 10 * hookOut) + ")"')
    if broken.count("2 + 2/30") != 1 or 'translate(3 "' not in broken:
        raise RuntimeError("starter changed; update the selftest's deliberate offsets")
    (work / "broken").mkdir()
    (work / "broken" / "index.html").write_text(broken, encoding="utf-8")
    run(SCRIPTS / "render_video.py", work / "broken" / "index.html", "--reference", reference, "--out", work / "render-broken",
        "--workers", "2", "--no-font-audit", *env_browser)
    run(SCRIPTS / "diagnose_offsets.py", reference, work / "render-broken" / "frames.json", "--spec", spec,
        "--regions", regions, "--out", work / "offsets.json")
    windows = {w["id"]: w for w in json.loads((work / "offsets.json").read_text())["windows"]}
    hook_dx = windows["hook"]["spatial"]["full_frame"]["dx"]
    check("diagnose: 3 px hook shift found", abs(hook_dx - 3) <= 0.5, f"dx={hook_dx}")
    check("diagnose: CTA found 2 frames late", windows["cta"]["candidate_early_by_frames"] == -2,
          f"early_by={windows['cta']['candidate_early_by_frames']}")
    check("diagnose: product scene timing ok", windows["product"]["candidate_early_by_frames"] == 0)


def measurement_test(work, reference):
    run(SCRIPTS / "track_element.py", reference, "--template-frame", "85", "--box", "60,150,520,50", "--frames", "60:90",
        "--out", work / "track.json", "--series-dir", work / "series", "--preview", work / "track.png")
    track = json.loads((work / "track.json").read_text())
    good = [f for f in track["frames"] if not f.get("lost") and f["score"] >= 0.9]
    rise = good[0]["cy"] - good[-1]["cy"] if good else 0
    # The title starts 13 px low at t=2.0 and eases up; frame 60 is t=2.0.
    check("track: CTA title rise measured", 10 <= rise <= 13.5 and len(good) >= 25, f"rise {rise:.2f}px over {len(good)} frames")
    fit = json_tail(run(SCRIPTS / "fit_easing.py", work / "series" / "cy.json", "--out", work / "fit.json").stdout)
    check("fit: easing estimated from tracked series", fit["status"] == "estimated" and fit["best_fit"][0]["rmse"] < 0.05,
          f"{fit['best_fit'][0]['name']} rmse {fit['best_fit'][0]['rmse']:.4f}")
    zoom = json_tail(run(SCRIPTS / "inspect_frame.py", reference, "--frame", "45", "--box", "120,80,200,60",
                         "--candidate", work / "render" / "frames.json", "--out", work / "zoom.png").stdout)
    check("inspect: zoom sheet written", Path(zoom["output"]).is_file() and zoom["scale"] >= 2, f"x{zoom['scale']}")
    background = json_tail(run(SCRIPTS / "sample_color.py", reference, "--frame", "0", "--point", "2,2").stdout)
    check("sample: starter background colour", max(abs(a - b) for a, b in zip(background["median"]["rgb"], (11, 17, 36))) <= 2,
          background["median"]["hex"])


SLIDER = """<!doctype html><html><head><meta charset="utf-8"><link rel="icon" href="data:,"><style>
html,body{margin:0;width:100%;height:100%;overflow:hidden;background:#f4f1ec}
#shape{position:absolute;left:0;top:50px;width:120px;height:80px;border-radius:28px;background:#5b7cfa}
</style></head><body><div id="shape"></div><script>
const W=320,H=180,D=1, el=document.getElementById("shape");
function seek(t){t=Math.min(D,Math.max(0,t)); el.style.transform="translateX("+(-120+440*t)+"px)";}
window.anim={width:W,height:H,duration:D,loop:false,seek,pause(){}};
seek(0); document.documentElement.dataset.ready="1";
</script></body></html>"""


def sharpness_test(work, env_browser):
    (work / "slider").mkdir()
    (work / "slider" / "index.html").write_text(SLIDER, encoding="utf-8")
    frames = [{"index": i, "time": i / 30, "duration": 1 / 30, "file": f"frames/{i:06d}.png"} for i in range(30)]
    (work / "slider.json").write_text(json.dumps({"schema_version": 1, "width": 320, "height": 180, "fps": "30/1",
                                                  "duration": 1.0, "frames": frames}))
    html = work / "slider" / "index.html"
    run(SCRIPTS / "render_video.py", html, "--reference", work / "slider.json", "--out", work / "slider-sharp", "--no-font-audit", *env_browser)
    run(SCRIPTS / "render_video.py", html, "--reference", work / "slider.json", "--out", work / "slider-blur", "--no-font-audit",
        "--motion-blur-samples", "12", "--shutter-angle", "180", *env_browser)
    sharp, blurred = work / "slider-sharp" / "frames.json", work / "slider-blur" / "frames.json"
    too_sharp = json_tail(run(SCRIPTS / "compare_frames.py", blurred, sharp, "--out", work / "cmp-sharp", "--no-ssim", expect=(0, 1)).stdout)
    check("sharpness: unblurred render vs motion-blurred reference flagged too sharp",
          any("sharper" in w for w in too_sharp["warnings"]), "; ".join(too_sharp["warnings"])[:160])
    too_soft = json_tail(run(SCRIPTS / "compare_frames.py", sharp, blurred, "--out", work / "cmp-soft", "--no-ssim", expect=(0, 1)).stdout)
    check("sharpness: over-blurred render flagged too soft", any("softer" in w for w in too_soft["warnings"]),
          "; ".join(too_soft["warnings"])[:160])
    same = json_tail(run(SCRIPTS / "compare_frames.py", sharp, sharp, "--out", work / "cmp-same", "--no-ssim", expect=(0, 1)).stdout)
    check("sharpness: identical renders give no warning", not same["warnings"])


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--keep", type=Path, help="keep all outputs in this new directory")
    parser.add_argument("--browser", help="Chromium executable (otherwise MOTION_BROWSER / system / Playwright)")
    args = parser.parse_args()
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            sys.exit(f"{tool} is required on PATH")
    if args.keep:
        if args.keep.exists() and any(args.keep.iterdir()):
            sys.exit(f"{args.keep} is not empty")
        args.keep.mkdir(parents=True, exist_ok=True)
        work = args.keep.resolve()
        cleanup = None
    else:
        cleanup = tempfile.TemporaryDirectory(prefix="software-ad-motion-selftest-")
        work = Path(cleanup.name)
    try:
        colour_test(work)
        reference, spec, regions, env_browser = pipeline_test(work, args.browser)
        diagnosis_test(work, reference, spec, regions, env_browser)
        measurement_test(work, reference)
        sharpness_test(work, env_browser)
    except (RuntimeError, subprocess.CalledProcessError, KeyError, ValueError) as error:
        print(f"ERROR {error}", file=sys.stderr)
        FAILURES.append("unexpected error")
    finally:
        if cleanup:
            cleanup.cleanup()
    print(f"\n{'ALL CHECKS PASSED' if not FAILURES else f'{len(FAILURES)} FAILED: ' + '; '.join(FAILURES)}")
    sys.exit(1 if FAILURES else 0)


if __name__ == "__main__":
    main()
