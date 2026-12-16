# Runbook: container OOMKilled / restarting
source: https://kubernetes.io/docs/tasks/debug/debug-application/determine-reason-pod-failure/ (summary written for this project; verify against the page)
last_reviewed: 2026-12-13
keywords: oomkilled, out of memory, restarts, crashloop, last state terminated, memory limit exceeded

## Symptoms
- Restart count increases; last termination reason is OOMKilled; brief unavailability of that pod.

## How to confirm
1. Read the pod's last state and the cluster events for OOMKilled.
2. Compare memory at the time of kill with the memory limit. A steady climb is a leak; a sudden jump is a load or release problem.

## Remediation options
1. If one pod keeps getting killed: restart_pod resets it, but expect a repeat if the cause remains.
2. If it began after a rollout: rollback.
3. If the memory limit is simply too low for normal load: this needs a human decision to change limits (not an allowed automatic action).

## Cautions
- Repeated OOMKilled after a restart means the fix did not work; escalate rather than loop.
