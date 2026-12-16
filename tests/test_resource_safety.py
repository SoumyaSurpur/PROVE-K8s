import time
import threading
import pytest

from prove.controller import Controller
from prove.config import CFG


def make_controller(mem=40, cpu=0.10, other_cpu=0.10):
    ctl = Controller.__new__(Controller)
    ctl.cfg = dict(CFG)
    ctl.thr = {"mem": CFG["mem_limit_mb"] * CFG["mem_alarm_frac"]}
    ctl.lock = threading.Lock()

    now = time.time()

    ctl.ticks = [
        {
            "t": now - offset,
            "lat": 40,
            "err": 0.0,
            "pods": {
                "web-0": {
                    "mem_mb": mem,
                    "cpu": cpu,
                    "err": 0.0
                },
                "web-1": {
                    "mem_mb": 40,
                    "cpu": other_cpu,
                    "err": 0.0
                }
            }
        }
        for offset in [8, 6, 4, 2, 0]
    ]

    return ctl


def test_healthy_pod_blocks_restart():
    ctl = make_controller()
    allowed, _ = ctl._resource_evidence(
        {"type": "restart_pod", "pod": "web-0"},
        {"replicas": 2}
    )
    assert not allowed


def test_memory_pressure_allows_restart():
    ctl = make_controller(mem=190)
    allowed, _ = ctl._resource_evidence(
        {"type": "restart_pod", "pod": "web-0"},
        {"replicas": 2}
    )
    assert allowed


def test_cpu_pressure_allows_restart():
    ctl = make_controller(cpu=0.29)
    allowed, _ = ctl._resource_evidence(
        {"type": "restart_pod", "pod": "web-0"},
        {"replicas": 2}
    )
    assert allowed


def test_healthy_replicas_block_scaling():
    ctl = make_controller()
    allowed, _ = ctl._resource_evidence(
        {"type": "scale_up"}, {"replicas": 2}
    )
    assert not allowed


def test_distributed_pressure_allows_scaling():
    ctl = make_controller(cpu=0.29, other_cpu=0.28)
    allowed, _ = ctl._resource_evidence(
        {"type": "scale_up"}, {"replicas": 2}
    )
    assert allowed


def test_isolated_cpu_pressure_blocks_scaling():
    ctl = make_controller(cpu=0.29)
    allowed, _ = ctl._resource_evidence(
        {"type": "scale_up"}, {"replicas": 2}
    )
    assert not allowed


def test_stale_metrics_block_restart():
    ctl = make_controller(mem=190)

    for tick in ctl.ticks:
        tick["t"] -= 100

    allowed, _ = ctl._resource_evidence(
        {"type": "restart_pod", "pod": "web-0"},
        {"replicas": 2}
    )
    assert not allowed


def test_missing_replica_metrics_block_scaling():
    ctl = make_controller(cpu=0.29, other_cpu=0.28)

    for tick in ctl.ticks:
        del tick["pods"]["web-1"]

    allowed, _ = ctl._resource_evidence(
        {"type": "scale_up"}, {"replicas": 2}
    )
    assert not allowed


def test_predictive_memory_growth_allows_restart():
    ctl = make_controller()

    for tick, mem in zip(
        ctl.ticks, [100, 110, 120, 130, 140]
    ):
        tick["pods"]["web-0"]["mem_mb"] = mem

    allowed, _ = ctl._resource_evidence(
        {"type": "restart_pod", "pod": "web-0"},
        {"replicas": 2}
    )
    assert allowed


def test_gradual_memory_leak_allows_predictive_restart():
    ctl = make_controller()
    ctl.thr = {"mem": 180.0}

    now = time.time()
    template = ctl.ticks[-1]

    ctl.ticks = [
        {
            **template,
            "t": now - (15 - i) * 2,
            "pods": {
                "web-0": {
                    "mem_mb": 85 + i * 3.5,
                    "cpu": 0.10,
                    "err": 0.0,
                    "sample_age_s": 0.1
                },
                "web-1": {
                    "mem_mb": 26,
                    "cpu": 0.10,
                    "err": 0.0
                }
            }
        }
        for i in range(16)
    ]

    allowed, reason = ctl._resource_evidence(
        {"type": "restart_pod", "pod": "web-0"},
        {"replicas": 2}
    )

    assert allowed
    assert reason == "sustained predictive memory pressure"


def test_flat_memory_does_not_allow_predictive_restart():
    ctl = make_controller(mem=140)
    ctl.thr = {"mem": 180.0}

    allowed, _ = ctl._resource_evidence(
        {"type": "restart_pod", "pod": "web-0"},
        {"replicas": 2}
    )

    assert not allowed
