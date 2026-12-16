import time
import tempfile
from unittest.mock import patch

from test_candidates_hitl import CandidateHITLTests, candidate


LATENCY_ALARM = {
    "series": "lat",
    "kind": "lat",
    "current": 100,
    "threshold": 250,
    "forecast": 270,
    "upper": 290,
    "eta_s": 25
}

MEMORY_ALARM = {
    "series": "mem:web-0",
    "kind": "mem",
    "current": 140,
    "threshold": 180,
    "forecast": 190,
    "upper": 200,
    "eta_s": 20
}


def test_competing_memory_alarm_detected():
    with tempfile.TemporaryDirectory() as d:
        ctl = CandidateHITLTests().ctl(d)

        ctl.ticks[-1]["t"] = time.time()
        ctl.ticks[-1]["active_alarms"] = [
            LATENCY_ALARM, MEMORY_ALARM
        ]

        result = ctl._competing_alarm(LATENCY_ALARM)

        assert result is not None
        assert result["series"] == "mem:web-0"


def test_stale_competing_alarm_ignored():
    with tempfile.TemporaryDirectory() as d:
        ctl = CandidateHITLTests().ctl(d)

        ctl.ticks[-1]["t"] = time.time() - 100
        ctl.ticks[-1]["active_alarms"] = [MEMORY_ALARM]

        assert ctl._competing_alarm(LATENCY_ALARM) is None


def test_same_alarm_does_not_interrupt():
    with tempfile.TemporaryDirectory() as d:
        ctl = CandidateHITLTests().ctl(d)

        ctl.ticks[-1]["t"] = time.time()
        ctl.ticks[-1]["active_alarms"] = [LATENCY_ALARM]

        assert ctl._competing_alarm(LATENCY_ALARM) is None


def test_human_review_prevents_replanning():
    with tempfile.TemporaryDirectory() as d:
        ctl = CandidateHITLTests().ctl(d)

        ctl.needs_human = True
        ctl.ticks[-1]["t"] = time.time()
        ctl.ticks[-1]["active_alarms"] = [MEMORY_ALARM]

        assert ctl._competing_alarm(LATENCY_ALARM) is None


def test_actual_verification_interrupts_for_memory():
    with tempfile.TemporaryDirectory() as d:
        ctl = CandidateHITLTests().ctl(d)

        ctl.warm_signals["lat"] = [0.2] * 30
        ctl.cfg["settle_s"] = 2
        ctl.cfg["recovery_timeout_s"] = 5

        ctl.ticks[-1]["t"] = time.time()
        ctl.ticks[-1]["active_alarms"] = [MEMORY_ALARM]

        started = time.monotonic()

        result = ctl.verify(LATENCY_ALARM, True)

        assert result["verdict"] == "replan"
        assert result["new_alarm"]["series"] == "mem:web-0"
        assert time.monotonic() - started < 2


def test_latency_incident_replans_to_memory_restart():
    with tempfile.TemporaryDirectory() as d:
        ctl = CandidateHITLTests().ctl(d)

        ctl.warm_signals["lat"] = [0.2] * 30
        ctl.cfg["settle_s"] = 2
        ctl.cfg["recovery_timeout_s"] = 5

        ctl.ticks[-1]["t"] = time.time()
        ctl.ticks[-1]["active_alarms"] = [MEMORY_ALARM]

        actual_verify = ctl.verify

        def verify(alarm, interruptible=False):
            if interruptible:
                return actual_verify(alarm, True)

            return {"verdict": "recovered"}

        ctl.verify = verify

        ctl.gate = lambda a: (
            (False, "agent chose no action")
            if a["type"] == "none"
            else (True, "supported memory pressure")
        )

        acted = []
        ctl.act = lambda a, *_: acted.append(dict(a))

        responses = [
            {
                "diagnosis": "Initial latency disturbance",
                "confidence": 0.95,
                "candidates": [
                    candidate({"type": "none"})
                ],
                "trace": [],
                "rag_chunk_ids": []
            },
            {
                "diagnosis": "Sustained memory pressure",
                "confidence": 0.95,
                "candidates": [
                    candidate({
                        "type": "restart_pod",
                        "pod": "web-0"
                    })
                ],
                "trace": [],
                "rag_chunk_ids": []
            }
        ]

        with patch(
            "prove.controller.run_agent",
            side_effect=responses
        ) as agent:
            rec = ctl.handle(dict(LATENCY_ALARM))

        assert rec["outcome"] == "recovered"
        assert len(rec["alarm_transitions"]) == 1
        assert rec["alarm"]["series"] == "lat"
        assert rec["active_alarm"]["series"] == "mem:web-0"

        assert acted == [
            {"type": "restart_pod", "pod": "web-0"}
        ]

        assert agent.call_count == 2

        second_request = agent.call_args_list[1].args[1]

        assert second_request["alarm"]["kind"] == "mem"
