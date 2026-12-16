import pytest

from test_core import Scripted
from prove.agent import run_agent
from prove.config import CFG
from prove.llm import LLMError


FINAL = {
    "diagnosis": "Resource pressure",
    "confidence": 0.9,
    "candidates": [{
        "action": {"type": "scale_up"},
        "rationale": "Resource pressure",
        "expected_effect": "Improve capacity"
    }]
}


def tools(metrics=None, pods=None):
    return {
        "metrics": lambda a: (
            {"cpu": 0.29} if metrics is None else metrics
        ),
        "pods": lambda a: (
            [{"name": "web-0", "ready": True}]
            if pods is None else pods
        ),
        "events": lambda a: {"events": []},
        "logs": lambda a: {"logs": []}
    }


def test_required_tools_allow_decision():
    llm = Scripted([
        {"tool": "metrics"},
        {"tool": "pods"},
        FINAL
    ])

    result = run_agent(llm, {"alarm": {}}, tools(), CFG)

    assert result["candidates"][0]["action"]["type"] == "scale_up"


def test_events_and_logs_not_sufficient():
    llm = Scripted([
        {"tool": "events"},
        {"tool": "logs"}
    ] + [FINAL] * 20)

    with pytest.raises(LLMError):
        run_agent(llm, {"alarm": {}}, tools(), CFG)


def test_missing_pods_blocks_decision():
    llm = Scripted([
        {"tool": "metrics"}
    ] + [FINAL] * 20)

    with pytest.raises(LLMError):
        run_agent(llm, {"alarm": {}}, tools(), CFG)


def test_unavailable_metrics_blocks_decision():
    llm = Scripted([
        {"tool": "metrics"},
        {"tool": "pods"}
    ] + [FINAL] * 20)

    with pytest.raises(LLMError):
        run_agent(
            llm,
            {"alarm": {}},
            tools(metrics={"unavailable": True}),
            CFG
        )


def test_empty_pods_blocks_decision():
    llm = Scripted([
        {"tool": "metrics"},
        {"tool": "pods"}
    ] + [FINAL] * 20)

    with pytest.raises(LLMError):
        run_agent(
            llm,
            {"alarm": {}},
            tools(pods=[]),
            CFG
        )
