# PROVE-K8s

**Agentic Predictive Failure Detection and Verified Proactive Recovery in Kubernetes**

[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![Zero Runtime Deps](https://img.shields.io/badge/runtime%20deps-stdlib%20only-brightgreen.svg)](#installation)
[![Tests](https://img.shields.io/badge/tests-168%20passing-success.svg)](#testing--verification)
[![Kubernetes](https://img.shields.io/badge/kubernetes-kind%20%7C%20kubectl-326CE5.svg)](#live-kubernetes-quickstart)

PROVE-K8s is a closed-loop, predictive self-healing controller for Kubernetes workloads. Instead of waiting for pods to crash or blindly trusting LLM-generated commands, PROVE-K8s forecasts upcoming SLO/resource breaches using **online OLS + split-conformal prediction**, diagnoses faults with an **LLM agent grounded by BM25 runbook retrieval and bounded read-only tools**, enforces a **deterministic safety gate and server-side dry-run**, and statistically verifies recovery using **Wald's Sequential Probability Ratio Test (SPRT)** — automatically rolling back to a pre-action snapshot and replanning if remediation fails.

> **Core Principle:** *The LLM proposes; the deterministic safety gate and statistical verifier decide.*

![PROVE-K8s System Architecture](docs/diagrams/system_architecture.png)

---

## Key Features (Implemented & Verified in Code)

- **Online Predictive Early Warning (`prove/predictor.py`)**: Calibrates live during a ~2-minute healthy warm-up (`min_residuals = 25`, `alpha = 0.05`) using OLS linear trend projection (`window = 10`, `horizon = 30s`) and split-conformal uncertainty bounds — no offline training dataset required.
- **Freshness-Aware Telemetry Pipeline (`prove/controller.py`)**: Scrapes pods, readiness, restart counts, and `/metrics` every `2s`; rejects stale, future-dated, or non-finite samples; resets baselines on container restarts/counter resets; and raises `monitoring_blind` alerts after 3 missing ticks.
- **Bounded Read-Only LLM Agent + BM25 RAG (`prove/agent.py`, `prove/retrieval.py`, `prove/llm.py`)**: Uses a standard-library OpenAI-compatible client (`gemini`, `grok`, `openai`, `custom`) with 6 read-only tools (`pods`, `metrics`, `logs`, `events`, `deployment`, `history`), prompt-injection sanitization, and Okapi BM25 runbook retrieval (`runbooks/*.md`).
- **Deterministic Safety Gate (`prove/controller.py`)**: Enforces a strict 4-action catalogue (`restart_pod`, `scale_up`, `rollback`, `none`), replica bounds (`2–5`), per-action cooldown (`45s`), quantitative resource/rollout evidence checks, and `kubectl --dry-run=server`.
- **SPRT Recovery Verification & Automatic Undo (`prove/verify.py`, `prove/cluster.py`)**: Combines a `20s` settling window, Wald SPRT ($\alpha=0.05, \beta=0.10$, min `6` samples, `3` stable samples), and hard readiness/error-rate/memory-slope checks. Unrecovered actions automatically invoke `restore()` against the pre-action snapshot and trigger dynamic replanning.
- **Human-in-the-Loop (HITL) & Crash Recovery**: Escalates exhausted or low-confidence incidents to `results/handoff_<incident_id>.md`, exposes `/approve` and `/dismiss` endpoints (and CLI commands), and reconciles interrupted in-flight actions on startup via `fsync`-ed `incident_pending.json`.
- **Live Web Dashboard (`prove/dashboard.py`)**: Real-time charts for `p95` latency vs. SLO, per-pod memory and CPU vs. limits, pipeline health status, and incident logs on `http://127.0.0.1:8501`.

---

## Control Loop Workflow

![PROVE-K8s Control Loop](docs/diagrams/pipeline_flow.png)

For full module contracts, mathematical derivations, and trust boundaries, see **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**.

---

## Repository Structure

```text
PROVE-K8s/
├── run.py                      # Main CLI: setup, smoke, run, inject, bench, verify, approve, dismiss, teardown
├── prove/                      # Core controller package (Python standard library only)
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
├── runbooks/                   # Curated Markdown troubleshooting runbooks indexed by BM25
├── scripts/                    # Offline evals, SPRT simulation, chart generation & PPTX extraction
├── tests/                      # 29 test modules (168 unit, safety, retrieval & local-process tests)
├── results/                    # Retained live Kubernetes incident logs, handoffs & summary.csv
├── docs/                       # Architecture, experiments, diagrams, graphs, screenshots & dev logs
├── releases/                   # Release asset instructions for original archival ZIP
├── .env.example                # Environment variable template (API key & provider defaults)
├── requirements.txt            # Runtime dependency note (Python 3.10+ stdlib only)
└── requirements-dev.txt        # Optional dev dependencies (pytest, Pillow)
```

---

## Installation

### Prerequisites
- **Python 3.10+** (runtime uses only the Python standard library)
- **Docker Desktop**, **kind**, and **kubectl** (required for live Kubernetes experiments; not needed for unit tests or `--local` mode)
- An API key for an OpenAI-compatible LLM provider (live experiments used **Google Gemini** `gemini-3.1-flash-lite`)

### Setup Environment

```powershell
git clone https://github.com/SoumyaSurpur/PROVE-K8s.git PROVE-K8s
cd PROVE-K8s

python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
```

Set your API key securely without saving it to disk (see `.env.example` for supported variables):

```powershell
$env:LLM_API_KEY = [System.Net.NetworkCredential]::new("", (Read-Host "Gemini API key" -AsSecureString)).Password
```

---

## Live Kubernetes Quickstart

1. **Provision the `kind` cluster and deploy the demo service:**

```powershell
python run.py setup
kubectl --context kind-prove get pods -n prove
```

2. **Verify LLM and cluster connectivity:**

```powershell
python run.py smoke --provider gemini --model gemini-3.1-flash-lite --base-url https://generativelanguage.googleapis.com/v1beta/openai --context kind-prove
```

3. **Start the PROVE-K8s controller & dashboard:**

```powershell
python run.py run --provider gemini --model gemini-3.1-flash-lite --base-url https://generativelanguage.googleapis.com/v1beta/openai --context kind-prove --mode prove --rag
```

Open **`http://127.0.0.1:8501`** and wait ~2 minutes for live predictor calibration (`status: watching`).

4. **Inject a fault in a second terminal (one at a time after baseline calibration):**

```powershell
python run.py inject memleak --context kind-prove
python run.py inject cpuhog --context kind-prove
python run.py inject badrelease --context kind-prove
python run.py inject surge --context kind-prove
python run.py inject badrelease_gradual --context kind-prove
```

5. **Human-in-the-Loop (HITL) controls (if an incident escalates):**

```powershell
python run.py approve <incident_id> <candidate_index> --context kind-prove --port 8501
python run.py dismiss <incident_id> --context kind-prove --port 8501
```

6. **Reset between trials or tear down the cluster:**

```powershell
kubectl --context kind-prove set env deployment/web -n prove BAD_RELEASE=0
kubectl --context kind-prove scale deployment/web -n prove --replicas=2
kubectl --context kind-prove rollout restart deployment/web deployment/loadgen -n prove
kubectl --context kind-prove rollout status deployment/web -n prove --timeout=180s
kubectl --context kind-prove rollout status deployment/loadgen -n prove --timeout=180s

# Delete the kind cluster when finished
python run.py teardown
```

---

## Live Experimental Results

The table below summarizes the recorded live Kubernetes trials (`results/summary.csv` and `results/*/incidents.jsonl`):

| Fault Scenario | Predicted ETA | Remediation Action | SPRT Verification | Incident Duration |
|---|---:|---|---|---:|
| **Memory Leak** (retest 2) | `28.4 s` | `restart_pod` | Verified (`recovered`) | `50.0 s` |
| **CPU Hog** | `0.0 s` | Human escalation | Not autonomous (`awaiting_human`) | `98.8 s` |
| **Abrupt Bad Release** (trial 2) | `0.0 s` | `rollback` | Verified (`recovered`) | `56.2 s` |
| **Traffic Surge** (trial 1) | `14.2 s` | `scale_up` (`2 -> 3`) | Verified (`recovered`) | `83.5 s` |
| **Gradual Bad Release** | `40.3 s` | `rollback` (after replan) | Verified (`recovered`) | `110.1 s` |

![Live Experiment Summary](docs/graphs/experiment_summary_durations.png)

- **Autonomous Recovery Coverage**: **4 / 5** fault scenarios achieved SPRT-verified autonomous recovery; `cpuhog` escalated safely to HITL.
- **Advance Warning**: **3 / 5** fault scenarios (`memleak`, `surge`, `badrelease_gradual`) raised alarms prior to SLO/resource limit breach.
- **Full Dataset & Caveats**: See **[docs/EXPERIMENTS.md](docs/EXPERIMENTS.md)** for all 9 retained incident records (including failed retests and follow-up escalations), OLS+Conformal plots, SPRT trajectories, LLM token/latency telemetry, and BM25 retrieval scores.

---

## Testing & Verification

```powershell
# Run fast unit & safety regression tests (160 passed)
python -m pytest tests -v --tb=short -k "not local_restart"

# Run real OS-process restart, OOM, rollback & crash-reconciliation tests (8 passed, ~2 min)
python -m pytest tests/test_local_restart.py -v --tb=short

# Run BM25 runbook retrieval evaluation (6/6 top-1) & seeded SPRT simulation
python scripts/evaluate_retrieval.py
python scripts/simulate_sprt.py
```

For full live acceptance testing (requires `kind` cluster + `LLM_API_KEY`) and comparative mode benchmarking (`prove` vs. `reactive` vs. `off`):

```powershell
python run.py verify --provider gemini --model gemini-3.1-flash-lite --base-url https://generativelanguage.googleapis.com/v1beta/openai --context kind-prove
python run.py bench --provider gemini --model gemini-3.1-flash-lite --base-url https://generativelanguage.googleapis.com/v1beta/openai --context kind-prove --reps 5
```

---

## Known Limitations & Scope

- **Research Prototype**: Designed as a reproducible academic lab (`2–5` replicas, single `web` deployment), not a production multi-tenant cluster operator.
- **No Distributed Tracing**: Diagnosis uses metrics, logs, Kubernetes events, deployment metadata, and tick history; OpenTelemetry trace ingestion is not implemented.
- **Known-Good Rollback Check**: `KubectlCluster.rollback_target()` selects the most recent ReplicaSet with `BAD_RELEASE=0` and `image=prove-web:1`, which is lab-specific rather than a production artifact registry.
- **CPU Hog & Warm-up Sensitivity**: Single-pod CPU hogging escalated to HITL in the live trial; newly scaled pods require `15` healthy ticks before per-pod SPRT warm-up is available.
- **Multi-Trial Benchmarking**: Comparative `bench` statistics (`prove` vs `reactive` vs `off` across multiple repetitions) remain open for future evaluation.

---

## Academic Context & Authors

Developed at **KLE Technological University** — Department of Computer Science and Engineering (Theme 2 | Team 10, Guide: Ms. Umadevi F M):

- **Ananya Bhat** (`01FE24BCI117`)
- **Priya Kshirasagar** (`01FE24BCI110`)
- **B Bhagyashree** (`01FE25BCI107`)
- **Soumya S** (`01FE24BCI090`)

See **[releases/README.md](releases/README.md)** for instructions on attaching the original baseline archive (`PROVE-K8s-final-cleaned.zip`) as a GitHub Release asset.
