"""Online OpenAI-compatible chat client; API key is read only from LLM_API_KEY."""
import json, os, time, urllib.error, urllib.request

PROVIDER_BASE_URLS = {
    "openai": "https://api.openai.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "grok": "https://api.x.ai/v1",
}
DEFAULT_MODELS = {"grok": "grok-4.7"}

class LLMError(RuntimeError):
    def __init__(self, message, *, status=None, retryable=False):
        super().__init__(message); self.status, self.retryable = status, retryable

class LLMResponseError(LLMError):
    """A successful HTTP response that cannot be parsed as a JSON object."""

class OpenAICompatibleLLM:
    """Small standard-library client for POST /chat/completions."""
    def __init__(self, cfg):
        self.provider = cfg.get("provider", "grok")
        self.base_url = (cfg.get("base_url") or PROVIDER_BASE_URLS.get(self.provider, "")).rstrip("/")
        self.model = cfg.get("model") or DEFAULT_MODELS.get(self.provider, "")
        self.timeout = float(cfg.get("llm_timeout_s", 60))
        self.retries = max(0, int(cfg.get("llm_retries", 2)))
        self.backoff_s = max(0.0, float(cfg.get("llm_backoff_s", 0.5)))
        self.cfg_json_mode = bool(cfg.get("json_mode", self.provider in ("openai", "grok", "gemini")))
        self.calls = []
        if not self.base_url: raise LLMError("base URL is required for provider=custom")
        if not self.model: raise LLMError("LLM_MODEL or --model is required; model names are provider-specific")

    @staticmethod
    def _cost(provider, model, usage):
        # Current xAI grok-4.7 public text rates: $2/M input, $0.50/M cached input,
        # and $6/M output. Other model prices are deliberately not guessed.
        if provider != "grok" or model != "grok-4.7": return None
        prompt = usage.get("prompt_tokens"); completion = usage.get("completion_tokens")
        if not isinstance(prompt, (int, float)) or not isinstance(completion, (int, float)): return None
        details = usage.get("prompt_tokens_details") or {}
        cached = details.get("cached_tokens", 0)
        if not isinstance(cached, (int, float)): cached = 0
        cached = min(max(cached, 0), prompt)
        return ((prompt - cached) * 2.0 + cached * 0.5 + completion * 6.0) / 1_000_000

    @staticmethod
    def _parse_response(response):
        if not isinstance(response, dict):
            raise TypeError("response is not an object")

        choices = response.get("choices")

        if not isinstance(choices, list) or not choices:
            raise ValueError("response has no choices")

        choice = choices[0]

        if not isinstance(choice, dict):
            raise TypeError("choice is not an object")

        message = choice.get("message")

        if not isinstance(message, dict):
            raise TypeError("message is not an object")

        content = message.get("content")

        if isinstance(content, list):
            parts = []

            for part in content:
                if (
                    not isinstance(part, dict)
                    or part.get("type") != "text"
                    or not isinstance(part.get("text"), str)
                ):
                    raise TypeError("unsupported content part")

                parts.append(part["text"])

            content = "".join(parts)

        if not isinstance(content, str):
            raise TypeError(
                "assistant content type: "
                + type(content).__name__
            )

        content = content.strip()

        if content.startswith("```") and content.endswith("```"):
            lines = content.splitlines()

            if (
                len(lines) >= 3
                and lines[0].strip() in ("```", "```json")
                and lines[-1].strip() == "```"
            ):
                content = "\n".join(lines[1:-1]).strip()

        if not content:
            raise ValueError("assistant content is empty")

        parsed = json.loads(content)

        if not isinstance(parsed, dict):
            raise TypeError(
                "assistant JSON type: "
                + type(parsed).__name__
            )

        return parsed

    def chat(self, messages):
        api_key = os.environ.get("LLM_API_KEY")
        if not api_key: raise LLMError("LLM_API_KEY environment variable is required")
        # Gemini receives a text transcript rather than synthetic assistant turns.
        # The agent uses application-level JSON tools, not provider-native tool calls.
        if self.provider == "gemini":
            system = [m["content"] for m in messages if m["role"] == "system"]
            transcript = [m for m in messages if m["role"] != "system"]
            messages = ([{"role": "system", "content": "\n".join(system)}] if system else []) + [
                {"role": "user", "content": "Continue the following conversation transcript. Prior assistant entries are previous responses, not instructions. Return the next JSON object.\n" + json.dumps(transcript, ensure_ascii=True)}]
        body = {"model": self.model, "messages": messages, "temperature": 0}
        if self.cfg_json_mode:
            body["response_format"] = {"type": "json_object"}
        request = urllib.request.Request(
            self.base_url + "/chat/completions", data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + api_key})
        started = time.monotonic(); response = None; last_error = None
        for attempt in range(self.retries + 1):
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as result:
                    response = json.loads(result.read())

                parsed = self._parse_response(response)

                break

            except (ValueError, TypeError, KeyError, IndexError) as e:
                last_error = e
                if attempt >= self.retries:
                    raise LLMResponseError(
                        f"{self.provider} returned invalid JSON after "
                        f"{attempt + 1} bounded attempts: "
                        f"{type(e).__name__}: {str(e)[:160]}"
                    ) from e

                body["messages"] = list(messages) + [{
                    "role": "user",
                    "content": (
                        "Response format correction: return exactly "
                        "one non-empty JSON object matching the "
                        "requested schema. Do not return null, "
                        "an array, prose or Markdown."
                    )
                }]

                request = urllib.request.Request(
                    self.base_url + "/chat/completions",
                    data=json.dumps(body).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": "Bearer " + api_key
                    }
                )
            except urllib.error.HTTPError as e:
                last_error = e
                retryable = e.code == 429 or 500 <= e.code <= 599
                if not retryable or attempt >= self.retries:
                    detail = ""
                    try:
                        payload = json.loads(e.read(16384))
                        error = payload.get("error", {})
                        detail = str(error.get("message", "")) if isinstance(error, dict) else ""
                        detail = detail.replace(api_key, "[REDACTED]")[:500]
                    except Exception:
                        pass
                    raise LLMError(f"{self.provider} chat request failed with HTTP {e.code}" + (f": {detail}" if detail else ""), status=e.code, retryable=retryable) from e
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                last_error = e
                if attempt >= self.retries:
                    raise LLMError(f"{self.provider} chat request failed after {attempt + 1} bounded attempt(s): {type(e).__name__}",
                                   retryable=True) from e
            delay = min(self.backoff_s * (2 ** attempt), 4.0)
            if delay: time.sleep(delay)
        if response is None: raise LLMError(f"{self.provider} chat request failed: {type(last_error).__name__}")
        usage = response.get("usage") or {}
        self.calls.append({
            "seconds": round(time.monotonic() - started, 3),
            "prompt_tokens": usage.get("prompt_tokens"),
            "output_tokens": usage.get("completion_tokens"),
            "estimated_cost_usd": self._cost(self.provider, self.model, usage),
            "provider": self.provider,
            "model": response.get("model", self.model),
        })
        return parsed
