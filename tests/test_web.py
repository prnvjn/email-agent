import http.client
import json
import os
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

from email_agent.web import ServiceHandler, tick_authorized


class WebServiceTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), ServiceHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def request(self, method, path, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            conn.request(method, path, headers=headers or {})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def test_healthz_returns_ok_without_secrets(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TICK_SECRET", None)
            status, body = self.request("GET", "/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"status": "ok"})

    def test_unknown_path_is_404(self):
        self.assertEqual(self.request("GET", "/")[0], 404)
        self.assertEqual(self.request("POST", "/internal/other")[0], 404)

    def test_tick_rejects_missing_secret(self):
        with mock.patch.dict(os.environ, {"TICK_SECRET": "s3cret"}):
            self.assertEqual(self.request("POST", "/internal/tick")[0], 401)

    def test_tick_rejects_wrong_secret(self):
        with mock.patch.dict(os.environ, {"TICK_SECRET": "s3cret"}):
            self.assertEqual(self.request("POST", "/internal/tick", {"X-Tick-Secret": "nope"})[0], 401)
            self.assertEqual(self.request("POST", "/internal/tick", {"Authorization": "Bearer nope"})[0], 401)

    def test_tick_accepts_correct_secret(self):
        with mock.patch.dict(os.environ, {"TICK_SECRET": "s3cret"}):
            status, body = self.request("POST", "/internal/tick", {"X-Tick-Secret": "s3cret"})
            self.assertEqual(status, 200)
            self.assertEqual(body["status"], "accepted")
            status, _ = self.request("POST", "/internal/tick", {"Authorization": "Bearer s3cret"})
            self.assertEqual(status, 200)

    def test_tick_rejects_everything_when_secret_not_configured(self):
        with mock.patch.dict(os.environ, {"TICK_SECRET": ""}):
            self.assertEqual(self.request("POST", "/internal/tick", {"X-Tick-Secret": ""})[0], 401)
        self.assertFalse(tick_authorized({"X-Tick-Secret": "x"}, ""))


if __name__ == "__main__":
    unittest.main()
