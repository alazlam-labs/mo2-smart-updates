"""Offscreen UI test for the Smart Conflicts table.

Real PyQt6 with mobase stubbed, same setup as ``test_ui_offscreen.py``:

    $env:QT_QPA_PLATFORM="offscreen"
    python -m unittest discover -s tests -t . -v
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

try:
    from PyQt6.QtWidgets import (  # noqa: E402
        QApplication,
        QPushButton,
        QTableWidgetItem,
    )
except ImportError:
    QApplication = None
    QPushButton = None
    QTableWidgetItem = None

HAS_QT = QApplication is not None


def pair(severity, winner, loser, counts=None, paths=None, hints=None,
         identical_paths=None):
    """One conflict row shaped exactly as conflicts.analyse() builds it."""
    result = {
        "winner": winner,
        "loser": loser,
        "severity": severity,
        "winner_priority": 3,
        "loser_priority": 1,
        "counts": {name: 0 for name in conflicts.CLASSES},
        "paths": list(paths or []),
        "identical_paths": list(identical_paths or []),
        "hints": list(hints or []),
    }
    result["counts"].update(counts or {})
    return result


def suggestion(patch="Parent Mod Patch", parent="Parent Mod"):
    return {
        "patch": patch,
        "parent": parent,
        "patch_priority": 1,
        "parent_priority": 2,
    }


def load_plugin():
    """Import the MO2 plugin module under the package."""
    import mo2_smart_updates.plugin as plugin

    return plugin


@unittest.skipUnless(HAS_QT, "PyQt6 is not installed")
class ConflictsTableTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.plugin = load_plugin()

    def make_dialog(self):
        # object() has no pluginDataPath, so the cache path is "".
        return self.plugin._ConflictsDialog(object(), "")

    def sample_result(self):
        return {
            "mods": 8,
            "pairs": [
                pair(
                    conflicts.HIGH,
                    "Winner Mod",
                    "Loser Mod",
                    {conflicts.DATA: 2},
                    ["ps2data/binaryfile/a.bin", "ps2data/plan_master/b.ebp"],
                    [{"from": "Winner Mod", "mentions": "Loser Mod",
                      "text": "Load after Loser Mod."}],
                ),
                pair(
                    conflicts.MEDIUM,
                    "Script Winner",
                    "Script Loser",
                    {conflicts.SCRIPT: 1},
                    ["x64/scripts/a.lua"],
                ),
                pair(
                    conflicts.LOW,
                    "Art Winner",
                    "Art Loser",
                    {conflicts.ART: 3, conflicts.AUDIO: 1},
                    ["artdata/a.dds.phyre"],
                ),
                pair(
                    conflicts.IDENTICAL,
                    "Same Winner",
                    "Same Loser",
                    identical_paths=["artdata/same.dds.phyre"],
                ),
            ],
            "path_classes": {
                conflicts.DATA: 2,
                conflicts.SCRIPT: 1,
                conflicts.ART: 3,
                conflicts.AUDIO: 1,
            },
            "identical_paths": 1,
            "contested_paths": 6,
            "severity_counts": {
                conflicts.HIGH: 1,
                conflicts.MEDIUM: 1,
                conflicts.LOW: 1,
                conflicts.IDENTICAL: 1,
            },
            "suggestions": [suggestion()],
            "hint_mods": 1,
            "hints": 1,
        }

    def loaded_dialog(self):
        dialog = self.make_dialog()
        dialog._results = self.sample_result()
        dialog._populate()
        return dialog

    def severity_column(self, dialog):
        return [
            dialog._table.item(index, 0).text()
            for index in range(dialog._table.rowCount())
        ]

    # -- rows --------------------------------------------------------------
    def test_one_row_of_every_severity_is_shown(self):
        dialog = self.loaded_dialog()

        # Identical files and LOW art/audio overwrites are the harmless ones,
        # so they start hidden; HIGH and MEDIUM are the point of the tool.
        self.assertEqual(self.severity_column(dialog), [conflicts.HIGH, conflicts.MEDIUM])

        dialog._show_all.setChecked(True)
        dialog._populate()

        self.assertEqual(
            self.severity_column(dialog),
            [conflicts.HIGH, conflicts.MEDIUM, conflicts.LOW, conflicts.IDENTICAL],
        )
        self.assertEqual(dialog._table.rowCount(), len(dialog._results["pairs"]))

    def test_class_counts_are_shown_in_their_own_columns(self):
        dialog = self.loaded_dialog()
        high = 0
        self.assertEqual(dialog._table.item(high, 1).text(), "Winner Mod")
        self.assertEqual(dialog._table.item(high, 2).text(), "Loser Mod")
        self.assertEqual(
            [dialog._table.item(high, column).text() for column in range(3, 7)],
            ["2", "0", "0", "0"],
        )

    def test_rows_hold_no_widgets(self):
        dialog = self.loaded_dialog()
        for column in range(dialog._table.columnCount()):
            self.assertIsNone(
                dialog._table.cellWidget(0, column),
                "column %d must be an item, not a widget" % column,
            )
            self.assertIsInstance(dialog._table.item(0, column), QTableWidgetItem)

    def test_a_pair_with_hints_gets_a_hint_icon(self):
        dialog = self.loaded_dialog()
        self.assertFalse(dialog._table.item(0, 7).icon().isNull())
        self.assertIn("Load after", dialog._table.item(0, 7).toolTip())
        self.assertTrue(dialog._table.item(1, 7).icon().isNull())

    def test_expanding_a_row_shows_the_losing_paths_and_hints(self):
        dialog = self.loaded_dialog()
        high = dialog._results["pairs"][0]

        dialog._toggle_pair(high)

        self.assertEqual(dialog._table.rowCount(), 3)
        detail = dialog._table.item(1, 0).text()
        self.assertIn("ps2data/binaryfile/a.bin", detail)
        self.assertIn("Load after Loser Mod.", detail)

        dialog._toggle_pair(high)
        self.assertEqual(dialog._table.rowCount(), 2)

    def test_expanding_an_identical_row_shows_the_identical_paths(self):
        dialog = self.loaded_dialog()
        dialog._show_all.setChecked(True)
        dialog._populate()
        identical = dialog._results["pairs"][3]

        dialog._toggle_pair(identical)

        self.assertIn("artdata/same.dds.phyre", dialog._table.item(4, 0).text())

    def test_one_broken_row_cannot_hide_the_others(self):
        dialog = self.make_dialog()
        dialog._results = self.sample_result()
        dialog._show_all.setChecked(True)
        fill_row = dialog._fill_pair_row
        calls = {"count": 0}

        def flaky_fill_row(index, row):
            calls["count"] += 1
            if row["loser"] == "Loser Mod":
                raise RuntimeError("boom")
            fill_row(index, row)

        dialog._fill_pair_row = flaky_fill_row
        dialog._populate()

        self.assertEqual(calls["count"], 4)
        self.assertEqual(dialog._table.rowCount(), 4)
        # The row after the broken one is still filled in.
        self.assertEqual(dialog._table.item(3, 0).text(), conflicts.IDENTICAL)
        self.assertEqual(dialog._table.item(3, 1).text(), "Same Winner")

    # -- order suggestions -------------------------------------------------
    def test_order_suggestions_get_a_fix_button(self):
        dialog = self.loaded_dialog()

        self.assertEqual(dialog._suggestions_table.rowCount(), 1)
        text = dialog._suggestions_table.item(0, 0).text()
        self.assertIn("Parent Mod", text)
        self.assertIn("Parent Mod Patch", text)
        self.assertIsInstance(dialog._suggestions_table.cellWidget(0, 1), QPushButton)

    def test_no_suggestions_leaves_the_table_empty(self):
        dialog = self.make_dialog()
        result = self.sample_result()
        result["suggestions"] = []
        dialog._results = result
        dialog._populate()

        self.assertEqual(dialog._suggestions_table.rowCount(), 0)

    # -- summary -----------------------------------------------------------
    def test_the_summary_reports_counts_without_names(self):
        dialog = self.loaded_dialog()
        dialog._on_done(dialog._results, "")

        summary = dialog._summary.text()
        self.assertIn("HIGH 1", summary)
        self.assertIn("DATA 2", summary)
        for name in ("Winner Mod", "Loser Mod", "Art Winner"):
            self.assertNotIn(name, summary)


if __name__ == "__main__":
    unittest.main()
