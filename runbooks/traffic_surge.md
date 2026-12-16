# Runbook: traffic surge / insufficient capacity
source: https://kubernetes.io/docs/tasks/run-application/horizontal-pod-autoscale/ (summary written for this project; verify against the page)
last_reviewed: 2026-12-13
keywords: traffic surge, load increase, requests per second, capacity, scale up, all pods hot, saturation

## Symptoms
- Request rate rises across the service; ALL pods show rising CPU and latency together.
- No single outlier pod; no recent rollout; no error spike caused by a dependency.

## How to confirm
1. Compare requests per second now against the earlier baseline.
2. Check that all pods are similarly loaded (rules out a single bad pod).

## Remediation options (best first)
1. scale_up by one replica (never above the configured maximum). Spreads load.
2. If already at the maximum replica count: none, escalate to a human (needs more capacity or rate limiting).

## Expected effect if the fix works
- Per-pod CPU and latency fall after the new replica is Ready; p95 returns below the SLO.

## Cautions
- Restart is not useful here; it removes capacity temporarily.
- New replicas need time to become Ready; allow the verification window.
