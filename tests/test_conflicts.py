"""Frozen fixture tests for conflicts.py (Smart Conflicts).

Written before conflicts.py and not edited afterwards to make code pass.
Every fixture is a tiny mod folder under ``tests/fixtures/conflicts/`` with an
MO2 ``modlist.txt`` next to it (top line = highest priority, as MO2 writes it).

Run with:  python -m unittest discover -s tests -t .
"""

import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mo2_smart_updates import conflicts, core  # noqa: E402

FIXTURES = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "fixtures", "conflicts"
)


def mods_of(case):
    """Enabled fixture mods for a case, as mods_from_disk() returns them."""
    folder = os.path.join(FIXTURES, case)
    return conflicts.mods_from_disk(
        os.path.join(folder, "mods"), os.path.join(folder, "modlist.txt")
    )


def analyse(case, pages=None):
    """(mods, analyse result) for a fixture case."""
    mods = mods_of(case)
    return mods, conflicts.run(mods, pages)


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------
class ClassifyTest(unittest.TestCase):
    def test_data_folder_beats_the_extension(self):
        # plan_master holds gameplay data whatever the file is called.
        self.assertEqual(
            conflicts.classify(
                "mods/deploy/gamedata/ps2data/plan_master/us/plan_map/a/global/a.mot"
            ),
            conflicts.DATA,
        )
        self.assertEqual(
            conflicts.classify("x/test_battle/us/binaryfile/help_menu.bin"),
            conflicts.DATA,
        )
        self.assertEqual(
            conflicts.classify("mods/deploy/gamedata/ps2data/battle/us/x.dat"),
            conflicts.DATA,
        )

    def test_art_folder(self):
        self.assertEqual(
            conflicts.classify(
                "mods/deploy/gamedata/d3d11/artdata/chr/chara/a.dds.phyre"
            ),
            conflicts.ART,
        )

    def test_documented_extensions(self):
        for path, expected in (
            ("a/b/c.dds", conflicts.ART),
            ("a/b/c.png", conflicts.ART),
            ("a/b/c.phyre", conflicts.ART),
            ("a/b/c.tga", conflicts.ART),
            ("a/b/c.lua", conflicts.SCRIPT),
            ("a/b/c.bin", conflicts.DATA),
            ("a/b/c.ebp", conflicts.DATA),
            ("a/b/c.fst", conflicts.DATA),
            ("a/b/c.ogg", conflicts.AUDIO),
            ("a/b/c.wav", conflicts.AUDIO),
            ("a/b/c.bnk", conflicts.AUDIO),
            ("a/b/c.sab", conflicts.AUDIO),
            ("a/b/c.mab", conflicts.AUDIO),
            ("a/b/c.scd", conflicts.AUDIO),
        ):
            self.assertEqual(conflicts.classify(path), expected, path)

    def test_common_game_asset_formats(self):
        # Common loose-file formats that are assets, not gameplay data.
        for path, expected in (
            ("a/b/menu.tm2", conflicts.ART),
            ("a/b/menu.mrp", conflicts.ART),
            ("a/b/chara.ca", conflicts.ART),
            ("a/b/effect.efx", conflicts.ART),
            ("a/b/menu_item.as7", conflicts.ART),
        ):
            self.assertEqual(conflicts.classify(path), expected, path)

    def test_unknown_extension_counts_as_important(self):
        self.assertEqual(conflicts.classify("a/b/whatever.xyz"), conflicts.DATA)
        self.assertEqual(conflicts.classify("a/b/no_extension"), conflicts.DATA)


# ---------------------------------------------------------------------------
# modlist.txt priorities
# ---------------------------------------------------------------------------
class PriorityTest(unittest.TestCase):
    def test_top_line_has_the_highest_priority(self):
        mods = mods_of("three_mods")
        priorities = {mod["name"]: mod["priority"] for mod in mods}
        self.assertGreater(priorities["Top Mod"], priorities["Middle Mod"])
        self.assertGreater(priorities["Middle Mod"], priorities["Bottom Mod"])

    def test_disabled_mods_are_not_in_the_list(self):
        names = [mod["name"] for mod in mods_of("disabled_mod")]
        self.assertEqual(names, ["Active Mod"])


