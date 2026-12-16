import time
import threading

from prove.controller import Controller
from prove.config import CFG


def make_controller(values):
    ctl = Controller.__new__(Controller)
    ctl.cfg = dict(CFG)
    ctl.lock = threading.Lock()

    now = time.time()

    ctl.ticks = [
        {
            "t": now - (len(values) - 1 - i) * 2,
            "pods": {
                "web-0": {
                    "mem_mb": value,
                    "sample_age_s": 0.1
                }
            }
        }
        for i, value in enumerate(values)
    ]

    return ctl


def test_ongoing_memory_leak_detected():
    ctl = make_controller(
        [40, 44, 48, 52, 56, 60, 64, 68]
    )
    assert ctl._ongoing_memory_growth("web-0")


def test_stable_memory_accepted():
    ctl = make_controller(
        [26, 26, 27, 26, 27, 26, 26, 27]
    )
    assert not ctl._ongoing_memory_growth("web-0")


def test_memory_reset_after_restart():
    ctl = make_controller(
        [100, 120, 140, 160, 26, 26, 27, 26, 26]
    )
    assert not ctl._ongoing_memory_growth("web-0")


def test_stale_memory_history_ignored():
    ctl = make_controller(
        [40, 44, 48, 52, 56, 60, 64, 68]
    )

    for tick in ctl.ticks:
        tick["t"] -= 100

    assert not ctl._ongoing_memory_growth("web-0")


def test_temporary_memory_spike_not_persistent():
    ctl = make_controller(
        [26, 26, 45, 26, 27, 26, 26, 27]
    )
    assert not ctl._ongoing_memory_growth("web-0")
