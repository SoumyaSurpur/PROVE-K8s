import time
import tempfile

from test_candidates_hitl import CandidateHITLTests


ALARM = {
    "series": "cpu:web-0",
    "kind": "cpu",
    "current": 0.301,
    "threshold": 0.285,
    "forecast": 0.31,
    "upper": 0.32,
    "eta_s": 0
}


def prepare(ctl, values, stale=False):
    ctl.ticks.clear()

    now = time.time() - (100 if stale else 0)

    for i, value in enumerate(values):
        ctl.ticks.append({
            "t": now - (len(values) - 1 - i) * 2,
            "pods": {
                "web-0": {
                    "cpu": value,
                    "mem_mb": 26.4,
                    "sample_age_s": 0.1
                }
            },
            "active_alarms": []
        })


def test_persistent_cpu_saturation_detected():
    with tempfile.TemporaryDirectory() as d:
        ctl = CandidateHITLTests().ctl(d)
        prepare(ctl, [0.291, 0.299, 0.301])

        result = ctl._persistent_alarm(ALARM)

        assert result is not None
        assert result["persistent_samples"] == 3
        assert result["series"] == ALARM["series"]


def test_temporary_cpu_spike_ignored():
    with tempfile.TemporaryDirectory() as d:
        ctl = CandidateHITLTests().ctl(d)
        prepare(ctl, [0.12, 0.301, 0.13])

        assert ctl._persistent_alarm(ALARM) is None


def test_stale_cpu_samples_ignored():
    with tempfile.TemporaryDirectory() as d:
        ctl = CandidateHITLTests().ctl(d)
        prepare(ctl, [0.29, 0.30, 0.301], stale=True)

        assert ctl._persistent_alarm(ALARM) is None


def test_human_review_blocks_persistent_replan():
    with tempfile.TemporaryDirectory() as d:
        ctl = CandidateHITLTests().ctl(d)
        prepare(ctl, [0.29, 0.30, 0.301])
        ctl.needs_human = True

        assert ctl._persistent_alarm(ALARM) is None


def test_actual_verification_replans_persistent_cpu():
    with tempfile.TemporaryDirectory() as d:
        ctl = CandidateHITLTests().ctl(d)
        prepare(ctl, [0.29, 0.30, 0.301])

        ctl.warm_signals[ALARM["series"]] = [0.35] * 30
        ctl.cfg["settle_s"] = 2
        ctl.cfg["recovery_timeout_s"] = 5

        result = ctl.verify(ALARM, True)

        assert result["verdict"] == "replan"
        assert result["new_alarm"]["series"] == ALARM["series"]
        assert "persistent same alarm" in result["reason"]
