"""Tests for the MO2 side of Smart Conflicts: the mod list read and the fix.

The only code in the plugin that changes the user's load order is
``_apply_suggestions``, so it is pinned here against a fake ``IModList`` that
behaves like MO2's: a higher number is a higher priority, and ``setPriority``
shifts the mods between the old and the new position by one.

Two more things are pinned because they can crash MO2 rather than fail
quietly: the dialog must not accept or reject while its worker runs, and neither
the fix buttons nor a second check may start one.

    $env:QT_QPA_PLATFORM="offscreen"
    .venv\\Scripts\\python -m unittest discover -s tests -t .
"""

import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(HERE, "stubs"))

from mo2_smart_updates import conflicts  # noqa: E402
import mobase  # noqa: E402
try:
    from PyQt6.QtWidgets import QApplication  # noqa: E402
except ImportError:
    QApplication = None

HAS_QT = QApplication is not None

MODS = os.path.join(HERE, "fixtures", "conflicts", "patch_below", "mods")


def load_plugin():
    import mo2_smart_updates.plugin as plugin

    return plugin


class FakeMod:
    """The IModInterface members the plugin reads."""

    def __init__(self, path, flags=None):
        self._path = path
        self._flags = flags or {}

    def absolutePath(self):
        return self._path

    def isSeparator(self):
        return self._flags.get("separator", False)

    def isOverwrite(self):
        return self._flags.get("overwrite", False)

    def isBackup(self):
        return self._flags.get("backup", False)

    def isForeign(self):
        return self._flags.get("foreign", False)


class FakeModList:
    """IModList with MO2's priority semantics."""

    def __init__(self, priorities, paths=None, enabled=None, flags=None):
        self._priority = dict(priorities)
        self._paths = dict(paths or {})
        self._enabled = dict(enabled or {})
        self._flags = dict(flags or {})
        self.calls = []

    def allMods(self):
        return list(self._priority)

    def getMod(self, name):
        if name not in self._priority:
            return None
        return FakeMod(self._paths.get(name, ""), self._flags.get(name))

    def state(self, name):
        return mobase.ModState.ACTIVE if self._enabled.get(name, True) else 0

    def priority(self, name):
        return self._priority[name]

    def setPriority(self, name, new_priority):
        self.calls.append((name, new_priority))
        new_priority = max(0, min(int(new_priority), len(self._priority) - 1))
        old_priority = self._priority[name]
        if new_priority == old_priority:
            return False
        for other, priority in list(self._priority.items()):
            if other == name:
                continue
            if new_priority < old_priority and new_priority <= priority < old_priority:
                self._priority[other] = priority + 1
            elif new_priority > old_priority and old_priority < priority <= new_priority:
                self._priority[other] = priority - 1
        self._priority[name] = new_priority
        return True


class FakeOrganizer:
    def __init__(self, mod_list, data_path=""):
        self._mod_list = mod_list
        self._data_path = data_path
        self.refreshed = False

    def modList(self):
        return self._mod_list

    def pluginDataPath(self):
        return self._data_path

    def refresh(self, save=True):
        self.refreshed = True


class BusyWorker:
    """A thread stand-in that always reports as running."""

    def isRunning(self):
        return True


