from prove.controller import Controller
from prove.config import CFG


def make_controller(directory):
    return Controller(
        None, None,
        dict(CFG, state_dir=str(directory)),
        say=lambda *_: None
    )


def test_human_review_survives_restart(tmp_path):
    c = make_controller(tmp_path)

    rec = {
        "incident_id": "test-001",
        "alarm": {"kind": "cpu"},
        "attempts": []
    }

    c._handoff(rec, "test escalation")

    restarted = make_controller(tmp_path)

    assert restarted.needs_human
    assert restarted.handoff == "test-001"
    assert restarted.awaiting_record["incident_id"] == "test-001"


def test_dismissal_survives_restart(tmp_path):
    c = make_controller(tmp_path)

    c._handoff({
        "incident_id": "test-002",
        "alarm": {"kind": "cpu"},
        "attempts": []
    }, "test escalation")

    assert c.dismiss("test-002")["ok"]

    restarted = make_controller(tmp_path)

    assert not restarted.needs_human
    assert restarted.handoff is None


def test_wrong_incident_cannot_clear_review(tmp_path):
    c = make_controller(tmp_path)

    c._handoff({
        "incident_id": "test-003",
        "alarm": {"kind": "cpu"},
        "attempts": []
    }, "test escalation")

    assert not c.dismiss("wrong-id")["ok"]

    restarted = make_controller(tmp_path)

    assert restarted.needs_human
    assert restarted.handoff == "test-003"
