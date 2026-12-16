#!/usr/bin/env python3
"""PROVE live. Commands: setup | smoke | run | inject | bench | teardown"""
import argparse, csv, json, os, shutil, subprocess, sys, threading, time
import urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from prove.config import CFG
from prove.cluster import KubectlCluster, LocalCluster
from prove.llm import OpenAICompatibleLLM, PROVIDER_BASE_URLS
from prove.controller import Controller
from prove.dashboard import serve
ROOT = os.path.dirname(os.path.abspath(__file__)); FAULTS = ["memleak", "cpuhog", "badrelease", "surge"]

def sh(*a, **k):
    print("$", " ".join(a)); subprocess.run(a, check=True, **k)

def need(*tools):
    miss = [t for t in tools if not shutil.which(t)]
    if miss: sys.exit("Missing tools on PATH: " + ", ".join(miss) + " (see README)")

def make_cluster(a):
    if a.local: return LocalCluster(CFG)
    need("kubectl"); return KubectlCluster(CFG, context=a.context)

def cmd_setup(a):
    need("docker", "kind", "kubectl")
    if "prove" in subprocess.run(["kind", "get", "clusters"], capture_output=True, text=True).stdout.split():
        print("kind cluster 'prove' already exists - reusing it")
    else: sh("kind", "create", "cluster", "--name", "prove")
    sh("docker", "build", "-t", "prove-web:1", os.path.join(ROOT, "app"))
    sh("kind", "load", "docker-image", "prove-web:1", "--name", "prove")
    sh("kubectl", "--context", "kind-prove", "apply", "-f", os.path.join(ROOT, "k8s", "app.yaml"))
    for d in ("web", "loadgen"): sh("kubectl", "--context", "kind-prove", "-n", "prove", "rollout", "status", f"deploy/{d}", "--timeout=180s")
    print("\nCluster ready. Next: python run.py smoke   then   python run.py run")

def cmd_teardown(a): sh("kind", "delete", "cluster", "--name", "prove")

def llm_from(a):
    cfg = dict(CFG)
    cfg["provider"] = a.provider or os.environ.get("LLM_PROVIDER", CFG["provider"])
    cfg["base_url"] = a.base_url or os.environ.get("LLM_BASE_URL") or PROVIDER_BASE_URLS.get(cfg["provider"], "")
    cfg["model"] = a.model or os.environ.get("LLM_MODEL") or (CFG["model"] if cfg["provider"] == "grok" else "")
    return OpenAICompatibleLLM(cfg), cfg

def cmd_smoke(a):
    llm, cfg = llm_from(a); r = llm.chat([{"role": "system", "content": "Reply with JSON only."}, {"role": "user", "content": 'Return {"tool":"metrics","args":{}}'}])
    call = llm.calls[-1]
    print("Online model reachable. Provider:", llm.provider, "model:", llm.model, "| latency", call["seconds"],
          "s, prompt/output tokens", call["prompt_tokens"], "/", call["output_tokens"],
          "| estimated cost USD", call["estimated_cost_usd"])
    if a.local or a.context or shutil.which("kubectl"):
        try: cl = make_cluster(a); print("Cluster pods:", [p["name"] for p in cl.pods()]); print("Sample metrics:", cl.metrics(cl.pods()[0]["name"]))
        except Exception as e: print("Cluster check failed:", e)

def build(a):
    cl = make_cluster(a); llm, cfg = llm_from(a); ctl = Controller(cl, llm, cfg, mode=a.mode, rag_enabled=a.rag); return cl, ctl

def cmd_run(a):
    cl, ctl = build(a); serve(ctl, a.port)
    print(f"Dashboard: http://127.0.0.1:{a.port}   mode={a.mode}   model={ctl.llm.model}\nWarm-up takes about 2 minutes (the predictor calibrates on live healthy data). Ctrl-C to stop.")
    if a.auto_inject:
        f, delay = a.auto_inject.split(":"); threading.Timer(float(delay), lambda: (ctl.log("inject", f"injecting fault {f}"), cl.inject(f))).start()
    try: ctl.run()
    except KeyboardInterrupt: pass
    finally:
        ctl.stop = True
        if a.local: cl.close()

