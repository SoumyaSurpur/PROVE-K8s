import time
from test_rollback_safety import make_controller


def predictive_controller():
    ctl = make_controller()
    now = time.time()

    ctl.ticks = [
        {
            "t": now - (5-i)*2,
            "lat": value,
            "err": 0.0,
            "readiness_ok": True,
            "pods": {
                "web-a": {"sample_age_s": 0.1},
                "web-b": {"sample_age_s": 0.1}
            },
            "active_alarms": []
        }
        for i, value in enumerate(
            [130, 142, 155, 168, 181, 195]
        )
    ]

    ctl.ticks[-1]["active_alarms"] = [{
        "series": "lat",
        "kind": "lat",
        "current": 195,
        "threshold": 250,
        "forecast": 300,
        "upper": 320,
        "eta_s": 9
    }]

    return ctl


def test_predictive_rollback_allowed():
    ctl = predictive_controller()
    allowed, reason = ctl._rollback_evidence({"revision": "10"})
    assert allowed, reason


def test_no_prediction_blocks_rollback():
    ctl = predictive_controller()
    ctl.ticks[-1]["active_alarms"] = []
    allowed, reason = ctl._rollback_evidence({"revision": "10"})
    assert not allowed


def test_flat_latency_blocks_rollback():
    ctl = predictive_controller()
    for tick in ctl.ticks:
        tick["lat"] = 195
    allowed, reason = ctl._rollback_evidence({"revision": "10"})
    assert not allowed


def test_stale_pod_metrics_block_rollback():
    ctl = predictive_controller()
    for tick in ctl.ticks:
        tick["pods"]["web-a"]["sample_age_s"] = 100
    allowed, reason = ctl._rollback_evidence({"revision": "10"})
    assert not allowed


def test_no_revision_change_blocks_predictive_rollback():
    ctl = predictive_controller()
    ctl.rollout["change_observed_at"] = None
    allowed, reason = ctl._rollback_evidence({"revision": "10"})
    assert not allowed


def test_zero_eta_blocks_preventive_rollback():
    ctl = predictive_controller()
    ctl.ticks[-1]["active_alarms"][0]["eta_s"] = 0
    allowed, reason = ctl._rollback_evidence({"revision": "10"})
    assert not allowed


def test_weak_forecast_blocks_rollback():
    ctl = predictive_controller()
    ctl.ticks[-1]["active_alarms"][0]["forecast"] = 220
    allowed, reason = ctl._rollback_evidence({"revision": "10"})
    assert not allowed


def test_pre_rollout_samples_block_rollback():
    ctl = predictive_controller()
    ctl.rollout["change_observed_at"] = time.time() - 3
    allowed, reason = ctl._rollback_evidence({"revision": "10"})
    assert not allowed


def test_revision_mismatch_blocks_predictive_rollback():
    ctl = predictive_controller()
    allowed, reason = ctl._rollback_evidence({"revision": "11"})
    assert not allowed
