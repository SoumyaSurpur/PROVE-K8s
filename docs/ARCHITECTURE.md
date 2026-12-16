# System Architecture — PROVE-K8s

**PROVE-K8s** (*Agentic Predictive Failure Detection and Verified Proactive Recovery in Kubernetes*) is a closed-loop self-healing controller for Kubernetes workloads. Its core design principle is **separation of proposal and authority**:

> **The LLM proposes; the deterministic safety gate, cluster adapter, and statistical verifier decide.**

![PROVE-K8s System Architecture](diagrams/system_architecture.png)

---

## 1. Design Goals & Trust Boundaries

1. **Predict before SLO breach** where degradation follows a detectable trend (memory leaks, traffic ramp-up, gradual performance regressions) without offline training datasets.
2. **Constrain LLM authority** to read-only inspection tools and a strict four-action typed catalogue (`restart_pod`, `scale_up`, `rollback`, `none`).
3. **Treat all external text as untrusted data**: pod logs, Kubernetes events, retrieved runbook chunks, past incident summaries, and LLM JSON outputs are sanitized (`prove/retrieval.py:sanitize_untrusted`) and wrapped in explicit delimiters (`<<< BEGIN UNTRUSTED ... >>>`).
4. **Verify recovery statistically** rather than assuming an executed `kubectl` command succeeded. Unverified or degrading actions are automatically compensated via pre-action snapshot restoration.

---

## 2. Control Loop Pipeline

![PROVE-K8s Control Loop](diagrams/pipeline_flow.png)

The controller (`prove/controller.py`) executes an infinite monitoring loop (`tick_s = 2.0` seconds) alongside an incident handling loop:

### Stage 1 — Observe (`Controller.scrape`, `prove/cluster.py`)
- Polls Kubernetes (`KubectlCluster`) or OS processes (`LocalCluster`) every 2 seconds for pod inventory (`/api/v1/...`), readiness, container restart counts, and per-pod `/metrics` (`mem_mb`, `cpu_s`, `p95_ms`, `rps`, `err_rate`, `ts`).
- **Freshness & validity checks**:
  - Rejects samples whose timestamp `ts` is non-finite, future-dated (`ts > received_at + tick_s`), or older than `metric_stale_ticks * tick_s` (`4.0 s`).
  - Rejects missing, negative, `NaN`, `Inf`, or invalid `err_rate > 1` values rather than substituting zeros.
  - Computes per-pod CPU cores via delta over monotonic `cpu_s` counters (`(cpu_s_now - cpu_s_prev) / (ts_now - ts_prev)`).
  - Resets predictor history (`Predictor.reset_series`) whenever a pod's `restartCount` changes, its `cpu_s` counter decreases, or the pod disappears.
  - Tracks `monitoring_blind_ticks = 3`: pods without fresh samples for 3 consecutive ticks trigger a `monitoring_blind` event and mark the tick as an SLO violation.

### Stage 2 — Predict (`Predictor`, `prove/predictor.py`)
PROVE-K8s pairs **Ordinary Least Squares (OLS)** linear extrapolation with **Split-Conformal Prediction** calibrated live during warm-up:

- **Configured Thresholds (`prove/config.py`)**:
  - Memory (`mem`): `0.90 × 200.0 MB = 180.0 MB`
  - CPU (`cpu`): `0.95 × 0.30 cores = 0.285 cores`
  - Latency (`lat`): `slo_ms = 250.0 ms`
- **Calibration**:
  - During healthy operation (`v < 0.6 * threshold`), forecasts made `horizon_ticks = 15` ticks (`30 s`) earlier are compared against realized values to collect absolute residuals $|v_t - \hat{y}_{t|t-H}|$.
  - Warm-up completes once all three signal kinds (`mem`, `cpu`, `lat`) accumulate `min_residuals = 25` calibration residuals (~2 minutes).
- **Conformal Upper Bound**:
  $$q_\alpha = \text{conformal\_q}(\text{residuals}, \alpha=0.05) = s_{\lceil (n+1)(1-\alpha) \rceil}$$
  $$m = \max(q_\alpha, \; 0.03 \cdot \theta)$$
  $$\text{upper} = \hat{y}(t + H) + m$$
- **Forecasting & Alarm Triggering**:
  - Fits OLS slope $b$ over the sliding `window = 10` ticks (`20 s`) and extrapolates from the latest point: $\hat{y} = y_t + b \cdot H$.
  - Predicted time-to-threshold:
    $$\text{ETA (s)} = \max\left(0, \; \frac{\theta - y_t}{b / \text{tick\_s}}\right)$$
  - For `cpu` and `lat`, an alarm requires either an actual breach ($y_t \ge \theta$) or sustained monotonic growth (`rising >= 3` of last 5 ticks, growth $\ge 0.10\theta$, and point forecast $\ge 0.80\theta$) across `alarm_hits = 2` consecutive ticks.