def cmd_verify(a):
    from prove.acceptance import Suite
    cl = make_cluster(a); llm, cfg = llm_from(a); suite = Suite(cl, llm, cfg, a.port, rag_enabled=a.rag)
    res = suite.run(a.faults.split(","))
    hard = [r for r in res if not r["ok"] and not r["soft"]]; soft = [r for r in res if not r["ok"] and r["soft"]]
    os.makedirs(CFG["state_dir"], exist_ok=True); json.dump({"time": time.strftime("%F %T"), "backend": "local" if a.local else "kubernetes", "model": llm.model, "results": res}, open(os.path.join(CFG["state_dir"], "verify_report.json"), "w"), indent=1)
    print(f"\n{len(res)-len(hard)-len(soft)}/{len(res)} passed, {len(hard)} HARD failures, {len(soft)} soft warnings -> results/verify_report.json")
    if a.local: cl.close()
    sys.exit(1 if hard else 0)

def cmd_inject(a):
    cl = make_cluster(a); cl.inject(a.fault); print("injected", a.fault)

def ctl_post(port, endpoint, payload):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/{endpoint}", data=json.dumps(payload).encode(), headers={"Content-Type":"application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=120) as r: return json.loads(r.read())

def cmd_dismiss(a):
    print(ctl_post(a.port, "dismiss", {"incident_id": a.incident_id}))

def cmd_approve(a):
    try: selected = int(a.candidate)
    except ValueError:
        selected = json.loads(a.candidate)
    if isinstance(selected, int):
        with urllib.request.urlopen(f"http://127.0.0.1:{a.port}/state", timeout=5) as r: state = json.loads(r.read())
        if not state.get("needs_human") or state.get("handoff") != a.incident_id: sys.exit("That incident is not awaiting review in the live controller")
        try: action = state["candidates"][selected]["action"]
        except (IndexError, KeyError): sys.exit("Candidate index is not available")
    else: action = selected
    result = ctl_post(a.port, "approve", {"incident_id": a.incident_id, "action": action}); print(result)
    if not result.get("ok"): sys.exit(1)

def cmd_bench(a):
    cl, initial = build(a)
    session = str(time.time_ns())
    trial_root = os.path.join(CFG["state_dir"], "bench_trials", session)
    os.makedirs(trial_root, exist_ok=True)
    rows = []; out = os.path.join(CFG["state_dir"], "bench.csv")
    for mode in a.modes.split(","):
        for fault in a.faults.split(","):
            for rep in range(a.reps):
                cl.reset()
                trial_dir = os.path.join(
                    trial_root, f"{mode}_{fault}_{rep}"
                )
                cfg = dict(CFG, state_dir=trial_dir)
                ctl = Controller(
                    cl, initial.llm, cfg,
                    mode="off", rag_enabled=a.rag
                )
                worker = threading.Thread(
                    target=ctl.run, daemon=True
                )
                worker.start()

                deadline = time.monotonic() + 300
                while ctl.pred.calibrating:
                    if time.monotonic() >= deadline:
                        ctl.stop = True
                        worker.join(timeout=30)
                        raise RuntimeError("Benchmark calibration timed out")
                    time.sleep(2)

                time.sleep(a.settle)
                ctl.alarm_q.clear()
                ctl.mode = mode; n_inc = len(ctl.incidents); t0 = time.time(); ctl.log("bench", f"mode={mode} fault={fault} rep={rep}"); cl.inject(fault)
                end = None
                while time.time() - t0 < a.timeout:
                    time.sleep(2)
                    if len(ctl.incidents) > n_inc and end is None: end = time.time()
                    if end and time.time() - end > 25: break
                ctl.mode = "off"
                ctl.stop = True
                worker.join(timeout=180)

                if worker.is_alive() or ctl.busy:
                    raise RuntimeError(
                        "Previous trial did not stop safely"
                    )

                with ctl.lock: tk = [t for t in ctl.ticks if t["t"] >= t0]
                viol = [t for t in tk if t["violation"]]; inc = ctl.incidents[n_inc] if len(ctl.incidents) > n_inc else None
                row = {"backend": "local" if a.local else "kubernetes", "model": ctl.llm.model, "mode": mode, "fault": fault, "rep": rep, "violation_s": len(viol) * CFG["tick_s"],
                       "t_first_violation": round(viol[0]["t"] - t0, 1) if viol else None,
                       "t_alarm": round(inc["t_alarm"] - t0, 1) if inc else None,
                       "lead_s": round(viol[0]["t"] - inc["t_alarm"], 1) if (viol and inc) else None,
                       "outcome": inc["outcome"] if inc else "no incident",
                       "recovery_source": (inc or {}).get(
                           "recovery_attribution", {}
                       ).get("source", "unknown"),
                       "observed_container_restarts": (inc or {}).get(
                           "recovery_attribution", {}
                       ).get("restart_count_increase"),
                       "executed_actions": (inc or {}).get(
                           "recovery_attribution", {}
                       ).get("executed_actions"),
                       "prove_verified_recovery": bool(
                           inc and inc["outcome"] == "recovered"
                           and inc.get("recovery_attribution", {}).get(
                               "source"
                           ) == "prove_action_observed"
                       ),
                       "action": json.dumps(inc["attempts"][-1]["action"]) if inc and inc["attempts"] else "",
                       "t_fix_s": round(inc["t_end"] - t0, 1)
                       if inc and inc["outcome"] == "recovered" else None,
                       "candidates_tried": len(inc.get("attempts", [])) if inc else 0,
                       "hitl": bool(inc and inc.get("status") == "awaiting_human"),
                       "llm_latency_s": round(sum(c.get("seconds", 0) for c in (inc or {}).get("llm_calls", [])), 3),
                       "prompt_tokens": sum(c.get("prompt_tokens", 0) or 0 for c in (inc or {}).get("llm_calls", [])),
                       "output_tokens": sum(c.get("output_tokens", 0) or 0 for c in (inc or {}).get("llm_calls", [])),
                       "estimated_cost_usd": sum(c.get("estimated_cost_usd", 0) or 0 for c in (inc or {}).get("llm_calls", []))}
                rows.append(row); print(row)
                with open(out, "w", newline="") as f: w = csv.DictWriter(f, rows[0].keys()); w.writeheader(); w.writerows(rows)
    ctl.stop = True
    if a.local: cl.close()
    from prove import report; print("\nSaved", out, "and", report.build(CFG["state_dir"]))
    for mode in a.modes.split(","):
        r = [x for x in rows if x["mode"] == mode]
        if r: print(f"{mode:9s} mean violation {sum(x['violation_s'] for x in r)/len(r):6.1f}s | recovered {sum(x['prove_verified_recovery'] for x in r)}/{len(r)}")

