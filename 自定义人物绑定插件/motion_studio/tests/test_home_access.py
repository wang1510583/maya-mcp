import http.client
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
import sys
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server
import home_access


class HomeServerTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.key = home_access.access_key(folder.name)
        self.assertEqual(self.key, home_access.access_key(folder.name))
        self.address = "100.100.100.10"
        self.guard = home_access.HomeAccess(self.address, 8787, self.key)
        self.h = {"Host": self.guard.host, "X-Studio": "1"}

    def test_custom_key(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "home.key"
            self.assertGreaterEqual(len(home_access.access_key(folder)), 32)
            path.write_text("x" * 10 + "\n", encoding="ascii")
            self.assertEqual(home_access.access_key(folder), "x" * 10)
            path.write_text("x" * 9, encoding="ascii")
            with self.assertRaises(ValueError):
                home_access.access_key(folder)

    def test_peer_and_origin(self):
        allowed = self.guard.allowed
        self.assertTrue(allowed("100.90.1.2", self.h))
        self.assertFalse(allowed("192.168.1.2", self.h))
        self.assertFalse(allowed("100.90.1.2", dict(self.h, Host="localhost:8787")))
        self.assertFalse(allowed("100.90.1.2", dict(self.h, Origin="http://other.invalid")))
        self.assertFalse(allowed("100.90.1.2", dict(self.h, **{"Sec-Fetch-Site": "cross-site"})))
        self.assertFalse(self.guard.authorized(self.h, "100.90.1.2"))
        self.assertTrue(self.guard.authorized(dict(self.h, Authorization="Bearer " + self.key), "100.90.1.2"))

    def test_login_and_maya(self):
        app = server.StudioServer(("127.0.0.1", 0), server.Handler)
        self.addCleanup(app.server_close)
        app.home_access = self.guard
        thread = threading.Thread(target=app.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(app.shutdown)

        def call(route, data=None, **headers):
            conn = http.client.HTTPConnection("127.0.0.1", app.server_port, timeout=4)
            try:
                conn.request("POST" if data else "GET", route, data, dict(self.h, **headers))
                r = conn.getresponse()
                return r.status, r.getheader("Set-Cookie"), r.read()
            finally:
                conn.close()

        with patch.object(self.guard, "allowed", return_value=True):
            self.assertIn("请输入家庭服务器".encode(), call("/")[2])
            self.assertEqual(call("/api/library")[0], 401)
            self.assertEqual(call("/api/health", Authorization="Bearer wrong")[0], 401)
            self.assertEqual(call("/login", "key=wrong", Origin=self.guard.origin)[0], 401)
            self.assertEqual(call("/login", urlencode({"key": self.key}))[0], 403)
            ok, cookie, _ = call("/login", urlencode({"key": self.key}), Origin=self.guard.origin)
            self.assertEqual(ok, 303)
            self.assertNotIn(self.key, cookie)
            self.assertIn("HttpOnly", cookie)
            auth = cookie.split(";")[0]
            self.assertFalse(self.guard.authorized(dict(Cookie=auth), "100.80.2.3"))
            self.assertEqual(call("/api/health", Cookie=auth)[0], 200)
            with patch.object(home_access, "time") as clock:
                clock.time.return_value = 10**11
                self.assertEqual(call("/api/health", Cookie=auth)[0], 401)
            self.assertEqual(call("/api/health", Authorization="Bearer " + self.key)[0], 200)
            self.assertEqual(call("/api/action", '{"op":"locate"}', Cookie=auth)[0], 403)
            self.assertEqual(call("/api/stop", server.TOKEN, Cookie=auth)[0], 403)
