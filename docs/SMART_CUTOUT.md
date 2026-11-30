# Local smart cutout and tracking

Run `python -m pip install -r requirements.txt`, then `python main.py` (Python 3.10+, Tk required). No video is uploaded and no model is downloaded. OpenCV/Pillow/NumPy/imageio are the local dependencies; no new model weights or third-party artwork are bundled.

1. **Load Video**, pause playback and scrub to any source frame.
2. Open **ROI → Smart cutout / Tracking…**. Drag a box around the object, body part or small detail. Use **+ click/brush** for foreground and **− click/brush** for background. **Zoom** and scroll allow source-pixel eye corrections. Include the visible white, iris and pupil when selecting an entire eye.
3. **Refine selection**, inspect Overlay or Alpha, and **Save correction keyframe**. An empty selection can explicitly mark a closed eye, fully occluded or absent target.
4. **Track clip** prepares masks in both temporal directions. Inspect difficult intervals. A lost target produces an empty mask and a visible reason. To resume, select it again on the correct frame, save a correction and track again. There is no global search or automatic identity reassignment.
5. Existing **Convert Video** with **Transparent PNG (original)** exports lossless RGBA source pixels and `tracking.json`. The sequence includes the selected start position, reverse, mirror, flip and rotation. This format deliberately uses original pixels; style effects, audio muxing and batch export do not apply. MP4/AVI export still uses the old opaque workflow. RGBA is not silently flattened into MP4.
6. Save the existing project to retain lossless manual mask keyframes. The video SHA-256 guards against using masks with a different source. Derived tracking masks are regenerated after loading or correction. Cache lives in a temporary directory; do not commit user videos or project files.

`Cancel tracking` invalidates an incomplete mask preparation. A stopped/failed transparent export retains an `INCOMPLETE` marker and is not reported as saved. Export directories are new-only. Foreground tracking uses a local affine optical-flow estimate with appearance checks, not a semantic video-segmentation model. Textureless details, motion blur, large deformation, fast scale changes and similar occluders can fail; gates cannot guarantee identity under every ambiguity. Empty output after a suspected blink may require manual correction even when the eye reopens.

## Reproduce the engineering checks

```sh
PYTHONPATH=.:tests python -m unittest discover -s tests -p test_cutout.py -v
PYTHONPATH=.:tests python tests/benchmark_cutout.py
PYTHONPATH=.:tests python tests/extended_metrics.py
# With a working desktop/display:
PYTHONPATH=.:tests python tests/ui_cutout_smoke.py
```

The six regression cases and the real Tk `main.py` / canvas / tracking / project / Convert Video smoke pass in the Cloud Linux test environment. Synthetic inputs are 180×120, 18 frames, 12 fps, lossless FFV1. The old baseline is pinned to `0b4b90909fd329a70cbb6d565ed53627ca9ebdc1` and was captured from its actual VideoMask method before GUI integration. The automatic comparison uses the same ideal first-frame mask. Assisted results add an oracle correction at frame 12 and must not be presented as an equal-input automatic improvement.

`cutout-*-synthetic.json`, `cutout-visible-metrics.json`, `cutout-qa-protocol.json` and `cutout-ui-smoke.json` retain complete per-frame evidence. Boundary F uses 2 source pixels, not a resolution-normalized DAVIS tolerance. Visible-only IoU and false masks on absent frames are separate. Flicker is prediction-error change relative to annotations. Synthetic eye component coverage and skin leakage are measured; partial eyelids and real fine-eye boundaries remain unverified. Human correction time/click efficiency is unavailable: UI events are automated, not measured human work.

## Real footage and remaining acceptance gap

Two public clips were downloaded locally for holdout inspection, separately from the synthetic fixtures:

- [Rozi the cheetah running at the Cincinnati Zoo](https://commons.wikimedia.org/wiki/File:Rozi_the_cheetah_running_at_the_Cincinnati_Zoo.webm), HAV0Xunderscore, [CC0](https://creativecommons.org/publicdomain/zero/1.0/). The source is slowed to 23% of real time; it does not validate real-speed motion.
- [Horses running in a pasture](https://commons.wikimedia.org/wiki/File:Horses_running_in_a_pasture.webm), Field of Dreams, [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/). Any extracted/resized QA frames are modifications and carry this credit.

No independently human-annotated real object/body-part/eye/animal masks were supplied. Real-footage pixel metrics, semantic identity-switch rate, true re-acquisition delay, human cleanup cost and general quality improvement therefore remain unavailable. The synthetic scores are engineering evidence only. Local CPU tests do not establish CUDA performance, Windows packaged-app compatibility or a production-quality replacement for a modern video segmentation model. This branch remains a reviewable implementation with that quality gate open.
