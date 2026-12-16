"""Estimate per-signal RecoverySPRT error rates with seeded Gaussian sequences.

Simulation only; this is not live system validation. Run from the repository root:
    python scripts/simulate_sprt.py
"""
import json, random, sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from prove.verify import RecoverySPRT

def estimate(trials=1000, seed=731):
    rng = random.Random(seed); false_accept = false_reject = 0
    for _ in range(trials):
        warm = [rng.gauss(0.25, 0.05) for _ in range(20)]
        v = RecoverySPRT(warm, 1.25)
        outcome = "inconclusive"
        for _ in range(30):
            outcome = v.add(rng.gauss(1.25, 0.08))
            if outcome in ("recovered", "degraded"): break
        false_accept += outcome == "recovered"

        warm = [rng.gauss(0.25, 0.05) for _ in range(20)]
        v = RecoverySPRT(warm, 1.25)
        outcome = "inconclusive"
        for _ in range(30):
            outcome = v.add(rng.gauss(0.25, 0.05))
            if outcome in ("recovered", "degraded"): break
        false_reject += outcome != "recovered"
    return {"backend": "seeded simulation", "seed": seed, "trials_per_class": trials,
            "degraded_mean": 1.25, "healthy_mean": 0.25,
            "false_accept_rate": false_accept / trials, "false_reject_rate": false_reject / trials}

if __name__ == "__main__": print(json.dumps(estimate(), sort_keys=True, indent=2))
