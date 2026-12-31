# SPDX-License-Identifier: Apache-2.0
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from unittest.mock import patch
from urllib.parse import urlsplit

from scripts.satarb_wallet import approve


class TestApproval(unittest.TestCase):
    def test_loopback_requires_same_origin(self):
        signature = "0x" + "ab" * 65

        def visit(url):
            target = urlsplit(url)
            self.assertEqual(target.hostname, "127.0.0.1")
            conn = HTTPConnection(target.netloc, timeout=4)
            try:
                conn.request("GET", target.path)
                page = conn.getresponse()
                self.assertEqual(page.status, 200)
                self.assertEqual(page.getheader("Cache-Control"), "no-store")
                self.assertIn(b"Review in wallet", page.read())
                for origin, expected in [("https://example.org", 403), ("http://" + target.netloc, 204)]:
                    conn.request("POST", target.path, signature, {"Origin": origin})
                    response = conn.getresponse()
                    response.read()
                    self.assertEqual(response.status, expected)
            finally:
                conn.close()

        tasks = []
        with ThreadPoolExecutor(max_workers=1) as pool:
            def launch(url):
                tasks.append(pool.submit(visit, url))
                return True

            with patch("scripts.satarb_wallet.webbrowser.open", side_effect=launch):
                result = approve({"message": {"validBefore": int(time.time()) + 12}})
            tasks[0].result()
            self.assertEqual(result, signature)

    def test_browser_unavailable(self):
        with patch("scripts.satarb_wallet.webbrowser.open", return_value=False):
            with self.assertRaises(RuntimeError):
                approve({"message": {"validBefore": int(time.time()) + 120}})