# ---------------------------------------------------------------------------
# Severity per mod pair
# ---------------------------------------------------------------------------
class SeverityTest(unittest.TestCase):
    def test_same_dds_is_low_and_the_higher_mod_wins(self):
        _mods, result = analyse("dds_low")
        self.assertEqual(len(result["pairs"]), 1)
        pair = result["pairs"][0]
        self.assertEqual(pair["severity"], conflicts.LOW)
        self.assertEqual(pair["winner"], "Winner Mod")
        self.assertEqual(pair["loser"], "Loser Mod")
        self.assertEqual(pair["counts"][conflicts.ART], 1)
        self.assertEqual(len(pair["paths"]), 1)
        self.assertEqual(result["path_classes"][conflicts.ART], 1)
        self.assertEqual(result["path_classes"][conflicts.DATA], 0)

    def test_same_bin_is_high(self):
        _mods, result = analyse("bin_high")
        pair = result["pairs"][0]
        self.assertEqual(pair["severity"], conflicts.HIGH)
        self.assertEqual(pair["counts"][conflicts.DATA], 1)
        self.assertEqual(len(pair["paths"]), 1)
        self.assertEqual(result["path_classes"][conflicts.DATA], 1)
        self.assertEqual(result["severity_counts"][conflicts.HIGH], 1)

    def test_identical_bin_is_not_a_conflict(self):
        _mods, result = analyse("bin_identical")
        self.assertEqual(result["identical_paths"], 1)
        self.assertEqual(result["path_classes"][conflicts.DATA], 0)
        self.assertEqual(len(result["pairs"]), 1)
        pair = result["pairs"][0]
        self.assertEqual(pair["severity"], conflicts.IDENTICAL)
        self.assertEqual(pair["counts"][conflicts.DATA], 0)
        self.assertEqual(pair["paths"], [])
        self.assertEqual(len(pair["identical_paths"]), 1)

    def test_unknown_extension_is_data_and_high(self):
        _mods, result = analyse("unknown_ext")
        pair = result["pairs"][0]
        self.assertEqual(pair["severity"], conflicts.HIGH)
        self.assertEqual(pair["counts"][conflicts.DATA], 1)

    def test_three_mods_have_one_winner_and_two_loser_pairs(self):
        _mods, result = analyse("three_mods")
        pairs = result["pairs"]
        self.assertEqual(len(pairs), 2)
        self.assertEqual({pair["winner"] for pair in pairs}, {"Top Mod"})
        self.assertEqual(
            {pair["loser"] for pair in pairs}, {"Middle Mod", "Bottom Mod"}
        )
        # One contested path, counted once per class, not once per pair.
        self.assertEqual(result["path_classes"][conflicts.DATA], 1)

    def test_disabled_mod_is_ignored(self):
        _mods, result = analyse("disabled_mod")
        self.assertEqual(result["pairs"], [])
        self.assertEqual(result["contested_paths"], 0)