### Stage 3 — Reason (`run_agent`, `prove/agent.py`, `prove/llm.py`, `prove/retrieval.py`)
When an alarm enters `alarm_q` (prioritized by shortest `eta_s`):
1. **Evidence Summary (`Controller.evidence_summary`)**: Computes per-pod metrics, memory OLS slopes (`MB/min`), cross-pod median/outlier comparisons, recent Kubernetes events with `freshness` classification (`recent_current_object` vs. `historical_or_unconfirmed`), and rollout revision metadata.
2. **BM25 Runbook Retrieval (`RunbookRetriever`, `prove/retrieval.py`)**:
   - Indexes section chunks from `runbooks/*.md` using Okapi BM25 ($k_1 = 1.5, b = 0.75$).
   - Retrieves top-3 distinct runbooks alongside up to 3 similar historical incidents from `results/incidents.jsonl`.
3. **Bounded Read-Only Tool Loop (`max_tool_turns = 5`)**:
   - Available tools: `pods()`, `metrics()`, `logs(pod)`, `events()`, `deployment()`, `history(pod, metric, minutes)`.
   - The agent **must** successfully call `metrics()` and `pods()` before returning a final JSON decision.
   - Outputs `diagnosis`, `confidence` in $[0, 1]$, `reference_use`, and up to 3 ranked `candidates` from the strict catalogue:
     - `{"type": "restart_pod", "pod": "<live pod name>"}`
     - `{"type": "scale_up"}`
     - `{"type": "rollback"}`
     - `{"type": "none"}`
   - Receives at most 1 JSON format repair and 1 schema repair; malformed responses thereafter escalate to HITL.

### Stage 4 — Deterministic Safety Gate (`Controller.gate`)
Even if the LLM proposes an allowed action, `gate(action)` independently verifies:
- **No-Action Handling**: `{"type": "none"}` is blocked from execution and routed to interruptible health/alarm verification (`verify(alarm, interruptible=True)`).
- **Pod Existence & Replica Limits**: `restart_pod` target must exist in live `pods()`; `scale_up` must not exceed `max_replicas = 5`.
- **Resource Evidence (`_resource_evidence`)**:
  - `restart_pod` requires sustained pod memory/CPU pressure ($\ge 90\%$ limit or rising $\ge 60\%$ limit), sustained predictive memory pressure (`eta <= 30s`, $\ge 5$ fresh ticks, $\ge 10\%$ growth), or $\ge 2$ recent error ticks.
  - `scale_up` requires complete replica metrics and distributed CPU pressure across $\ge \max(2, \lceil R/2 \rceil)$ replicas (or sustained SLO latency breach with average CPU $\ge 60\%$ limit). Isolated single-pod CPU hogging cannot trigger `scale_up`.
- **Rollback Evidence (`_rollback_evidence`, `_predictive_rollback_evidence`)**:
  - Requires an observed revision change within the last 300 seconds and either active degradation ($\ge 2$ of last 3 ticks with latency $> 250\text{ ms}$, error $> 5\%$, or readiness failure) OR sustained post-rollout predictive latency growth (`>= 5` ticks, $\ge 70\%$ rising, $\ge 10\%$ growth, `0.5 * SLO <= current < SLO`, and active predictive `lat` alarm).
- **Cooldown & Server Dry-Run**: Enforces `cooldown_s = 45` per `(action_type, pod)` and executes `kubectl ... --dry-run=server` (for `rollback`, also pins `target_revision` to an eligible healthy `BAD_RELEASE=0` ReplicaSet).

### Stage 5 — Act & Snapshot (`Controller.act`, `KubectlCluster.snapshot`)
- Saves a pre-action deployment snapshot (`replicas`, `revision`, `image`, `env`, `pods`, `ready`) and persists an `fsync`-ed transaction marker (`incident_pending.json`).
- Executes the approved action (`kubectl delete pod`, `kubectl scale`, or `kubectl rollout undo --to-revision=<target>`).

### Stage 6 — Verify Recovery (`RecoverySPRT`, `prove/verify.py`)
After a `settle_s = 20` second settling window (during which `no_action` checks remain interruptible for competing or persistent alarms):
- **Normalization**: Trigger metric is normalized by its threshold ($x_t = \text{metric}_t / \theta$, so $x_t = 1.0$ is the limit).
- **Hypotheses**:
  - $H_0$ (Healthy): $\mu_0, \sigma$ estimated from live non-violating warm-up samples (`sprt_min_healthy_samples = 15`, $\sigma = \max(1.5 \cdot \text{pstdev}, 0.05)$).
  - $H_1$ (Degraded): $\mu_1 = \text{clamp}(\text{evidence}/\theta, 1.05, 2.0)$.
