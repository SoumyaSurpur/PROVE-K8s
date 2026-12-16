"""Monitoring freshness, counter reset, and pod churn regressions."""
import copy, os, sys, tempfile, time, unittest
import json, urllib.request
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from prove.config import CFG
from prove.controller import Controller
from prove.dashboard import serve


class FakeCluster:
    def __init__(self):
        self.inventory_fails = False
        self.metrics_fail = False
        self.pod_list = [{"name": "web-a", "ready": True, "restarts": 0}]
        self.sample = {"ts": time.time(), "mem_mb": 40.0, "cpu_s": 12.0,
                       "p95_ms": 35.0, "rps": 5.0, "err_rate": 0.0}

    def pods(self):
        if self.inventory_fails: raise RuntimeError("injected inventory failure")
        return copy.deepcopy(self.pod_list)

    def metrics(self, pod):
        if self.metrics_fail: raise RuntimeError("injected metrics failure")
        return dict(self.sample)


class MonitoringTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cluster = FakeCluster()
        self.ctl = Controller(self.cluster, None, dict(CFG, state_dir=self.tmp.name), say=lambda *_: None)

    def tearDown(self): self.tmp.cleanup()

    def test_scrape_failure_becomes_stale_then_monitoring_blind(self):
        self.ctl.scrape(); self.cluster.metrics_fail = True
        for _ in range(CFG["monitoring_blind_ticks"]): pods, data = self.ctl.scrape()
        self.assertEqual(data, {})
        self.assertEqual(self.ctl.metric_health["scrape_failures"], CFG["monitoring_blind_ticks"])
        self.assertEqual(self.ctl.metric_health["blind_pods"], ["web-a"])
        self.assertTrue(any(e["kind"] == "monitoring_blind" for e in self.ctl.events))

    def test_frozen_endpoint_is_excluded_as_stale(self):
        self.cluster.sample["ts"] = time.time() - (CFG["metric_stale_ticks"] * CFG["tick_s"] + 1)
        pods, data = self.ctl.scrape()
        self.assertFalse(data)
        self.assertEqual(self.ctl.metric_health["stale_pods"], ["web-a"])

    def test_invalid_metrics_are_excluded(self):
        for key, value in (("mem_mb", float("nan")), ("p95_ms", -1), ("rps", float("inf"))):
            with self.subTest(key=key):
                self.cluster.sample[key] = value
                _, data = self.ctl.scrape()
                self.assertNotIn("web-a", data)
                self.cluster.sample = self.cluster.metrics("web-a")

    def test_counter_reset_discards_cpu_baseline_and_predictor_history(self):
        self.cluster.sample.update(cpu_s=50.0, ts=time.time()); self.ctl.scrape()
        self.ctl.pred.hist["cpu:web-a"].append(0.2)
        self.cluster.sample.update(cpu_s=0.1, ts=time.time() + 0.01)
        _, data = self.ctl.scrape()
        self.assertIsNone(data["web-a"]["cpu"])
        self.assertNotIn("cpu:web-a", self.ctl.pred.hist)

    def test_restart_and_pod_churn_clear_incarnation_state(self):
        self.ctl.scrape(); self.ctl.pred.hist["mem:web-a"].append(30)
        self.cluster.pod_list[0]["restarts"] = 1
        self.ctl.scrape()
        self.assertNotIn("mem:web-a", self.ctl.pred.hist)
        self.cluster.pod_list = [{"name": "web-b", "ready": True, "restarts": 0}]
        self.cluster.sample = self.cluster.metrics("web-b")
        self.ctl.scrape()
        self.assertNotIn("web-a", self.ctl.prev_cpu)
        self.assertNotIn("web-a", self.ctl.missing_ticks)

    def test_inventory_failure_tracks_blind_pods(self):
        self.ctl.scrape(); self.cluster.inventory_fails = True
        for _ in range(CFG["monitoring_blind_ticks"]): self.ctl.scrape()
        self.assertEqual(self.ctl.metric_health["blind_pods"], ["web-a"])

    def test_state_endpoint_and_dashboard_expose_pipeline_health(self):
        self.ctl.scrape()
        srv = serve(self.ctl, 0)
        try:
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            state = json.loads(urllib.request.urlopen(base + "/state", timeout=2).read())
            page = urllib.request.urlopen(base + "/", timeout=2).read().decode()
            self.assertIn("metric_health", state)
            self.assertEqual(state["metric_health"]["fresh_pods"], 1)
            self.assertIn("Metric pipeline", page)
        finally:
            srv.shutdown(); srv.server_close()


if __name__ == "__main__": unittest.main()