# ---------------------------------------------------------------------------
# Patch-order rule
# ---------------------------------------------------------------------------
class OrderSuggestionTest(unittest.TestCase):
    def test_patch_below_its_parent_gets_one_suggestion(self):
        _mods, result = analyse("patch_below")
        suggestions = result["suggestions"]
        self.assertEqual(len(suggestions), 1)
        suggestion = suggestions[0]
        self.assertEqual(suggestion["patch"], "Parent Mod Patch")
        self.assertEqual(suggestion["parent"], "Parent Mod")
        self.assertLess(suggestion["patch_priority"], suggestion["parent_priority"])

    def test_patch_already_above_its_parent_gets_none(self):
        _mods, result = analyse("patch_above")
        self.assertEqual(result["suggestions"], [])

    def test_a_compat_mod_name_also_counts_as_a_patch(self):
        mods = [
            {"name": "Parent Mod", "priority": 2, "path": "", "files": {}},
            {"name": "Parent Mod Compat", "priority": 1, "path": "", "files": {}},
        ]
        suggestions = conflicts.suggest_orders(mods)
        self.assertEqual(len(suggestions), 1)
        self.assertEqual(suggestions[0]["patch"], "Parent Mod Compat")

    def test_a_summary_can_make_a_mod_a_patch(self):
        mods = [
            {"name": "Parent Mod", "priority": 2, "path": "", "files": {}},
            {
                "name": "Extra Bits",
                "priority": 1,
                "path": "",
                "files": {},
                "summary": "A patch for Parent Mod that adds the extra scenes.",
            },
        ]
        suggestions = conflicts.suggest_orders(mods)
        self.assertEqual(len(suggestions), 1)
        self.assertEqual(suggestions[0]["parent"], "Parent Mod")


# ---------------------------------------------------------------------------
# Author compatibility hints
# ---------------------------------------------------------------------------
class AuthorHintTest(unittest.TestCase):
    DESCRIPTION = (
        "[b]Load after[/b] [url=https://www.nexusmods.com/x]Enhanced Clothing[/url] "
        "or the recolours will not show.[line]"
        "[b]Installation[/b] extract the archive into the mods folder."
        "[*] Requires [color=#ff0]HD Environment[/color] for the parallax."
    )

    def test_bbcode_is_stripped(self):
        text = conflicts.strip_bbcode("[b]Requires[/b] [url=https://x]Other Mod[/url]")
        self.assertNotIn("[", text)
        self.assertIn("Requires", text)
        self.assertIn("Other Mod", text)

    def test_sentences_with_a_keyword_and_an_installed_mod_are_hints(self):
        hints = conflicts.compat_hints(
            self.DESCRIPTION,
            "Test Mod",
            ["Enhanced Clothing", "HD Environment", "Unrelated Mod"],
        )
        self.assertEqual(len(hints), 2, [hint["text"] for hint in hints])
        self.assertEqual(
            {hint["mentions"] for hint in hints},
            {"Enhanced Clothing", "HD Environment"},
        )
        for hint in hints:
            self.assertEqual(hint["from"], "Test Mod")
            self.assertNotIn("[", hint["text"])

    def test_a_sentence_without_a_keyword_is_not_a_hint(self):
        hints = conflicts.compat_hints(
            "Works fine with Enhanced Clothing.", "Test Mod", ["Enhanced Clothing"]
        )
        self.assertEqual(hints, [])

    def test_a_sentence_naming_no_installed_mod_is_not_a_hint(self):
        hints = conflicts.compat_hints(
            "Requires SKSE and nothing else.", "Test Mod", ["Enhanced Clothing"]
        )
        self.assertEqual(hints, [])

    def test_fuzzy_name_match_at_the_threshold(self):
        self.assertEqual(
            conflicts.match_names(
                "Compatible with Enhanced Clothing Pack.", ["Enhanced Clothing"], 0.85
            ),
            ["Enhanced Clothing"],
        )

    def test_hints_land_on_the_matching_pair(self):
        mods = [
            {"name": "Alpha", "priority": 2, "path": "", "files": {"x/y.bin": "a"}},
            {"name": "Beta", "priority": 1, "path": "", "files": {"x/y.bin": "b"}},
        ]
        result = conflicts.analyse(
            mods,
            hints=[
                {"from": "Alpha", "mentions": "Beta", "text": "Load after Beta."},
                {"from": "Beta", "mentions": "Nobody", "text": "Requires Nothing."},
            ],
        )
        pair = result["pairs"][0]
        self.assertEqual([hint["text"] for hint in pair["hints"]], ["Load after Beta."])
        self.assertEqual(result["hint_mods"], 1)
        self.assertEqual(result["hints"], 1)


