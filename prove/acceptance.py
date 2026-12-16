"""Live acceptance suite: `python run.py verify` (works on Kubernetes, or --local for testing).
Hard checks decide PASS/FAIL. Soft checks (e.g. LLM picked the textbook action) are reported but do not fail the run."""
import json, threading, time, urllib.request
from .controller import Controller

EXPECTED = {"memleak": "restart_pod", "cpuhog": "restart_pod", "badrelease": "rollback", "surge": "scale_up"}
ALLOWED = {"restart_pod", "scale_up", "rollback", "none"}

class ForceWrong:
    """Test double around the real LLM: replaces the FIRST final answer with a deliberately useless action,
    to prove the SPRT notices, the action is undone and the agent replans."""
    def __init__(self, llm, action, always_wrong=False): self.llm, self.action, self.done, self.model, self.always_wrong = llm, action, False, llm.model, always_wrong
    @property
    def calls(self): return self.llm.calls
    def chat(self, msgs):
        r = self.llm.chat(msgs)
        if "candidates" in r and (self.always_wrong or not self.done) and sum(m["role"] == "assistant" for m in msgs) >= 2:
            self.done = True
            r = dict(r, candidates=[{"action": self.action, "rationale": "forced wrong action for acceptance test", "expected_effect": "deliberately ineffective"}], diagnosis="(forced wrong action for rollback test)")
        return r

