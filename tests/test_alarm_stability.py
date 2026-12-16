import pytest
from prove.predictor import Predictor
from prove.config import CFG


def make_predictor(kind, threshold):
    cfg = dict(
        CFG,
        window=5,
        horizon_ticks=15,
        alarm_hits=2
    )

    p = Predictor(cfg, {kind: threshold})
    p.resid[kind] = [threshold * 0.8] * cfg["min_residuals"]
    p.calibrating = False
    return p


@pytest.mark.parametrize("kind,threshold,values", [
    ("cpu", 0.285,
     [0.10, 0.11, 0.12, 0.11, 0.12, 0.13, 0.12]),
    ("lat", 250,
     [25, 30, 35, 30, 35, 40, 35])
])
def test_healthy_fluctuations(kind, threshold, values):
    p = make_predictor(kind, threshold)

    for value in values:
        assert not p.update({kind: (kind, value)})


@pytest.mark.parametrize("kind,threshold", [
    ("cpu", 0.285),
    ("lat", 250)
])
def test_actual_breach(kind, threshold):
    p = make_predictor(kind, threshold)

    for _ in range(5):
        p.update({kind: (kind, threshold * 0.4)})

    alarms = p.update({
        kind: (kind, threshold * 1.05)
    })

    assert alarms


@pytest.mark.parametrize("kind,threshold", [
    ("cpu", 0.285),
    ("lat", 250)
])
def test_sustained_growth(kind, threshold):
    p = make_predictor(kind, threshold)
    alarms = []

    for ratio in [0.3, 0.4, 0.5, 0.6, 0.7, 0.8]:
        alarms.extend(p.update({
            kind: (kind, threshold * ratio)
        }))

    assert alarms
    assert alarms[0]["current"] < threshold
