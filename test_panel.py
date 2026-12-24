"""Uses the panel like a browser does; the stores are pretended."""
import json, io, os, re, tempfile, threading, time, unittest
from pathlib import Path
from unittest import mock
import requests, waitress
from cryptography.hazmat.primitives.asymmetric import ec
from test_store import pem
os.environ["BASE_PATH"] = "/shop"
import panel, store

FIRST, SECOND = "first-password", "my own long password"


class Panel(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        store.KEYS = Path(folder.name)
        panel._failed.clear()
        panel.forget()
        panel.set_password("Owner", FIRST, True)
        self.web = panel.app.test_client()

    def get(self, path, web=None):
        return (web or self.web).get("/shop" + path, base_url="https://x.test")

    def post(self, path, data, page="/giris", web=None, address="1.1.1.1"):
        web = web or self.web
        token = re.search(r'name="csrf" value="([^"]+)"', self.get(page, web).text).group(1)
        return web.post("/shop" + path, base_url="https://x.test", data={"csrf": token} | data, headers={"X-Forwarded-For": address})

    def enter(self, password=SECOND, web=None):
        return self.post("/giris", {"user": "owner", "password": password}, web=web)

    def ready(self):
        self.enter(FIRST)
        self.post("/hesap", {"old": FIRST, "new": SECOND, "again": SECOND}, "/hesap")

    def test_everything_needs_a_sign_in(self):
        pages = [r for r in panel.app.url_map.iter_rules() if r.endpoint not in ("login", "static")]
        self.assertGreater(len(pages), 10)
        for rule in pages:
            path = re.sub("<[^>]+>", "apple", rule.rule)
            if "GET" in rule.methods:
                self.assertIn(self.get(path).status_code, (302, 401), path)
            else:
                self.assertEqual("/shop/giris", self.post(path, {}).headers["Location"], path)
        self.assertEqual([], [f.name for f in store.KEYS.iterdir() if f.name != "panel.json"])

    def test_first_password_must_be_replaced(self):
        self.assertEqual(302, self.enter(FIRST).status_code)
        self.assertEqual("/shop/hesap", self.get("/ayarlar").headers["Location"])
        for bad in ({"old": "x", "new": SECOND, "again": SECOND}, {"old": FIRST, "new": "short", "again": "short"},
                    {"old": FIRST, "new": SECOND, "again": "other other other"}, {"old": FIRST, "new": FIRST, "again": FIRST}):
            self.post("/hesap", bad, "/hesap")
            self.assertTrue(panel.account()["must_change"])
        other = panel.app.test_client()
        self.enter(FIRST, other)
        self.post("/hesap", {"old": FIRST, "new": SECOND, "again": SECOND}, "/hesap")
        self.assertEqual(200, self.get("/ayarlar").status_code)
        self.assertEqual("/shop/giris", self.get("/ayarlar", other).headers["Location"])
        self.assertEqual(401, self.enter(FIRST, panel.app.test_client()).status_code)
        self.assertNotIn(SECOND, (store.KEYS / "panel.json").read_text())

    def test_signing_out_ends_a_copied_session(self):
        self.ready()
        copy = panel.app.test_client()
        copy.set_cookie(panel.app.config["SESSION_COOKIE_NAME"], self.web.get_cookie(panel.app.config["SESSION_COOKIE_NAME"], "x.test", "/shop").value, domain="x.test", path="/shop", secure=True)
        self.assertEqual(self.get("/hesap", copy).status_code, 200)
        self.post("/cikis", {}, "/hesap")
        self.assertEqual(self.get("/hesap", copy).status_code, 302)
        self.assertEqual(self.enter().status_code, 302)
        self.assertEqual(self.get("/hesap").status_code, 200)

    def test_guessing_is_stopped_per_address(self):
        for _ in range(panel.TRIES):
            self.assertEqual(401, self.enter("wrong").status_code)
        self.assertEqual(429, self.enter(FIRST).status_code)
        self.assertEqual(302, self.post("/giris", {"user": "Owner", "password": FIRST}, address="2.2.2.2").status_code)

    def test_the_real_server_passes_the_visitor_address_on(self):
        server = waitress.create_server(panel.app, listen="127.0.0.1:0", **panel.SERVER)
        threading.Thread(target=server.run, daemon=True).start()
        self.addCleanup(server.close)
        seen = []
        with mock.patch("panel.blocked", side_effect=lambda address: seen.append(address) or True):
            url, web = f"http://127.0.0.1:{server.effective_port}/shop/giris", requests.Session()
            page = web.get(url, timeout=10)
            token = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
            cookie = {"Cookie": page.headers["Set-Cookie"].split(";")[0], "X-Forwarded-For": "9.9.9.9, 3.3.3.3"}
            self.assertEqual(429, web.post(url, data={"csrf": token}, headers=cookie, timeout=10).status_code)
        self.assertEqual(["3.3.3.3"], seen)

    def test_forged_forms_are_refused(self):
        self.ready()
        self.web.post("/shop/ayarlar/codemagic", base_url="https://x.test", data={"text": "token-token"})
        self.web.post("/shop/ayarlar/codemagic", base_url="https://x.test", data={"text": "token-token", "csrf": "ğ"})
        self.assertFalse((store.KEYS / "codemagic.token").exists())

    def test_keys_are_stored_and_never_shown(self):
        self.ready()
        secret = pem(ec.generate_private_key(ec.SECP256R1()))
        ids = {"key_id": "KEY1234567", "issuer_id": "0" * 8 + "-0000-0000-0000-" + "0" * 12}
        self.post("/ayarlar/uygulama", {"ios": "com.example.app", "android": "com.example.app"}, "/ayarlar")
        self.post("/ayarlar/apple", ids | {"text": "nonsense"}, "/ayarlar")
        self.assertFalse((store.KEYS / "apple.p8").exists())
        with mock.patch("store.apple", return_value={"data": [{"id": "1", "attributes": {"bundleId": "com.example.app"}}]}):
            self.post("/ayarlar/apple", ids | {"file": (io.BytesIO(secret.encode()), "key.p8")}, "/ayarlar")
        self.assertEqual(0o600, (store.KEYS / "apple.p8").stat().st_mode & 0o777)
        page = self.get("/ayarlar").text
        self.assertIn("Bağlantı çalışıyor", page)
        self.assertIn("KEY1234567", page)
        self.assertNotIn(secret.split("\n")[1], page + self.get("/anahtarlar").text)
        self.post("/ayarlar/apple/sil", {}, "/ayarlar")
        self.assertFalse((store.KEYS / "apple.p8").exists())

    def test_github_token_is_stored_and_never_shown(self):
        self.ready()
        token = "github_pat_" + "b" * 40
        self.post("/ayarlar/github", {"text": "ghx_nope"}, "/ayarlar")
        self.assertFalse((store.KEYS / "github.token").exists())
        with mock.patch("store.github", return_value={"login": "someone"}) as asked:
            self.post("/ayarlar/github", {"text": token}, "/ayarlar")
        asked.assert_called_with("GET", "/user")
        self.assertEqual(0o600, (store.KEYS / "github.token").stat().st_mode & 0o777)
        page = self.get("/ayarlar").text
        self.assertIn("Bağlantı çalışıyor", page)
        self.assertNotIn(token, page + self.get("/anahtarlar").text)
        self.post("/ayarlar/github/sil", {}, "/ayarlar")
        self.assertFalse((store.KEYS / "github.token").exists())

    def test_plesk_login_is_stored_and_the_password_never_shown(self):
        self.ready()
        login = {"url": "https://plesk.example.com:8445/smb/", "user": "someone", "password": "plesk-secret"}
        refused = store.StoreError("GET /api/v2/domains: HTTP 401: no")
        with mock.patch("store.send", side_effect=refused):
            self.post("/ayarlar/plesk", login, "/ayarlar")
        self.assertFalse((store.KEYS / "plesk.json").exists())
        self.assertIn("kabul etmedi", self.get("/ayarlar").text)
        blocked = store.StoreError("GET /api/v2/domains: HTTP 403: disabled by admin access policy for 1.2.3.4")
        with mock.patch("store.send", side_effect=blocked):
            self.post("/ayarlar/plesk", login, "/ayarlar")
        self.assertIn("Kaydedildi ama bağlanılamadı. Plesk bu sunucunun adresine", self.get("/ayarlar").text)
        with mock.patch("store.send", return_value=[]):
            self.post("/ayarlar/plesk", login, "/ayarlar")
        page = self.get("/ayarlar").text
        self.assertIn("Bağlantı çalışıyor", page)
        self.assertIn("https://plesk.example.com:8445", page)
        self.assertNotIn("plesk-secret", page)
        self.post("/ayarlar/plesk/sil", {}, "/ayarlar")
        self.assertFalse((store.KEYS / "plesk.json").exists())

    def test_cloudflare_token_is_kept_only_when_it_works(self):
        self.ready()
        token, file = "cfut_" + "a" * 48, store.KEYS / "cloudflare.token"
        for given, answer, said in (("cfk_" + "a" * 48, None, "Global API Key"), ("short", None, "eksiksiz"), (token, {"result": []}, "hiçbir alan adını görmüyor"),
                                    (token, store.StoreError("GET /client/v4/zones: HTTP 403: 9109: Invalid access token"), "kabul etmedi"),
                                    (token, store.StoreError("GET /client/v4/zones: HTTP 403: 9109: Cannot use the access token from location: 1.2.3.4"), "IP")):
            with mock.patch("store.send", side_effect=[answer]):
                self.post("/ayarlar/cloudflare", {"text": given}, "/ayarlar")
            self.assertIn(said, self.get("/ayarlar").text)
            self.assertFalse(file.exists())
        with mock.patch("store.send", return_value={"result": [{"id": "1", "name": "example.com"}]}):
            self.post("/ayarlar/cloudflare", {"text": f" {token} "}, "/ayarlar")
        page = self.get("/ayarlar").text
        self.assertIn("Bağlantı çalışıyor", page)
        self.assertNotIn(token, page)
        self.assertEqual((token, 0o600), (file.read_text(), file.stat().st_mode & 0o777))
        self.assertIn("permissionGroupKeys=%5B%7B%22key%22%3A%22zone%22", self.get("/anahtarlar").text)

    def test_store_texts_are_escaped_and_states_shown(self):
        self.ready()
        bad = [{"id": "1", "rating": 4, "title": "<script>x</script>", "body": "ok", "createdDate": "2026-12-01"}]
        with mock.patch("store.reviews", return_value=bad):
            self.assertNotIn("<script>", self.get("/veri/yorumlar/ios").text)
        for state, (stage, text, _) in panel.STATES.items():
            panel.forget()
            with mock.patch("store.ios_status", return_value={"versions": [{"version": "1.0", "state": state}], "builds": []}):
                page = self.get("/veri/apple").text
            self.assertIn(text, page)
            self.assertIn(f'class="here" aria-current="step">{panel.STAGES[stage]}<', page)
        self.assertIn("Anahtar girilmemiş", self.get("/veri/google").text)

    def test_panel_can_be_installed_and_links_the_test_phone(self):
        page = self.get("/giris").text
        self.assertIn('rel="manifest" href="/shop/static/app.webmanifest"', page)
        answer = self.get("/static/app.webmanifest")
        self.assertEqual("application/manifest+json", answer.mimetype)
        manifest = json.loads(answer.data)
        self.assertEqual(("../", "../"), (manifest["start_url"], manifest["scope"]))
        for icon in manifest["icons"]:
            self.assertTrue(Path(panel.app.root_path, "static", icon["src"]).exists())
        self.ready()
        self.assertNotIn("Telefon</a>", self.get("/hesap").text)
        with mock.patch("panel.PHONE", "/shop/phone/"):
            self.assertIn('<a href="/shop/phone/">Telefon</a>', self.get("/hesap").text)

    def test_second_step(self):
        self.assertEqual("287082", panel.code_at("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", 1))  # RFC 6238
        self.ready()
        other = panel.app.test_client()
        self.enter(web=other)
        key = re.search(r'class="key">([A-Z2-7]+)<', self.get("/iki-adim").text).group(1)
        self.assertIn(key, self.get("/iki-adim").text)  # the same key until it is confirmed
        now = [int(time.time())]
        code = lambda: panel.code_at(key, now[0] // 30)
        with mock.patch("panel.time.time", lambda: now[0]):
            self.post("/iki-adim", {"password": SECOND, "code": "000000"}, "/iki-adim")
            self.post("/iki-adim", {"password": "wrong", "code": code()}, "/iki-adim")
            self.assertNotIn("code_key", panel.account())
            page = self.post("/iki-adim", {"password": SECOND, "code": code()}, "/iki-adim").text
            spare = re.findall(r"<li><code>([0-9a-f]{10})</code>", page)
            self.assertEqual(6, len(spare))
            self.assertNotIn(spare[0], (store.KEYS / "panel.json").read_text())
            self.assertEqual(200, self.get("/ayarlar").status_code)
            self.assertEqual(302, self.get("/ayarlar", other).status_code)
            panel._failed.clear()

            def enter(code):
                web = panel.app.test_client()
                return self.post("/giris", {"user": "owner", "password": SECOND, "code": code}, web=web).status_code
            self.assertIn('name="code"', self.get("/giris", other).text)
            self.assertEqual(401, enter(""))
            self.assertEqual(401, enter(code()))  # used when it was switched on
            now[0] += 60
            self.assertEqual(302, enter(code()[:3] + " " + code()[3:]))
            self.assertEqual(401, enter(code()))
            self.assertEqual(302, enter(spare[0]))
            self.assertEqual(401, enter(spare[0]))
            panel._failed.clear()
            # A new password keeps the second step; a first password from the shell ends it.
            self.post("/hesap", {"old": SECOND, "new": "another long password", "again": "another long password"}, "/hesap")
            self.assertIn("code_key", panel.account())
            now[0] += 60
            self.post("/iki-adim", {"password": "another long password", "code": code()}, "/iki-adim")
            self.assertNotIn("code_key", panel.account())
            self.assertNotIn('name="code"', self.get("/giris", other).text)

    def test_addresses_and_headers(self):
        self.assertEqual(308, self.web.get("/shop").status_code)
        self.assertEqual(404, self.web.get("/shopping/giris").status_code)
        answer = self.get("/giris")
        self.assertIn("frame-ancestors 'none'", answer.headers["Content-Security-Policy"])
        cookie = answer.headers["Set-Cookie"]
        for part in ("Secure", "HttpOnly", "SameSite=Lax", "Path=/shop"):
            self.assertIn(part, cookie)
        for page in Path(panel.app.root_path, "templates").iterdir():
            self.assertNotRegex(page.read_text(), r"\son\w+=|\sstyle=|\|\s*safe")


if __name__ == "__main__":
    unittest.main()
