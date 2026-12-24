"""Runs the tool against pretend stores; nothing leaves this machine."""
import json, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
import jwt
from cryptography.hazmat.primitives import serialization as s
from cryptography.hazmat.primitives.asymmetric import ec, rsa
import store

HERE = Path(__file__).with_name("store.py")
pem = lambda k: k.private_bytes(s.Encoding.PEM, s.PrivateFormat.PKCS8, s.NoEncryption()).decode()


class Reply:
    def __init__(self, body=None, status=200):
        self.status_code, self._body = status, body
        self.content, self.text, self.headers = (b"x" if body is not None else b""), str(body), {"Content-Type": "application/json"}

    def json(self):
        return self._body


class Stores(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        d = store.KEYS = Path(self.dir.name)
        self.ec, self.rsa = ec.generate_private_key(ec.SECP256R1()), rsa.generate_private_key(65537, 2048)
        for name, text in {"apple.p8": pem(self.ec), "apple.json": '{"key_id":"KEY1234567","issuer_id":"issuer"}', "codemagic.token": "cm", "app.json": '{"ios":"com.example.app","android":"com.example.app"}',
                           "google.json": json.dumps({"type": "service_account", "client_email": "a@b.test", "private_key": pem(self.rsa)})}.items():
            (d / name).write_text(text)
            (d / name).chmod(0o600)
        self.picture = d / "a.png"
        self.picture.write_bytes(b"0123456789")
        store._cache.clear()
        self.calls, self.fail, self.state, self.image, self.items = [], None, "PREPARE_FOR_SUBMISSION", "PREPARE_FOR_SUBMISSION", []
        for p in (mock.patch("requests.request", self.request), mock.patch("time.sleep")):
            p.start()
            self.addCleanup(p.stop)

    def request(self, method, url, headers=None, **o):
        path = url.split("//", 1)[1]
        body = o.get("json") or o.get("data")
        if hasattr(body, "read"):
            body = body.read()
        self.calls.append((method, path, body, headers or {}))
        if self.fail and self.fail in f"{method} {path}":
            return Reply({"errors": [{"code": "BAD", "detail": "no"}]}, 409)
        if "oauth2" in path:
            claim = jwt.decode(body["assertion"], self.rsa.public_key(), algorithms=["RS256"], audience="https://oauth2.googleapis.com/token")
            self.assertEqual("a@b.test", claim["iss"])
            return Reply({"access_token": "google-token"})
        if "androidpublisher" in path:
            self.assertEqual("Bearer google-token", headers["Authorization"])
            if path.endswith("/edits"): return Reply({"id": "E1"})
            if path.endswith("/bundles"): return Reply({"versionCode": 230})
            if path.endswith("/tracks/production") and method == "GET":
                return Reply({"releases": [{"versionCodes": ["222"], "status": "completed"}]})
            return Reply({})
        if "codemagic" in path:
            self.assertEqual("cm", headers["x-auth-token"])
            return Reply({"buildId": "B"})
        if "upload.test" in path:
            self.assertNotIn("Authorization", headers)
            return Reply()
        token = headers["Authorization"].split()[1]
        self.assertEqual("issuer", jwt.decode(token, self.ec.public_key(), algorithms=["ES256"], audience="appstoreconnect-v1")["iss"])
        self.assertEqual("KEY1234567", jwt.get_unverified_header(token)["kid"])
        p = path.split("apple.com", 1)[1]
        if p == "/v1/apps": return Reply({"data": [{"id": "X", "attributes": {"bundleId": "com.example.app.old"}}, {"id": "A", "attributes": {"bundleId": "com.example.app"}}]})
        if p.endswith("/A/appStoreVersions"): return Reply({"data": [{"id": "V", "attributes": {"versionString": "1.9.0", "appVersionState": self.state}}]})
        if p.endswith("/appStoreVersionLocalizations"): return Reply({"data": [{"id": "L", "attributes": {"locale": "tr"}}]})
        if p == "/v1/builds": return Reply({"data": [{"id": "BU", "attributes": {"version": "230", "processingState": "VALID", "uploadedDate": "x"}}]})
        if p.endswith("/V/build"): return Reply({"data": {"id": "BU"}})
        if p.endswith("/items"): return Reply({"data": self.items})
        if p == "/v1/reviewSubmissions": return Reply({"data": [] if method == "GET" else {"id": "S"}})
        if p.endswith("/placements"): return Reply({"data": [{"id": "OLD"}]})
        if p.endswith("/assetLibrary"): return Reply({"data": {"id": "LIB"}})
        if p == "/v1/appAssetLibraryImages":
            return Reply({"data": {"id": "I", "attributes": {"uploadOperations": [
                {"method": "PUT", "url": "https://upload.test/1", "offset": 0, "length": 6, "requestHeaders": []},
                {"method": "PUT", "url": "https://upload.test/2", "offset": 6, "length": 4, "requestHeaders": []}]}}})
        if p == "/v1/appAssetLibraryImages/I" and method == "GET": return Reply({"data": {"attributes": {"state": self.image, "stateDetails": "size"}}})
        if p == "/v1/appStoreVersions": return Reply({"data": {"id": "V2"}})
        return Reply({"data": {}})

    def did(self, text):
        return [c for c in self.calls if text in f"{c[0]} {c[1]}"]

    def test_publishing_needs_confirmation(self):
        good = dict(build_start=dict(app_id="a", workflow="w", branch="b"), ios_submit=dict(version_number="1.9.0"), ios_release=dict(version_number="1.9.0"),
                    android_release=dict(track="production", version_code="1"), android_listing=dict(language="tr-TR", title="x"),
                    review_reply=dict(store="ios", review="1", text="x"))
        self.assertEqual(set(good), {n for n, t in store.TOOLS.items() if t["publishes"] and not n.startswith(("plesk_", "cloudflare_"))})
        for name, arguments in good.items():
            for confirm in ({}, {"confirm": False}):
                with self.assertRaisesRegex(store.StoreError, "Nothing was sent"):
                    store.run(name, arguments | confirm)
        with self.assertRaises(store.StoreError):
            store.run("ios_submit", {"version_number": "1.9.0", "confirm": "true"})
        self.assertEqual([], self.calls)

    def test_status_and_prepare(self):
        self.assertEqual([{"version": "1.9.0", "state": "PREPARE_FOR_SUBMISSION"}], store.run("status", {})["app_store"]["versions"])
        self.assertTrue(self.did("DELETE androidpublisher"))
        self.assertFalse(store.run("ios_prepare", dict(version_number="1.9.0", notes={"tr": "Yeni"}, build="230"))["created"])
        self.assertEqual("Yeni", self.did("PATCH api.appstoreconnect.apple.com/v1/appStoreVersionLocalizations/L")[0][2]["data"]["attributes"]["whatsNew"])
        with self.assertRaisesRegex(store.StoreError, "still open"):
            store.run("ios_prepare", dict(version_number="2.0.0"))
        self.state = "IN_REVIEW"
        with self.assertRaisesRegex(store.StoreError, "cannot be changed"):
            store.run("ios_prepare", dict(version_number="1.9.0"))
        self.assertTrue(store.run("ios_prepare", dict(version_number="2.0.0"))["created"])

    def test_screenshots_are_uploaded_before_old_ones_go(self):
        arguments = dict(version_number="1.9.0", locale="tr", group="G", files=[str(self.picture)], replace=True)
        store.run("ios_screenshots", arguments)
        self.assertEqual([b"012345", b"6789"], [c[2] for c in self.did("PUT upload.test")])
        order = [f"{c[0]} {c[1]}" for c in self.calls]
        self.assertLess(max(i for i, c in enumerate(order) if "appAssetLibraryImages/I" in c), next(i for i, c in enumerate(order) if c.startswith("DELETE")))
        self.calls.clear()
        self.image = "FAILED"
        with self.assertRaisesRegex(store.StoreError, "refused"):
            store.run("ios_screenshots", arguments)
        self.assertEqual([], self.did("DELETE"))

    def test_submit(self):
        store.run("ios_submit", dict(version_number="1.9.0", confirm=True))
        self.assertEqual(1, len(self.did("POST api.appstoreconnect.apple.com/v1/reviewSubmissionItems")))
        self.assertTrue(self.did("PATCH api.appstoreconnect.apple.com/v1/reviewSubmissions/S")[0][2]["data"]["attributes"]["submitted"])
        self.calls.clear()
        self.items = [{"relationships": {"appStoreVersion": {"data": {"id": "V"}}}}]
        store.run("ios_submit", dict(version_number="1.9.0", confirm=True))
        self.assertEqual([], self.did("reviewSubmissionItems"))

    def test_android_release(self):
        aab = self.picture.with_suffix(".aab")
        aab.write_bytes(b"bundle")
        store.run("android_release", dict(track="production", aab=str(aab), percent=20, notes={"tr-TR": "Yeni"}, confirm=True))
        sent = self.did("PUT androidpublisher")[0][2]["releases"]
        self.assertEqual((["230"], "inProgress", .2), (sent[0]["versionCodes"], sent[0]["status"], sent[0]["userFraction"]))
        self.assertEqual(["222"], sent[1]["versionCodes"])
        self.assertEqual(b"bundle", self.did("/bundles")[0][2])
        self.assertEqual(1, len(self.did(":commit")))
        self.calls.clear()
        self.fail = "PUT androidpublisher"
        with self.assertRaises(store.StoreError):
            store.run("android_release", dict(track="production", version_code="230", confirm=True))
        self.assertEqual((0, 1), (len(self.did(":commit")), len(self.did("DELETE"))))

    def test_bad_input_and_keys(self):
        for name, arguments in (("reviews", {"store": "x"}), ("reviews", {}), ("status", {"a": 1}), ("nope", {}),
                                ("build_download", {"url": "https://evil.test/a", "to": "/tmp/never"})):
            with self.assertRaises(store.StoreError):
                store.run(name, arguments)
        (store.KEYS / "codemagic.token").chmod(0o644)
        with self.assertRaisesRegex(store.StoreError, "read by others"):
            store.run("build_apps", {})
        self.assertEqual([], self.calls)

    def test_keys_are_checked_and_stored_for_the_owner_only(self):
        given = self.dir.name + "/given"
        Path(given).write_text(pem(self.ec))
        store.KEYS = Path(self.dir.name) / "new"
        with mock.patch("builtins.input", side_effect=["com.example.app", "com.example.app", given, "KEY1234567", "0" * 8 + "-0000-0000-0000-" + "0" * 12, given]), \
                mock.patch("getpass.getpass", return_value="token-token"), mock.patch("builtins.print") as shown:
            store.ask_keys()
        self.assertEqual({"app.json", "apple.p8", "apple.json", "codemagic.token"}, {f.name for f in store.KEYS.iterdir()})
        self.assertEqual({0o600}, {f.stat().st_mode & 0o777 for f in store.KEYS.iterdir()})
        self.assertNotIn("PRIVATE", str(shown.mock_calls))
        self.assertIn("not saved", str(shown.mock_calls))

    def test_github_token_and_git_credential(self):
        with self.assertRaises(store.StoreError):
            store.save_github("not-a-token")
        token = "ghp_" + "a" * 36
        store.save_github(token + "\n")
        self.assertEqual(token, (store.KEYS / "github.token").read_text())
        asked = ["protocol=https", "host=github.com"]
        self.assertEqual(f"username=x-access-token\npassword={token}\n", store.git_credential("get", asked))
        self.assertEqual("", store.git_credential("store", asked))
        self.assertEqual("", store.git_credential("get", ["protocol=https", "host=evil.test"]))
        self.assertEqual("", store.git_credential("get", ["protocol=http", "host=github.com"]))
        (store.KEYS / "github.token").unlink()
        self.assertEqual("", store.git_credential("get", asked))

    def test_mcp_over_stdio(self):
        asked = [dict(id=1, method="initialize", params={"protocolVersion": "2025-11-25"}), dict(method="notifications/initialized"),
                 dict(id=2, method="tools/list"), dict(id=3, method="tools/call", params={"name": "ios_submit", "arguments": {"version_number": "1"}}),
                 dict(id=4, method="other"), dict(id=5, method="tools/call", params={"name": "build_apps"})]
        done = subprocess.run([sys.executable, HERE], input="\n".join(json.dumps({"jsonrpc": "2.0"} | a) for a in asked) + "\nbad\n",
                              capture_output=True, text=True, env={"STORE_KEYS": "/nonexistent", "PATH": "/usr/bin"}, timeout=30)
        got = [json.loads(l) for l in done.stdout.splitlines()]
        self.assertEqual([1, 2, 3, 4, 5, None], [g["id"] for g in got])
        self.assertEqual("2025-11-25", got[0]["result"]["protocolVersion"])
        self.assertEqual(len([n for n in store.TOOLS if not n.startswith(("instagram_", "plesk_", "cloudflare_"))]), len(got[1]["result"]["tools"]))
        self.assertTrue(got[2]["result"]["isError"])
        self.assertEqual(-32601, got[3]["error"]["code"])
        self.assertIn("Key missing", got[4]["result"]["content"][0]["text"])


if __name__ == "__main__":
    unittest.main()
