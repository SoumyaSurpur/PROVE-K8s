"""Kubectl timeout, bounded retry, and typed failure tests using command fixtures."""
import subprocess, sys, os, unittest
from unittest.mock import patch
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from prove.cluster import KubectlCluster, ClusterError
from prove.config import CFG


class ClusterRetryTests(unittest.TestCase):
    def test_read_retries_timeout_then_returns(self):
        cluster = KubectlCluster(CFG); success = subprocess.CompletedProcess([], 0, "ok", "")
        with patch("subprocess.run", side_effect=[subprocess.TimeoutExpired("kubectl", 1), success]) as run, patch("time.sleep"):
            self.assertEqual(cluster.k("get", "pods", timeout=1), "ok")
        self.assertEqual(run.call_count, 2)

    def test_mutation_does_not_retry_ambiguous_timeout(self):
        cluster = KubectlCluster(CFG)
        with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("kubectl", 1)) as run:
            with self.assertRaises(ClusterError) as err: cluster.k("delete", "pod", "p", retries=0, timeout=1)
        self.assertEqual(run.call_count, 1); self.assertTrue(err.exception.retryable)


if __name__ == "__main__": unittest.main()