- **Sequential Log-Likelihood Ratio**:
  $$\ln \Lambda_n = \sum_{i=1}^n \frac{\mu_1 - \mu_0}{\sigma^2} \left(x_i - \frac{\mu_0 + \mu_1}{2}\right)$$
  - Upper bound: $\ln A = \ln\left(\frac{1-\beta}{\alpha}\right) \approx +2.89$ ($\alpha = 0.05, \beta = 0.10$) $\Rightarrow$ `degraded`.
  - Lower bound: $\ln B = \ln\left(\frac{\beta}{1-\alpha}\right) \approx -2.25$ $\Rightarrow$ recovery candidate.
- **Dependent Hard Constraints**: Recovery is accepted **only** when:
  1. `n >= 6` (`sprt_min_samples`),
  2. `stable >= 3` consecutive recovered samples (`recovery_stability_samples`),
  3. Trigger ratio $x_t < 1.0$,
  4. `_deployment_healthy(tick)` passes (all replicas ready, no `bad_release` flag, latency $< 250\text{ ms}$, error $\le 5\%$, all pods below CPU/mem limits), and
  5. No pod exhibits `_ongoing_memory_growth`.
  - Capped at `sprt_max_samples = 30` samples and `recovery_timeout_s = 90` seconds.

### Stage 7 — Undo, Dynamic Replan & Attribution
- If SPRT returns `degraded` or `inconclusive`, `Controller.undo` restores the pre-action snapshot and verifies cluster convergence (`kubectl rollout status`). Failed actions are added to `failed` and never repeated.
- Remaining ranked candidates are tried sequentially; if exhausted, the controller refreshes live evidence and re-queries the LLM with structured failure feedback (up to `max_failed_attempts = 5`).
- On incident completion, `_recovery_attribution` inspects pod restart counters and executed actions to classify recovery attribution (`prove_action_observed`, `native_container_restart`, `mixed_or_uncertain`, `no_restart_observed`).

### Stage 8 — Human-in-the-Loop (HITL) & Crash Reconciliation
- On exhausted retry budgets, repeated low confidence (`< 0.5`), or unrecovered `none` decisions, `_handoff` writes `results/handoff_<incident_id>.md`, persists `results/human_review.json`, and pauses automated mutations while monitoring continues.
- Operators inspect the handoff report and run `python run.py approve <incident_id> <candidate_index>` (still enforced by `gate()` and `verify()`) or `python run.py dismiss <incident_id>`.
- If the controller crashes mid-action, startup `_recover_pending()` reads `incident_pending.json`, restores the saved snapshot, logs the reconciled incident, and clears the pending lock.

---

## 3. Codebase Module Map

| Path | Role |
|---|---|
| `run.py` | Unified CLI (`setup`, `teardown`, `smoke`, `run`, `inject`, `bench`, `verify`, `approve`, `dismiss`) |
| `prove/config.py` | Central configuration (`CFG`: thresholds, OLS/conformal params, SPRT params, retry/safety budgets) |
| `prove/controller.py` | Core monitoring loop, evidence builder, safety gate, incident manager, SPRT orchestration, HITL & crash recovery |
| `prove/predictor.py` | Online OLS trend extrapolation + split-conformal quantile predictor |
| `prove/agent.py` | Bounded read-only tool loop, prompt sanitization, JSON schema enforcement |
| `prove/llm.py` | OpenAI-compatible stdlib HTTPS client (`gemini`, `grok`, `openai`, `custom`) with bounded retries & key redaction |
| `prove/retrieval.py` | Okapi BM25 runbook chunker/retriever + prompt-injection sanitizer |
| `prove/verify.py` | `Sprt` and `RecoverySPRT` statistical verification engine |
| `prove/cluster.py` | `KubectlCluster` (real Kubernetes via `kubectl`) and `LocalCluster` (local OS processes for testing) |
| `prove/dashboard.py` | Live HTTP dashboard on `127.0.0.1:8501` (`/`, `/state`, `/approve`, `/dismiss`) |
| `prove/acceptance.py` | Automated end-to-end acceptance suite (`python run.py verify`), including `ForceWrong` fault-injection rollback test |
| `prove/report.py` | Aggregates `results/bench.csv` + `incidents.jsonl` into `results/REPORT.md` with 95% bootstrap CIs |
| `app/app.py` | Demo HTTP web service & load generator with real switchable faults (`memleak`, `cpuhog`, `surge`, `BAD_RELEASE=1|gradual`) |
| `k8s/app.yaml` | Kubernetes Namespace (`prove`), Deployment (`web`, `loadgen`), Service, readiness probe, and resource limits |
| `runbooks/*.md` | Curated troubleshooting Markdown runbooks for BM25 RAG |
| `scripts/` | Evaluation, SPRT simulation, visualization generation (`generate_visuals.py`), and PPTX asset extraction |
| `tests/` | 29 pytest/unittest modules covering 168 unit, regression, safety, and local-process integration tests |
