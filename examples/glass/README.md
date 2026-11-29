# Glass — independent reconstruction benchmark

Technical evaluation of a real software advertisement supplied as a reference. The original is credited to Ramp as identified for the test; this is not a Ramp project or an endorsed release. The full original, reconstructed video, soundtrack and extracted third-party assets are not redistributed with the MIT-licensed skill.

## Visual evidence

![Original vs reconstruction, synchronized excerpts](glass-comparison.gif)

[Silent MP4, 960 × 318, 30 fps](glass-comparison.mp4) · [Original launch post](https://x.com/rampglass/status/2124885462921904233)

The comparison shows source frame intervals 58–87 (1.933–2.900 s), 237–266 (7.900–8.867 s), and 615–644 (20.500–21.467 s), with the original on the left and reconstruction on the right. The GIF samples every third frame at 10 fps; the MP4 retains all 90 selected frame pairs at 30 fps. Each excerpt is exactly one second; cuts between excerpts are not original transitions. Both displays are resized for presentation only, not for the reported numeric metrics. No original audio is included. These limited excerpts illustrate the measured discrepancies and remain third-party material outside the software license.

## Protocol

- Native dimensions: 910 × 512.
- Duration: 33.633 seconds; 30 fps; 1,009 frames.
- Compare all reconstructed frames against the source at their original timestamps without temporal shifts, resizing or omitted images.
- Compare again after MP4 encoding/decoding.
- Difference threshold: greater than 3 levels out of 255; MAE is mean absolute RGB-channel error normalized to [0,1], not a percentage of fidelity.

## Observed results

| Metric | Before compression | Decoded MP4 |
|---|---:|---:|
| Frames compared | 1,009 | 1,009 |
| Mean RGB MAE | 0.038987 | 0.040269 |
| Worst-frame RGB MAE | 0.182358 | 0.183218 |
| Mean fraction of pixels above threshold | 29.95% | 32.64% |
| Exactly equal frames | 0 | 0 |
| Declared tolerance pass | No | No |

Worst pre-compression frame: 86 (2.867 s), during the opening exit. The department-wall sequence had the largest mean scene error.

## What remains different

- Translucent glass: approximate shape contours, refraction, material and lighting.
- Opening wordmark: substituted typography, blur and scale differences.
- Department wall: spacing and camera zoom differences.
- Chat and integrations: icon, border, typography and animation phase discrepancies.
- Some illustrations, photos and icons were isolated raster assets; their internal content was not editable.

The reconstruction was authored in HTML/SVG/JavaScript. Because Chromium was unavailable in the test environment, its MP4 was rendered through Sharp/librsvg; the HTML browser preview was not independently verified. Original and delivered decoded audio matched in the private test; audio is not included here.

These figures are recorded results of the previous reconstruction run, not a claim of a new execution or independent replication by this repository. The demo is evidence of a measured reconstruction workflow, not pixel equality.

These figures were produced before the toolchain gained explicit colour conversion (tagged BT.709 decoding/encoding), the codec noise floor, motion blur and the measurement tools; the benchmark has not been re-run with them.
