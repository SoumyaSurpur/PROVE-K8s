"""OpenAI-compatible online LLM HTTP plumbing tests; the fake server is not a model."""
import json, os, sys, threading, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from prove.llm import OpenAICompatibleLLM, LLMError

class FakeState:
    statuses = []
    requests = []

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeState.requests.append((self.path, self.headers.get("Authorization"), body))
        code = FakeState.statuses.pop(0) if FakeState.statuses else 200
        self.send_response(code); self.send_header("Content-Type", "application/json"); self.end_headers()
        if code == 200:
            out = {"model": "grok-4.7", "choices": [{"message": {"content": '{"tool":"metrics","args":{}}'}}],
                   "usage": {"prompt_tokens": 10, "completion_tokens": 3, "prompt_tokens_details": {"cached_tokens": 2}}}
        else: out = {"error": {"message": "fixture error"}}
        self.wfile.write(json.dumps(out).encode())

class LLMHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True); cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/v1"
    @classmethod
    def tearDownClass(cls): cls.server.shutdown(); cls.server.server_close(); cls.thread.join(timeout=2)
    def setUp(self):
        FakeState.statuses = []; FakeState.requests = []
    def client(self, retries=1, timeout=1):
        return OpenAICompatibleLLM({"provider": "grok", "base_url": self.url, "model": "grok-4.7",
                                    "llm_timeout_s": timeout, "llm_retries": retries, "llm_backoff_s": 0})
    def test_json_request_auth_usage_and_cost(self):
        FakeState.statuses = [200]
        with patch.dict(os.environ, {"LLM_API_KEY": "fixture-secret"}):
            llm = self.client(); result = llm.chat([{"role": "user", "content": "Return JSON"}])
        self.assertEqual(result["tool"], "metrics")
        path, auth, body = FakeState.requests[0]
        self.assertEqual(path, "/v1/chat/completions"); self.assertEqual(auth, "Bearer fixture-secret")
        self.assertEqual(body["temperature"], 0); self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertEqual(llm.calls[0]["prompt_tokens"], 10); self.assertAlmostEqual(llm.calls[0]["estimated_cost_usd"], 35e-6)
        self.assertNotIn("fixture-secret", repr(llm.calls))
    def test_retries_429_and_5xx_then_succeeds(self):
        FakeState.statuses = [429, 503, 200]
        with patch.dict(os.environ, {"LLM_API_KEY": "fixture"}):
            llm = self.client(retries=2); self.assertEqual(llm.chat([])["tool"], "metrics")
        self.assertEqual(len(FakeState.requests), 3)
    def test_does_not_retry_nonretryable_4xx(self):
        FakeState.statuses = [401, 200]
        with patch.dict(os.environ, {"LLM_API_KEY": "fixture"}):
            with self.assertRaises(LLMError) as err: self.client(retries=2).chat([])
        self.assertEqual(err.exception.status, 401); self.assertEqual(len(FakeState.requests), 1)
    def test_timeout_retries_are_bounded_and_typed(self):
        with patch.dict(os.environ, {"LLM_API_KEY": "fixture"}), patch("urllib.request.urlopen", side_effect=TimeoutError), patch("time.sleep"):
            with self.assertRaises(LLMError): self.client(retries=1).chat([])
    def test_missing_key_fails_without_request(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(LLMError): self.client().chat([])
        self.assertFalse(FakeState.requests)
    def test_provider_defaults_and_custom_requires_base_url(self):
        self.assertEqual(OpenAICompatibleLLM({"provider": "grok", "model": "grok-4.7"}).base_url, "https://api.x.ai/v1")
        with self.assertRaises(LLMError): OpenAICompatibleLLM({"provider": "custom", "model": "my-model"})

if __name__ == "__main__": unittest.main()
