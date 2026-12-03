import concurrent.futures
import http.client
import io
import json
import os
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import server


class FakeOllama(BaseHTTPRequestHandler):
    lock = threading.Lock()
    active = 0
    peak = 0
    received = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"models": [{"name": f"model/{x}", "size": 2_000_000_000} for x in ['alpha', 'beta', 'gamma', 'fail']]}).encode())

    def do_POST(self):
        raw = self.rfile.read(int(self.headers['Content-Length']))
        if not raw:  # A loading request may be cancelled before its body arrives.
            return
        body = json.loads(raw)
        with self.lock:
            FakeOllama.active += 1
            FakeOllama.peak = max(FakeOllama.peak, FakeOllama.active)
            FakeOllama.received.append(body)
        try:
            if body['model'] == 'model/fail':
                self.send_response(500)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header('Content-Type', 'application/x-ndjson')
            self.end_headers()
            if body['model'] == 'model/slow':
                time.sleep(2)
            prompt = body['messages'][-1]['content']
            for word in ['Hello café 🌿 ', body['model'] + ': ', prompt]:
                time.sleep(0.07)
                self.wfile.write((json.dumps({'message': {'content': word}, 'done': False}, ensure_ascii=False) + '\n').encode())
                self.wfile.flush()
            self.wfile.write(b'{"done":true,"eval_count":12}\n')
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            with self.lock:
                FakeOllama.active -= 1


def start_server(instance):
    thread = threading.Thread(target=instance.serve_forever, daemon=True)
    thread.start()
    return instance


class AppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.provider = start_server(ThreadingHTTPServer(('127.0.0.1', 0), FakeOllama))
        cls.env = patch.dict(os.environ, {'OLLAMA_HOST': f'http://127.0.0.1:{cls.provider.server_port}'})
        cls.env.start()
        cls.app = start_server(server.AppServer(('127.0.0.1', 0)))

    @classmethod
    def tearDownClass(cls):
        cls.app.shutdown(); cls.app.server_close()
        cls.provider.shutdown(); cls.provider.server_close()
        cls.env.stop()

    def request(self, method, path, body=None, extra=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.app.server_port, timeout=5)
        headers = {'Content-Type': 'application/json', **(extra or {})}
        conn.request(method, path, json.dumps(body).encode() if body is not None else None, headers)
        response = conn.getresponse()
        status, data = response.status, response.read()
        conn.close()
        return status, data

    @staticmethod
    def payload(model='model/alpha'):
        return {'provider': 'ollama', 'model': model, 'messages': [{'role':'user', 'content':'Compare this'}], 'temperature':0.7}

    def test_model_discovery_and_static_assets(self):
        status, data = self.request('GET', '/api/models?provider=ollama')
        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(data)['models']), 4)
        for path in ['/', '/style.css', '/app.js', '/favicon.svg']:
            self.assertEqual(self.request('GET', path)[0], 200)
        self.assertEqual(self.request('GET', '/server.py')[0], 404)
        self.assertEqual(self.request('GET', '/..%2Fserver.py')[0], 404)

    def test_three_models_really_run_concurrently(self):
        FakeOllama.peak = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(self.request, 'POST', '/api/chat', self.payload('model/' + x)) for x in ['alpha', 'beta', 'gamma']]
            results = [future.result() for future in futures]
        self.assertGreaterEqual(FakeOllama.peak, 3)
        for status, data in results:
            self.assertEqual(status, 200)
            events = [json.loads(line) for line in data.splitlines()]
            self.assertEqual(events[-1]['type'], 'done')
            self.assertIn('café 🌿', ''.join(e.get('text', '') for e in events))

    def test_response_streams_before_completion(self):
        conn = http.client.HTTPConnection('127.0.0.1', self.app.server_port, timeout=5)
        conn.request('POST', '/api/chat', json.dumps(self.payload()), {'Content-Type':'application/json'})
        response = conn.getresponse()
        first = json.loads(response.readline())
        self.assertEqual(first['type'], 'delta')
        self.assertGreater(FakeOllama.active, 0)
        self.assertIn(b'"done"', response.read())
        conn.close()

    def test_one_failure_does_not_cancel_another(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            good = pool.submit(self.request, 'POST', '/api/chat', self.payload())
            bad = pool.submit(self.request, 'POST', '/api/chat', self.payload('model/fail'))
            self.assertEqual(json.loads(good.result()[1].splitlines()[-1])['type'], 'done')
            self.assertEqual(json.loads(bad.result()[1])['type'], 'error')

    def test_independent_histories_are_forwarded_without_mutation(self):
        body = self.payload('model/beta')
        body['messages'] = [{'role':'system','content':'Be precise'}, {'role':'user','content':'First'}, {'role':'assistant','content':'Beta only'}, {'role':'user','content':'Next'}]
        self.request('POST', '/api/chat', body)
        self.assertEqual(FakeOllama.received[-1]['messages'], body['messages'])

    def test_validation(self):
        for body in [[], {}, self.payload() | {'temperature': float('nan')}, self.payload() | {'temperature':True}, self.payload() | {'messages':[{'role':'tool','content':'x'}]}, self.payload() | {'model':'../../x?<script>'}, self.payload() | {'provider':'remote'}, self.payload() | {'messages':[]}]:
            with self.subTest(body=body):
                self.assertEqual(self.request('POST', '/api/chat', body)[0], 400)
        self.assertEqual(self.request('POST', '/api/chat', self.payload(), {'Content-Type':'text/plain'})[0], 415)

    def test_local_origin_and_host_guards(self):
        self.assertEqual(self.request('POST', '/api/chat', self.payload(), {'Origin':'https://evil.example'})[0], 403)
        self.assertEqual(self.request('GET', '/api/config', extra={'Host':'evil.example'})[0], 403)
        self.assertEqual(self.request('GET', '/api/config', extra={'Sec-Fetch-Site':'cross-site'})[0], 403)
        self.assertEqual(self.request('GET', '/api/config')[0], 200)

    def test_demo_disabled_by_default(self):
        self.assertEqual(self.request('POST', '/api/chat', self.payload() | {'provider':'demo', 'model':'demo/concise'})[0], 400)
        self.assertEqual(self.request('GET', '/api/models?provider=demo')[0], 400)

    def test_no_groq_key_returns_actionable_error(self):
        with patch.dict(os.environ, {'GROQ_API_KEY':''}):
            status, data = self.request('GET', '/api/models?provider=groq')
            self.assertEqual(status, 503)
            self.assertIn('GROQ_API_KEY', json.loads(data)['error'])

    def test_local_only_ollama_configuration(self):
        for host in ['https://example.com', 'http://example.com', 'http://user:pass@localhost:11434', 'http://localhost:11434/path']:
            with patch.dict(os.environ, {'OLLAMA_HOST':host}):
                with self.assertRaises(server.ProviderError): server.ollama_address()

    def test_stopping_loading_requests_releases_all_slots(self):
        clients = []
        for _ in range(3):
            conn = http.client.HTTPConnection('127.0.0.1', self.app.server_port, timeout=5)
            conn.request('POST', '/api/chat', json.dumps(self.payload('model/slow')), {'Content-Type':'application/json'})
            response = conn.getresponse()
            clients.append((conn, response))
        self.assertEqual(self.request('POST', '/api/chat', self.payload())[0], 429)
        for conn, response in clients:
            response.close(); conn.close()
        deadline = time.monotonic() + 1.8
        while time.monotonic() < deadline:
            status, _ = self.request('POST', '/api/chat', self.payload())
            if status == 200: break
            time.sleep(0.05)
        self.assertEqual(status, 200, 'Cancelled upstream connections must release the generation slots')


class GroqProtocolTests(unittest.TestCase):
    def fake_connection(self, data):
        class Conn:
            def __init__(self): self.sock = self
            def connect(self): pass
            def settimeout(self, value): pass
            def request(self, *args): self.request_args = args
            def getresponse(self):
                self.response = io.BytesIO(data); self.response.status = 200
                return self.response
            def close(self): pass
        return Conn()

    def test_sse_stream_and_finish_reason(self):
        conn = self.fake_connection(b': heartbeat\n\ndata: {"choices":[{"delta":{"content":"Hello"}}]}\n\ndata: {"choices":[{"delta":{},"finish_reason":"length"}]}\n\ndata: [DONE]\n')
        with patch.object(server, 'connection', return_value=(conn, {})):
            events = list(server.stream_provider('groq', 'some-model', [{'role':'user','content':'Hi'}], 0.7))
        self.assertEqual(events[0], {'type':'delta','text':'Hello'})
        self.assertEqual(events[1]['reason'], 'length')
        self.assertEqual(conn.request_args[1], '/openai/v1/chat/completions')

    def test_truncated_stream_is_an_error(self):
        conn = self.fake_connection(b'data: {"choices":[{"delta":{"content":"Partial"}}]}\n\n')
        with patch.object(server, 'connection', return_value=(conn, {})):
            with self.assertRaises(server.ProviderError): list(server.stream_provider('groq', 'model', [{'role':'user','content':'Hi'}], 0.7))


if __name__ == '__main__':
    unittest.main()
