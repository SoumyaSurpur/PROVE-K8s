import threading

from prove.controller import Controller


def controller(before=0, after=0):
    ctl = Controller.__new__(Controller)
    ctl.lock = threading.Lock()

    ctl.ticks = [
        {
            "t": 100,
            "restart_counters": {"web-0": before}
        },
        {
            "t": 102,
            "restart_counters": {"web-0": after}
        },
        {
            "t": 104,
            "restart_counters": {"web-0": after}
        }
    ]

    return ctl


def test_native_container_restart():
    ctl = controller(0, 1)
    result = ctl._recovery_attribution(101, [])

    assert result["source"] == "native_container_restart"
    assert result["restart_count_increase"] == 1
    assert result["executed_actions"] == 0


def test_prove_action_observed():
    ctl = controller(0, 0)

    result = ctl._recovery_attribution(
        101, [{"t_acted": 102}]
    )

    assert result["source"] == "prove_action_observed"


def test_mixed_recovery():
    ctl = controller(0, 1)

    result = ctl._recovery_attribution(
        101, [{"t_acted": 102}]
    )

    assert result["source"] == "mixed_or_uncertain"


def test_no_restart_observed():
    ctl = controller(0, 0)
    result = ctl._recovery_attribution(101, [])

    assert result["source"] == "no_restart_observed"


def test_blocked_action_is_not_executed():
    ctl = controller(0, 1)

    result = ctl._recovery_attribution(
        101, [{"action_status": "blocked"}]
    )

    assert result["source"] == "native_container_restart"


def test_previous_restarts_not_counted():
    ctl = controller(3, 3)
    result = ctl._recovery_attribution(101, [])

    assert result["restart_count_increase"] == 0


def test_insufficient_monitoring_evidence():
    ctl = controller()
    ctl.ticks = []

    result = ctl._recovery_attribution(101, [])

    assert result["source"] == "insufficient_evidence"


def test_uncertain_action_execution():
    ctl = controller()

    result = ctl._recovery_attribution(
        101, [{"action_status": "execution_started"}]
    )

    assert result["source"] == "uncertain"
