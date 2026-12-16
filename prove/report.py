"""Turns results/bench.csv (+ incidents.jsonl) into results/REPORT.md with means and 95% bootstrap CIs."""
import csv, json, os, random, statistics, sys, time

def ci(xs, n=2000, seed=1):
    if len(xs) < 2: return (None, None)
    r = random.Random(seed); ms = sorted(statistics.mean(r.choices(xs, k=len(xs))) for _ in range(n))
    return ms[int(.025 * n)], ms[int(.975 * n) - 1]
def f(x): return "-" if x is None else f"{x:.1f}"
def num(v): return float(v) if v not in ("", None, "None") else None

def build(results_dir="results"):
    rows = list(csv.DictReader(open(os.path.join(results_dir, "bench.csv"))))
    if not rows: raise SystemExit("bench.csv is empty")
    out = ["# PROVE live - experiment report", "", f"Generated {time.strftime('%Y-%m-%d %H:%M')} from `bench.csv` ({len(rows)} episodes).",
           f"Backend: **{rows[0].get('backend','?')}**, LLM: **{rows[0].get('model','?')}**.", ""]
    if rows[0].get("backend") == "local": out += ["> WARNING: backend is local processes, not Kubernetes. Do not present these as cluster results.", ""]
    modes = sorted({r["mode"] for r in rows}); faults = sorted({r["fault"] for r in rows})
    out += ["## Seconds spent in SLO violation after injection (lower is better)", "", "| fault | " + " | ".join(f"{m} (mean [95% CI], n)" for m in modes) + " |", "|---|" + "---|" * len(modes)]
    for fl in faults:
        cells = []
        for m in modes:
            xs = [num(r["violation_s"]) for r in rows if r["mode"] == m and r["fault"] == fl]
            lo, hi = ci(xs); cells.append(f"{f(statistics.mean(xs))} [{f(lo)}, {f(hi)}] n={len(xs)}" if xs else "-")
        out.append(f"| {fl} | " + " | ".join(cells) + " |")
    out += ["", "## Overall by mode", "", "| mode | episodes | mean violation s | recovered | mean time-to-fix s | mean lead before first violation s | candidates tried | HITL rate | mean LLM latency s | mean prompt/output tokens | mean estimated cost USD |", "|---|---|---|---|---|---|---:|---:|---:|---:|---:|"]
    for m in modes:
        rs = [r for r in rows if r["mode"] == m]; v = [num(r["violation_s"]) for r in rs]; fx = [num(r["t_fix_s"]) for r in rs if num(r["t_fix_s"]) is not None]
        ld = [num(r["lead_s"]) for r in rs if num(r["lead_s"]) is not None]
        tried = [num(r.get("candidates_tried")) or 0 for r in rs]; latency = [num(r.get("llm_latency_s")) for r in rs]; latency = [x for x in latency if x is not None]
        tokens = [num(r.get("prompt_tokens")) or 0 for r in rs]; output_tokens = [num(r.get("output_tokens")) or 0 for r in rs]
        costs = [num(r.get("estimated_cost_usd")) for r in rs]; costs = [x for x in costs if x is not None]
        out.append(f"| {m} | {len(rs)} | {f(statistics.mean(v))} | {sum(r['outcome']=='recovered' for r in rs)}/{len(rs)} | {f(statistics.mean(fx)) if fx else '-'} | {f(statistics.mean(ld)) if ld else '-'} | {statistics.mean(tried):.1f} | {sum(str(r.get('hitl','')).lower()=='true' for r in rs)}/{len(rs)} | {f(statistics.mean(latency)) if latency else '-'} | {statistics.mean(tokens):.0f}/{statistics.mean(output_tokens):.0f} | {f(statistics.mean(costs)) if costs else '-'} |")
    out += ["", "Lead = first-violation time minus alarm time. Positive = the alarm came before users were hurt. `off` mode takes no action.", ""]
    acts = {}
    for r in rows:
        if r["mode"] != "off": acts.setdefault((r["fault"], r["action"]), 0); acts[(r["fault"], r["action"])] += 1
    out += ["## Actions chosen by the LLM", "", "| fault | action | count |", "|---|---|---|"] + [f"| {a} | `{b}` | {n} |" for (a, b), n in sorted(acts.items())] + [""]
    ip = os.path.join(results_dir, "incidents.jsonl")
    if os.path.exists(ip):
        inc = [json.loads(l) for l in open(ip)]; calls = [c for i in inc for c in i.get("llm_calls", []) if c.get("seconds") is not None]
        undone = sum(1 for i in inc for a in i["attempts"] if "undo" in a)
        out += ["## LLM and safety statistics", "", f"- incident records: {len(inc)}; awaiting human review: {sum(i.get('status') == 'awaiting_human' or i.get('outcome') == 'awaiting_human' for i in inc)}",
                f"- actions undone after a failed SPRT verification: {undone}",
                f"- LLM calls logged: {len(calls)}; mean latency {statistics.mean(c['seconds'] for c in calls):.1f} s" if calls else "- no LLM latency data", ""]
    out += ["## How to read this", "- Small n gives wide intervals. Overlapping intervals mean no demonstrated difference.",
            "- A bad release is a step change; prediction cannot help there, only fast detection.", "- Report these numbers as they are, including any fault where prove is not better."]
    p = os.path.join(results_dir, "REPORT.md"); open(p, "w").write("\n".join(out) + "\n"); return p

if __name__ == "__main__": print(build(sys.argv[1] if len(sys.argv) > 1 else "results"))
