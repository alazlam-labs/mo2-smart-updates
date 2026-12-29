"""HTTP error handling for Smart Updates, Smart Conflicts, and Download."""

import json
import os
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mo2_smart_updates import conflicts, core  # noqa: E402

META = """[General]
gameName=finalfantasy12
modid=9001
version=1.5.1
nexusFileStatus=1
installationFile=downloads/Some Mod-9001-1-5-1-1700000000.7z

[installedFiles]
size=0
"""

FILES = {
    "files": [
        {
            "file_id": 9003,
            "file_name": "Some Mod-9001-2-0-0-1700000000.7z",
            "name": "Some Mod",
            "category_id": 1,
            "category_name": "MAIN",
            "version": "2.0.0",
        }
    ]
}


class FakeResponse:
    def __init__(self, payload):
        if isinstance(payload, bytes):
            self._body = payload
        else:
            self._body = json.dumps(payload).encode("utf-8")
        self.headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def read(self, size=-1):
        return self._body


def http_error(code):
    return urllib.error.HTTPError(
        "https://api.nexusmods.com/v1/test", code, "HTTP %d" % code, {}, None
    )


class NexusErrorTest(unittest.TestCase):
    def test_code_is_stored(self):
        error = core.NexusError("no access", code=403)
        self.assertEqual(str(error), "no access")
        self.assertEqual(error.code, 403)

    def test_code_defaults_to_none(self):
        self.assertIsNone(core.NexusError("plain").code)


class SmartUpdatesHttpErrorTest(unittest.TestCase):
    def test_http_errors_do_not_abort_the_check(self):
        for code in (403, 404, 429):
            client = core.NexusClient("test-key")
            with mock.patch.object(core, "urlopen", side_effect=http_error(code)):
                with self.assertRaises(core.NexusError) as caught:
                    client.files(9001)
            self.assertEqual(caught.exception.code, code)

            client = core.NexusClient("test-key")
            with mock.patch.object(core, "urlopen", side_effect=http_error(code)):
                result = client.check(META, "Example Mod")
            self.assertEqual(result["status"], core.ERROR)
            self.assertIn(str(code), result["reason"])


class SmartConflictsHttpErrorTest(unittest.TestCase):
    def test_http_errors_become_page_errors(self):
        for code in (403, 404, 429):
            cache = conflicts.CompatCache(None)
            client = core.NexusClient("test-key")
            with mock.patch.object(core, "urlopen", side_effect=http_error(code)):
                pages = conflicts.fetch_pages(client, [9001], cache, now=1000)
            self.assertIn("error", pages[9001])
            self.assertEqual(pages[9001]["summary"], "")
            self.assertIn(str(code), pages[9001]["error"])


class DownloadHttpErrorTest(unittest.TestCase):
    def test_403_is_treated_as_no_direct_link(self):
        client = core.NexusClient("test-key")
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(
                core,
                "urlopen",
                side_effect=[FakeResponse(FILES), http_error(403)],
            ):
                with self.assertRaises(core.NexusError) as caught:
                    core.download_target(client, META, 9003, tmp)
        self.assertEqual(caught.exception.code, 403)
        self.assertIn(core.NO_LINK_REASON, str(caught.exception))

    def test_download_link_http_errors_keep_their_code(self):
        for code in (404, 429):
            client = core.NexusClient("test-key")
            with mock.patch.object(core, "urlopen", side_effect=http_error(code)):
                with self.assertRaises(core.NexusError) as caught:
                    client.download_link(9001, 9003)
            self.assertEqual(caught.exception.code, code)
            self.assertIn(str(code), str(caught.exception))


if __name__ == "__main__":
    unittest.main()
