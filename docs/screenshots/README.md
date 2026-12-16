# Experimental Dashboard Screenshots

Live dashboard screenshots captured during `kind-prove` Kubernetes experiments using `gemini-3.1-flash-lite` (extracted from `S0_PROVE_K8s.pptx` via [extract_pptx_assets.py](../../scripts/extract_pptx_assets.py)):

1. **Healthy Baseline** — [01_healthy_baseline.png](01_healthy_baseline.png): Two ready `web` pods, predictor calibrated (`watching`), configured limits (`180 MB` memory, `0.285` CPU cores, `250 ms` p95 SLO).
2. **Memory Leak Recovery** — [02_memleak_recovery.png](02_memleak_recovery.png): `mem:web-9544d5cb-k89p9` predicted `ETA 28.4s` at `116.3 MB`, autonomous `restart_pod`, SPRT `recovered` (`6` samples, `LLR = -77.65`, `50.0s` total).
3. **Abrupt Bad Release Rollback** — [03_abrupt_badrelease_rollback.png](03_abrupt_badrelease_rollback.png): Sudden `p95` spike to `375.9 ms` on revision `15`, autonomous `rollback` (`15 -> 14`), SPRT `recovered` (`6` samples, `LLR = -425.28`, `66.5s` in trial 1; `56.2s` in trial 2).
4. **Traffic Surge Warning & Replan** — [04_traffic_surge_warning.png](04_traffic_surge_warning.png): Rising CPU across both replicas (`ETA 14.2s`), initial `none` decision interrupted by competing urgent alarm (`ETA 2.1s`).
5. **Traffic Surge Recovery** — [05_traffic_surge_recovery.png](05_traffic_surge_recovery.png): Autonomous `scale_up` (`2 -> 3` replicas), CPU drops below threshold across all 3 pods, SPRT `recovered` (`8` samples, `LLR = -230.14`, `83.5s`).
6. **Gradual Bad Release Early Warning** — [06_gradual_release_warning.png](06_gradual_release_warning.png): Progressive latency ramp on revision `20` triggers advance alarm at `123.4 ms` (`ETA 40.3s`), where the LLM initially selects `none`.
7. **Gradual Bad Release Rollback** — [07_gradual_release_rollback.png](07_gradual_release_rollback.png): Persistent latency alarm (`259.3 ms`) triggers dynamic replanning -> autonomous `rollback` (`20 -> 19`), SPRT `recovered` (`110.1s` total).
8. **CPU Hog Human Escalation** — [08_cpuhog_escalation.png](08_cpuhog_escalation.png): Reactive CPU saturation (`0.301` cores, `ETA 0s`), `rollback` blocked by safety gate (no revision change), `none` health check fails -> escalated to human review (`handoff_1797195024780-192.md`).
