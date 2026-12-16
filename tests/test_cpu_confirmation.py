from prove.predictor import Predictor
from prove.config import CFG


def make_predictor():
    cfg = dict(
        CFG,
        window=5,
        horizon_ticks=5,
        alarm_hits=2
    )

    p = Predictor(cfg, {"cpu": 0.285})
    p.resid["cpu"] = [0.08] * cfg["min_residuals"]
    p.calibrating = False
    return p


def feed(p, values):
    alarms = []
    for value in values:
        alarms.extend(
            p.update({"cpu:web-1": ("cpu", value)})
        )
    return alarms


def test_transient_cpu_spike():
    p = make_predictor()

    alarms = feed(
        p, [0.10, 0.11, 0.10, 0.11,
            0.23, 0.12, 0.10, 0.11]
    )

    assert not alarms


def test_sustained_cpu_growth():
    p = make_predictor()

    alarms = feed(
        p, [0.10, 0.12, 0.14, 0.16,
            0.18, 0.20, 0.22, 0.24]
    )

    assert alarms
    assert alarms[0]["current"] < 0.285


def test_actual_cpu_breach():
    p = make_predictor()

    feed(p, [0.15] * 5)

    alarms = p.update(
        {"cpu:web-1": ("cpu", 0.29)}
    )

    assert alarms
