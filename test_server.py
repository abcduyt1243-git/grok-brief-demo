import contextlib
import http.client
import io
import json
import socket
import threading
import unittest
from unittest.mock import MagicMock, patch

import server


class RulesTests(unittest.TestCase):
    def test_validation(self):
        invalid = [None, [], {}, {'text': '', 'mode': 'mock'}, {'text': ' \n', 'mode': 'mock'},
                   {'text': 1, 'mode': 'mock'}, {'text': 'x', 'mode': 'other'},
                   {'text': 'x', 'mode': []}, {'text': 'x' * 8001, 'mode': 'mock'},
                   {'text': 'x', 'mode': 'mock', 'model': 'injected'}]
        for value in invalid:
            with self.subTest(value_type=type(value).__name__), self.assertRaises(server.AppError):
                server.validate(value)
        self.assertEqual(server.validate({'text': '  资料 ', 'mode': 'mock'}), ('资料', 'mock'))
        self.assertEqual(len(server.validate({'text': '😀' * 8000, 'mode': 'mock'})[0]), 8000)

    def test_mock_exact_and_deterministic(self):
        text = '项目已启动。\n需要小林周五提交反馈。\n项目已启动。'
        expected = {'summary': '项目已启动。需要小林周五提交反馈。',
                    'points': ['项目已启动。', '需要小林周五提交反馈。'],
                    'todos': ['需要小林周五提交反馈。'], 'mode': 'mock'}
        self.assertEqual(server.simulate(text), expected)
        self.assertEqual(server.simulate(text), server.simulate(text))

    def test_mock_no_invented_task_and_bounded(self):
        self.assertEqual(server.simulate('今天天气晴朗。')['todos'], [])
        result = server.simulate('资料' * 4000)
        self.assertLessEqual(len(result['summary']), 361)
        self.assertLessEqual(len(result['points'][0]), 241)

    def test_completed_progress_is_not_a_task(self):
        self.assertEqual(server.simulate('本周完成了资料导入流程的原型。')['todos'], [])


class GrokTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(server.os.environ, {'XAI_API_KEY': 'fake-test-secret', 'XAI_MODEL': 'fake-test-model'}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.connection = patch('server.http.client.HTTPSConnection')
        self.factory = self.connection.start()
        self.addCleanup(self.connection.stop)
        self.conn = self.factory.return_value
        self.response = self.conn.getresponse.return_value
        self.response.status = 200
        self.result = {'summary': '简报', 'points': ['要点'], 'todos': []}
        self.body(self.result)

    def body(self, result, finish='stop'):
        self.response.read.return_value = json.dumps({'choices': [{'finish_reason': finish, 'message': {'content': json.dumps(result)}}]}).encode()

    def assert_error(self, status):
        with self.assertRaises(server.AppError) as caught:
            server.call_grok('测试资料')
        self.assertEqual(caught.exception.status, status)
        self.assertNotIn('fake-test-secret', caught.exception.message)
        self.assertNotIn('fake-test-model', caught.exception.message)

    def test_success_and_private_payload(self):
        result = server.call_grok('测试资料')
        self.assertEqual(result, dict(self.result, mode='grok'))
        self.assertNotIn('fake-test', json.dumps(result))
        args, kwargs = self.conn.request.call_args
        self.assertEqual(args, ('POST', '/v1/chat/completions'))
        self.assertEqual(json.loads(kwargs['body'])['model'], 'fake-test-model')
        self.assertEqual(kwargs['headers']['Authorization'], 'Bearer fake-test-secret')
        self.factory.assert_called_once_with('api.x.ai', timeout=25)
        self.conn.close.assert_called_once()

    def test_missing_configuration(self):
        for key in ['XAI_API_KEY', 'XAI_MODEL']:
            with self.subTest(key=key), patch.dict(server.os.environ, {key: ''}):
                self.assert_error(503)
        self.factory.assert_not_called()

    def test_invalid_configuration(self):
        with patch.dict(server.os.environ, {'XAI_API_KEY': 'bad\r\nheader'}):
            self.assert_error(503)
        self.factory.assert_not_called()

    def test_upstream_statuses(self):
        for status in [400, 401, 403, 429, 500, 503, 302]:
            with self.subTest(status=status):
                self.response.status = status
                self.assert_error(502)
        self.response.read.assert_not_called()

    def test_timeout(self):
        self.conn.request.side_effect = socket.timeout()
        self.assert_error(504)
        self.conn.close.assert_called_once()

    def test_network_error(self):
        self.conn.request.side_effect = OSError('private diagnostic')
        self.assert_error(502)

    def test_bad_json_and_oversize(self):
        for body in [b'not json', b'{}', b'\xff', b'x' * (server.MAX_UPSTREAM + 1)]:
            with self.subTest(size=len(body)):
                self.response.read.return_value = body
                self.assert_error(502)

    def test_bad_schema(self):
        for result in [[], {}, dict(self.result, summary=42), dict(self.result, summary=''),
                       dict(self.result, todos='task'), dict(self.result, points=[{}]),
                       dict(self.result, todos=['a'] * 11), dict(self.result, extra='x')]:
            with self.subTest(result=result):
                self.body(result)
                self.assert_error(502)

    def test_incomplete_result(self):
        self.body(self.result, finish='length')
        self.assert_error(502)


class HTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.make_server(0)
        cls.port = cls.httpd.server_port
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join()

    def request(self, path='/api/brief', body=None, headers=None, method='POST'):
        if body is None:
            body = json.dumps({'text': '项目已启动。需要提交反馈。', 'mode': 'mock'}).encode()
        hdrs = {'Content-Type': 'application/json'}
        hdrs.update(headers or {})
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=3)
        try:
            conn.request(method, path, body=body, headers=hdrs)
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()

    def test_loopback_binding(self):
        self.assertEqual(self.httpd.server_address[0], '127.0.0.1')

    def test_mock_never_reads_environment_or_calls_network(self):
        with patch('server.os.environ.get', side_effect=AssertionError('environment read')), patch('server.call_grok', side_effect=AssertionError('network call')):
            status, headers, body = self.request()
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)['mode'], 'mock')
        self.assertEqual(headers['Cache-Control'], 'no-store')

    def test_config_contains_no_secrets(self):
        with patch('server.os.environ.get', side_effect=AssertionError('environment read')):
            status, _, body = self.request('/api/config', method='GET', body=b'')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {'grokEnabled': False, 'maxChars': 8000})

    def test_grok_disabled_without_environment_access(self):
        with patch('server.os.environ.get', side_effect=AssertionError('environment read')):
            status, _, body = self.request(body=b'{"text":"test","mode":"grok"}')
        self.assertEqual(status, 503)
        self.assertIn('--enable-grok', body.decode())

    def test_grok_enabled_but_unconfigured(self):
        self.httpd.grok_enabled = True
        try:
            with patch.dict(server.os.environ, {}, clear=True), patch('server.http.client.HTTPSConnection') as network:
                status, _, body = self.request(body=b'{"text":"test","mode":"grok"}')
                network.assert_not_called()
            self.assertEqual(status, 503)
            self.assertIn('XAI_MODEL', body.decode())
        finally:
            self.httpd.grok_enabled = False

    def test_validation_statuses(self):
        cases = [(b'{', {}, 400), (b'\xff', {}, 400), (b'{}', {}, 400),
                 (b'[]', {}, 400), (b'x', {'Content-Type': 'text/plain'}, 415),
                 (b'x' * 64001, {}, 413), (b'x', {'Content-Length': '-1'}, 413),
                 (b'x', {'Content-Length': 'abc'}, 400),
                 (b'x', {'Transfer-Encoding': 'chunked'}, 400)]
        for body, headers, expected in cases:
            with self.subTest(expected=expected, headers=headers):
                self.assertEqual(self.request(body=body, headers=headers)[0], expected)

    def test_cross_site_and_rebinding(self):
        for headers in [{'Origin': 'https://example.com'}, {'Host': 'evil.example'},
                        {'Origin': 'null'}, {'Sec-Fetch-Site': 'cross-site'}]:
            with self.subTest(headers=headers):
                self.assertEqual(self.request(headers=headers)[0], 403)
        self.assertEqual(self.request(headers={'Origin': f'http://localhost:{self.port}'})[0], 200)

    def test_static_routes_and_security_headers(self):
        for path in ['/', '/app.js', '/style.css']:
            with self.subTest(path=path):
                status, headers, body = self.request(path, method='GET', body=b'')
                self.assertEqual(status, 200)
                self.assertTrue(body)
                self.assertIn("frame-ancestors 'none'", headers['Content-Security-Policy'])
                self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')
        for path in ['/server.py', '/../server.py', '/.env', '/api/other']:
            self.assertEqual(self.request(path, method='GET', body=b'')[0], 404)
        self.assertEqual(self.request('/other')[0], 404)

    def test_html_is_returned_as_data_and_no_logs(self):
        capture = io.StringIO()
        with contextlib.redirect_stderr(capture), contextlib.redirect_stdout(capture):
            status, _, body = self.request(body=json.dumps({'text': '<script>alert(1)</script>', 'mode': 'mock'}).encode())
        self.assertEqual(status, 200)
        self.assertIn('<script>', json.loads(body)['summary'])
        self.assertEqual(capture.getvalue(), '')

    def test_internal_errors_are_sanitized(self):
        with patch('server.simulate', side_effect=RuntimeError('sensitive input')):
            status, _, body = self.request()
        self.assertEqual(status, 500)
        self.assertNotIn('sensitive', body.decode())


if __name__ == '__main__':
    unittest.main(verbosity=2)
