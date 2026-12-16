# Runbook: CPU saturation / CPU throttling in one pod
source: https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/ (summary written for this project; verify against the page)
last_reviewed: 2026-12-13
keywords: cpu, throttling, saturation, hot pod, high latency, busy threads, cpu limit

## Symptoms
- CPU use of one pod approaches or hits its CPU limit while others are low.
- p95 latency rises on that pod; requests queue up; throttling slows the container.

## How to confirm
1. Compare CPU per pod. One hot pod suggests a stuck loop or runaway work in that pod.
2. If ALL pods are hot and request rate is up, it is a load problem, not a pod fault (see traffic_surge).
3. Check logs for a repeating error or retry loop.

## Remediation options (best first)
1. restart_pod on the single hot pod (clears a runaway loop).
2. scale_up if all pods are hot or restart does not help; more replicas spread the load.
3. rollback if the problem began right after a rollout.

## Expected effect if the fix works
- CPU of the affected pod returns to baseline; p95 latency falls below the SLO within the verification window.

## Cautions
- Do not scale up beyond the configured replica maximum.
- Restarting a pod during a traffic surge can briefly reduce capacity.