if __name__ == "__main__":
    p = argparse.ArgumentParser(); sub = p.add_subparsers(dest="cmd", required=True)
    for name, fn in [("setup", cmd_setup), ("teardown", cmd_teardown), ("smoke", cmd_smoke), ("run", cmd_run), ("inject", cmd_inject), ("bench", cmd_bench), ("verify", cmd_verify), ("approve", cmd_approve), ("dismiss", cmd_dismiss)]:
        s = sub.add_parser(name); s.set_defaults(fn=fn)
        s.add_argument("--local", action="store_true", help="use local processes instead of Kubernetes (testing only)")
        s.add_argument("--context", default="kind-prove"); s.add_argument("--provider", choices=["openai", "gemini", "grok", "custom"])
        s.add_argument("--model"); s.add_argument("--base-url")
        rg = s.add_mutually_exclusive_group(); rg.add_argument("--rag", dest="rag", action="store_true"); rg.add_argument("--no-rag", dest="rag", action="store_false"); s.set_defaults(rag=True)
        s.add_argument("--mode", default="prove", choices=["prove", "reactive", "off"]); s.add_argument("--port", type=int, default=8501)
        if name == "run": s.add_argument("--auto-inject", help="fault:delay_seconds, e.g. memleak:150")
        if name == "inject": s.add_argument("fault", choices=FAULTS + ["badrelease_gradual"])
        if name in ("approve", "dismiss"):
            s.add_argument("incident_id"); s.add_argument("candidate", help="candidate index or JSON catalogue action") if name == "approve" else None
        if name == "verify": s.add_argument("--faults", default=",".join(FAULTS))
        if name == "bench":
            s.add_argument("--modes", default="prove,reactive,off"); s.add_argument("--faults", default=",".join(FAULTS))
            s.add_argument("--reps", type=int, default=5); s.add_argument("--timeout", type=int, default=200); s.add_argument("--settle", type=int, default=20)
    a = p.parse_args(); a.fn(a)
