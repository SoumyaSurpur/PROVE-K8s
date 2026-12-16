import tempfile
from unittest.mock import patch

from test_candidates_hitl import CandidateHITLTests, candidate


def response(*actions):
    return {
        "diagnosis": "simulated resource pressure",
        "confidence": 0.95,
        "candidates": [candidate(a) for a in actions],
        "trace": [],
        "rag_chunk_ids": []
    }


def alarm():
    return {
        "kind": "mem",
        "series": "mem:web-0",
        "current": 140,
        "threshold": 180,
        "eta_s": 20
    }


def test_blocked_restart_can_be_reconsidered():
    with tempfile.TemporaryDirectory() as d:
        ctl = CandidateHITLTests().ctl(d)

        action = {"type": "restart_pod", "pod": "web-0"}
        decisions = iter([
            (False, "insufficient current evidence"),
            (True, "fresh evidence supports restart")
        ])

        ctl.gate = lambda a: next(decisions)
        ctl.verify = lambda *_: {"verdict": "recovered"}

        acted = []
        ctl.act = lambda a, *_: acted.append(dict(a))

        with patch(
            "prove.controller.run_agent",
            side_effect=[response(action), response(action)]
        ) as agent:
            rec = ctl.handle(alarm())

        assert rec["outcome"] == "recovered"
        assert len(acted) == 1
        assert agent.call_count == 2

        assert [
            a["action_status"] for a in rec["attempts"]
        ] == ["blocked", "recovered"]


def test_executed_failed_restart_is_not_repeated():
    with tempfile.TemporaryDirectory() as d:
        ctl = CandidateHITLTests().ctl(d)

        action = {"type": "restart_pod", "pod": "web-0"}

        ctl.gate = lambda a: (True, "approved")
        ctl.verify = lambda *_: {"verdict": "degraded"}
        ctl.undo = lambda *_: {"verified": True}

        acted = []
        ctl.act = lambda a, *_: acted.append(dict(a))

        with patch(
            "prove.controller.run_agent",
            return_value=response(action)
        ):
            rec = ctl.handle(alarm())

        assert len(acted) == 1
        assert rec["status"] == "awaiting_human"
        assert rec["attempts"][0]["action_status"] == "executed_failed"


def test_replanning_refreshes_evidence():
    with tempfile.TemporaryDirectory() as d:
        ctl = CandidateHITLTests().ctl(d)

        action = {"type": "restart_pod", "pod": "web-0"}

        summaries = []

        def evidence(*_):
            result = {"sample": len(summaries) + 1}
            summaries.append(result)
            return result

        ctl.evidence_summary = evidence

        decisions = iter([
            (False, "insufficient evidence"),
            (True, "updated evidence")
        ])

        ctl.gate = lambda a: next(decisions)
        ctl.verify = lambda *_: {"verdict": "recovered"}

        with patch(
            "prove.controller.run_agent",
            return_value=response(action)
        ) as agent:
            rec = ctl.handle(alarm())

        assert rec["outcome"] == "recovered"

        first = agent.call_args_list[0].args[1]
        second = agent.call_args_list[1].args[1]

        assert (
            first["evidence_summary"]["sample"]
            < second["evidence_summary"]["sample"]
        )
