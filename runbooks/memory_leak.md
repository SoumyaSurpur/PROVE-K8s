# Runbook: memory leak / rising memory in one pod
source: https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/ (summary written for this project; verify against the page)
last_reviewed: 2026-12-13
keywords: memory leak, memory growth, rss, oomkilled, memory limit, one pod higher than others

## Symptoms
- Memory of ONE pod climbs steadily while sibling pods stay flat.
- Container is killed with reason OOMKilled when it passes its memory limit, then restarts (restart count rises).
- Latency and errors may rise only on the leaking pod.

## How to confirm
1. Compare memory per pod. A single outlier with a steady positive slope points to a leak in that pod.
2. Check pod events and last termination reason for OOMKilled.
3. Check whether a rollout happened recently. A leak that starts right after a new revision points to the release.

## Remediation options (best first, pick only from the allowed action list)
1. restart_pod on the leaking pod only. Frees memory immediately; the deployment recreates it. Low risk when other replicas are healthy.
2. If ALL pods leak and the leak began after a rollout: rollback to the previous revision.
3. If the leaking pod cannot be restarted safely or the leak returns quickly: scale_up to keep capacity while a human fixes the code.

## Expected effect if the fix works
- Restarted pod memory drops to baseline within seconds; no new OOMKilled events; p95 latency stays under SLO.

## Cautions
- Restarting hides the bug, it does not fix it. Escalate to a human if the leak returns after a restart.
- Do not restart all pods at once.
