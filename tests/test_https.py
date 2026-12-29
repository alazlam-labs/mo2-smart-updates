"""HTTPS-only URL validation in core.py."""

import os
import sys
import unittest
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mo2_smart_updates import core  # noqa: E402


class RequireHttpsTest(unittest.TestCase):
    def test_https_url_is_accepted(self):
        url = "https://api.nexusmods.com/v1/games/finalfantasy12/mods/1.json"
        self.assertEqual(core.require_https(url), url)

    def test_http_url_is_rejected(self):
        with self.assertRaises(core.NexusError):
            core.require_https("http://api.nexusmods.com/v1/test")

    def test_file_url_is_rejected(self):
        with self.assertRaises(core.NexusError):
            core.require_https("file:///etc/passwd")

    def test_missing_host_is_rejected(self):
        with self.assertRaises(core.NexusError):
            core.require_https("https:///no-host")

    def test_empty_url_is_rejected(self):
        with self.assertRaises(core.NexusError):
            core.require_https("")


class SafeRedirectTest(unittest.TestCase):
    def request(self):
        return urllib.request.Request(
            "https://api.nexusmods.com/v1/test",
            headers={"apikey": "test-key"},
        )

    def test_non_https_redirect_is_refused(self):
        handler = core.SafeRedirectHandler()
        with self.assertRaises(core.NexusError):
            handler.redirect_request(
                self.request(), None, 302, "Found", {},
                "http://other.example.invalid/path",
            )

    def test_apikey_is_removed_on_a_host_change(self):
        handler = core.SafeRedirectHandler()
        redirected = handler.redirect_request(
            self.request(), None, 302, "Found", {},
            "https://other.example.invalid/path",
        )
        self.assertIsNotNone(redirected)
        self.assertFalse(
            any(key.lower() == "apikey" for key in redirected.headers)
        )

    def test_apikey_is_kept_on_the_same_host(self):
        handler = core.SafeRedirectHandler()
        redirected = handler.redirect_request(
            self.request(), None, 302, "Found", {},
            "https://api.nexusmods.com/v2/other",
        )
        self.assertIsNotNone(redirected)
        self.assertTrue(
            any(key.lower() == "apikey" for key in redirected.headers)
        )


if __name__ == "__main__":
    unittest.main()
