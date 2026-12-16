import json, os, tempfile, unittest
from unittest.mock import patch
from prove.llm import OpenAICompatibleLLM, LLMError
from prove.agent import run_agent
from prove.config import CFG
from prove.controller import Controller

class Regression(unittest.TestCase):
    def test_gemini_transcript(self):
        llm = OpenAICompatibleLLM(dict(provider='gemini', model='test'))
        with patch.dict(os.environ, {'LLM_API_KEY':'test'}), patch('urllib.request.urlopen') as call:
            call.return_value.__enter__.return_value.read.return_value = b'{"choices":[{"message":{"content":"{}"}}]}'
            llm.chat([{'role':'system','content':'rules'}, {'role':'user','content':'first'}, {'role':'assistant','content':'{}'}, {'role':'user','content':'second'}])
            body = json.loads(call.call_args.args[0].data)
            self.assertEqual([m['role'] for m in body['messages']], ['system','user'])
            self.assertIn('second', body['messages'][1]['content'])
            self.assertEqual(body['response_format'], {'type':'json_object'})
    def test_http_error_not_schema_repaired(self):
        class Broken:
            calls = 0
            def chat(self, msgs):
                self.calls += 1
                raise LLMError('bad request', status=400)
        llm = Broken()
        with self.assertRaises(LLMError): run_agent(llm, {'alarm':{}}, {}, CFG)
        self.assertEqual(llm.calls, 1)
    def test_delayed_fresh_sample(self):
        class Cluster:
            def pods(self): return [{'name':'a','ready':True,'restarts':0}]
            def metrics(self, name): return dict(ts=103, mem_mb=10,cpu_s=1,p95_ms=20,rps=1,err_rate=0)
        with tempfile.TemporaryDirectory() as d:
            ctl = Controller(Cluster(), None, dict(CFG,state_dir=d), say=lambda *_:None)
            with patch('prove.controller.time.time', side_effect=[100,103,103]):
                _, data = ctl.scrape()
            self.assertIn('a',data)
