# Runbook: pod not ready / CrashLoopBackOff
source: https://kubernetes.io/docs/tasks/debug/debug-application/debug-running-pod/ (summary written for this project; verify against the page)
last_reviewed: 2026-12-13
keywords: crashloopbackoff, not ready, readiness probe failing, pending, restart loop, startup failure

## Symptoms
- Pod shows not Ready, restarts repeatedly, or stays Pending; fewer ready replicas than desired.

## How to confirm
1. Check pod phase, readiness, restart count and recent events.
2. Read the last log lines of the failing pod for the startup error.
3. If all new pods fail after a rollout, the new revision is broken.

## Remediation options (best first)
1. rollback if failures began with a new revision.
2. restart_pod for a single stuck pod when others are healthy.
3. none and escalate if the cause is a missing dependency or configuration that automation cannot fix.

## Cautions
- Do not scale up when the new pods themselves are failing; more bad pods do not help.
