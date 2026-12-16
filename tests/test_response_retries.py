import json
import pytest

from unittest.mock import patch
from prove.llm import OpenAICompatibleLLM, LLMResponseError


class FakeResponse:
    def __init__(self, content):
        self.content = content

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps({
            "choices": [{
                "message": {"content": self.content}
            }],
            "usage": {}
        }).encode()


def make_client(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "test-key")

    return OpenAICompatibleLLM({
        "provider": "gemini",
        "model": "gemini-3.1-flash-lite",
        "llm_retries": 2,
        "llm_backoff_s": 0
    })


@pytest.mark.parametrize("invalid", [
    None,
    "",
    "invalid JSON",
    "[]",
    123
])
def test_invalid_response_then_valid(monkeypatch, invalid):
    client = make_client(monkeypatch)

    with patch("urllib.request.urlopen", side_effect=[
        FakeResponse(invalid),
        FakeResponse('{"ok": true}')
    ]) as mocked:

        result = client.chat([
            {"role": "user", "content": "test"}
        ])

        assert result == {"ok": True}
        assert mocked.call_count == 2


def test_persistent_invalid_response(monkeypatch):
    client = make_client(monkeypatch)

    with patch("urllib.request.urlopen", side_effect=[
        FakeResponse(None),
        FakeResponse(None),
        FakeResponse(None)
    ]) as mocked:

        with pytest.raises(LLMResponseError):
            client.chat([
                {"role": "user", "content": "test"}
            ])

        assert mocked.call_count == 3
