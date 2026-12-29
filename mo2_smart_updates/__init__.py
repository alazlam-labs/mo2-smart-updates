"""MO2 Smart Updates and Smart Conflicts.

MO2 calls ``createPlugins()`` when it loads this folder from its plugins
directory. The Qt and ``mobase`` imports are deferred to that call so the
standalone CLI and the core modules work without Mod Organizer 2.
"""

from ._version import __version__


def createPlugins():
    """MO2 entry point: one plugin package, two tool plugins in Tools."""
    from .plugin import createPlugins as _create_plugins

    return _create_plugins()
