# PROVE-K8s

**Agentic Predictive Failure Detection and Verified Proactive Recovery in Kubernetes**

**PROVE-K8s** is a closed-loop, predictive self-healing controller for Kubernetes workloads. Instead of waiting for pods to crash or blindly trusting LLM-generated commands, PROVE-K8s forecasts upcoming SLO/resource breaches using **online OLS + split-conformal prediction**, diagnoses faults with an **LLM agent grounded by BM25 runbook retrieval and bounded read-only tools**, enforces a **deterministic safety gate and server-side dry-run**, and statistically verifies recovery using **Wald's Sequential Probability Ratio Test (SPRT)** — automatically rolling back to a pre-action snapshot and replanning if remediation fails.

> **Core Design Principle:** *The LLM proposes; the deterministic safety gate and statistical verifier decide.*

---

## Table of Contents

- [Motivation & Research Context](#motivation--research-context)
- [System Architecture & Control Loop](#system-architecture--control-loop)
- [Mathematical Formulation](#mathematical-formulation)
- [Safety Gate & Action Catalogue](#safety-gate--action-catalogue)
- [Fault Scenarios Supported](#fault-scenarios-supported)
- [Live Kubernetes Experimental Results & Dashboard Screenshots](#live-kubernetes-experimental-results--dashboard-screenshots)
- [Performance & Algorithmic Analysis](#performance--algorithmic-analysis)
- [Repository Structure](#repository-structure)
- [Installation & Live Kubernetes Quickstart](#installation--live-kubernetes-quickstart)
- [CLI Command Reference](#cli-command-reference)
- [Testing & Verification](#testing--verification)
- [Known Limitations & Scope](#known-limitations--scope)
- [Academic Context & Authors](#academic-context--authors)

---

## Motivation & Research Context

Kubernetes workloads degrade from memory leaks, single-pod CPU saturation, faulty releases, and sudden traffic surges well before reactive restarts or manual operator triage respond. Prior empirical studies highlight two critical gaps in LLM-driven operations:

- **Diagnosis–Recovery Divergence (*R2Act* & *MicroRemed*)**: Even when LLM/RAG systems identify the faulty service accurately, selecting a structurally valid, effective remediation action without typed operational constraints and closed-loop verification fails frequently.
- **The Verification Gap**: Executing a `kubectl` command or receiving HTTP `200 OK` proves only that a mutation was *accepted*, not that the service actually recovered.

PROVE-K8s addresses both gaps in deterministic Python code:
- **Zero-trust boundaries**: Logs, Kubernetes events, BM25-retrieved runbook sections, past incidents, and LLM JSON responses are treated strictly as untrusted data (`<<< BEGIN UNTRUSTED ... >>>`).
- **Typed actions + quantitative gates**: Only `restart_pod`, `scale_up`, `rollback`, or `none` can ever be proposed, and every action must pass independent evidence checks and server-side dry-run.
- **Bounded-error verification**: Recovery is accepted only after a settling window, SPRT boundary crossing, and independent readiness/error-rate/trend checks.

---

## System Architecture & Control Loop

![PROVE-K8s System Architecture](docs/diagrams/system_architecture.png)

### End-to-End Pipeline

![PROVE-K8s Control Loop](docs/diagrams/pipeline_flow.png)

1. **Observe (`Controller.scrape`, every `2s`)**: Scrapes pod inventory, readiness, restart counts, and per-pod `/metrics` (`mem_mb`, `cpu_s`, `p95_ms`, `rps`, `err_rate`, `ts`). Rejects stale (`> 4s`), future-dated, or non-finite samples; resets series on pod restarts or CPU counter decreases; raises `monitoring_blind` after `3` consecutive missing ticks.
2. **Predict (`Predictor.update`)**: Calibrates live on healthy warm-up data (`~2` minutes, `25` residuals per signal kind). Projects OLS trend `15` ticks (`30s`) ahead and compares `forecast + conformal_margin` against configured limits (`180 MB`, `0.285` CPU cores, `250 ms` p95).
3. **Reason (`run_agent` + `RunbookRetriever`)**: Builds a compact per-pod evidence summary (with MB/min memory slopes, cross-pod outlier medians, freshness-tagged events, and rollout revision age), retrieves top-3 distinct runbook chunks via Okapi BM25 (`k1=1.5, b=0.75`) plus up to 3 similar past incidents, and runs up to `5` read-only tool turns (`pods`, `metrics`, `logs`, `events`, `deployment`, `history`).
4. **Safety Gate (`Controller.gate`)**: Independently validates pod existence, replica limits (`2–5`), `45s` cooldown, resource/rollout evidence, and `kubectl --dry-run=server`.
5. **Act & Snapshot (`Controller.act`, `KubectlCluster.snapshot`)**: Persists an `fsync`-ed pre-action snapshot (`incident_pending.json`) and executes the approved Kubernetes mutation.
6. **Verify (`RecoverySPRT`)**: Waits `settle_s = 20s`, then sequentially tests normalized trigger metrics ($x_t = \text{metric}_t / \theta$) against healthy baseline $(\mu_0, \sigma)$ and degraded alternative $\mu_1$ while enforcing deployment readiness, `err_rate <= 5%`, and absence of ongoing memory growth.
7. **Compensate, Replan & Escalate**: Unverified or `degraded` fixes restore the saved snapshot via `Controller.undo()`, mark the action as failed so it is never repeated, try remaining candidates or re-query the LLM with fresh evidence, and escalate to `results/handoff_<incident_id>.md` (HITL) once retry budgets are exhausted.

For full module contracts and edge-case semantics, see **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**.

---

## Mathematical Formulation

### 1. Online OLS + Split-Conformal Prediction (`prove/predictor.py`)

Over a sliding window of $w = 10$ ticks (`20s`), the predictor fits an ordinary least squares linear slope $b$ and extrapolates $H = 15$ ticks (`30s`) forward from the latest observed value $y_t$:

$$\hat{y}(t + H) = y_t + b \cdot H, \qquad \text{ETA (s)} = \max\left(0, \; \frac{\theta - y_t}{b / \Delta t}\right)$$

During live healthy warm-up ($y_t < 0.6\theta$), absolute forecast residuals $r_i = |y_i - \hat{y}_{i \mid i-H}|$ are collected until $n \ge 25$ per signal kind (`mem`, `cpu`, `lat`). The split-conformal margin at miscoverage level $\alpha = 0.05$ is:

$$q_\alpha = s_{\lceil (n+1)(1-\alpha) \rceil}, \qquad m = \max(q_\alpha, \; 0.03\,\theta), \qquad \text{upper} = \hat{y}(t + H) + m$$

An early-warning alarm fires when `upper >= theta` (with a sustained-growth filter for `cpu` and `lat`) across `alarm_hits = 2` consecutive ticks, or immediately upon an actual breach ($y_t \ge \theta$).

### 2. Sequential Probability Ratio Test — SPRT (`prove/verify.py`)

After remediation and a `20s` settling window, `RecoverySPRT` normalizes the triggering signal by its threshold ($x_i = \text{metric}_i / \theta$) and evaluates:
- $H_0$ (**Recovered**): $\mu_0, \sigma$ measured live from non-violating warm-up samples (`sprt_min_healthy_samples = 15`).
- $H_1$ (**Degraded**): $\mu_1 = \text{clamp}(\text{evidence}/\theta, \, 1.05, \, 2.0)$.

At each fresh sample $x_i$, the cumulative log-likelihood ratio updates as:

$$\ln \Lambda_n = \sum_{i=1}^{n} \frac{\mu_1 - \mu_0}{\sigma^2} \left(x_i - \frac{\mu_0 + \mu_1}{2}\right)$$

with Wald stopping boundaries ($\alpha = 0.05$, $\beta = 0.10$):

$$\ln A = \ln\left(\frac{1-\beta}{\alpha}\right) \approx +2.89 \quad (\text{accept } H_1: \text{degraded}), \qquad \ln B = \ln\left(\frac{\beta}{1-\alpha}\right) \approx -2.25 \quad (\text{accept } H_0: \text{candidate recovered})$$

Recovery is finalized **only** when $\ln \Lambda_n \le \ln B$, $n \ge 6$, $x_n < 1.0$ for `3` consecutive stable ticks, all replicas are ready with `err_rate <= 5%`, and no pod shows ongoing memory growth.

---

## Safety Gate & Action Catalogue

The LLM may **only** output actions from the following strict catalogue, each gated independently in `prove/controller.py`:

| Action | Payload | Deterministic Gate Checks | Undo / Compensation |
|---|---|---|---|
| `restart_pod` | `{"type": "restart_pod", "pod": "<name>"}` | Pod exists live; sustained/predictive memory growth, CPU pressure, or pod error ticks; `45s` cooldown; `kubectl delete pod --dry-run=server` | `restore()` verifies deployment state; flags pod-identity change for human review if triggered |
| `scale_up` | `{"type": "scale_up"}` | All replica metrics fresh; distributed CPU pressure ($\ge \max(2, \lceil R/2 \rceil)$ pods) or SLO breach + avg CPU $\ge 60\%$; `replicas + 1 <= 5`; `--dry-run=server` | `scale_to(snapshot.replicas)` + rollout convergence check |
| `rollback` | `{"type": "rollback"}` | Observed revision change within `300s`; $\ge 2/3$ degraded ticks **or** sustained post-rollout predictive latency growth; eligible `BAD_RELEASE=0` ReplicaSet; `--dry-run=server` | `kubectl rollout undo --to-revision=<snapshot.revision>` + verification |
| `none` | `{"type": "none"}` | Blocked from cluster mutation; routes to interruptible health/alarm verification (`replan` on persistent/competing alarm, or HITL on failed health) | No mutation applied |

---

## Fault Scenarios Supported

| Fault Key | Injection Mechanism (`app/app.py` / `k8s/app.yaml`) | Observed Symptom | Intended Remediation |
|---|---|---|---|
| `memleak` | `GET /inject?fault=memleak` on one pod (`+2.5 MB/s` RSS) | Linear memory climb on 1 outlier pod toward `200Mi` limit | `restart_pod` on leaking pod |
| `cpuhog` | `GET /inject?fault=cpuhog` on one pod (busy thread up to 95% duty) | Single hot pod hits `300m` CPU limit while sibling stays low | `restart_pod` if sustained isolated pressure |
| `badrelease` | `kubectl set env BAD_RELEASE=1` (`+350ms` delay, `25%` HTTP 500) | Immediate step jump in `p95` latency and `500` errors on all pods | `rollback` to previous healthy revision |
| `surge` | `GET /inject?fault=surge` on `loadgen` (ramps `8 -> 45 RPS`) | Distributed CPU rise and latency increase across all replicas | `scale_up` (`+1` replica, max `5`) |
| `badrelease_gradual` | `kubectl set env BAD_RELEASE=gradual` (`+3ms/s` delay, errors after `90s`) | Progressive `p95` latency ramp across replicas before SLO breach | Preventive or replanned `rollback` |

---

## Live Kubernetes Experimental Results & Dashboard Screenshots

Experiments were conducted on a local **`kind-prove`** cluster (`2` initial `web` replicas, `1` `loadgen` pod, `300m` CPU / `200Mi` RAM limits, `250ms` p95 SLO) using **Gemini `gemini-3.1-flash-lite`**.

### Summary of Recorded Trials (`results/summary.csv`)

| Fault Scenario | Incident ID | Predicted ETA | Outcome | Action Taken | Duration | SPRT Verdict |
|---|---|---:|---|---|---:|---|
| **Memory Leak** (Trial 1) | `1797194770157-65` | `27.7 s` | `recovered` | `restart_pod` | `76.4 s` | `recovered` (`N=6`, `LLR=-993.80`) |
| **Memory Leak** (Failed Retest) | `1797231658236-2815` | `29.3 s` | `awaiting_human` | *(escalated — LLM JSON error)* | `65.7 s` | `replan` (`N=1`) |
| **Memory Leak** (Retest 2) | `1797232208836-79` | `28.4 s` | `recovered` | `restart_pod` | `50.0 s` | `recovered` (`N=6`, `LLR=-77.65`) |
| **CPU Hog** | `1797195024780-192` | `0.0 s` | `awaiting_human` | *(escalated — HITL)* | `98.8 s` | `inconclusive` (`N=0`, health fail) |
| **Abrupt Bad Release** (Trial 1) | `1797222313763-112` | `0.0 s` | `recovered` | `rollback` (`15 -> 14`) | `66.5 s` | `recovered` (`N=6`, `LLR=-425.28`) |
| **Abrupt Bad Release** (Trial 2) | `1797224466932-59` | `0.0 s` | `recovered` | `rollback` (`17 -> 16`) | `56.2 s` | `recovered` (`N=6`, `LLR=-507.39`) |
| **Traffic Surge** (Trial 1) | `1797222702009-306` | `14.2 s` | `recovered` | `scale_up` (`2 -> 3`) | `83.5 s` | `recovered` (`N=8`, `LLR=-230.14`) |
| **Traffic Surge** (Follow-up) | `1797222795762-345` | `0.0 s` | `awaiting_human` | *(escalated — warmup short)* | `13.2 s` | `inconclusive` (`N=0`) |
| **Gradual Bad Release** | `1797226196065-96` | `40.3 s` | `recovered` | `rollback` (`20 -> 19`) | `110.1 s` | `recovered` (`N=6`, `LLR=-243.25`) |

- **Scenario Coverage**: **4 / 5** fault scenarios achieved SPRT-verified autonomous recovery (`80%` scenario coverage); `cpuhog` escalated safely to HITL.
- **Advance Warning**: **3 / 5** scenarios (`memleak`, `surge`, `badrelease_gradual`) triggered alarms prior to threshold breach (`14.2s` – `40.3s` predicted ETA).

---

### Live Dashboard Captures (`docs/screenshots/`)

#### 1. Healthy Baseline (Calibrated Predictor)
Two ready `web` pods serving steady traffic; predictor calibrated with thresholds `180 MB` memory, `0.285` CPU cores, and `250 ms` p95 latency.
![Healthy Baseline Dashboard](docs/screenshots/01_healthy_baseline.png)

#### 2. Fault 1 — Memory Leak (Proactive Restart & SPRT Verification)
`mem:web-9544d5cb-k89p9` rises linearly toward `200 MB`; predictor raises an early alarm at `116.3 MB` (`ETA 28.4s`), Gemini diagnoses the isolated outlier pod, the safety gate approves `restart_pod`, and SPRT verifies recovery in `6` samples (`50.0s` total incident duration).
![Memory Leak Recovery Dashboard](docs/screenshots/02_memleak_recovery.png)

#### 3. Fault 3 — Abrupt Bad Release (Reactive Detection & Autonomous Rollback)
Rolling out revision `15` (`BAD_RELEASE=1`) produces an immediate latency step (`375.9 ms` vs `250 ms` SLO) and `20%` error rate across replicas. Gemini identifies the systemic rollout regression, `rollback` reverts to revision `14`, and SPRT confirms recovery (`LLR = -425.28`).
![Abrupt Bad Release Rollback Dashboard](docs/screenshots/03_abrupt_badrelease_rollback.png)

#### 4. Fault 4 — Traffic Surge (Early Warning, Dynamic Replan & Scale-Up)
Rising RPS drives CPU across both replicas (`ETA 14.2s`). After an initial `none` proposal, a competing urgent CPU alarm (`ETA 2.1s`) triggers dynamic replanning; Gemini recommends `scale_up` (`2 -> 3` replicas) and SPRT verifies recovery across all 3 pods (`LLR = -230.14`, `83.5s`).
![Traffic Surge Warning Dashboard](docs/screenshots/04_traffic_surge_warning.png)
![Traffic Surge Recovery Dashboard](docs/screenshots/05_traffic_surge_recovery.png)

#### 5. Fault 5 — Gradual Bad Release (40.3s Early Warning & Replanned Rollback)
Revision `20` (`BAD_RELEASE=gradual`) causes latency to creep upward (`ETA 40.3s` at `123.4 ms`). The initial LLM decision (`none`) is caught by persistent-alarm verification (`259.3 ms`), triggering dynamic replanning to `rollback` (`20 -> 19`) and SPRT recovery (`110.1s` total).
![Gradual Bad Release Warning Dashboard](docs/screenshots/06_gradual_release_warning.png)
![Gradual Bad Release Rollback Dashboard](docs/screenshots/07_gradual_release_rollback.png)

#### 6. Fault 2 — CPU Hog (Safe Human Escalation / HITL)
Single-pod CPU saturation (`0.301` cores, `ETA 0s`) triggers an alarm while historical readiness-probe events mislead the LLM into proposing `rollback` (blocked by the deterministic safety gate because no revision change occurred) and then `none`. Deployment health verification catches the unresolved degradation and escalates cleanly to `results/handoff_1797195024780-192.md` with autonomous mutations paused.
![CPU Hog Human Escalation Dashboard](docs/screenshots/08_cpuhog_escalation.png)

---

## Performance & Algorithmic Analysis

| Experiment Durations & Early-Warning ETA | Online OLS + Split-Conformal Predictor |
|---|---|
| ![Experiment Summary](docs/graphs/experiment_summary_durations.png) | ![OLS Conformal Forecast](docs/graphs/ols_conformal_forecast.png) |

| SPRT Decision Trajectories | LLM Telemetry & BM25 Retrieval Separation |
|---|---|
| ![SPRT Trajectory](docs/graphs/sprt_decision_trajectory.png) | ![LLM and RAG](docs/graphs/llm_telemetry_and_rag.png) |

For the complete breakdown of all 9 retained incident records, failure-mode analysis, and offline reproduction commands, see **[docs/EXPERIMENTS.md](docs/EXPERIMENTS.md)**.

---

## Repository Structure

```text
PROVE-K8s/
├── run.py                      # Unified CLI: setup, smoke, run, inject, bench, verify, approve, dismiss, teardown
├── prove/                      # Core controller package (Python 3.10+ standard library only)
│   ├── config.py               # Thresholds, OLS/conformal, SPRT, safety, and retry budgets
│   ├── controller.py           # Scrape loop, evidence summary, safety gate, replanning, HITL, crash recovery
│   ├── predictor.py            # Online OLS + split-conformal early-warning predictor
│   ├── agent.py                # Bounded read-only tool loop & strict JSON schema validation
│   ├── llm.py                  # OpenAI-compatible HTTP client (Gemini, Grok, OpenAI, Custom)
│   ├── retrieval.py            # Okapi BM25 runbook retriever & untrusted-text sanitizer
│   ├── verify.py               # Wald SPRT + RecoverySPRT with dependent health checks
│   ├── cluster.py              # KubectlCluster (Kubernetes) & LocalCluster (OS-process test adapter)
│   ├── dashboard.py            # Live monitoring web UI (127.0.0.1:8501)
│   ├── acceptance.py           # End-to-end acceptance suite (`run.py verify`)
│   └── report.py               # Benchmark CSV/JSONL -> Markdown report with 95% bootstrap CIs
├── app/                        # Demo microservice & load generator with switchable fault injection
│   ├── app.py                  # HTTP service (/metrics, /healthz, /inject) + loadgen
│   └── Dockerfile              # Container image (`prove-web:1`)
├── k8s/
│   └── app.yaml                # Kubernetes Namespace, Deployment (web, loadgen), Service & limits
├── runbooks/                   # 6 curated Markdown troubleshooting runbooks indexed by BM25
├── scripts/                    # BM25 eval, SPRT simulation, chart generation & PPTX screenshot extractor
├── tests/                      # 29 test modules (168 unit, safety, retrieval & local-process tests)
├── results/                    # Retained live Kubernetes incident logs, handoffs & summary.csv
├── docs/                       # Architecture, experiments, diagrams, graphs, screenshots & dev logs
├── releases/                   # Release asset instructions for original archival ZIP
├── .env.example                # Environment variable template (API key & provider defaults)
└── requirements.txt            # Optional dev dependencies (pytest, Pillow; runtime uses stdlib only)
```

---

## Installation & Live Kubernetes Quickstart

### Prerequisites
- **Python 3.10+** (runtime uses only the Python standard library)
- **Docker Desktop**, **kind**, and **kubectl** (required for live Kubernetes experiments; not needed for unit tests or `--local` mode)
- An API key for an OpenAI-compatible LLM provider (live experiments used **Google Gemini** `gemini-3.1-flash-lite`)

### 1. Clone & Set Up Environment

```powershell
git clone https://github.com/SoumyaSurpur/PROVE-K8s.git PROVE-K8s
cd PROVE-K8s

python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

Set your API key in memory without saving it to disk (see `.env.example` for supported variables):

```powershell
$env:LLM_API_KEY = [System.Net.NetworkCredential]::new("", (Read-Host "Gemini API key" -AsSecureString)).Password
```

### 2. Provision Kind Cluster & Smoke-Test

```powershell
python run.py setup
kubectl --context kind-prove get pods -n prove

python run.py smoke --provider gemini --model gemini-3.1-flash-lite --base-url https://generativelanguage.googleapis.com/v1beta/openai --context kind-prove
```

### 3. Run Controller & Inject Faults

Terminal 1 (controller + dashboard at **`http://127.0.0.1:8501`** — wait ~2 minutes for calibration):

```powershell
python run.py run --provider gemini --model gemini-3.1-flash-lite --base-url https://generativelanguage.googleapis.com/v1beta/openai --context kind-prove --mode prove --rag
```

Terminal 2 (inject **one** fault at a time after status reaches `watching`):

```powershell
python run.py inject memleak --context kind-prove
python run.py inject cpuhog --context kind-prove
python run.py inject badrelease --context kind-prove
python run.py inject surge --context kind-prove
python run.py inject badrelease_gradual --context kind-prove
```

### 4. Reset Between Trials or Tear Down

```powershell
kubectl --context kind-prove set env deployment/web -n prove BAD_RELEASE=0
kubectl --context kind-prove scale deployment/web -n prove --replicas=2
kubectl --context kind-prove rollout restart deployment/web deployment/loadgen -n prove
kubectl --context kind-prove rollout status deployment/web -n prove --timeout=180s
kubectl --context kind-prove rollout status deployment/loadgen -n prove --timeout=180s

# Delete the disposable cluster when finished
python run.py teardown
```

---

## CLI Command Reference

| Command | Purpose |
|---|---|
| `python run.py setup` | Creates `kind` cluster `prove`, builds `prove-web:1`, loads image, applies `k8s/app.yaml` |
| `python run.py smoke ...` | Verifies LLM JSON connectivity (latency, tokens) and Kubernetes pod `/metrics` |
| `python run.py run ...` | Starts monitoring loop + live dashboard (`--mode prove|reactive|off`, `--rag|--no-rag`, `--port 8501`) |
| `python run.py inject <fault>` | Injects `memleak`, `cpuhog`, `badrelease`, `surge`, or `badrelease_gradual` |
| `python run.py approve <id> <idx>` | Approves a ranked HITL candidate (still validated by `gate()` and `RecoverySPRT`) |
| `python run.py dismiss <id>` | Dismisses an open HITL review after manual verification |
| `python run.py verify ...` | Runs automated acceptance checks including `ForceWrong` forced-undo/replan test |
| `python run.py bench ...` | Benchmarks `prove`, `reactive`, and `off` modes across `--reps` repetitions -> `results/REPORT.md` |
| `python run.py teardown` | Deletes the `prove` `kind` cluster |

---

## Testing & Verification

```powershell
# Fast unit, predictor, BM25 retrieval, safety gate, and replanning tests (160 passed)
python -m pytest tests -v --tb=short -k "not local_restart"

# Live OS-process restart, OOM, rollback, and crash-reconciliation tests (8 passed, ~2 min)
python -m pytest tests/test_local_restart.py -v --tb=short

# Offline BM25 top-1 evaluation (6/6) and seeded SPRT error simulation (1,000 trials/class)
python scripts/evaluate_retrieval.py
python scripts/simulate_sprt.py

# Regenerate architecture diagrams and performance graphs (requires Pillow)
python scripts/generate_visuals.py
```

---

## Known Limitations & Scope

- **Research Prototype**: Built as a reproducible academic testbed (`2–5` replicas, single `web` deployment), not a production multi-tenant cluster operator.
- **No Distributed Tracing**: Diagnosis relies on metrics, logs, Kubernetes events, deployment metadata, and tick history; OpenTelemetry trace ingestion is not implemented.
- **Lab Rollback Target Rule**: `KubectlCluster.rollback_target()` selects the most recent ReplicaSet with `BAD_RELEASE=0` and `image=prove-web:1`, which is specific to this demo app rather than a production artifact registry.
- **CPU Hog & Warm-up Sensitivity**: Single-pod CPU hogging escalated to HITL in the live trial; newly scaled replicas require `15` healthy ticks before per-pod SPRT calibration is available.
- **Multi-Trial Comparative Benchmarking**: Repeated-trial `bench` runs comparing `prove`, `reactive`, and `off` modes remain open for future evaluation.

---

## Academic Context & Authors

Developed at **KLE Technological University** — Department of Computer Science and Artificial Intelligence

- **Ananya Bhat** (`01FE24BCI117`)
- **Priya Kshirasagar** (`01FE24BCI110`)
- **B Bhagyashree** (`01FE25BCI107`)
- **Soumya S** (`01FE24BCI121`)
