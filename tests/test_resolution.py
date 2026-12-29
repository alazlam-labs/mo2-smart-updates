"""Frozen tests for the file-id resolution order and the file-id cache.

Written before the code they cover: these fail on core.py as it was before
the resolution steps existed. Run with:  python -m unittest
"""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mo2_smart_updates import core  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def load(name):
    """Return (meta.ini text, files.json payload, fixture folder).

    ``__DIR__`` in a fixture's installationFile becomes the fixture folder, so
    the ".meta next to the archive" case can be tested without absolute paths
    baked into the fixture.
    """
    folder = os.path.join(FIXTURES, name)
    with open(os.path.join(folder, "meta.ini"), "r", encoding="utf-8") as handle:
        meta = handle.read().replace("__DIR__", folder.replace("\\", "/"))
    payload = {}
    path = os.path.join(folder, "files.json")
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    return meta, payload, folder


class CountingClient(core.NexusClient):
    """A client that fails the test if it is asked to make a request."""

    def __init__(self):
        super().__init__("test-key")
        self.calls = []

    def _get(self, path):
        self.calls.append(path)
        raise AssertionError("unexpected Nexus API call: %s" % path)


class ResolutionTest(unittest.TestCase):
    def check(self, name, cache=None, mod_name="Fixture Mod"):
        meta, payload, _folder = load(name)
        return core.check_mod(meta, payload, cache=cache, mod_name=mod_name)


class DotMeta(ResolutionTest):
    """A .meta beside the archive, or beside the name in MO2's downloads folder."""

    def test_fileid_from_dotmeta(self):
        self.assertEqual(self.check("dotmeta")["fileid"], 555)

    def test_dotmeta_beats_the_exact_match(self):
        # files.json also holds a file_name equal to the archive name (id 554).
        self.assertEqual(self.check("dotmeta")["resolved_by"], "dotmeta")

    def test_found_in_the_downloads_folder(self):
        meta, payload, folder = load("dotmeta_downloads")
        result = core.check_mod(meta, payload, downloads_dir=folder)
        self.assertEqual(result["resolved_by"], "dotmeta")
        self.assertEqual(result["fileid"], 777)


class Exact(ResolutionTest):
    """Archive basename equals a file_name on the mod page."""

    def test_fileid(self):
        self.assertEqual(self.check("exact")["fileid"], 601)

    def test_resolved_by(self):
        self.assertEqual(self.check("exact")["resolved_by"], "exact")

    def test_not_marked_guessed(self):
        self.assertFalse(self.check("exact")["guessed"])


class NexusSuffix(ResolutionTest):
    """"-{modid}-{version}-{timestamp}" is stripped, then matched by name."""

    def test_resolved_by_name(self):
        self.assertEqual(self.check("nexus_suffix")["resolved_by"], "name")

    def test_fileid(self):
        self.assertEqual(self.check("nexus_suffix")["fileid"], 701)

    def test_marked_guessed(self):
        self.assertTrue(self.check("nexus_suffix")["guessed"])


class VortexSuffix(ResolutionTest):
    """A trailing "-vortex" is stripped too."""

    def test_resolved_by_name(self):
        self.assertEqual(self.check("vortex_suffix")["resolved_by"], "name")

    def test_fileid(self):
        self.assertEqual(self.check("vortex_suffix")["fileid"], 801)


class AmbiguousName(ResolutionTest):
    """Two files equally close: no guess, and no version to fall back on."""

    def test_no_guess_at_all(self):
        result = self.check("ambiguous_name")
        self.assertEqual(result["status"], "NO_INFO")
        self.assertEqual(result["resolved_by"], "")


class VersionUnique(ResolutionTest):
    """No name match, but one file carries the mod's version."""

    def test_resolved_by_version(self):
        self.assertEqual(self.check("version_unique")["resolved_by"], "version")

    def test_fileid(self):
        self.assertEqual(self.check("version_unique")["fileid"], 1001)


class VersionShared(ResolutionTest):
    """Two files share the mod's version, so nothing is guessed."""

    def test_no_guess_at_all(self):
        result = self.check("version_shared")
        self.assertEqual(result["status"], "NO_INFO")
        self.assertEqual(result["resolved_by"], "")


class NoModId(unittest.TestCase):
    """modid 0 or missing: NO_INFO without asking Nexus anything."""

    def test_no_info_without_an_api_call(self):
        meta, _payload, _folder = load("no_modid")
        client = CountingClient()
        result = client.check(meta, "Fixture Mod")
        self.assertEqual(result["status"], core.NO_INFO)
        self.assertEqual(client.calls, [])


