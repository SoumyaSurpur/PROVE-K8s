import pytest
from prove.controller import Controller


def controller():
    c = Controller.__new__(Controller)
    c.thr = {"cpu": 0.285, "mem": 180, "lat": 250}
    return c


def healthy_tick():
    return {
        "expected_replicas": 2,
        "inventory_count": 2,
        "ready": 2,
        "readiness_ok": True,
        "bad_release": False,
        "lat": 25,
        "err": 0,
        "pods": {
            "web-1": {"cpu": 0.12, "mem_mb": 30},
            "web-2": {"cpu": 0.15, "mem_mb": 35}
        }
    }


def test_healthy_deployment():
    assert controller()._deployment_healthy(healthy_tick())


@pytest.mark.parametrize("field,value", [
    ("ready", 1),
    ("inventory_count", 1),
    ("expected_replicas", None),
    ("lat", 300),
    ("err", 0.10),
    ("bad_release", True),
    ("readiness_ok", False)
])
def test_unhealthy_deployment(field, value):
    tick = healthy_tick()
    tick[field] = value
    assert not controller()._deployment_healthy(tick)


@pytest.mark.parametrize("metric,value", [
    ("cpu", 0.29),
    ("mem_mb", 190),
    ("cpu", None),
    ("mem_mb", None)
])
def test_unhealthy_resource(metric, value):
    tick = healthy_tick()
    tick["pods"]["web-2"][metric] = value
    assert not controller()._deployment_healthy(tick)


def test_missing_pod_metrics():
    tick = healthy_tick()
    del tick["pods"]["web-2"]
    assert not controller()._deployment_healthy(tick)
