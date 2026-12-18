"""Exercise local configuration and HTTP transport without contacting a real model."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch
from uuid import uuid4

from longreport import config, local_model, matching
from longreport.__main__ import search


class SettingsTests(unittest.TestCase):
    def setUp(self):
        root = config.ROOT / 'runtime'
        root.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(tmp.cleanup)
        self.local = Path(tmp.name) / 'config.local.json'

    def write(self, data):
        self.local.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8-sig')
        return config.load(self.local)

    def test_no_local_file_uses_offline_defaults(self):
        settings = config.load(self.local)
        self.assertFalse(any(config.features(settings).values()))
        self.assertEqual(settings['server']['port'], 18088)
        self.assertFalse(self.local.exists())

    def test_relative_paths_and_redacted_features(self):
        secret = uuid4().hex
        data = self.write(dict(
            server={'port': 18181}, database={'path': 'data/本次.db'},
            llm=dict(enabled=True, model='demo', api_key=secret, base_url='https://example.internal/models/v1/'),
            embedding=dict(enabled=True, model_path='.')))
        self.assertEqual(data['database']['path'], self.local.parent / 'data/本次.db')
        self.assertEqual(data['embedding']['model_path'], str(self.local.parent))
        self.assertEqual(data['llm']['base_url'], 'https://example.internal/models/v1')
        self.assertEqual(config.features(data), dict(llm=True, ocr=False, embedding=True, reranker=False))
        self.assertNotIn(secret, json.dumps(config.features(data)))

    def test_invalid_settings_stop_before_use(self):
        for bad in [
            dict(server={'port': 65536}), dict(server={'port': True}), dict(database={'path': 'file.json'}),
            dict(llm={'enabled':'false'}), dict(llm={'enabled':True}), dict(llm={'timeout_seconds':0}),
            dict(llm=dict(enabled=True,model='demo',api_key=uuid4().hex + '\nkey')),
            dict(embedding={'enabled':True,'model_path':'nonexistent'}),
            dict(reranker={'enabled':True,'device':'bad'}), dict(ocr={'enabled':True}),
            dict(llm={'apiKey':'secret'})
        ]:
            with self.subTest(section=list(bad)), self.assertRaises(ValueError):
                self.write(bad)
        for raw in ['{"api_key":"secret",}', '{"llm": {}, "llm":{}}']:
            self.local.write_text(raw, encoding='utf8')
            with self.assertRaises(ValueError) as exc:
                config.load(self.local)
            self.assertNotIn('secret', str(exc.exception))

    def test_intranet_only(self):
        for url in ('http://127.0.0.1:8040/v1', 'http://[::1]/v1', 'https://10.50.1.3/ai/v1',
                    'https://inference.internal/v1'):
            config.validate_url(url)
        for url in ('https://user:secret@localhost', 'https://192.168.1.5:99999',
                    'https://192.168.1.5?secret', 'http://10.0.0.1/chat/completions',
                    'https://192.0.2.44', 'http://169.254.169.254', 'file:///folder'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                config.validate_url(url)
        data = self.write(dict(llm=dict(enabled=True, model='probe', api_key=uuid4().hex,
                                        base_url='https://inference.internal/v1')))
        with patch.object(local_model,'HTTPSConnection') as conn:
            conn.return_value.sock.getpeername.return_value = ('192.0.2.1', 443)
            with self.assertRaises(ValueError):
                local_model.request({}, data['llm'])
            conn.return_value.request.assert_not_called()

    def test_gateway_auth_and_no_redirects(self):
        observed = []
        class Gateway(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                observed.append((self.path, self.headers.get('Authorization'), body['model']))
                if len(observed) == 2:
                    self.send_response(307)
                    self.send_header('Location', '/other')
                    self.end_headers()
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(dict(choices=[dict(message={'content':'{}'})])).encode())
        with HTTPServer(('127.0.0.1', 0), Gateway) as server:
            worker = Thread(target=server.serve_forever, args=(0.03,), daemon=True)
            worker.start()
            try:
                secret = uuid4().hex
                llm = self.write(dict(llm=dict(enabled=True, model='demo', api_key=secret,
                    base_url=f'http://127.0.0.1:{server.server_port}/internal/v1')))['llm']
                self.assertEqual(local_model.request({}, llm), {})
                llm['api_key'] = ''
                with self.assertRaises(ValueError):
                    local_model.request({}, llm)
            finally:
                server.shutdown()
                worker.join()
        self.assertEqual(observed, [('/internal/v1/chat/completions', 'Bearer ' + secret,'demo'),
                                    ('/internal/v1/chat/completions',None,'demo')])

    def test_manual_search_degrades_to_exact(self):
        settings = self.write(dict(embedding=dict(enabled=True, model_path='.')))
        items = matching.Index([dict(id='1', kind='text',name='file',location='sheet',text='Batch')])
        with patch('longreport.retrieval.search', side_effect=RuntimeError('private')):
            with self.assertLogs(level='WARNING') as captured:
                result = search(items, dict(kind='text', q='Batch', semantic='1'), settings)
        self.assertEqual(result['total'], 1)
        self.assertIn('关键词', result['warning'])
        self.assertNotIn('private', repr(captured.output))
