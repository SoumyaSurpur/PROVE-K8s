"""Bounded history tool validation and agent exposure."""
import os, sys, time, unittest
from unittest.mock import patch
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from prove.agent import SYSTEM, TOOLS, run_agent
from prove.config import CFG
from prove.controller import Controller
from prove.llm import LLMError

class HistoryToolTests(unittest.TestCase):
    def setUp(self):
        self.ctl = Controller(None, None, dict(CFG, state_dir="results"), say=lambda *_: None)
        now = time.time()
        for i in range(25):
            stamp = now - 720 + i * 30
            value = float(i)
            self.ctl.ticks.append({"t": stamp, "pods": {"web-a": {"mem_mb": value, "cpu": value / 100,
                                "p95_ms": value * 2, "err": value / 1000, "rps": value * 3}}})
    def test_history_is_bounded_summarized_and_evenly_sampled(self):
        tool = self.ctl.tools()["history"]
        fixed_now = self.ctl.ticks[-1]["t"] + 0.01

        with patch("prove.controller.time.time", return_value=fixed_now):
            result = tool({"pod": "web-a", "metric": "mem_mb", "minutes": 100})
            bounded_result = tool({"pod": "web-a", "metric": "mem_mb", "minutes": 10})
        self.assertEqual(set(result), {"start", "end", "min", "max", "slope_per_minute", "points"})
        self.assertLessEqual(len(result["points"]), 12)
        self.assertEqual(result, bounded_result)
        self.assertAlmostEqual(result["slope_per_minute"], 2.0, places=3)
        self.assertAlmostEqual(result["start"], result["points"][0][0], places=2)
        self.assertAlmostEqual(result["end"], result["points"][-1][0], places=2)

    def test_unknown_pods_and_metrics_are_rejected(self):
        tool = self.ctl.tools()["history"]
        for args in ({"pod": "missing", "metric": "mem_mb", "minutes": 2},
                     {"pod": "web-a", "metric": "shell", "minutes": 2},
                     {"pod": "web-a", "metric": [], "minutes": 2}):
            with self.subTest(args=args), self.assertRaises(ValueError): tool(args)

    def test_tool_is_allowlisted_and_described_to_agent(self):
        self.assertIn("history", TOOLS)
        self.assertIn("history(pod, metric, minutes)", SYSTEM)
        class Scripted:
            def __init__(self): self.replies = [{"tool": "history", "args": {"pod": "web-a", "metric": "mem_mb", "minutes": 3}},
                                                   {"tool": "metrics", "args": {}},
                                                   {"tool": "pods", "args": {}},
                                                   {"diagnosis": "reviewed trend", "confidence": .8, "candidates": [{"action": {"type": "none"}, "rationale": "inspect", "expected_effect": "none"}]}]
            def chat(self, _): return self.replies.pop(0)
        tools = {
            "pods": lambda _a: [{"name": "web-a", "ready": True}],
            "metrics": lambda _a: {"web-a": {"mem_mb": 24, "cpu": 0.24}},
            "logs": lambda _a: {},
            "events": lambda _a: {},
            "deployment": lambda _a: {}
        }
        tools["history"] = self.ctl.tools()["history"]
        result = run_agent(Scripted(), {"alarm": {}}, tools, CFG)
        self.assertEqual([item["tool"] for item in result["trace"]], ["history", "metrics", "pods"])

if __name__ == "__main__": unittest.main()
