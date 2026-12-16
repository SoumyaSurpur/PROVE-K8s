# Experimental Evaluation & Reproducibility — PROVE-K8s

This document details the live Kubernetes fault-injection experiments, statistical simulations, and verification checks conducted for **PROVE-K8s**.

---

## 1. Experimental Testbed

- **Cluster**: Local Kubernetes (`kind` cluster `kind-prove` on Docker Desktop), namespace `prove` (`k8s/app.yaml`)
- **Workload (`web` Deployment)**:
  - Initial replicas: `2` (scalable up to `max_replicas = 5` by PROVE-K8s)
  - Container limits: `300m` CPU (`0.30` cores), `200Mi` memory (`200.0 MB`)
  - Readiness probe: `GET /healthz` every `2s`
  - Service SLO: `p95_ms < 250.0 ms`, `err_rate <= 5%`
- **Load Generator (`loadgen` Deployment)**: Continuous HTTP load (~8 RPS baseline across `web` replicas)
- **Controller & Model**:
  - External Python controller (`run.py run --mode prove --rag`) scraping every `2.0 s`
  - Warning thresholds: `180.0 MB` memory (`90%`), `0.285` CPU cores (`95%`), `250.0 ms` p95 latency
  - LLM Provider: Google Gemini (`gemini-3.1-flash-lite`) via OpenAI-compatible `/v1beta/openai/chat/completions`

---

## 2. Fault Scenarios & Live Kubernetes Results

All 9 retained incident records in `results/summary.csv` and `results/*/incidents.jsonl` are summarized below:

| Fault Scenario | Incident ID | Role | Predicted ETA (s) | Outcome | Executed Action | Duration (s) | SPRT Verdict (Samples / LLR) |
|---|---|---|---:|---|---|---:|---|
| **Memory Leak** | `1797194770157-65` | Fault trial | `27.7` | `recovered` | `restart_pod` (`web-5b5678d967-ps69b`) | `76.4` | `recovered` (`N=6`, `LLR=-993.80`) |
| **Memory Leak** | `1797231658236-2815` | Fault trial (failed retest) | `29.3` | `awaiting_human` | *(escalated — LLM JSON error)* | `65.7` | `replan` (`N=1`) |
| **Memory Leak** | `1797232208836-79` | Fault trial (retest 2) | `28.4` | `recovered` | `restart_pod` (`web-9544d5cb-k89p9`) | `50.0` | `recovered` (`N=6`, `LLR=-77.65`) |
| **CPU Hog** | `1797195024780-192` | Fault trial | `0.0` (reactive) | `awaiting_human` | *(escalated — HITL)* | `98.8` | `inconclusive` (`N=0`, health fail) |
| **Abrupt Bad Release** | `1797222313763-112` | Fault trial | `0.0` (reactive) | `recovered` | `rollback` (`rev 15 -> 14`) | `66.5` | `recovered` (`N=6`, `LLR=-425.28`) |
| **Abrupt Bad Release** | `1797224466932-59` | Fault trial (trial 2) | `0.0` (reactive) | `recovered` | `rollback` (`rev 17 -> 16`) | `56.2` | `recovered` (`N=6`, `LLR=-507.39`) |
| **Traffic Surge** | `1797222702009-306` | Fault trial | `14.2` | `recovered` | `scale_up` (`2 -> 3` replicas) | `83.5` | `recovered` (`N=8`, `LLR=-230.14`) |
| **Traffic Surge** | `1797222795762-345` | Follow-up alarm | `0.0` (reactive) | `awaiting_human` | *(escalated — HITL)* | `13.2` | `inconclusive` (`N=0`, warmup insufficient) |
| **Gradual Bad Release** | `1797226196065-96` | Fault trial | `40.3` | `recovered` | `rollback` (`rev 20 -> 19`) | `110.1` | `recovered` (`N=6`, `LLR=-243.25`) |

![Experiment Durations and Early Warning ETA](graphs/experiment_summary_durations.png)

### Key Findings & Honest Scope Notes

1. **Scenario Coverage**: Autonomous SPRT-verified recovery succeeded in **4 of 5 fault scenarios** (`memleak`, `badrelease`, `surge`, `badrelease_gradual`), while `cpuhog` was safely escalated to a human operator rather than taking an unverified action.
2. **Early-Warning Lead Time**: Advance warning (`ETA > 0`) was achieved in **3 of 5 scenarios**:
   - **Memory Leak**: `27.7 s` – `29.3 s` predicted ETA before reaching the `180 MB` threshold (`restart_pod` prevented OOMKill).
   - **Traffic Surge**: `14.2 s` predicted ETA before breaching `0.285` CPU cores.
   - **Gradual Bad Release**: `40.3 s` predicted ETA at `123.4 ms` latency; the LLM initially chose `none` (latency was still below the `250 ms` SLO), then dynamic replanning triggered `rollback` once persistent degradation breached the SLO (`259.3 ms`).
   - **Abrupt Bad Release & CPU Hog**: Detected reactively (`ETA = 0 s`). An abrupt release (`BAD_RELEASE=1`) causes an immediate step jump in latency/errors that linear trend forecasting cannot anticipate ahead of rollout.
