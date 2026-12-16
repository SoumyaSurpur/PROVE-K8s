import sys, os, random, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from prove.config import CFG
from prove.predictor import Predictor, conformal_q
from prove.verify import Sprt
from prove.agent import run_agent
from prove.llm import LLMError

THR = {"mem": 180.0, "lat": 250.0}
def warm(p, n=60):
    random.seed(1)
    for _ in range(n): p.update({"m": ("mem", 40 + random.gauss(0, .3)), "l": ("lat", 30 + random.gauss(0, 3))})

class Scripted:
    def __init__(self, replies): self.r = list(replies); self.calls = []
    def chat(self, msgs): return self.r.pop(0)

class T(unittest.TestCase):
    def test_conformal_quantile(self): self.assertEqual(conformal_q(list(range(1, 100)), 0.05), 95)
    def test_predictor_calibrates_then_alarms_before_breach(self):
        p = Predictor(CFG, THR); warm(p); self.assertTrue(p.ready)
        for i in range(40):
            a = p.update({"m": ("mem", 40 + 5 * i)})
            if a: break
        self.assertTrue(a); self.assertLess(a[0]["current"], 180); self.assertGreater(a[0]["eta_s"], 0)
    def test_no_alarm_when_flat(self):
        p = Predictor(CFG, THR); warm(p); random.seed(2)
        self.assertFalse(any(p.update({"m": ("mem", 40 + random.gauss(0, .3))}) for _ in range(40)))
    def test_sprt_directions(self):
        s = Sprt(0.35, 0.15); self.assertEqual([s.add(1.3) for _ in range(5)][-1], "degraded")
        s = Sprt(0.35, 0.15); self.assertEqual([s.add(0.3) for _ in range(5)][-1], "recovered")
    def tools(self): return {k: (lambda a, name=k: [{"name": "web-a"}] if name == "pods" else {"x": 1}) for k in ("pods", "metrics", "logs", "events", "deployment")}
    def final(self, action): return {"diagnosis": "d", "confidence": 0.9, "candidates": [{"action": action, "rationale": "r", "expected_effect": "improve"}]}
    def test_agent_valid(self):
        llm = Scripted([{"tool": "metrics"}, {"tool": "pods"}, self.final({"type": "scale_up", "evil": "rm -rf"}), self.final({"type": "scale_up"})])
        r = run_agent(llm, {"alarm": {}}, self.tools(), CFG); self.assertEqual(r["candidates"][0]["action"], {"type": "scale_up"})
    def test_agent_rejects_unknown_action_and_tool(self):
        for bad in ({"diagnosis": "d", "confidence": 1, "candidates": [{"action": {"type": "delete_namespace"}, "rationale": "x", "expected_effect": "x"}]}, {"tool": "shell", "args": {"cmd": "ls"}}):
            llm = Scripted([{"tool": "metrics"}, {"tool": "pods"}, bad, bad])
            with self.assertRaises(LLMError): run_agent(llm, {"alarm": {}}, self.tools(), CFG)
    def test_agent_must_inspect_first(self):
        llm = Scripted([self.final({"type": "scale_up"}), {"tool": "metrics"}, {"tool": "pods"}, {"diagnosis": "d", "confidence": 0.9, "candidates": [{"action": {"type": "none"}, "rationale": "r", "expected_effect": "none"}]}])
        self.assertEqual(run_agent(llm, {"alarm": {}}, self.tools(), CFG)["candidates"][0]["action"]["type"], "none")
if __name__ == "__main__": unittest.main()
