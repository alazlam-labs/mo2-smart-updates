"""Minimal stand-in for MO2's ``mobase`` so the plugin can be imported in tests.

The real module wraps MO2's C++ interfaces and only exists inside the
ModOrganizer.exe process. Only what ``__init__.py`` touches is stubbed here:
the tool-plugin base class, VersionInfo and PluginSetting.
"""


class VersionInfo:
    """MO2's four-part plugin version."""

    def __init__(self, major=0, minor=0, subminor=0, build=0):
        self.major = major
        self.minor = minor
        self.subminor = subminor
        self.build = build

    def __repr__(self):
        return "VersionInfo(%d, %d, %d, %d)" % (
            self.major, self.minor, self.subminor, self.build)


class ModState:
    """MO2's mod state flags; the plugins only read ACTIVE."""

    EXISTS = 1
    ACTIVE = 2
    ESSENTIAL = 4
    EMPTY = 8
    ENDORSED = 16
    VALID = 32
    ALTERNATE = 64


class PluginSetting:
    """One entry of a plugin's settings page."""

    def __init__(self, name, description, default=None):
        self.name = name
        self.description = description
        self.default = default

    def __repr__(self):
        return "PluginSetting(%r)" % (self.name,)


class IPluginTool:
    """MO2's tool-plugin interface: a plugin overrides what it needs."""

    def init(self, organizer):
        return True

    def name(self):
        return ""

    def author(self):
        return ""

    def description(self):
        return ""

    def version(self):
        return VersionInfo()

    def settings(self):
        return []

    def displayName(self):
        return self.name()

    def tooltip(self):
        return self.description()

    def icon(self):
        return None

    def setParentWidget(self, widget):
        pass

    def display(self):
        pass
