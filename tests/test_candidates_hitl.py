"""Candidate fallback and human handoff tests with scripted (non-live) LLM outputs."""
import os, sys, tempfile, unittest, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import prove.controller as controller_module
from prove.config import CFG
from prove.controller import Controller

class Cluster:
    def __init__(self): self.pods_now = [{"name": f"web-{i}", "ready": True, "restarts": 0} for i in range(2)]
    def pods(self): return self.pods_now
    def deployment(self): return {"revision": 1, "replicas": 2}
    def events(self, n=8): return []
    def dry_run(self, action): return True
    def snapshot(self): return {"ok": True}
    def restore(self, snap): return {"verified": True}
    def restart_pod(self, pod): pass
    def scale_to(self, replicas): pass
    def rollback(self): pass

def candidate(action): return {"action": action, "rationale": "fixture", "expected_effect": "fixture"}

class CandidateHITLTests(unittest.TestCase):
    def ctl(self, directory):
        ctl = Controller(
            Cluster(),
            type("FakeLLM", (), {"calls": []})(),
            dict(
                CFG,
                state_dir=directory,
                settle_s=0,
                cooldown_s=0
            ),
            say=lambda *_: None
        )

        now = time.time()

        for i in range(5):
            ctl.ticks.append({
                "t": now - (4 - i) * 2,
                "lat": 350,
                "rps": 20,
                "err": 0.0,
                "readiness_ok": True,
                "ready": 2,
                "inventory_count": 2,
                "expected_replicas": 2,
                "stress": 1.4,
                "violation": True,
                "pods": {
                    "web-0": {
                        "mem_mb": 190,
                        "cpu": 0.29,
                        "p95_ms": 350,
                        "rps": 10,
                        "err": 0.0,
                        "restarts": 0,
                        "sample_age_s": 0.1
                    },
                    "web-1": {
                        "mem_mb": 40,
                        "cpu": 0.28,
                        "p95_ms": 350,
                        "rps": 10,
                        "err": 0.0,
                        "restarts": 0,
                        "sample_age_s": 0.1
                    }
                }
            })

        return ctl

    def test_uses_ranked_fallback_without_new_model_call(self):
        with tempfile.TemporaryDirectory() as d:
            ctl = self.ctl(d); calls = []
            response = {"diagnosis": "fixture", "confidence": .9, "candidates": [candidate({"type": "restart_pod", "pod": "web-0"}), candidate({"type": "scale_up"})], "trace": [], "rag_chunk_ids": []}
            original = controller_module.run_agent
            controller_module.run_agent = lambda *args, **kwargs: (calls.append(1) or response)
            verdicts = iter(["degraded", "recovered"]); ctl.verify = lambda *_: {"verdict": next(verdicts)}; ctl.undo = lambda *_: {"verified": True}
            try: rec = ctl.handle({"kind": "mem", "series": "mem:web-0", "current": 190, "threshold": 180, "eta_s": 1})
            finally: controller_module.run_agent = original
            self.assertEqual(rec["outcome"], "recovered"); self.assertEqual(len(calls), 1)
            self.assertEqual([a["action"]["type"] for a in rec["attempts"]], ["restart_pod", "scale_up"])

    def test_low_confidence_twice_hands_off_without_acting(self):
        with tempfile.TemporaryDirectory() as d:
            ctl = self.ctl(d); calls = []
            response = {"diagnosis": "uncertain", "confidence": .2, "candidates": [candidate({"type": "scale_up"})], "trace": [], "rag_chunk_ids": []}
            original = controller_module.run_agent; controller_module.run_agent = lambda *args, **kwargs: (calls.append(1) or response)
            acted = []; ctl.act = lambda *_: acted.append(1)
            try: rec = ctl.handle({"kind": "mem", "series": "mem:web-0", "current": 190, "threshold": 180, "eta_s": 1})
            finally: controller_module.run_agent = original
            self.assertEqual(rec["status"], "awaiting_human"); self.assertEqual(len(calls), 2); self.assertFalse(acted)
            self.assertTrue(os.path.exists(rec["handoff_path"]))

    def test_approve_and_dismiss_still_use_catalogue_gate(self):
        with tempfile.TemporaryDirectory() as d:
            ctl = self.ctl(d); rec = {"incident_id": "i1", "attempts": [], "alarm": {"kind": "lat"}}
            ctl.awaiting_record = rec; ctl.handoff = "i1"; ctl.needs_human = True
            result = ctl.approve("i1", {"type": "delete_namespace"})
            self.assertFalse(result["ok"])
            ctl.verify = lambda *_: {"verdict": "recovered"}
            self.assertTrue(ctl.approve("i1", {"type": "scale_up"})["ok"])
            ctl.awaiting_record = rec; ctl.handoff = "i2"; ctl.needs_human = True
            self.assertTrue(ctl.dismiss("i2")["ok"])

if __name__ == "__main__": unittest.main()