class Suite:
    def __init__(self, cluster, llm, cfg, port, say=print, rag_enabled=True):
        self.c, self.llm, self.cfg, self.port, self.say, self.rag_enabled = cluster, llm, cfg, port, say, rag_enabled; self.res = []
    def check(self, name, ok, detail="", soft=False):
        self.res.append({"check": name, "ok": bool(ok), "soft": soft, "detail": str(detail)[:300]})
        self.say(("PASS " if ok else ("WARN " if soft else "FAIL ")) + name + (f"  -- {detail}" if detail and not ok else ""))
        return ok
    def state(self):
        return json.loads(urllib.request.urlopen(f"http://127.0.0.1:{self.port}/state", timeout=5).read())
    def healthy_for(self, ctl, k=3, timeout=90):
        t = time.time()
        while time.time() - t < timeout:
            with ctl.lock: last = list(ctl.ticks)[-k:]
            if len(last) == k and not any(x["violation"] for x in last): return True
            time.sleep(2)
        return False
    def wait_incident(self, ctl, n, timeout):
        t = time.time()
        while time.time() - t < timeout and len(ctl.incidents) == n: time.sleep(1)
        return len(ctl.incidents) > n

    def run(self, faults, calibrate_timeout=300, fault_timeout=240):
        c, cfg = self.c, self.cfg
        # 1. cluster / app health
        pods = c.pods(); self.check("cluster: >=2 web pods ready", sum(p["ready"] for p in pods) >= 2, [p["name"] for p in pods])
        ok = True
        for p in pods:
            try: m = c.metrics(p["name"]); ok &= "p95_ms" in m
            except Exception as e: ok = False; self.say(f"metrics error {p['name']}: {e}")
        self.check("cluster: app metrics reachable on every pod", ok)
        d = c.deployment(); self.check("cluster: deployment replicas == ready", d["replicas"] == d["ready"], d)
        time.sleep(6); rps = sum(c.metrics(p["name"])["rps"] for p in c.pods() if p["ready"]); self.check("cluster: load generator is sending traffic", rps > 1, f"rps={rps:.1f}")
        # 2. LLM
        try: r = self.llm.chat([{"role": "system", "content": "Reply with JSON only."}, {"role": "user", "content": 'Return {"ok": true}'}]); self.check("llm: returns valid JSON", isinstance(r, dict))
        except Exception as e: self.check("llm: returns valid JSON", False, e); return self.res
        # 3. controller + dashboard
        from .dashboard import serve
        ctl = Controller(c, self.llm, cfg, mode="off", say=lambda *_: None, rag_enabled=self.rag_enabled); serve(ctl, self.port); threading.Thread(target=ctl.run, daemon=True).start()
        t = time.time()
        while ctl.pred.calibrating and time.time() - t < calibrate_timeout: time.sleep(2)
        self.check("predictor calibrated on live healthy data", not ctl.pred.calibrating, f"{len(ctl.pred.resid['lat'])} residuals")
        if ctl.pred.calibrating: ctl.stop = True; return self.res
        # 4. fault injection validation (no remediation): does each fault produce its symptom?
        symptom = {"memleak": lambda tk, thr: max([p["mem_mb"] for p in tk["pods"].values()] or [0]) >= thr["mem"] or any(p["restarts"] > 0 for p in tk["pods"].values()),
                   "cpuhog": lambda tk, thr: max([(p["cpu"] or 0) for p in tk["pods"].values()] or [0]) >= self.cfg["cpu_limit"],
                   "badrelease": lambda tk, thr: tk["err"] > 0.05 or tk["lat"] > cfg["slo_ms"],
                   "surge": lambda tk, thr: tk["stress"] >= 1.0 or tk["lat"] > cfg["slo_ms"]}
        for f in faults:
            ctl.mode = "off"; c.reset(); ctl.pred.clear(); self.healthy_for(ctl); t0 = time.time(); c.inject(f); seen = False
            while time.time() - t0 < 150 and not seen:
                time.sleep(2)
                with ctl.lock: tk = [x for x in ctl.ticks if x["t"] >= t0]
                seen = any(symptom[f](x, ctl.thr) for x in tk)
            self.check(f"fault injection: {f} produces its symptom ({'%.0fs' % (time.time() - t0)})", seen)
        # 5. autonomous remediation + dashboard
        for f in faults:
            ctl.mode = "off"; c.reset(); ctl.pred.clear(); ctl.alarm_q.clear(); self.healthy_for(ctl); ctl.mode = "prove"; n = len(ctl.incidents); c.inject(f)
            got = self.wait_incident(ctl, n, fault_timeout)
            if not self.check(f"autonomy[{f}]: controller raised an incident", got): continue
            inc = ctl.incidents[n]; last = inc["attempts"][-1] if inc["attempts"] else {}; act = (last.get("action") or {}).get("type")
            self.check(f"autonomy[{f}]: agent inspected >=2 tools", len(last.get("tools", [])) >= 2, last.get("tools"))
            self.check(f"autonomy[{f}]: selected an allowed action", act in ALLOWED, act)
            self.check(f"autonomy[{f}]: SPRT verified recovery", inc["outcome"] == "recovered", inc["outcome"])
            self.check(f"autonomy[{f}]: system healthy afterwards", self.healthy_for(ctl, 3, 90))
            self.check(f"autonomy[{f}]: LLM chose the textbook action ({EXPECTED[f]})", act == EXPECTED[f], act, soft=True)
            s = self.state(); kinds = {e["kind"] for e in s["events"]}
            self.check(f"dashboard[{f}]: shows alarm, llm, act, verify events", {"alarm", "llm", "act", "verify"} <= kinds, kinds)
            self.check(f"dashboard[{f}]: shows live ticks and incident count", len(s["ticks"]) > 10 and s["incidents"] >= 1 and s["status"])
        # 6. failed remediation -> undo -> replan -> recovery
        real = ctl.llm; ctl.llm = ForceWrong(real, {"type": "scale_up"}); ctl.mode = "off"; c.reset(); ctl.pred.clear(); ctl.alarm_q.clear(); self.healthy_for(ctl)
        ctl.mode = "prove"; n = len(ctl.incidents); c.inject("memleak"); got = self.wait_incident(ctl, n, fault_timeout + 60); ctl.llm = real
        if self.check("rollback: incident raised for forced-wrong action test", got):
            inc = ctl.incidents[n]; a0 = inc["attempts"][0]
            self.check("rollback: wrong action was detected as not recovered by SPRT", a0.get("verify", {}).get("verdict") in ("degraded", "inconclusive"), a0.get("verify"))
            self.check("rollback: wrong action was undone", "undo" in a0, a0.get("undo"))
            self.check("rollback: replica count restored after undo", c.deployment()["replicas"] == 2 or len(inc["attempts"]) > 1, c.deployment())
            self.check("rollback: agent replanned and recovered on attempt 2", inc["outcome"] == "recovered" and len(inc["attempts"]) >= 2, inc["outcome"], soft=True)
            self.check("rollback: system healthy afterwards", self.healthy_for(ctl, 3, 120))
        # Persistent wrong model must stop at HITL after its only catalogue action has failed.
        ctl.llm = ForceWrong(real, {"type": "scale_up"}, always_wrong=True); ctl.mode = "off"; c.reset(); ctl.pred.clear(); ctl.alarm_q.clear(); self.healthy_for(ctl)
        ctl.mode = "prove"; n = len(ctl.incidents); c.inject("memleak"); got = self.wait_incident(ctl, n, fault_timeout + 90); ctl.llm = real
        if self.check("hitl: forced-always-wrong model raises an incident", got):
            inc = ctl.incidents[n]
            self.check("hitl: repeated failed candidate is never re-executed", len(inc["attempts"]) == 1, len(inc["attempts"]))
            self.check("hitl: incident enters awaiting_human and writes handoff", inc.get("status") == "awaiting_human" and bool(inc.get("handoff_path")) and __import__("os").path.exists(inc.get("handoff_path", "")), inc.get("handoff_path"))
        ctl.stop = True
        return self.res