3. **Failure Modes Observed & Retained**:
   - **Memory Leak Retest (`1797231658236-2815`)**: Gate blocked initial `restart_pod`/`scale_up` proposals before the memory trend matured; after replanning onto the competing memory alarm (`29.3 s` ETA), Gemini returned invalid JSON across 3 bounded attempts (`LLMResponseError`), triggering safe HITL escalation (`results/memleak/handoff_1797231658236-2815.md`).
   - **CPU Hog (`1797195024780-192`)**: Historical `Unhealthy` readiness probe events misled the LLM into proposing `rollback` (blocked by gate because no rollout revision change occurred) and then `none`. Health verification detected ongoing degradation and safely escalated (`results/cpuhog/handoff_1797195024780-192.md`).
   - **Surge Follow-Up (`1797222795762-345`)**: Newly spawned replica `web-d84c589-688jw` triggered a reactive CPU alarm before accumulating 15 warm-up samples (`insufficient healthy warmup for trigger signal`), escalating cleanly (`results/surge/handoff_1797222795762-345.md`).
4. **Statistical Caution**: These records represent single-run/small-trial scenario demonstrations, not repeated-trial benchmark averages across `prove`, `reactive`, and `off` modes (`run.py bench`).

---

## 3. Algorithmic Behavior & Telemetry Analysis

### 3.1 Online OLS + Split-Conformal Prediction
![OLS and Split-Conformal Prediction](graphs/ols_conformal_forecast.png)

Using `prove/predictor.py` (`window=10`, `horizon_ticks=15`, `alpha=0.05`, `min_residuals=25`), the predictor calibrates its conformal uncertainty quantile $q_\alpha$ from live healthy residuals and fires early alarms when the conformal upper bound crosses the warning threshold across 2 consecutive ticks.

### 3.2 SPRT Recovery Verification
![SPRT Decision Trajectory](graphs/sprt_decision_trajectory.png)

`RecoverySPRT` (`prove/verify.py`) bounds Type I ($\alpha = 0.05$) and Type II ($\beta = 0.10$) verification error while requiring both `min_samples = 6` and `stability_samples = 3` plus hard deployment health checks. Across 1,000 simulated trials per class (`scripts/simulate_sprt.py`, `seed=731`, healthy mean `0.25`, degraded mean `1.25`), observed false-accept and false-reject rates were both `0.000`.

### 3.3 LLM Latency & BM25 Retrieval Separation
![LLM Telemetry and BM25 Retrieval](graphs/llm_telemetry_and_rag.png)

- **LLM Telemetry** (from `results/*/incidents.jsonl`): Single-pass recovered incidents (`badrelease`, `memleak` retest 2) required `4–6` Gemini API calls (`8.0–15.4 s` cumulative LLM latency), whereas replanning incidents (`badrelease_gradual`, `surge`) required `10–12` calls (`21.1–46.1 s`).
- **BM25 Retrieval** (`scripts/evaluate_retrieval.py`): Ranked the expected troubleshooting runbook **Top-1 in 6/6 fault-description fixtures** (`memory_leak`, `cpu_saturation`, `bad_release`, `traffic_surge`, `oomkilled`, `readiness_crashloop`), with strong score margins over the runner-up document.

---

## 4. Reproducing Offline Checks & Visualizations

From the repository root:

```powershell
# 1. Run all unit & regression tests (excluding the 2-minute live OS-process restart suite)
python -m pytest tests -v --tb=short -k "not local_restart"

# 2. Run the live OS-process restart/rollback/reconciliation tests (~2 minutes)
python -m pytest tests/test_local_restart.py -v --tb=short

# 3. Evaluate BM25 runbook retrieval on the 6 labelled fault fixtures
python scripts/evaluate_retrieval.py

# 4. Run seeded SPRT error-rate simulation (1,000 trials/class)
python scripts/simulate_sprt.py

# 5. Regenerate all architecture diagrams and performance graphs (requires Pillow)
python scripts/generate_visuals.py
```

For live Kubernetes reproduction steps (`kind`, `kubectl`, `smoke`, `inject`, `bench`, `verify`), see the [README](../README.md).