class PageHidden(unittest.TestCase):
    """nexusFileStatus ARCHIVED_HIDDEN: its own status, no API call."""

    def test_page_hidden_without_an_api_call(self):
        meta, _payload, _folder = load("page_hidden")
        client = CountingClient()
        result = client.check(meta, "Fixture Mod")
        self.assertEqual(result["status"], core.PAGE_HIDDEN)
        self.assertEqual(client.calls, [])

    def test_sorts_after_error(self):
        self.assertLess(
            core.SORT_ORDER.index(core.ERROR),
            core.SORT_ORDER.index(core.PAGE_HIDDEN),
        )


class CacheBehaviour(unittest.TestCase):
    """The cache is keyed by mod folder and dies when the mod changes."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "fileid_cache.json")
        self.meta, self.payload, _folder = load("exact")
        self.info = core.mod_info(self.meta)

    def tearDown(self):
        self._tmp.cleanup()

    def _cache_with(self, fileid, resolved_by, installation_file=None,
                    modid=None, guessed=False, rejected=False):
        cache = core.FileIdCache.load(self.path)
        cache.store(
            "Fixture Mod",
            self.info["modid"] if modid is None else modid,
            fileid,
            resolved_by,
            self.info["installation_file"] if installation_file is None else installation_file,
            guessed=guessed,
            rejected=rejected,
        )
        return cache

    def test_hit_reports_cache(self):
        result = core.check_mod(
            self.meta, self.payload, cache=self._cache_with(601, "exact"),
            mod_name="Fixture Mod",
        )
        self.assertEqual(result["resolved_by"], "cache")
        self.assertEqual(result["fileid"], 601)

    def test_cache_beats_dotmeta(self):
        meta, payload, _folder = load("dotmeta")
        info = core.mod_info(meta)
        cache = core.FileIdCache.load(self.path)
        cache.store("Fixture Mod", info["modid"], 556, "exact", info["installation_file"])
        result = core.check_mod(meta, payload, cache=cache, mod_name="Fixture Mod")
        self.assertEqual(result["resolved_by"], "cache")
        self.assertEqual(result["fileid"], 556)

    def test_saved_and_reloaded(self):
        self._cache_with(601, "exact").save()
        self.assertTrue(os.path.isfile(self.path))
        reloaded = core.FileIdCache.load(self.path)
        self.assertIsNotNone(
            reloaded.lookup("Fixture Mod", self.info["modid"],
                            self.info["installation_file"])
        )

    def test_old_installation_file_is_re_resolved(self):
        cache = self._cache_with(999, "cache", installation_file="downloads/old.zip")
        result = core.check_mod(self.meta, self.payload, cache=cache, mod_name="Fixture Mod")
        self.assertEqual(result["resolved_by"], "exact")
        self.assertEqual(result["fileid"], 601)

    def test_changed_modid_is_re_resolved(self):
        result = core.check_mod(
            self.meta, self.payload, cache=self._cache_with(888, "exact", modid=999),
            mod_name="Fixture Mod",
        )
        self.assertEqual(result["resolved_by"], "exact")

    def test_rejected_guess_stays_no_info(self):
        cache = self._cache_with(0, "", rejected=True)
        result = core.check_mod(self.meta, self.payload, cache=cache, mod_name="Fixture Mod")
        self.assertEqual(result["status"], core.NO_INFO)
        self.assertEqual(result["resolved_by"], "")

    def test_guessed_survives_the_cache(self):
        cache = self._cache_with(701, "name", guessed=True)
        result = core.check_mod(self.meta, self.payload, cache=cache, mod_name="Fixture Mod")
        self.assertEqual(result["resolved_by"], "cache")
        self.assertTrue(result["guessed"])

    def test_save_writes_a_snapshot(self):
        cache = core.FileIdCache(self.path)
        cache.store("First", 9001, 9002, "exact", "downloads/first.zip")
        real_dump = core.json.dump

        def dump_and_store(obj, handle, **kwargs):
            real_dump(obj, handle, **kwargs)
            cache.store("Second", 9001, 9003, "exact", "downloads/second.zip")

        with mock.patch.object(core.json, "dump", dump_and_store):
            cache.save()
        loaded = core.FileIdCache.load(self.path)
        self.assertIsNotNone(
            loaded.lookup("First", 9001, "downloads/first.zip")
        )
        self.assertIsNone(
            loaded.lookup("Second", 9001, "downloads/second.zip")
        )
        cache.save()
        loaded = core.FileIdCache.load(self.path)
        self.assertIsNotNone(
            loaded.lookup("Second", 9001, "downloads/second.zip")
        )


if __name__ == "__main__":
    unittest.main()
