from prove.controller import Controller


def test_replacement_pod_cpu():
    tick = {
        "pods": {
            "web-new": {"cpu": 0.12},
            "web-other": {"cpu": 0.15}
        }
    }

    ratio = Controller._trigger_ratio(
        None, "cpu:web-deleted", tick, 0.30
    )

    assert ratio == 0.5


def test_replacement_pod_memory():
    tick = {
        "pods": {
            "web-new": {"mem_mb": 40},
            "web-other": {"mem_mb": 60}
        }
    }

    ratio = Controller._trigger_ratio(
        None, "mem:web-deleted", tick, 200
    )

    assert ratio == 0.3


def test_missing_replacement_metrics():
    tick = {
        "pods": {
            "web-new": {"cpu": None}
        }
    }

    assert Controller._trigger_ratio(
        None, "cpu:web-deleted", tick, 0.30
    ) is None


def test_no_replacement_pods():
    assert Controller._trigger_ratio(
        None, "cpu:web-deleted", {"pods": {}}, 0.30
    ) is None