# ---------------------------------------------------------------------------
# Nexus summary cache
# ---------------------------------------------------------------------------
class FakeClient:
    def __init__(self, payloads):
        self.payloads = payloads
        self.calls = []

    def mod_page(self, modid):
        self.calls.append(modid)
        payload = self.payloads.get(modid)
        if payload is None:
            raise core.NexusError("mod not found (404)")
        return payload


class CompatCacheTest(unittest.TestCase):
    def test_a_cached_page_is_not_fetched_again(self):
        cache = conflicts.CompatCache(None)
        client = FakeClient(
            {1: {"updated_timestamp": 100, "summary": "s", "description": "d"}}
        )
        first = conflicts.fetch_pages(client, [1], cache, now=1000)
        second = conflicts.fetch_pages(client, [1], cache, now=1100)
        self.assertEqual(client.calls, [1])
        self.assertEqual(first[1]["summary"], "s")
        self.assertEqual(second[1]["summary"], "s")

    def test_a_changed_updated_timestamp_replaces_the_entry(self):
        cache = conflicts.CompatCache(None)
        client = FakeClient(
            {1: {"updated_timestamp": 100, "summary": "old", "description": ""}}
        )
        conflicts.fetch_pages(client, [1], cache, now=1000)
        client.payloads[1] = {
            "updated_timestamp": 200,
            "summary": "new",
            "description": "",
        }
        pages = conflicts.fetch_pages(
            client, [1], cache, now=1000 + conflicts.COMPAT_CACHE_TTL + 1
        )
        self.assertEqual(client.calls, [1, 1])
        self.assertEqual(pages[1]["summary"], "new")
        self.assertEqual(cache.entry(1)["updated_timestamp"], 200)

    def test_an_api_error_does_not_crash_the_run(self):
        cache = conflicts.CompatCache(None)
        pages = conflicts.fetch_pages(FakeClient({}), [99], cache, now=1000)
        self.assertIn("error", pages[99])
        self.assertEqual(pages[99]["summary"], "")


# ---------------------------------------------------------------------------
# End to end: pages become hints and patch summaries
# ---------------------------------------------------------------------------
class PagesToHintsTest(unittest.TestCase):
    def test_a_page_description_becomes_a_hint_on_the_pair(self):
        mods = [
            {"name": "Winner Mod", "priority": 2, "path": "", "files": {"x/y.bin": "a"},
             "modid": 11},
            {"name": "Loser Mod", "priority": 1, "path": "", "files": {"x/y.bin": "b"},
             "modid": 22},
        ]
        pages = {
            22: {
                "updated_timestamp": 1,
                "summary": "",
                "description": "Not compatible with Winner Mod without this patch.",
            }
        }
        result = conflicts.run(mods, pages)
        pair = result["pairs"][0]
        self.assertEqual(len(pair["hints"]), 1)
        self.assertEqual(pair["hints"][0]["from"], "Loser Mod")
        self.assertEqual(result["hint_mods"], 1)


class SkippedFilesTest(unittest.TestCase):
    def test_docs_and_fomod_are_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = {}
            for name in ("Alpha", "Beta"):
                mod = os.path.join(tmp, name)
                paths[name] = mod
                for relative in (
                    "readme.txt",
                    "readme.md",
                    "fomod/info.xml",
                    "data/x.bin",
                ):
                    absolute = os.path.join(mod, *relative.split("/"))
                    os.makedirs(os.path.dirname(absolute), exist_ok=True)
                    with open(absolute, "wb") as handle:
                        handle.write(name.encode())
            mods = [
                {"name": "Alpha", "priority": 1, "path": paths["Alpha"]},
                {"name": "Beta", "priority": 0, "path": paths["Beta"]},
            ]
            result = conflicts.analyse(mods)
        pair = result["pairs"][0]
        self.assertEqual(pair["counts"][conflicts.DATA], 1)
        self.assertEqual(pair["paths"], ["data/x.bin"])


if __name__ == "__main__":
    unittest.main()
