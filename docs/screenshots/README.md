# Experimental Dashboard Screenshots

Live dashboard screenshots captured during the `kind-prove` Kubernetes experiments (with Gemini `gemini-3.1-flash-lite`) are presented on Slides 12–19 of `S0_PROVE_K8s.pptx`:

| Slide | Scenario | Observed Summary |
|---:|---|---|
| 12 | Healthy Baseline | 2 ready pods, calibrated predictor (`180 MB`, `0.285 cores`, `250 ms` limits) |
| 13 | Memory Leak (Retest 2) | Predicted `ETA 28.4 s`, autonomous `restart_pod`, SPRT `recovered` (`50.0 s`) |
| 14 | Abrupt Bad Release (Trial 2) | Reactive `ETA 0 s`, autonomous `rollback` (`15 -> 14`), SPRT `recovered` (`56.2 s`) |
| 15 | Traffic Surge (Warning) | Predicted `ETA 14.2 s`, initial `none` -> dynamic replanning on competing alarm |
| 16 | Traffic Surge (Recovery) | Autonomous `scale_up` (`2 -> 3` replicas), SPRT `recovered` (`83.5 s`) |
| 17 | Gradual Bad Release (Warning) | Predicted `ETA 40.3 s` at `123.4 ms`, initial `none` decision |
| 18 | Gradual Bad Release (Rollback) | Replanned after persistent alarm -> `rollback` (`20 -> 19`), SPRT `recovered` (`110.1 s`) |
| 19 | CPU Hog (Human Escalation) | Reactive `ETA 0 s`, `rollback` blocked, `none` health check failed -> `handoff_1797195024780-192.md` |

To extract the embedded dashboard PNGs directly from `S0_PROVE_K8s.pptx` into this directory, run:

```powershell
python scripts/extract_pptx_assets.py ..\S0_PROVE_K8s.pptx
```
