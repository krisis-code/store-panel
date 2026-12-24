"""Instagram is pretended; no request leaves this machine."""
import json, tempfile, time, unittest
from pathlib import Path
from unittest import mock
import instagram, store
from store import StoreError

TOKEN = "IG" + "a" * 80
ME = {"user_id": "17841400000000000", "username": "someone", "followers_count": 1234, "media_count": 1}
POST = {"id": "17900000000000001", "caption": "<b>hi</b>", "media_type": "VIDEO", "media_product_type": "REELS",
        "permalink": "https://www.instagram.com/reel/x/", "timestamp": "2026-12-01T10:00:00+0000"}


class Instagram(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        store.KEYS = Path(folder.name)
        instagram.save_token(TOKEN)
        self.asked, self.unsupported = [], set()
        patch = mock.patch("store.send", side_effect=self.meta)
        patch.start()
        self.addCleanup(patch.stop)

    def meta(self, method, url, headers=None, params=None):
        self.assertEqual("GET", method)
        self.asked.append((url, params))
        if url.endswith("/refresh_access_token"):
            return {"access_token": "IG" + "b" * 80, "expires_in": 5184000}
        self.assertNotIn(TOKEN, url + json.dumps(params))
        if url.endswith("/me"):
            return ME
        if url.endswith("/me/media"):
            return {"data": [POST], "paging": {"cursors": {"after": "CUR"}, "next": "https://x?access_token=" + TOKEN}}
        names = params["metric"].split(",")
        if self.unsupported & set(names):
            raise StoreError("GET /x: HTTP 400: metric not supported")
        return {"data": [{"name": n, "values": [{"value": 4500}]} for n in names]}

    def test_only_reading_tools(self):
        mine = {n: t for n, t in store.TOOLS.items() if n.startswith("instagram_")}
        self.assertEqual(5, len(mine))
        self.assertFalse(any(t["publishes"] for t in mine.values()))

    def test_posts_without_the_token(self):
        result = store.run("instagram_posts", {"limit": 5})
        self.assertNotIn(TOKEN, json.dumps(result))
        self.assertEqual("CUR", result["next"])
        self.assertEqual(4.5, result["posts"][0]["insights"]["avg_watch_seconds"])

    def test_one_unsupported_metric_does_not_hide_the_others(self):
        self.unsupported = {"reposts"}
        numbers = store.run("instagram_posts", {})["posts"][0]["insights"]
        self.assertEqual(4500, numbers["views"])
        self.assertNotIn("reposts", numbers)

    def test_refused_token_is_reported_at_once(self):
        with mock.patch("store.send", side_effect=StoreError("GET /me: HTTP 400: Error validating access token")) as sent:
            with self.assertRaises(StoreError):
                instagram.metrics("1/insights", ["a", "b"])
            self.assertEqual(1, sent.call_count)

    def test_token_renews_itself_and_survives_a_failure(self):
        old = {"token": TOKEN, "renewed": int(time.time()) - 8 * 86400, "expires": int(time.time()) + 86400}
        store.save_key("instagram.json", json.dumps(old))
        with mock.patch("store.send", side_effect=StoreError("down")):
            self.assertEqual(TOKEN, instagram.token())
        self.assertEqual(TOKEN, instagram.token())  # not tried again within the hour
        store.save_key("instagram.json", json.dumps(old))
        self.assertEqual("IG" + "b" * 80, instagram.token())
        self.assertGreater(instagram.days_left(), 58)
        self.assertEqual(0o600, (store.KEYS / "instagram.json").stat().st_mode & 0o777)

    def test_a_day_is_noted_once(self):
        self.assertTrue(instagram.note_today())
        self.assertFalse(instagram.note_today())
        self.assertEqual([1234], [d["followers"] for d in instagram.instagram_history().values()])
        self.assertEqual(1, len(instagram.instagram_history(POST["id"])))

    def test_a_unified_token_asks_the_other_host_for_the_shared_account(self):
        secret, number = "EA" + "c" * 200, ME["user_id"]
        instagram.save_token(secret)
        asked = []

        def meta(method, url, headers=None, params=None):
            asked.append(url)
            self.assertNotIn(secret, url + json.dumps(params))
            if url.endswith("/me/assigned_instagram_accounts"):
                return {"data": [{"id": number, "username": "someone"}]}
            if url.endswith("/" + number):
                return {"id": number, "username": "someone", "followers_count": 1234}
            return {"data": [POST]} if url.endswith(f"/{number}/media") else {"data": [{"name": n, "values": [{"value": 1}]} for n in params["metric"].split(",")]}
        with mock.patch("store.send", side_effect=meta):
            result = store.run("instagram_account", {})
            self.assertEqual((number, None), (result["profile"]["user_id"], result["token_days_left"]))
            self.assertEqual(1, len(store.run("instagram_posts", {})["posts"]))
        self.assertTrue(all(url.startswith("https://graph.facebook.com/") for url in asked))
        with mock.patch("store.send", return_value={"data": []}), self.assertRaises(StoreError):
            instagram.profile()

    def test_bad_input(self):
        for name, arguments in (("instagram_posts", {"limit": 500}), ("instagram_history", {"post": "../x"}),
                                ("instagram_download", {"post": "../me", "folder": "/tmp"}), ("instagram_download", {"post": POST["id"], "folder": "relative"})):
            with self.assertRaises(StoreError):
                store.run(name, arguments)
        for url in ("http://a.cdninstagram.com/x", "https://cdninstagram.com.evil.test/x", "https://127.0.0.1/x"):
            with self.assertRaises(StoreError):
                instagram.fetch(url, Path("/tmp/never"))

    def test_panel_page(self):
        import panel
        panel.forget()
        panel.set_password("Owner", "first-password", False)
        web = panel.app.test_client()
        base = panel.BASE
        with mock.patch("panel.session", {"epoch": 1, "csrf": "x"}):
            for part in ("hesap", "gonderiler"):
                answer = web.get(f"{base}/veri/instagram/{part}", base_url="https://x.test")
                self.assertEqual(200, answer.status_code)
                self.assertNotIn("<b>hi</b>", answer.text)
                self.assertNotIn(TOKEN, answer.text)
                self.assertIn("4.500", answer.text)
            self.assertNotIn(TOKEN, web.get(base + "/ayarlar", base_url="https://x.test").text)


if __name__ == "__main__":
    unittest.main()
