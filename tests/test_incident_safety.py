"""Durable incident journal and verified compensation tests."""
import json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from prove.config import CFG
from prove.controller import Controller


class RestoreStub:
    def __init__(self): self.restored = []
    def restore(self, snap): self.restored.append(snap); return {"verified": True, "expected": snap}


class FailedRestoreStub(RestoreStub):
    def restore(self, snap): self.restored.append(snap); return {"verified": False, "expected": snap}


class IncidentSafetyTests(unittest.TestCase):
    def test_llm_exception_is_recorded_and_does_not_escape(self):
        with tempfile.TemporaryDirectory() as d:
            ctl = Controller(None, None, dict(CFG, state_dir=d), say=lambda *_: None)
            alarm = {"series": "lat", "kind": "lat", "current": 251, "threshold": 250, "eta_s": 0}
            result = ctl.handle(alarm)
            self.assertEqual(result["outcome"], "awaiting_human")
            self.assertTrue(result["handoff_path"].endswith(".md"))
            self.assertTrue(os.path.exists(ctl.inc_path))
            self.assertFalse(os.path.exists(ctl.pending_path))

    def test_startup_reconciles_pending_action_and_logs_it(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(d, exist_ok=True); pending = {"incident_id": "x", "t_alarm": 1,
                "alarm": {"series": "lat"}, "attempts": [], "state": "action_pending", "snapshot": {"replicas": 2}}
            with open(os.path.join(d, "incident_pending.json"), "w", encoding="utf-8") as f: json.dump(pending, f)
            cluster = RestoreStub(); ctl = Controller(cluster, None, dict(CFG, state_dir=d), say=lambda *_: None)
            self.assertEqual(cluster.restored, [{"replicas": 2}])
            self.assertFalse(os.path.exists(ctl.pending_path))
            with open(ctl.inc_path, encoding="utf-8") as f: row = json.loads(f.readline())
            self.assertTrue(row["outcome"].startswith("reconciled:"))

    def test_undo_requires_verified_cluster_restore(self):
        with tempfile.TemporaryDirectory() as d:
            cluster = RestoreStub(); ctl = Controller(cluster, None, dict(CFG, state_dir=d), say=lambda *_: None)
            snap = {"replicas": 2}; result = ctl.undo({"type": "scale_up"}, snap)
            self.assertTrue(result["verified"]); self.assertEqual(cluster.restored, [snap])

    def test_undo_verification_failure_raises_for_escalation(self):
        with tempfile.TemporaryDirectory() as d:
            ctl = Controller(FailedRestoreStub(), None, dict(CFG, state_dir=d), say=lambda *_: None)
            with self.assertRaises(RuntimeError): ctl.undo({"type": "rollback"}, {"replicas": 2})


if __name__ == "__main__": unittest.main()
