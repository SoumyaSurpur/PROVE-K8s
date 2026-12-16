"""Regression tests for the LocalCluster restart race (real processes)."""
import sys, os, time, threading, unittest, urllib.request, tempfile, json
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from prove.config import CFG
from prove.cluster import LocalCluster
from prove.controller import Controller

def healthy(cl, name, wait=8):
    t = time.time()
    while time.time() - t < wait:
        try:
            if cl.procs.get(name): urllib.request.urlopen(f"http://127.0.0.1:{cl.procs[name]['port']}/healthz", timeout=.5).read(); return True
        except Exception: time.sleep(.2)
    return False

class T(unittest.TestCase):
    def setUp(self): self.cl = LocalCluster(dict(CFG, mem_limit_mb=200), base_port=19300); time.sleep(2)
    def tearDown(self): self.cl.close()
    def test_rapid_restarts_come_back(self):
        for _ in range(10):
            self.cl.restart_pod("web-1"); self.assertTrue(healthy(self.cl, "web-1"))
    def test_concurrent_restart_and_rollout(self):
        ts = [threading.Thread(target=self.cl.restart_pod, args=("web-1",)), threading.Thread(target=self.cl.inject, args=("badrelease",)),
              threading.Thread(target=self.cl.restart_pod, args=("web-2",))]
        [t.start() for t in ts]; [t.join() for t in ts]
        for n in ("web-1", "web-2"): self.assertTrue(healthy(self.cl, n))
        self.assertTrue(all(v["bad"] for v in self.cl.procs.values()))
    def test_restart_while_scaling_down_does_not_crash(self):
        self.cl.scale_to(3); time.sleep(1); t = threading.Thread(target=self.cl.scale_to, args=(2,)); t.start()
        self.cl.restart_pod("web-3"); t.join(); self.assertEqual(len(self.cl.procs), 2); self.assertTrue(healthy(self.cl, "web-1"))
    def test_oom_kill_and_manual_restart_race(self):
        self.cl.inject("memleak", "web-1")
        t = time.time()
        while time.time() - t < 150 and self.cl.procs["web-1"]["restarts"] == 0: self.cl.restart_pod("web-2"); time.sleep(1)
        self.assertGreaterEqual(self.cl.procs["web-1"]["restarts"], 1); self.assertTrue(healthy(self.cl, "web-1"))
    def test_rollback_restores_good_revision(self):
        self.cl.inject("badrelease"); self.assertTrue(self.cl.procs["web-1"]["bad"]); self.cl.rollback()
        self.assertFalse(any(v["bad"] for v in self.cl.procs.values())); self.assertTrue(healthy(self.cl, "web-1"))
    def test_snapshot_restore_reverts_scale_and_pod_set(self):
        snap = self.cl.snapshot(); self.cl.scale_to(3); result = self.cl.restore(snap)
        self.assertTrue(result["verified"]); self.assertEqual(sorted(self.cl.procs), snap["pods"])
        self.assertEqual(self.cl.deployment()["replicas"], snap["replicas"])
    def test_snapshot_restore_reverts_release_and_revision(self):
        self.cl.inject("badrelease"); snap = self.cl.snapshot(); self.cl.rollback()
        result = self.cl.restore(snap)
        self.assertTrue(result["verified"]); self.assertEqual(self.cl.revision, snap["revision"])
        self.assertEqual(self.cl.bad, snap["bad_release"])
    def test_controller_restart_reconciles_pending_local_action(self):
        with tempfile.TemporaryDirectory() as d:
            snap = self.cl.snapshot(); self.cl.scale_to(3)
            with open(os.path.join(d, "incident_pending.json"), "w", encoding="utf-8") as f:
                json.dump({"incident_id": "crash-test", "t_alarm": time.time(), "alarm": {"series": "mem:web-1"},
                           "attempts": [], "state": "action_pending", "snapshot": snap}, f)
            ctl = Controller(self.cl, None, dict(CFG, state_dir=d), say=lambda *_: None)
            self.assertEqual(self.cl.replicas, 2); self.assertFalse(os.path.exists(ctl.pending_path))
            with open(ctl.inc_path, encoding="utf-8") as f: row = json.loads(f.readline())
            self.assertTrue(row["outcome"].startswith("reconciled:"))
if __name__ == "__main__": unittest.main()
