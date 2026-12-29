"""Offscreen UI test for the results table.

The earlier headless check stubbed PyQt6, so a real Qt type error got through:
``_populate`` handed a ``QTableWidgetItem`` to ``setCellWidget`` and the table
died at the first row with nothing to download (row 6 onwards never appeared).
This test builds the real dialog against real PyQt6 and fills one row of every
status, including the no-download rows, then asserts every input row is shown.

The test uses real PyQt6 (mobase stays stubbed in ``tests/stubs``):

    $env:QT_QPA_PLATFORM="offscreen"
    python -m unittest discover -s tests -t . -v
"""

import os
import sys
import tempfile
import unittest
from unittest import mock

# Set before QApplication exists: https://doc.qt.io/qt-6/qpa.html
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(HERE, "stubs"))

from mo2_smart_updates import core  # noqa: E402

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

DOMAIN = "finalfantasy12"


def mod_url(modid, fileid=None):
    url = "https://www.nexusmods.com/%s/mods/%d" % (DOMAIN, modid)
    if fileid:
        url += "?tab=files&file_id=%d" % fileid
    return url


def make_row(status, mod_name, url="", target_file_id=None, reason="",
             guessed=False):
    """One row shaped exactly as _CheckWorker builds it for _populate."""
    return {
        "status": status,
        "mod_name": mod_name,
        "installed_name": "" if status == core.NO_INFO else "installed file.7z",
        "resolved_by": "" if status == core.NO_INFO else "exact",
        "guessed": guessed,
        "modid": 9001,
        "fileid": 9002,
        "target_file_id": target_file_id,
        "target_name": "target file.7z" if target_file_id else "",
        "target_size": 1024,
        "reason": reason,
        "url": url,
        "meta_text": "[General]\ngameName=%s\nmodid=9001\n" % DOMAIN,
    }


def load_plugin():
    """Import the MO2 plugin module under the package."""
    import mo2_smart_updates.plugin as plugin

    return plugin


