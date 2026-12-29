#!/usr/bin/env python3
"""Install the plugin into an existing Mod Organizer 2 folder.

    python scripts/install_to_mo2.py --mo2-dir <path-to-MO2>

Copies the plugin package to <MO2>/plugins/mo2_smart_updates. Nothing else in
the MO2 folder is touched; restart MO2 afterwards.
"""

import argparse
import shutil
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parents[1] / "mo2_smart_updates"
PLUGIN_FILES = (
    "__init__.py",
    "plugin.py",
    "core.py",
    "conflicts.py",
    "_version.py",
)
PLUGIN_FOLDER = "mo2_smart_updates"


def install(mo2_dir):
    """Copy the plugin files and return the destination folder."""
    mo2 = Path(mo2_dir).expanduser().resolve()
    if not mo2.is_dir():
        raise SystemExit("MO2 folder not found: %s" % mo2)
    target = mo2 / "plugins" / PLUGIN_FOLDER
    target.mkdir(parents=True, exist_ok=True)
    for name in PLUGIN_FILES:
        source = PACKAGE_DIR / name
        if not source.is_file():
            raise SystemExit("Missing plugin file: %s" % source)
        shutil.copy2(str(source), str(target / name))
    return target


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mo2-dir",
        required=True,
        help="Path to the MO2 folder that contains ModOrganizer.exe",
    )
    args = parser.parse_args(argv)
    target = install(args.mo2_dir)
    print("Installed plugin to %s" % target)
    print("Restart MO2, then open Tools -> Smart Updates or Tools -> Smart Conflicts.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
