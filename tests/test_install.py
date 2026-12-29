"""Tests for scripts/install_to_mo2.py."""

import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def load_installer():
    path = os.path.join(ROOT, "scripts", "install_to_mo2.py")
    spec = importlib.util.spec_from_file_location("install_to_mo2", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class InstallTest(unittest.TestCase):
    def test_copies_the_plugin_files(self):
        module = load_installer()
        with tempfile.TemporaryDirectory() as tmp:
            target = module.install(tmp)
            self.assertEqual(
                Path(target),
                Path(tmp).resolve() / "plugins" / "mo2_smart_updates",
            )
            for name in (
                "__init__.py",
                "plugin.py",
                "core.py",
                "conflicts.py",
                "_version.py",
            ):
                self.assertTrue((Path(target) / name).is_file(), name)

    def test_missing_mo2_folder_is_an_error(self):
        module = load_installer()
        with tempfile.TemporaryDirectory() as tmp:
            missing = os.path.join(tmp, "does-not-exist")
            with self.assertRaises(SystemExit):
                module.install(missing)


if __name__ == "__main__":
    unittest.main()
