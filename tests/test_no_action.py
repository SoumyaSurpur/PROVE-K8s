import pytest
import prove.controller as controller_module

from prove.controller import Controller
from prove.config import CFG


@pytest.mark.parametrize("verdict,expected,needs_human", [
    ("recovered", "resolved_without_action", False),
    ("degraded", "awaiting_human", True),
    ("inconclusive", "awaiting_human", True)
])
def test_no_action_decision(
    tmp_path, monkeypatch, verdict, expected, needs_human
):
    llm = type("FakeLLM", (), {"calls": []})()

    ctl = Controller(
        None, llm,
        dict(CFG, state_dir=str(tmp_path)),
        say=lambda *_: None,
        rag_enabled=False
    )

    response = {
        "diagnosis": "No immediate repair recommended",
        "confidence": 0.95,
        "candidates": [{
            "action": {"type": "none"},
            "rationale": "Inspect service stability",
            "expected_effect": "Avoid unnecessary intervention"
        }],
        "trace": [],
        "rag_chunk_ids": []
    }

    monkeypatch.setattr(
        controller_module, "run_agent",
        lambda *a, **k: response
    )

    ctl.evidence_summary = lambda *_: {}
    ctl.tools = lambda: {}

    verified = []
    acted = []

    def verify(alarm, interruptible=False):
        verified.append(alarm)
        return {"verdict": verdict}

    ctl.verify = verify
    ctl.act = lambda *a: acted.append(a)

    rec = ctl.handle({
        "kind": "cpu",
        "series": "cpu:web-1",
        "current": 0.18,
        "threshold": 0.285,
        "eta_s": 25
    })

    assert rec["outcome"] == expected
    assert ctl.needs_human == needs_human
    assert len(verified) == 1
    assert not acted
    assert not ctl.busy

    if not needs_human:
        assert ctl.status == "watching"
        assert rec["final_action"]["type"] == "none"
