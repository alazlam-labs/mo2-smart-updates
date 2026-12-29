"""Lifecycle tests for the plugin entry points and UI-thread snapshots."""

import os
import sys
import threading
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(HERE, "stubs"))

from mo2_smart_updates import core  # noqa: E402

try:
    from PyQt6.QtWidgets import QApplication, QWidget  # noqa: E402
except ImportError:
    QApplication = None
    QWidget = None

HAS_QT = QApplication is not None


def load_plugin():
    import mo2_smart_updates.plugin as plugin

    return plugin


class EmptyModList:
    def allMods(self):
        return []


class FakeOrganizer:
    def __init__(self, auto_check):
        self.auto_check = auto_check
        self.callback = None
        self.mod_list_threads = []

    def onUserInterfaceInitialized(self, callback):
        self.callback = callback

    def pluginSetting(self, _name, key):
        return self.auto_check if key == "autoCheck" else ""

    def managedGame(self):
        return type("Game", (), {"gameNexusName": "finalfantasy12"})()

    def modList(self):
        self.mod_list_threads.append(threading.get_ident())
        return EmptyModList()

    def pluginDataPath(self):
        return ""

    def downloadsPath(self):
        return ""


@unittest.skipUnless(HAS_QT, "PyQt6 is not installed")
class AutoCheckTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.plugin = load_plugin()

    def test_init_registers_a_callback_that_accepts_the_main_window(self):
        organizer = FakeOrganizer(auto_check=False)
        plugin = self.plugin.SmartUpdatesPlugin()

        self.assertTrue(plugin.init(organizer))
        self.assertIsNotNone(organizer.callback)
        organizer.callback(None)
        self.assertIsNone(plugin._startup_worker)

    def test_auto_check_uses_the_main_window_as_parent(self):
        organizer = FakeOrganizer(auto_check=True)
        plugin = self.plugin.SmartUpdatesPlugin()
        plugin.init(organizer)
        window = QWidget()
        try:
            with mock.patch.object(
                core, "get_api_key", return_value=("test-key", "NEXUS_API_KEY")
            ):
                organizer.callback(window)
            self.assertIsNotNone(plugin._startup_worker)
            self.assertIs(plugin._startup_worker.parent(), window)
            self.assertTrue(plugin._startup_worker.wait(5000))
        finally:
            window.deleteLater()

    def test_auto_check_without_a_window_has_no_plugin_parent(self):
        organizer = FakeOrganizer(auto_check=True)
        plugin = self.plugin.SmartUpdatesPlugin()
        plugin.init(organizer)
        with mock.patch.object(
            core, "get_api_key", return_value=("test-key", "NEXUS_API_KEY")
        ):
            organizer.callback()
        self.assertIsNotNone(plugin._startup_worker)
        self.assertIsNone(plugin._startup_worker.parent())
        self.assertTrue(plugin._startup_worker.wait(5000))


@unittest.skipUnless(HAS_QT, "PyQt6 is not installed")
class UiThreadSnapshotTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.plugin = load_plugin()

    def test_updates_snapshot_runs_on_the_ui_thread(self):
        organizer = FakeOrganizer(auto_check=False)
        dialog = self.plugin._Dialog(organizer, "")
        main_thread = threading.get_ident()

        with mock.patch.object(
            core, "get_api_key", return_value=("test-key", "plugin setting apiKey")
        ):
            dialog._start_check()
        self.assertTrue(dialog._worker.wait(5000))
        self.assertEqual(organizer.mod_list_threads, [main_thread])

    def test_conflicts_snapshot_runs_on_the_ui_thread(self):
        organizer = FakeOrganizer(auto_check=False)
        dialog = self.plugin._ConflictsDialog(organizer, "")
        main_thread = threading.get_ident()

        with mock.patch.object(
            core, "get_api_key", return_value=(None, None)
        ):
            dialog._start_check()
        self.assertTrue(dialog._worker.wait(5000))
        self.assertEqual(organizer.mod_list_threads, [main_thread])


if __name__ == "__main__":
    unittest.main()
