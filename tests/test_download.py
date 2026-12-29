"""Tests for the download path in core.py.

Bug 2 was that every UPDATE row failed with "nothing to download": the mod id
was taken from ``[installedFiles]``, which is empty for a loose-archive install,
instead of ``[General] modid``. These tests lock the resolution and the reason
Nexus gives when it has no direct link. No network: urlopen is patched, and the
download link must still be an https URL.
"""

import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mo2_smart_updates import core  # noqa: E402

# What an archive-installed mod looks like: [General] modid is set, the
# [installedFiles] section is empty.
META = """[General]
gameName=finalfantasy12
modid=9001
version=1.5.1
installationFile=downloads/Some Mod-9001-1-5-1-1700000000.7z

[installedFiles]
size=0
"""

NO_MODID_META = """[General]
gameName=finalfantasy12
version=1.0
"""

FILES = {
    "files": [
        {
            "file_id": 9002,
            "file_name": "Some Mod-9001-1-5-1-1700000000.7z",
            "name": "Some Mod",
            "category_id": 1,
            "category_name": "MAIN",
            "version": "1.5.1",
            "size_kb": 1024,
        },
        {
            "file_id": 9003,
            "file_name": "Some Mod-9001-2-0-0-1700000000.7z",
            "name": "Some Mod",
            "category_id": 1,
            "category_name": "MAIN",
            "version": "2.0.0",
            "size_kb": 2000,
        },
    ]
}


class FakeResponse:
    """Minimal urlopen response with a content-length header."""

    def __init__(self, body=b"fake update payload"):
        self._body = body
        self._offset = 0
        self.headers = {"content-length": str(len(body))}

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def read(self, size=-1):
        if self._offset >= len(self._body):
            return b""
        if size is None or size < 0:
            chunk = self._body[self._offset:]
            self._offset = len(self._body)
            return chunk
        chunk = self._body[self._offset:self._offset + size]
        self._offset += len(chunk)
        return chunk


class FakeClient:
    """Stands in for NexusClient: no network, and it records what was asked."""

    game_domain = "finalfantasy12"
    LINK = "https://cdn.example.invalid/updates/update.7z"

    def __init__(self, payload=None, link=LINK):
        self.payload = FILES if payload is None else payload
        self._link = link
        self.calls = []

    def files(self, modid):
        self.calls.append(("files", modid))
        return self.payload

    def download_link(self, modid, fileid):
        self.calls.append(("download_link", modid, fileid))
        if not self._link:
            raise core.NexusError("%s for file %d" % (core.NO_LINK_REASON, fileid))
        return self._link


class DownloadTarget(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.downloads = os.path.join(self._tmp.name, "downloads")
        patcher = mock.patch.object(
            core, "urlopen", return_value=FakeResponse()
        )
        self.urlopen = patcher.start()
        self.addCleanup(patcher.stop)

    def test_uses_the_general_modid(self):
        client = FakeClient()
        path = core.download_target(client, META, 9003, self.downloads)
        self.assertEqual(client.calls[0], ("files", 9001))
        self.assertIn(("download_link", 9001, 9003), client.calls)
        self.assertTrue(os.path.isfile(path))
        with open(path, "rb") as handle:
            self.assertEqual(handle.read(), b"fake update payload")
        request = self.urlopen.call_args[0][0]
        self.assertTrue(request.full_url.startswith("https://"))

    def test_writes_the_meta_mo2_needs(self):
        client = FakeClient()
        path = core.download_target(client, META, 9003, self.downloads)
        with open(path + ".meta", "r", encoding="utf-8") as handle:
            meta = handle.read()
        self.assertIn("modID=9001", meta)
        self.assertIn("fileID=9003", meta)
        self.assertIn("gameName=finalfantasy12", meta)

    def test_no_modid_still_raises_nothing_to_download(self):
        client = FakeClient()
        with self.assertRaises(core.NexusError) as caught:
            core.download_target(client, NO_MODID_META, 9003, self.downloads)
        self.assertIn("nothing to download", str(caught.exception))
        self.assertEqual(client.calls, [])
        self.urlopen.assert_not_called()

    def test_target_missing_from_the_page_is_reported(self):
        client = FakeClient()
        with self.assertRaises(core.NexusError) as caught:
            core.download_target(client, META, 9999, self.downloads)
        self.assertIn("no longer on the mod page", str(caught.exception))
        self.urlopen.assert_not_called()

    def test_no_link_from_nexus_is_a_stated_reason(self):
        client = FakeClient(link="")
        with self.assertRaises(core.NexusError) as caught:
            core.download_target(client, META, 9003, self.downloads)
        self.assertIn(core.NO_LINK_REASON, str(caught.exception))
        self.assertFalse(os.path.exists(self.downloads),
                         "a failed link request must write nothing")
        self.urlopen.assert_not_called()

    def test_a_non_https_link_is_refused(self):
        client = FakeClient(link="file:///etc/passwd")
        with self.assertRaises(core.NexusError) as caught:
            core.download_target(client, META, 9003, self.downloads)
        self.assertIn("non-https", str(caught.exception))
        self.urlopen.assert_not_called()

    def test_a_timeout_becomes_a_nexus_error(self):
        self.urlopen.side_effect = TimeoutError("timed out")
        client = FakeClient()
        with self.assertRaises(core.NexusError) as caught:
            core.download_target(client, META, 9003, self.downloads)
        self.assertIn("timed out", str(caught.exception))

    def test_an_existing_file_is_left_alone(self):
        client = FakeClient()
        os.makedirs(self.downloads)
        existing = os.path.join(
            self.downloads, "Some Mod-9001-2-0-0-1700000000.7z"
        )
        with open(existing, "wb") as handle:
            handle.write(b"already here")
        with self.assertRaises(core.NexusError) as caught:
            core.download_target(client, META, 9003, self.downloads)
        self.assertIn("already in the downloads folder", str(caught.exception))
        with open(existing, "rb") as handle:
            self.assertEqual(handle.read(), b"already here")
        self.urlopen.assert_not_called()


class ModIdForDownload(unittest.TestCase):
    def test_general_modid_wins(self):
        self.assertEqual(core.mod_id_for_download(META), 9001)

    def test_installed_files_is_the_fallback(self):
        meta = ("[General]\nmodid=0\n[installedFiles]\nsize=1\n"
                "1\\modid=9008\n1\\fileid=9007\n")
        self.assertEqual(core.mod_id_for_download(meta), 9008)

    def test_nothing_at_all_is_zero(self):
        self.assertEqual(core.mod_id_for_download(NO_MODID_META), 0)


class DownloadNameTest(unittest.TestCase):
    def test_windows_reserved_names_are_prefixed(self):
        self.assertEqual(
            core._safe_download_name({"file_name": "CON.txt"}, 9001, 9003),
            "_CON.txt",
        )
        self.assertEqual(
            core._safe_download_name({"file_name": "nul"}, 9001, 9003),
            "_nul",
        )
        self.assertEqual(
            core._safe_download_name({"file_name": "COM1.7z"}, 9001, 9003),
            "_COM1.7z",
        )

    def test_invalid_path_characters_are_replaced(self):
        self.assertEqual(
            core._safe_download_name({"file_name": "bad name?.zip"}, 9001, 9003),
            "bad name_.zip",
        )


if __name__ == "__main__":
    unittest.main()
