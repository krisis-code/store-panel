"""Plesk is pretended; no request leaves this machine."""
import json, tempfile, unittest
from pathlib import Path
from unittest import mock
import plesk, store
from store import StoreError

PASSWORD = "p:ä ss-word"


class Answer:
    def __init__(self, status, body):
        self.status_code, self.body, self.content, self.text = status, body, b"x", json.dumps(body)
        self.headers = {"Content-Type": "application/json"}

    def json(self):
        return self.body


class Plesk(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        store.KEYS = Path(folder.name)
        self.reply = Answer(200, [{"id": 1, "name": "example.com"}])
        patch = mock.patch("store.requests.request", side_effect=lambda *a, **k: self.reply)
        self.sent = patch.start()
        self.addCleanup(patch.stop)

    def login(self):
        plesk.save_login("https://plesk.example.com:8445/smb/web/view", " someone ", PASSWORD)

    def test_address_from_the_browser(self):
        for text in ("plesk.example.com:8445", "https://plesk.example.com:8445/smb/account/show/id/1", " https://PLESK.example.com:8445 "):
            self.assertEqual("https://plesk.example.com:8445", plesk.address(text))
        self.assertEqual("https://plesk.example.com:8443", plesk.address("plesk.example.com"))
        for bad in ("", "http://plesk.example.com", "localhost", "127.0.0.1:80", "https://x.com:99999", "https://[::1", "ftp://x.com"):
            with self.assertRaises(StoreError, msg=bad):
                plesk.address(bad)

    def test_reading_with_the_saved_login(self):
        self.login()
        self.assertEqual("example.com", store.run("plesk_sites", {})[0]["name"])
        method, url = self.sent.call_args.args
        self.assertEqual(("GET", "https://plesk.example.com:8445/api/v2/domains"), (method, url))
        self.assertEqual((b"someone", PASSWORD.encode()), self.sent.call_args.kwargs["auth"])
        self.assertFalse(self.sent.call_args.kwargs["allow_redirects"])

    def test_a_refused_password_is_asked_once_and_not_kept(self):
        self.reply = Answer(401, {"code": 0, "message": "wrong"})
        with self.assertRaises(StoreError) as caught:
            self.login()
        self.assertNotIn(PASSWORD, str(caught.exception))
        self.assertEqual(1, self.sent.call_count)
        self.assertFalse((store.KEYS / "plesk.json").exists())

    def test_a_blocked_server_keeps_the_login(self):
        self.reply = Answer(403, {"code": 0, "message": "Access to API is disabled by admin access policy for 1.2.3.4"})
        with self.assertRaisesRegex(StoreError, "admin access policy"):
            self.login()
        self.assertTrue((store.KEYS / "plesk.json").exists())

    def test_changes_need_a_yes(self):
        self.login()
        before = self.sent.call_count
        with self.assertRaisesRegex(StoreError, "confirm"):
            store.run("plesk_change", {"method": "DELETE", "path": "/domains/1"})
        with self.assertRaises(StoreError):
            store.run("plesk_change", {"method": "GET", "path": "/domains/1", "confirm": True})
        self.assertEqual(before, self.sent.call_count)
        store.run("plesk_change", {"method": "DELETE", "path": "/domains/1", "confirm": True})
        self.assertEqual("DELETE", self.sent.call_args.args[0])

    def test_paths_stay_inside_the_api(self):
        self.login()
        before = self.sent.call_count
        for bad in ("domains", "//evil.com/x", "/../../x", "/%2e%2e/x", "@evil.com/", "/a b", "/a#b"):
            with self.assertRaises(StoreError, msg=bad):
                store.run("plesk_read", {"path": bad})
        self.assertEqual(before, self.sent.call_count)


if __name__ == "__main__":
    unittest.main()
