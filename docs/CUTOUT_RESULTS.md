# Synthetic cutout comparison

Same 18 lossless 180×120 frames and ideal first-frame masks. Boundary F tolerance: 2 source pixels. Empty-frame effects are separated in cutout-visible-metrics.json. No real-footage accuracy claim.

| Case | Hard | Old static IoU | New automatic IoU | New F@2px | Error-change/pixel | ms/frame | Assisted IoU (extra manual key at 12) |
|---|---:|---:|---:|---:|---:|---:|---:|
| object | False | 0.382 | 0.993 | 1.000 | 0.0007 | 18.20 | 0.993 |
| object | True | 0.174 | 0.608 | 0.611 | 0.0089 | 7.85 | 0.940 |
| bodypart | False | 0.260 | 0.998 | 1.000 | 0.0003 | 19.11 | 0.998 |
| bodypart | True | 0.124 | 0.610 | 0.611 | 0.0154 | 9.71 | 0.943 |
| eye | False | 0.453 | 1.000 | 1.000 | 0.0000 | 11.24 | 1.000 |
| eye | True | 0.390 | 0.611 | 0.611 | 0.0043 | 8.19 | 0.944 |
| animal | False | 0.366 | 0.997 | 1.000 | 0.0004 | 16.37 | 0.997 |
| animal | True | 0.165 | 0.610 | 0.611 | 0.0185 | 8.86 | 0.942 |

Hard automatic cases lose at frame 8 and remain lost through 17. Ground truth returns at 11. There is no automatic reacquisition; the assisted correction at 12 resumes one frame after reappearance. That extra annotation prevents an equal-input improvement claim. Human correction clicks/time, real partial-blink boundaries and independent real-video quality remain unavailable.
