"""Per-signal recovery verifier behavior and seeded operating-characteristic estimate."""
import random, sys, os, unittest
import tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from prove.verify import RecoverySPRT
from prove.controller import Controller
from prove.config import CFG


class RecoveryTests(unittest.TestCase):
    def make(self):
        return RecoverySPRT([0.22, 0.25, 0.19, 0.24, 0.21, 0.23, 0.20, 0.24], 1.25,
                            min_samples=6, stability_samples=3)

    def test_clear_recovery_requires_minimum_and_stability(self):
        v = self.make(); states = [v.add(0.22) for _ in range(6)]
        self.assertEqual(states[-1], "recovered")
        self.assertEqual(v.n, 6)

    def test_no_recovery_is_degraded(self):
        v = self.make()
        self.assertEqual(v.add(1.35), "degraded")

    def test_noisy_borderline_does_not_claim_recovery(self):
        v = RecoverySPRT([0.2, 0.5, 0.1, 0.4, 0.3, 0.2, 0.4, 0.3], 1.2,
                         min_samples=6, stability_samples=3)
        states = [v.add(x) for x in [0.72, 0.84, 0.75, 0.88, 0.70, 0.83, 0.73, 0.86]]
        self.assertNotIn("recovered", states)

    def test_relapse_after_recovery_cancels_stability_and_degrades(self):
        v = self.make()
        state = "continue"
        for _ in range(6): state = v.add(0.22)
        self.assertEqual(state, "recovered")
        self.assertEqual(v.add(1.4), "degraded")

    def test_dependent_error_and_readiness_are_hard_constraints(self):
        self.assertEqual(self.make().add(0.2, error_rate=0.08, ready=True), "degraded")
        self.assertEqual(self.make().add(0.2, error_rate=0, ready=False), "degraded")

    def test_seeded_false_accept_and_false_reject_simulation(self):
        rng = random.Random(731)
        false_accept = false_reject = 0; trials = 300
        for _ in range(trials):
            healthy = [rng.gauss(0.25, 0.05) for _ in range(20)]
            v = RecoverySPRT(healthy, 1.25, min_samples=6, stability_samples=3)
            outcome = "inconclusive"
            for _ in range(30):
                outcome = v.add(rng.gauss(1.25, 0.08))
                if outcome in ("recovered", "degraded"): break
            false_accept += outcome == "recovered"
            healthy = [rng.gauss(0.25, 0.05) for _ in range(20)]
            v = RecoverySPRT(healthy, 1.25, min_samples=6, stability_samples=3)
            outcome = "inconclusive"
            for _ in range(30):
                outcome = v.add(rng.gauss(0.25, 0.05))
                if outcome in ("recovered", "degraded"): break
            false_reject += outcome != "recovered"
        self.assertLess(false_accept / trials, 0.10)
        self.assertLess(false_reject / trials, 0.15)

    def test_controller_verification_has_hard_timeout(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = dict(CFG, state_dir=d, settle_s=0.1, recovery_timeout_s=0.02)
            ctl = Controller(None, None, cfg, say=lambda *_: None)
            ctl.warm_signals["lat"] = [0.2] * 20
            started = __import__("time").monotonic()
            result = ctl.verify({"series": "lat", "kind": "lat", "threshold": 250, "current": 250})
            self.assertLess(__import__("time").monotonic() - started, 0.08)
            self.assertEqual(result["verdict"], "inconclusive")


if __name__ == "__main__": unittest.main()
