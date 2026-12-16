"""Report BM25 top-1 runbook relevance on six labelled fault descriptions."""
import json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from prove.retrieval import RunbookRetriever

CASES = {
    "memory_leak.md": "one pod memory rising RSS steady slope sibling flat memory leak",
    "cpu_saturation.md": "one hot pod CPU saturation throttling CPU limit busy threads",
    "bad_release.md": "latency jump all pods immediately after deployment revision HTTP 500 bad release",
    "traffic_surge.md": "request rate increase all pods hot no rollout insufficient capacity traffic surge",
    "oomkilled.md": "container terminated OOMKilled restart count increased after memory limit exceeded lastState reason",
    "readiness_crashloop.md": "Pod not Ready CrashLoopBackOff readiness probe failing fewer ready replicas",
}

if __name__ == "__main__":
    retriever = RunbookRetriever(os.path.join(os.path.dirname(__file__), "..", "runbooks"))
    rows = []
    for expected, query in CASES.items():
        top = retriever.retrieve(query, 3)["chunks"]
        actual = top[0]["filename"] if top else None
        rows.append({"expected": expected, "ranked_first": actual, "correct": actual == expected})
    print(json.dumps({"method": "BM25", "fixture_count": len(rows), "top1_correct": sum(x["correct"] for x in rows),
                      "results": rows}, indent=2, sort_keys=True))
