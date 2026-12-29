"""Frozen fixture tests for core.py.

Run from the repo root with:  python -m unittest discover -s tests -t . -v
Written before core.py and not edited afterwards to make code pass.
"""

import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mo2_smart_updates import core  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def load(name):
    """Return (meta.ini text, files.json payload) for a fixture."""
    folder = os.path.join(FIXTURES, name)
    with open(os.path.join(folder, "meta.ini"), "r", encoding="utf-8") as fh:
        meta = fh.read()
    path = os.path.join(folder, "files.json")
    payload = {}
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    return meta, payload


class FixtureTest(unittest.TestCase):
    def check(self, name):
        meta, payload = load(name)
        return core.check_mod(meta, payload)


class VariantUntouched(FixtureTest):
    """Installed A (MAIN); B gets a new upload linked B1->B2."""

    def test_status(self):
        self.assertEqual(self.check("variant_untouched")["status"], "UP_TO_DATE")

    def test_no_target(self):
        self.assertIsNone(self.check("variant_untouched")["target_file_id"])


class Chain(FixtureTest):
    """Installed A1; links A1->A2->A3."""

    def test_status(self):
        self.assertEqual(self.check("chain")["status"], "UPDATE")

    def test_target_is_last_in_chain(self):
        self.assertEqual(self.check("chain")["target_file_id"], 5103)


class UnlinkedArchived(FixtureTest):
    """'Outfit A v1.2' archived; MAIN holds 'Outfit A v1.3' and 'Outfit B v1.3'."""

    def test_status(self):
        self.assertEqual(self.check("unlinked_archived")["status"], "PROBABLE")

    def test_target_is_outfit_a_not_b(self):
        self.assertEqual(self.check("unlinked_archived")["target_file_id"], 5202)


class GoneNoMatch(FixtureTest):
    """Installed file deleted, nothing similar remains."""

    def test_status(self):
        self.assertEqual(self.check("gone_no_match")["status"], "CHECK_MANUALLY")


class ManualInstall(FixtureTest):
    """meta.ini without [installedFiles]."""

    def test_status(self):
        self.assertEqual(self.check("manual_install")["status"], "NO_INFO")

    def test_does_not_touch_the_payload(self):
        # No files.json for this fixture: NO_INFO must not need one.
        self.assertEqual(self.check("manual_install")["status"], "NO_INFO")


class ChainLoop(FixtureTest):
    """A->B->A must terminate and not crash."""

    def test_terminates_with_a_known_status(self):
        self.assertIn(self.check("chain_loop")["status"], core.STATUSES)

    def test_walk_detects_the_loop(self):
        final, looped = core.follow_updates(5401, {5401: 5402, 5402: 5401})
        self.assertEqual(final, 5401)
        self.assertTrue(looped)

    def test_plain_chain_is_not_a_loop(self):
        final, looped = core.follow_updates(1, {1: 2, 2: 3})
        self.assertEqual(final, 3)
        self.assertFalse(looped)


class VersionFormats(FixtureTest):
    """1-2-0, 1_2 and v1.2.0 all normalize to the same stem."""

    def test_groups_normalize_to_one_stem(self):
        with open(
            os.path.join(FIXTURES, "version_formats", "cases.json"),
            "r",
            encoding="utf-8",
        ) as fh:
            cases = json.load(fh)
        for group in cases["groups"]:
            stems = {core.normalize_name(name) for name in group}
            self.assertEqual(
                len(stems), 1, "%r normalized to %r, expected one stem" % (group, stems)
            )


class QuotedMetaValuesTest(unittest.TestCase):
    def test_quoted_values_are_unquoted(self):
        info = core.mod_info(
            '[General]\n'
            'installationFile="downloads/File, One-9001-1-0-1700000000.zip"\n'
            'version="1.2.3"\n'
        )
        self.assertEqual(
            info["installation_file"],
            "downloads/File, One-9001-1-0-1700000000.zip",
        )
        self.assertEqual(info["version"], "1.2.3")


if __name__ == "__main__":
    unittest.main()
