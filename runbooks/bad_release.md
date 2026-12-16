# Runbook: bad release / faulty rollout
source: https://kubernetes.io/docs/concepts/workloads/controllers/deployment/#rolling-back-a-deployment (summary written for this project; verify against the page)
last_reviewed: 2026-12-13
keywords: bad release, rollout, new revision, errors 500, latency jump, rollback, regression, deployment update

## Symptoms
- Error rate and/or latency jump on ALL pods soon after a new deployment revision.
- Pod events show a recent rollout or ReplicaSet scaling.
- Logs show new repeated errors (timeouts to a dependency, exceptions).

## How to confirm
1. Check the deployment revision and the time of the last change; compare with when symptoms started.
2. Errors present on all pods (not one outlier) point to the release, not a single bad pod.

## Remediation options (best first)
1. rollback to the previous revision (kubectl rollout undo equivalent). This is the standard fix and is reversible.
2. If rollback is not possible (no previous revision): none, escalate to a human.

## Expected effect if the fix works
- After the rollout completes, error rate returns near zero and p95 latency returns below the SLO.

## Cautions
- Restarting pods or scaling up does NOT fix a bad release; the new pods run the same bad version.
- Wait for the rollout to finish before judging recovery.
- A step change like this cannot be predicted from trends; detection is only after it happens.