@unittest.skipUnless(HAS_QT, "PyQt6 is not installed")
class ConflictModsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.plugin = load_plugin()

    def paths(self, *names):
        return {name: os.path.join(MODS, name) for name in names}

    def test_enabled_mods_come_through_with_their_priority(self):
        mod_list = FakeModList({"Parent Mod": 1, "Parent Mod Patch": 0},
                              self.paths("Parent Mod", "Parent Mod Patch"))
        mods = self.plugin._conflict_mods(FakeOrganizer(mod_list))
        self.assertEqual([mod["name"] for mod in mods],
                         ["Parent Mod", "Parent Mod Patch"])
        self.assertEqual([mod["priority"] for mod in mods], [1, 0])

    def test_a_disabled_mod_is_skipped(self):
        mod_list = FakeModList(
            {"Parent Mod": 1, "Parent Mod Patch": 0},
            self.paths("Parent Mod", "Parent Mod Patch"),
            enabled={"Parent Mod Patch": False},
        )
        mods = self.plugin._conflict_mods(FakeOrganizer(mod_list))
        self.assertEqual([mod["name"] for mod in mods], ["Parent Mod"])

    def test_separators_and_the_overwrite_are_skipped(self):
        mod_list = FakeModList(
            {"Separator": 2, "overwrite": 1, "Parent Mod": 0},
            self.paths("Separator", "overwrite", "Parent Mod"),
            flags={"Separator": {"separator": True},
                   "overwrite": {"overwrite": True}},
        )
        mods = self.plugin._conflict_mods(FakeOrganizer(mod_list))
        self.assertEqual([mod["name"] for mod in mods], ["Parent Mod"])

    def test_a_mod_folder_that_is_gone_is_skipped(self):
        mod_list = FakeModList({"Missing Mod": 0},
                              {"Missing Mod": os.path.join(MODS, "no such mod")})
        self.assertEqual(self.plugin._conflict_mods(FakeOrganizer(mod_list)), [])


@unittest.skipUnless(HAS_QT, "PyQt6 is not installed")
class FixOrderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.plugin = load_plugin()

    def make_dialog(self, mod_list):
        return self.plugin._ConflictsDialog(FakeOrganizer(mod_list), "")

    def test_a_patch_below_its_parent_moves_just_above_it(self):
        mod_list = FakeModList({"Parent Mod": 2, "Middle Mod": 1,
                                "Parent Mod Patch": 0})
        organizer = FakeOrganizer(mod_list)
        dialog = self.plugin._ConflictsDialog(organizer, "")

        moved, failed = dialog._apply_suggestions(
            [{"patch": "Parent Mod Patch", "parent": "Parent Mod",
              "patch_priority": 0, "parent_priority": 2}])

        self.assertEqual((moved, failed), (1, 0))
        self.assertEqual(mod_list.calls, [("Parent Mod Patch", 2)])
        self.assertGreater(mod_list.priority("Parent Mod Patch"),
                           mod_list.priority("Parent Mod"))
        # Everyone else keeps their relative order.
        self.assertLess(mod_list.priority("Middle Mod"),
                        mod_list.priority("Parent Mod"))
        self.assertTrue(organizer.refreshed)

    def test_a_patch_already_above_is_not_moved(self):
        mod_list = FakeModList({"Parent Mod Patch": 1, "Parent Mod": 0})
        dialog = self.make_dialog(mod_list)

        moved, failed = dialog._apply_suggestions(
            [{"patch": "Parent Mod Patch", "parent": "Parent Mod",
              "patch_priority": 1, "parent_priority": 0}])

        self.assertEqual((moved, failed), (0, 1))
        self.assertEqual(mod_list.calls, [])

    def test_fix_one_is_ignored_while_a_check_runs(self):
        mod_list = FakeModList({"Parent Mod": 1, "Parent Mod Patch": 0})
        dialog = self.make_dialog(mod_list)
        dialog._worker = BusyWorker()

        dialog._fix_one({"patch": "Parent Mod Patch", "parent": "Parent Mod",
                         "patch_priority": 0, "parent_priority": 1})

        self.assertEqual(mod_list.calls, [])

    def test_the_dialog_cannot_be_closed_under_a_running_check(self):
        dialog = self.make_dialog(FakeModList({}))
        dialog._worker = BusyWorker()

        dialog.setResult(7)
        dialog.reject()
        dialog.accept()

        self.assertEqual(dialog.result(), 7)

    def test_the_dialog_closes_once_the_check_is_done(self):
        dialog = self.make_dialog(FakeModList({}))

        dialog.accept()

        self.assertEqual(dialog.result(), 1)


class HintNameMatchTest(unittest.TestCase):
    def test_a_short_name_is_not_found_inside_another_word(self):
        self.assertEqual(
            conflicts.match_names("Compatible with HDTV mode.", ["HD"], 0.85), [])

    def test_a_short_name_is_found_as_a_word(self):
        self.assertEqual(
            conflicts.match_names("Compatible with HD textures.", ["HD"], 0.85),
            ["HD"])


if __name__ == "__main__":
    unittest.main()
