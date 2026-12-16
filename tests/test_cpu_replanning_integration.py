import tempfile
import time
from unittest.mock import patch

from test_candidates_hitl import CandidateHITLTests, candidate


CPU_ALARM = {
    "series": "cpu:web-0",
    "kind": "cpu",
    "current": 0.301,
    "threshold": 0.285,
    "forecast": 0.31,
    "upper": 0.32,
    "eta_s": 0
}


def prepare(ctl):
    now = time.time()

    for i, tick in enumerate(ctl.ticks):
        tick["t"] = now - (len(ctl.ticks) - 1 - i) * 2
        tick["active_alarms"] = []

        tick["pods"]["web-0"]["cpu"] = 0.301
        tick["pods"]["web-0"]["mem_mb"] = 40
        tick["pods"]["web-0"]["sample_age_s"] = 0.1

        tick["pods"]["web-1"]["cpu"] = 0.08
        tick["pods"]["web-1"]["mem_mb"] = 40
        tick["pods"]["web-1"]["sample_age_s"] = 0.1

    ctl.warm_signals["cpu:web-0"] = [0.3] * 30
    ctl.cfg["settle_s"] = 2
    ctl.cfg["recovery_timeout_s"] = 5


def response(action, diagnosis):
    return {
        "diagnosis": diagnosis,
        "confidence": 0.95,
        "candidates": [candidate(action)],
        "trace": [],
        "rag_chunk_ids": []
    }


def test_persistent_cpu_replans_to_restart():
    with tempfile.TemporaryDirectory() as d:
        ctl = CandidateHITLTests().ctl(d)
        prepare(ctl)

        actual_verify = ctl.verify

        def verify(alarm, interruptible=False):
            if interruptible:
                return actual_verify(alarm, True)

            return {"verdict": "recovered"}

        ctl.verify = verify

        acted = []
        ctl.act = lambda a, *_: acted.append(dict(a))

        responses = [
            response(
                {"type": "none"},
                "Initial observation"
            ),
            response(
                {"type": "restart_pod", "pod": "web-0"},
                "Isolated sustained CPU saturation"
            )
        ]

        with patch(
            "prove.controller.run_agent",
            side_effect=responses
        ) as agent:
            rec = ctl.handle(dict(CPU_ALARM))

        assert rec["outcome"] == "recovered"
        assert rec["persistent_replans"] == 1
        assert len(rec["alarm_transitions"]) == 1

        assert acted == [
            {"type": "restart_pod", "pod": "web-0"}
        ]

        assert agent.call_count == 2
        assert not ctl.needs_human


def test_persistent_replanning_budget_exhaustion():
    with tempfile.TemporaryDirectory() as d:
        ctl = CandidateHITLTests().ctl(d)
        prepare(ctl)

        acted = []
        ctl.act = lambda a, *_: acted.append(dict(a))

        def verify(alarm, interruptible=False):
            assert interruptible

            return {
                "verdict": "replan",
                "new_alarm": dict(CPU_ALARM),
                "reason": "persistent same alarm during verification"
            }

        ctl.verify = verify

        responses = [
            response({"type": "none"}, "Observe"),
            response({"type": "none"}, "Observe again"),
            response({"type": "none"}, "Still observing")
        ]

        with patch(
            "prove.controller.run_agent",
            side_effect=responses
        ) as agent:
            rec = ctl.handle(dict(CPU_ALARM))

        assert rec["outcome"] == "awaiting_human"
        assert rec["persistent_replans"] == 2
        assert ctl.needs_human
        assert agent.call_count == 3
        assert acted == []
