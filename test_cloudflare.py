"""Cloudflare is pretended; no request leaves this machine."""
import json, tempfile, unittest
from pathlib import Path
from unittest import mock
import cloudflare, store
from store import StoreError

TOKEN = "cfut_" + "a" * 48


class Cloudflare(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        store.KEYS = Path(folder.name)
        store.save_key("cloudflare.token", TOKEN)
        patch = mock.patch("store.send", side_effect=self.api)
        self.sent = patch.start()
        self.addCleanup(patch.stop)

    def api(self, method, url, headers=None, json=None):
        self.assertTrue(url.startswith("https://api.cloudflare.com/client/v4/"))
        self.assertEqual("Bearer " + TOKEN, headers["Authorization"])
        if "/zones?" in url:
            return {"result": [{"id": "z1", "name": "example.com", "status": "active", "plan": {"name": "Free"}}], "result_info": {"total_pages": 1}}
        page = int(url[-1]) if "dns_records" in url else 1
        return {"result": [{"id": f"r{page}", "type": "A", "name": "example.com", "content": "1.2.3.4", "proxied": False}], "result_info": {"total_pages": 2}}

    def test_every_page_of_records_is_read(self):
        found = store.run("cloudflare_dns", {"domain": " Example.com "})
        self.assertEqual("z1", found["zone_id"])
        self.assertEqual(["r1", "r2"], [r["id"] for r in found["records"]])
        self.assertNotIn(TOKEN, json.dumps(found))

    def test_unknown_domain(self):
        with self.assertRaisesRegex(StoreError, "not among"):
            store.run("cloudflare_dns", {"domain": "other.com"})

    def test_changes_need_a_yes_and_stay_inside_the_api(self):
        change = {"method": "DELETE", "path": "/zones/z1/dns_records/r1"}
        with self.assertRaisesRegex(StoreError, "confirm"):
            store.run("cloudflare_change", change)
        for bad in (change | {"method": "GET"}, change | {"path": "/../user"}, change | {"path": "@evil.com/"}):
            with self.assertRaises(StoreError):
                store.run("cloudflare_change", bad | {"confirm": True})
        self.assertEqual(0, self.sent.call_count)
        store.run("cloudflare_change", change | {"confirm": True})
        self.assertEqual("DELETE", self.sent.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