@unittest.skipUnless(HAS_QT, "PyQt6 is not installed")
class OffscreenTableTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.plugin = load_plugin()

    def make_dialog(self):
        # object() has no pluginDataPath, so _cache_path() returns "".
        return self.plugin._Dialog(object(), "")

    def every_status_row(self):
        return [
            make_row(core.UPDATE, "update mod", mod_url(9001, 9101), 9101,
                     reason="file_updates chain ends at file 9101"),
            make_row(core.PROBABLE, "probable mod", mod_url(9001, 9102), 9102,
                     reason="name match 0.93"),
            make_row(core.CHECK_MANUALLY, "manual check mod", mod_url(9002),
                     reason="installed file is not current"),
            make_row(core.ERROR, "error mod", mod_url(9003),
                     reason="Nexus returned HTTP 500"),
            make_row(core.PAGE_HIDDEN, "hidden mod", reason=core.PAGE_HIDDEN_REASON),
            make_row(core.UP_TO_DATE, "current mod", mod_url(9004)),
            make_row(core.NO_INFO, "manual install mod", reason=core.NO_MODID_REASON),
        ]

    def test_one_row_of_every_status_is_shown(self):
        dialog = self.make_dialog()
        rows = self.every_status_row()
        dialog._results = rows

        dialog._populate()

        self.assertEqual(dialog._table.rowCount(), len(rows))
        shown = [dialog._table.item(index, 2).text()
                 for index in range(dialog._table.rowCount())]
        self.assertEqual(sorted(shown), sorted(row["status"] for row in rows))
        # UPDATE first, then the rest in SORT_ORDER: a crash at the first
        # no-download row would drop everything after it.
        self.assertEqual(shown, sorted(shown, key=core.SORT_ORDER.index))

    def test_rows_without_a_download_are_items_not_widgets(self):
        dialog = self.make_dialog()
        rows = self.every_status_row()
        dialog._results = rows
        dialog._populate()

        index_by_status = {
            dialog._table.item(index, 2).text(): index
            for index in range(dialog._table.rowCount())
        }
        for status in (core.UPDATE, core.PROBABLE):
            index = index_by_status[status]
            self.assertIsInstance(
                dialog._table.cellWidget(index, 6), QPushButton,
                "%s row should offer a Download button" % status)
        for status in (core.CHECK_MANUALLY, core.ERROR, core.PAGE_HIDDEN,
                       core.UP_TO_DATE, core.NO_INFO):
            index = index_by_status[status]
            self.assertIsNone(dialog._table.cellWidget(index, 6),
                              "%s row must not hold a widget in the Download "
                              "column" % status)
            self.assertIsInstance(dialog._table.item(index, 6), QTableWidgetItem)
            self.assertEqual(dialog._table.item(index, 6).text(), "-")

    def test_rows_without_a_url_are_items_not_widgets(self):
        dialog = self.make_dialog()
        rows = self.every_status_row()
        dialog._results = rows
        dialog._populate()

        index_by_status = {
            dialog._table.item(index, 2).text(): index
            for index in range(dialog._table.rowCount())
        }
        for status in (core.PAGE_HIDDEN, core.NO_INFO):
            index = index_by_status[status]
            self.assertIsNone(dialog._table.cellWidget(index, 5))
            self.assertEqual(dialog._table.item(index, 5).text(), "-")
        self.assertIsInstance(
            dialog._table.cellWidget(index_by_status[core.UPDATE], 5),
            QPushButton)

    def test_a_reason_becomes_the_tooltip(self):
        dialog = self.make_dialog()
        dialog._results = self.every_status_row()
        dialog._populate()

        index_by_status = {
            dialog._table.item(index, 2).text(): index
            for index in range(dialog._table.rowCount())
        }
        self.assertEqual(
            dialog._table.item(index_by_status[core.PAGE_HIDDEN], 0).toolTip(),
            core.PAGE_HIDDEN_REASON)

    def test_one_broken_row_cannot_hide_the_others(self):
        dialog = self.make_dialog()
        dialog._results = [
            make_row(core.UPDATE, "first mod", mod_url(9001, 9101), 9101),
            make_row(core.NO_INFO, "broken mod"),
            make_row(core.UP_TO_DATE, "last mod", mod_url(9004)),
        ]
        fill_row = dialog._fill_row
        calls = {"count": 0}

        def flaky_fill_row(index, row):
            calls["count"] += 1
            if row["mod_name"] == "broken mod":
                raise RuntimeError("boom")
            fill_row(index, row)

        dialog._fill_row = flaky_fill_row
        dialog._populate()

        self.assertEqual(dialog._table.rowCount(), 3)
        self.assertEqual(calls["count"], 3)

    def test_not_this_file_repopulates_the_table(self):
        dialog = self.make_dialog()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        dialog._cache = core.FileIdCache.load(
            os.path.join(tmp.name, core.CACHE_FILENAME))
        guessed = make_row(core.UP_TO_DATE, "guessed mod", mod_url(9001),
                           guessed=True)
        dialog._results = [guessed, make_row(core.NO_INFO, "manual mod")]
        dialog._populate()

        dialog._reject_guess(guessed)

        self.assertEqual(dialog._table.rowCount(), 2)
        statuses = [dialog._table.item(index, 2).text() for index in range(2)]
        self.assertEqual(statuses, [core.NO_INFO, core.NO_INFO])

    def test_no_direct_link_opens_the_file_page(self):
        dialog = self.make_dialog()
        row = make_row(core.UPDATE, "update mod", mod_url(9001, 9101), 9101)
        dialog._download_row = row

        with mock.patch.object(self.plugin, "QDesktopServices") as desktop:
            dialog._on_download_done(
                "", "%s for file 9101" % core.NO_LINK_REASON
            )

        desktop.openUrl.assert_called_once()
        self.assertIn("Opened the Nexus file page", dialog._summary.text())


if __name__ == "__main__":
    unittest.main()
