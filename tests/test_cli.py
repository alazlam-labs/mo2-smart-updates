"""CLI output tests."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mo2_smart_updates import cli, core  # noqa: E402


class FakeClient:
    game_domain = "finalfantasy12"
    hourly_remaining = 99

    def __init__(self, *args, **kwargs):
        pass

    def check(self, meta, name, cache, downloads):
        return {
            "status": core.UPDATE,
            "modid": 9001,
            "fileid": 9002,
            "resolved_by": "meta",
            "guessed": False,
            "installed_name": "Example Mod-9001-1-0-1700000000.7z",
            "target_file_id": 9003,
            "target_name": "Example Target.7z",
            "target_size": 1024,
            "reason": "",
        }

    def files(self, modid):
        return {
            "files": [
                {
                    "file_id": 9003,
                    "file_name": "Example Target-9001-2-0-1700000000.7z",
                    "name": "Example Target",
                    "category_id": 1,
                    "category_name": "MAIN",
                    "version": "2.0",
                }
            ]
        }

    def download_link(self, modid, fileid):
        return "https://cdn.example.invalid/example.7z"


class JsonOutputTest(unittest.TestCase):
    def test_json_output_is_not_mixed_with_download_check_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            mods = os.path.join(tmp, "mods")
            mod = os.path.join(mods, "Example Mod")
            os.makedirs(mod)
            with open(os.path.join(mod, "meta.ini"), "w", encoding="utf-8") as fh:
                fh.write(
                    "[General]\n"
                    "gameName=finalfantasy12\n"
                    "modid=9001\n"
                    "version=1.0\n"
                    "installationFile=downloads/"
                    "Example Mod-9001-1-0-1700000000.7z\n"
                )
            stdout = io.StringIO()
            stderr = io.StringIO()
            with mock.patch.object(
                core, "get_api_key",
                return_value=("test-key", "NEXUS_API_KEY"),
            ), mock.patch.object(cli.core, "NexusClient", FakeClient), \
                    mock.patch.object(cli, "CACHE_PATH",
                                      os.path.join(tmp, "cache.json")):
                with contextlib.redirect_stdout(stdout), \
                        contextlib.redirect_stderr(stderr):
                    code = cli.main(
                        ["--mods", mods, "--json", "--check-downloads"]
                    )
        self.assertEqual(code, 0)
        data = json.loads(stdout.getvalue())
        self.assertEqual(data["download_check"], {"ok": 1, "fail": 0})
        self.assertEqual(data["rows"][0]["status"], core.UPDATE)
        self.assertIn("download link check", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
