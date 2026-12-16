import time
import threading
import pytest

from prove.controller import Controller
from prove.config import CFG


def make_controller():
    ctl = Controller.__new__(Controller)
    ctl.cfg = dict(CFG)
    ctl.lock = threading.Lock()

    now = time.time()

    ctl.rollout = {
        "revision": "10",
        "previous_revision": "9",
        "change_observed_at": now - 60
    }

    ctl.observe_deployment = lambda: None

    ctl.ticks = [
        {
            "t": now - offset,
            "lat": 40,
            "err": 0.0,
            "readiness_ok": True
        }
        for offset in [4, 2, 0]
    ]

    return ctl


def test_healthy_deployment_blocks_rollback():
    ctl = make_controller()
    allowed, reason = ctl._rollback_evidence({"revision": "10"})
    assert not allowed


def test_degraded_deployment_allows_rollback():
    ctl = make_controller()

    for tick in ctl.ticks:
        tick["lat"] = 500

    allowed, reason = ctl._rollback_evidence({"revision": "10"})
    assert allowed


def test_stale_metrics_block_rollback():
    ctl = make_controller()

    for tick in ctl.ticks:
        tick["t"] -= 100
        tick["lat"] = 500

    allowed, reason = ctl._rollback_evidence({"revision": "10"})
    assert not allowed


def test_no_revision_change_blocks_rollback():
    ctl = make_controller()
    ctl.rollout["change_observed_at"] = None

    for tick in ctl.ticks:
        tick["lat"] = 500

    allowed, reason = ctl._rollback_evidence({"revision": "10"})
    assert not allowed


def test_revision_mismatch_blocks_rollback():
    ctl = make_controller()

    for tick in ctl.ticks:
        tick["lat"] = 500

    allowed, reason = ctl._rollback_evidence({"revision": "11"})
    assert not allowed


def test_single_latency_spike_blocks_rollback():
    ctl = make_controller()
    ctl.ticks[-1]["lat"] = 500

    allowed, reason = ctl._rollback_evidence({"revision": "10"})
    assert not allowed


def test_old_revision_change_blocks_rollback():
    ctl = make_controller()
    ctl.rollout["change_observed_at"] = time.time() - 600

    for tick in ctl.ticks:
        tick["lat"] = 500

    allowed, reason = ctl._rollback_evidence({"revision": "10"})
    assert not allowed
