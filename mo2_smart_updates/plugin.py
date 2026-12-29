"""MO2 tool plugins: Smart Updates and Smart Conflicts.

Smart Updates adds "Smart Updates" to MO2's Tools menu: the check runs in a
background thread so the UI never freezes, then shows a results table, can open
the target file on Nexus, can clear the update flag on mods whose installed
file is still current, and can download an update into MO2's downloads folder.

Smart Conflicts adds "Smart Conflicts": which mod conflicts actually matter, who
wins each one, what mod authors say about compatibility, and one click to move a
patch mod above the mod it patches.

MO2 loads this module through the package initializer, which keeps the CLI and
the core modules importable without PyQt6 or ``mobase``.
"""

import os

from PyQt6.QtCore import (
    QObject,
    QRect,
    QThread,
    QUrl,
    Qt,
    pyqtSignal,
    qInfo,
    qWarning,
)
from PyQt6.QtGui import QDesktopServices, QIcon
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QStyle,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

import mobase

from . import conflicts, core
from ._version import __version__

PLUGIN_NAME = "Smart Updates"
CONFLICTS_NAME = "Smart Conflicts"
COLUMNS = ["Mod", "Installed file", "Status", "Resolved", "New file", "Nexus",
           "Download"]
CONFLICTS_COLUMNS = ["Severity", "Winner", "Loser", conflicts.DATA,
                     conflicts.SCRIPT, conflicts.ART, conflicts.AUDIO, "Hints"]
DOWNLOADABLE = core.DOWNLOADABLE
# Nesting the caches under its own folder keeps MO2's pluginDataPath tidy.
CACHE_FOLDER = "mo2_smart_updates"


def _value(obj, name):
    """Read an MO2 member that may be exposed as a method or as a property."""
    member = getattr(obj, name)
    return member() if callable(member) else member


def _megabytes(count):
    return "%.1f MB" % (count / 1048576.0) if count else "unknown size"


def _downloads_path(organizer):
    """MO2's downloads folder, or "" when MO2 cannot say."""
    try:
        return str(_value(organizer, "downloadsPath"))
    except Exception:
        return ""


def _cache_path(organizer):
    """Where this plugin keeps the file-id cache, under MO2's plugin data."""
    try:
        base = str(_value(organizer, "pluginDataPath"))
    except Exception:
        return ""
    if not base:
        return ""
    return os.path.join(base, CACHE_FOLDER, core.CACHE_FILENAME)


def _resolved_text(row):
    """The resolution step for a row, flagged when it was only a guess."""
    step = row.get("resolved_by") or ""
    if not step:
        return "-"
    return "%s (guessed)" % step if row.get("guessed") else step


def _version_info():
    """MO2's four-part version from the single package version string."""
    parts = []
    for part in __version__.split("."):
        try:
            parts.append(int(part))
        except ValueError:
            parts.append(0)
    while len(parts) < 4:
        parts.append(0)
    return mobase.VersionInfo(*parts[:4])


def _snapshot_mod_entries(organizer):
    """Read meta.ini text on the UI thread before a worker thread starts."""
    entries = []
    mod_list = organizer.modList()
    for name in mod_list.allMods():
        mod = mod_list.getMod(name)
        if mod is None:
            continue
        if any(_value(mod, flag) for flag in
               ("isSeparator", "isOverwrite", "isBackup", "isForeign")):
            continue
        meta_path = os.path.join(str(_value(mod, "absolutePath")), "meta.ini")
        if not os.path.isfile(meta_path):
            continue
        with open(meta_path, "r", encoding="utf-8", errors="replace") as handle:
            entries.append({"name": name, "meta": handle.read()})
    return entries


class _CheckWorker(QThread):
    """Checks snapshotted meta.ini entries and calls Nexus off the UI thread."""

    progress = pyqtSignal(int, int)
    done = pyqtSignal(list, str)

    def __init__(self, entries, api_key, game_domain, cache, downloads_dir,
                 parent=None):
        super().__init__(parent)
        self._entries = entries
        self._api_key = api_key
        self._game_domain = game_domain
        self._cache = cache
        self._downloads_dir = downloads_dir

    def run(self):
        try:
            results = self._collect()
        except Exception as exc:  # reported in the dialog, never fatal to MO2
            self.done.emit([], "%s: %s" % (type(exc).__name__, exc))
            return
        self.done.emit(results, "")

    def _collect(self):
        entries = self._entries
        client = core.NexusClient(self._api_key, self._game_domain)
        results = []
        total = len(entries)
        try:
            for index, entry in enumerate(entries, 1):
                result = client.check(entry["meta"], entry["name"], self._cache,
                                      self._downloads_dir)
                result["mod_name"] = entry["name"]
                result["meta_text"] = entry["meta"]
                result["url"] = (
                    core.mod_url(result["modid"], self._game_domain,
                                 result["target_file_id"])
                    if result["modid"] else ""
                )
                results.append(result)
                self.progress.emit(index, total)
        finally:
            self._cache.save()
        return results


class _DownloadWorker(QThread):
    """Downloads one update file off the UI thread."""

    progress = pyqtSignal(int, int)
    done = pyqtSignal(str, str)

    def __init__(self, api_key, game_domain, meta_text, target_file_id,
                 downloads_dir, parent=None):
        super().__init__(parent)
        self._api_key = api_key
        self._game_domain = game_domain
        self._meta_text = meta_text
        self._target_file_id = target_file_id
        self._downloads_dir = downloads_dir

    def run(self):
        try:
            client = core.NexusClient(self._api_key, self._game_domain)
            path = core.download_target(
                client, self._meta_text, self._target_file_id,
                self._downloads_dir,
                progress=lambda done, total: self.progress.emit(done, total),
            )
        except Exception as exc:
            self.done.emit("", "%s: %s" % (type(exc).__name__, exc))
            return
        self.done.emit(path, "")


class _Dialog(QDialog):
    def __init__(self, organizer, plugin_setting, parent=None):
        super().__init__(parent)
        self.setWindowTitle(PLUGIN_NAME)
        self.resize(1060, 540)
        self._organizer = organizer
        self._plugin_setting = plugin_setting
        self._worker = None
        self._download = None
        self._download_row = None
        self._results = []
        self._rows = []
        self._key_source = ""
        self._cache = core.FileIdCache.load(_cache_path(organizer))
        self._build()

    # -- layout ------------------------------------------------------------
    def _build(self):
        layout = QVBoxLayout(self)

        self._summary = QLabel(
            'Press "Check updates" to start. Nothing is written until you use '
            '"Clear false flags" or "Download".'
        )
        self._summary.setWordWrap(True)
        layout.addWidget(self._summary)

        self._table = QTableWidget(0, len(COLUMNS))
        self._table.setHorizontalHeaderLabels(COLUMNS)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._row_menu)
        header = self._table.horizontalHeader()
        for column, mode in (
            (0, QHeaderView.ResizeMode.Stretch),
            (1, QHeaderView.ResizeMode.Stretch),
            (2, QHeaderView.ResizeMode.ResizeToContents),
            (3, QHeaderView.ResizeMode.ResizeToContents),
            (4, QHeaderView.ResizeMode.Stretch),
            (5, QHeaderView.ResizeMode.ResizeToContents),
            (6, QHeaderView.ResizeMode.ResizeToContents),
        ):
            header.setSectionResizeMode(column, mode)
        layout.addWidget(self._table)

        buttons = QHBoxLayout()
        self._check_button = QPushButton("Check updates")
        self._check_button.clicked.connect(self._start_check)
        buttons.addWidget(self._check_button)

        self._clear_button = QPushButton("Clear false flags")
        self._clear_button.clicked.connect(self._clear_false_flags)
        buttons.addWidget(self._clear_button)

        buttons.addStretch(1)
        self._close_button = QPushButton("Close")
        self._close_button.clicked.connect(self.accept)
        buttons.addWidget(self._close_button)
        layout.addLayout(buttons)

    def closeEvent(self, event):
        # Never let the dialog be destroyed under a running QThread.
        if self._busy():
            event.ignore()
            return
        super().closeEvent(event)

    def _busy(self):
        """True while a background thread is running."""
        return any(thread is not None and thread.isRunning()
                   for thread in (self._worker, self._download))

    def accept(self):
        """Closing must wait for the thread too: accept is not closeEvent."""
        if self._busy():
            return
        super().accept()

    def reject(self):
        """Esc bypasses closeEvent, so it needs the same guard."""
        if self._busy():
            return
        super().reject()

    def _game_domain(self):
        game = self._organizer.managedGame()
        name = str(_value(game, "gameNexusName")) if game else ""
        return name or core.DEFAULT_GAME_DOMAIN

    # -- check -------------------------------------------------------------
    def _start_check(self):
        if self._worker is not None and self._worker.isRunning():
            return
        key, source = core.get_api_key(plugin_setting=self._plugin_setting)
        if not key:
            QMessageBox.warning(
                self, PLUGIN_NAME,
                "No Nexus API key found.\n\n"
                "Sign in to Nexus in MO2, or fill in this plugin's apiKey "
                "setting, or set the NEXUS_API_KEY environment variable.",
            )
            return
        try:
            entries = _snapshot_mod_entries(self._organizer)
        except Exception as exc:
            message = "%s: %s" % (type(exc).__name__, exc)
            self._summary.setText("Check failed: %s" % message)
            QMessageBox.critical(self, PLUGIN_NAME,
                                 "Check failed:\n\n%s" % message)
            return
        self._key_source = source
        self._check_button.setEnabled(False)
        self._close_button.setEnabled(False)
        self._summary.setText("Checking... (key from %s)" % source)
        self._worker = _CheckWorker(entries, key, self._game_domain(),
                                    self._cache, self._downloads_dir(), self)
        self._worker.progress.connect(self._on_progress)
        self._worker.done.connect(self._on_done)
        self._worker.start()

    def _on_progress(self, done, total):
        self._summary.setText("Checking %d of %d... (key from %s)"
                              % (done, total, self._key_source))

    def _on_done(self, results, error):
        self._check_button.setEnabled(True)
        self._close_button.setEnabled(True)
        if error:
            self._summary.setText("Check failed: %s" % error)
            QMessageBox.critical(self, PLUGIN_NAME, "Check failed:\n\n%s" % error)
            return
        self._results = results
        self._populate()
        self._summary.setText("%s   (key from %s)"
                              % (core.counts_summary(results), self._key_source))

    def _populate(self):
        rows = sorted(
            self._results,
            key=lambda row: (core.SORT_ORDER.index(row["status"]),
                             row["mod_name"].lower()),
        )
        self._rows = rows
        self._table.setRowCount(0)
        for row in rows:
            index = self._table.rowCount()
            self._table.insertRow(index)
            try:
                self._fill_row(index, row)
            except Exception as exc:
                # One bad row must never hide the rest of the table again.
                qWarning("[Smart Updates] row %r could not be filled: %s: %s"
                         % (row.get("mod_name", "?"), type(exc).__name__, exc))

    def _fill_row(self, index, row):
        self._set_cell(index, 0, row["mod_name"])
        self._set_cell(index, 1, row["installed_name"] or "-")
        self._set_cell(index, 2, row["status"])
        self._set_cell(index, 3, _resolved_text(row))
        self._set_cell(index, 4, row["target_name"] or "-")
        if row["reason"]:
            for column in range(len(COLUMNS)):
                item = self._table.item(index, column)
                if item is not None:
                    item.setToolTip(row["reason"])
        self._set_cell(index, 5, self._open_button(row))
        self._set_cell(index, 6, self._download_button(row))

    def _set_cell(self, index, column, value):
        """Every cell write goes through the typed helper; Qt rejects a mix."""
        _set_cell(self._table, index, column, value)

    # -- rejecting a guessed file id ---------------------------------------
    def _row_menu(self, position):
        """Right-click on a guessed row: say the guess is not this mod's file."""
        item = self._table.itemAt(position)
        if item is None:
            return
        index = item.row()
        if not 0 <= index < len(self._rows):
            return
        row = self._rows[index]
        if not row.get("guessed"):
            return
        menu = QMenu(self)
        menu.addAction("Not this file").triggered.connect(
            lambda _checked=False, target=row: self._reject_guess(target)
        )
        menu.exec(self._table.viewport().mapToGlobal(position))

    def _reject_guess(self, row):
        """Never guess this mod again until its installationFile changes."""
        info = core.mod_info(row["meta_text"])
        self._cache.store(row["mod_name"], info["modid"], 0, "",
                          info["installation_file"], rejected=True)
        self._cache.save()
        row.update(status=core.NO_INFO, resolved_by="", guessed=False,
                   reason=core.REJECTED_REASON)
        self._populate()
        self._summary.setText("%s   (key from %s)"
                              % (core.counts_summary(self._results),
                                 self._key_source))

    def _open_button(self, row):
        if not row["url"]:
            return _plain("-")
        button = QPushButton("Open on Nexus")
        button.clicked.connect(
            lambda _checked=False, url=row["url"]:
            QDesktopServices.openUrl(QUrl(url))
        )
        return button

    def _download_button(self, row):
        if row["status"] not in DOWNLOADABLE or not row["target_file_id"]:
            return _plain("-")
        button = QPushButton("Download")
        button.clicked.connect(
            lambda _checked=False, target=row: self._start_download(target)
        )
        return button

    # -- clear flags -------------------------------------------------------
    def _clear_false_flags(self):
        if not self._results:
            QMessageBox.information(self, PLUGIN_NAME, "Run the check first.")
            return
        targets = [row for row in self._results if row["status"] == core.UP_TO_DATE]
        if not targets:
            QMessageBox.information(
                self, PLUGIN_NAME,
                "No UP_TO_DATE mods, so there is no false flag to clear.",
            )
            return
        mod_list = self._organizer.modList()
        methods = {}
        cleared = 0
        for row in targets:
            mod = mod_list.getMod(row["mod_name"])
            if mod is None:
                continue
            method, changed = _clear_update_flag(mod)
            if method:
                methods[method] = methods.get(method, 0) + 1
                if changed:
                    cleared += 1
        self._refresh_mod_list()
        summary = ", ".join("%s x%d" % (name, count)
                            for name, count in sorted(methods.items())) or "none"
        self._summary.setText(
            "%d UP_TO_DATE mod(s) checked, update flag cleared on %d. Method: %s."
            % (len(targets), cleared, summary)
        )
        QMessageBox.information(
            self, PLUGIN_NAME,
            "Cleared the update flag on %d of %d UP_TO_DATE mod(s).\n\n"
            "Method: %s\n\n"
            "MO2's own update checker may re-flag a mod the next time it runs."
            % (cleared, len(targets), summary),
        )

    def _refresh_mod_list(self):
        refresh = getattr(self._organizer, "refresh", None)
        if callable(refresh):
            try:
                refresh(False)
            except Exception:
                pass

    # -- download ----------------------------------------------------------
    def _downloads_dir(self):
        return _downloads_path(self._organizer)

    def _start_download(self, row):
        if self._download is not None and self._download.isRunning():
            return
        downloads_dir = self._downloads_dir()
        if not downloads_dir:
            QMessageBox.warning(self, PLUGIN_NAME, "MO2 did not report a downloads folder.")
            return
        key, _source = core.get_api_key(plugin_setting=self._plugin_setting)
        if not key:
            QMessageBox.warning(self, PLUGIN_NAME, "No Nexus API key found.")
            return
        answer = QMessageBox.question(
            self, PLUGIN_NAME,
            "Download %s (%s) into MO2's downloads folder?\n\n"
            "You install it yourself afterwards; nothing is installed or "
            "replaced automatically."
            % (row["target_name"] or "the target file",
               _megabytes(row.get("target_size", 0))),
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        self._table.setEnabled(False)
        self._check_button.setEnabled(False)
        self._summary.setText("Downloading %s..." % (row["target_name"] or "file"))
        self._download_row = row
        self._download = _DownloadWorker(
            key, self._game_domain(), row["meta_text"], row["target_file_id"],
            downloads_dir, self,
        )
        self._download.progress.connect(self._on_download_progress)
        self._download.done.connect(self._on_download_done)
        self._download.start()

    def _on_download_progress(self, done, total):
        if total:
            self._summary.setText("Downloading... %d%% (%.1f of %.1f MB)"
                                  % (100 * done // total, done / 1048576.0,
                                     total / 1048576.0))
        else:
            self._summary.setText("Downloading... %.1f MB" % (done / 1048576.0))

    def _on_download_done(self, path, error):
        self._table.setEnabled(True)
        self._check_button.setEnabled(True)
        if error:
            row = self._download_row or {}
            if core.NO_LINK_REASON in error and row.get("url"):
                # Nexus refused a direct link for a file that is on the page:
                # hand the user the Nexus file tab so its "Mod Manager download"
                # goes through MO2's nxm handler, which records the file id.
                self._summary.setText(
                    "Download failed: %s. Opened the Nexus file page; use its "
                    "Mod Manager download." % error
                )
                QDesktopServices.openUrl(QUrl(row["url"]))
                return
            self._summary.setText("Download failed: %s" % error)
            QMessageBox.critical(self, PLUGIN_NAME, "Download failed:\n\n%s" % error)
            return
        self._summary.setText("Downloaded %s into MO2's downloads folder. "
                              "Install it from MO2's Downloads tab."
                              % os.path.basename(path))
        QMessageBox.information(
            self, PLUGIN_NAME,
            "Downloaded:\n%s\n\nA .meta file sits next to it, so MO2 links the "
            "download to the mod. Install it from MO2's Downloads tab."
            % os.path.basename(path),
        )


def _plain(text):
    return QTableWidgetItem(text)


def _set_cell(table, index, column, value):
    """setItem takes items and setCellWidget takes widgets; Qt rejects a mix."""
    if isinstance(value, QWidget):
        table.setCellWidget(index, column, value)
    elif isinstance(value, QTableWidgetItem):
        table.setItem(index, column, value)
    else:
        table.setItem(index, column, QTableWidgetItem(str(value)))


def _clear_update_flag(mod):
    """Clear MO2's update flag through the MO2 API.

    Returns (method, flag_changed). MO2 2.5's IModInterface exposes only
    setNewestVersion() for this; ignoreUpdate()/setIgnoredVersion() are not
    reachable from a Python plugin, so they are tried first for later versions.
    """
    ignore = getattr(mod, "ignoreUpdate", None)
    if callable(ignore):
        try:
            ignore(True)
            return "ignoreUpdate", True
        except Exception:
            pass

    try:
        before = str(_value(mod, "newestVersion"))
        mod.setNewestVersion(_value(mod, "version"))
        return "setNewestVersion", str(_value(mod, "newestVersion")) != before
    except Exception:
        return None, False


# ---------------------------------------------------------------------------
# Smart Conflicts
# ---------------------------------------------------------------------------
def _compat_cache_path(organizer):
    """Where Smart Conflicts caches Nexus mod pages, under MO2's plugin data."""
    try:
        base = str(_value(organizer, "pluginDataPath"))
    except Exception:
        return ""
    if not base:
        return ""
    return os.path.join(base, CACHE_FOLDER, conflicts.COMPAT_CACHE_FILENAME)


def _mod_is_active(mod_list, name):
    """True when MO2 has this mod enabled in the current profile."""
    active = getattr(mobase, "ModState", None)
    if active is None:
        return True
    try:
        return bool(mod_list.state(name) & active.ACTIVE)
    except Exception:
        return True


def _conflict_mods(organizer):
    """Enabled mods with their priority and folder, from MO2's own mod list.

    MO2's API is the authority for both: ``priority()`` is the number the mod
    list shows (higher wins a file), and ``absolutePath()`` is the folder whose
    relative paths say what the mod overrides.
    """
    mod_list = organizer.modList()
    mods = []
    for name in mod_list.allMods():
        mod = mod_list.getMod(name)
        if mod is None:
            continue
        if any(_value(mod, flag) for flag in
               ("isSeparator", "isOverwrite", "isBackup", "isForeign")):
            continue
        if not _mod_is_active(mod_list, name):
            continue
        path = str(_value(mod, "absolutePath"))
        if not path or not os.path.isdir(path):
            continue
        mods.append({
            "name": name,
            "priority": int(mod_list.priority(name)),
            "path": path,
            "modid": conflicts.meta_modid(path),
        })
    return mods


def _conflicts_summary(result, key_source=""):
    """Counts for the status line; the table is where mod names belong."""
    severities = result.get("severity_counts") or {}
    classes = result.get("path_classes") or {}
    text = (
        "%d mod(s), %d contested path(s) | %s | paths: %s | "
        "%d order suggestion(s) | %d mod(s) with author hints"
        % (
            result.get("mods", 0),
            result.get("contested_paths", 0),
            ", ".join("%s %d" % (severity, severities.get(severity, 0))
                      for severity in conflicts.SEVERITY_ORDER),
            ", ".join("%s %d" % (name, classes.get(name, 0))
                      for name in conflicts.CLASSES),
            len(result.get("suggestions") or []),
            result.get("hint_mods", 0),
        )
    )
    return text + ("   (key from %s)" % key_source if key_source else "")


class _ConflictsWorker(QThread):
    """Analyses snapshotted mods, hashes shared files and asks Nexus off the UI."""

    done = pyqtSignal(object, str)

    def __init__(self, mods, api_key, game_domain, cache_path, parent=None):
        super().__init__(parent)
        self._mods = mods
        self._api_key = api_key
        self._game_domain = game_domain
        self._cache_path = cache_path

    def run(self):
        try:
            mods = self._mods
            pages = {}
            if self._api_key:
                client = core.NexusClient(self._api_key, self._game_domain)
                cache = conflicts.CompatCache.load(self._cache_path)
                modids = [mod["modid"] for mod in mods if mod["modid"]]
                pages = conflicts.fetch_pages(client, modids, cache)
            result = conflicts.run(mods, pages)
        except Exception as exc:  # reported in the dialog, never fatal to MO2
            self.done.emit(None, "%s: %s" % (type(exc).__name__, exc))
            return
        self.done.emit(result, "")


class _ConflictsDialog(QDialog):
    """One row per mod pair that shares a file, with the order suggestions."""

    # Losing files listed before the detail row says "and N more".
    DETAIL_LIMIT = 40

    def __init__(self, organizer, plugin_setting, parent=None):
        super().__init__(parent)
        self.setWindowTitle(CONFLICTS_NAME)
        self.resize(1060, 640)
        self._organizer = organizer
        self._plugin_setting = plugin_setting
        self._worker = None
        self._results = {}
        self._suggestions = []
        # One entry per table row: the pair it shows, or None for a detail row.
        self._row_pairs = []
        self._expanded = set()
        self._key_source = ""
        self._cache_path = _compat_cache_path(organizer)
        self._build()

    # -- layout ------------------------------------------------------------
    def _build(self):
        layout = QVBoxLayout(self)

        self._summary = QLabel(
            'Press "Check conflicts" to start. Nothing is reordered until you '
            'press "Fix order".'
        )
        self._summary.setWordWrap(True)
        layout.addWidget(self._summary)

        self._table = QTableWidget(0, len(CONFLICTS_COLUMNS))
        self._table.setHorizontalHeaderLabels(CONFLICTS_COLUMNS)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setToolTip(
            "Click a row to show the losing files and the author hints behind it.")
        self._table.cellClicked.connect(self._on_cell_clicked)
        header = self._table.horizontalHeader()
        for column, mode in (
            (0, QHeaderView.ResizeMode.ResizeToContents),
            (1, QHeaderView.ResizeMode.Stretch),
            (2, QHeaderView.ResizeMode.Stretch),
            (3, QHeaderView.ResizeMode.ResizeToContents),
            (4, QHeaderView.ResizeMode.ResizeToContents),
            (5, QHeaderView.ResizeMode.ResizeToContents),
            (6, QHeaderView.ResizeMode.ResizeToContents),
            (7, QHeaderView.ResizeMode.ResizeToContents),
        ):
            header.setSectionResizeMode(column, mode)
        layout.addWidget(self._table, 1)

        self._show_all = QCheckBox("Show identical / LOW (harmless overwrites)")
        self._show_all.setChecked(False)
        self._show_all.toggled.connect(lambda _checked: self._populate())
        layout.addWidget(self._show_all)

        self._suggestions_label = QLabel("Order suggestions: run the check first.")
        self._suggestions_label.setWordWrap(True)
        layout.addWidget(self._suggestions_label)

        self._suggestions_table = QTableWidget(0, 2)
        self._suggestions_table.setHorizontalHeaderLabels(["Order suggestion", ""])
        self._suggestions_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers)
        suggestion_header = self._suggestions_table.horizontalHeader()
        suggestion_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        suggestion_header.setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self._suggestions_table, 0)

        buttons = QHBoxLayout()
        self._check_button = QPushButton("Check conflicts")
        self._check_button.clicked.connect(self._start_check)
        buttons.addWidget(self._check_button)

        self._fix_all_button = QPushButton("Fix all order suggestions")
        self._fix_all_button.setEnabled(False)
        self._fix_all_button.clicked.connect(self._fix_all)
        buttons.addWidget(self._fix_all_button)

        buttons.addStretch(1)
        self._close_button = QPushButton("Close")
        self._close_button.clicked.connect(self.accept)
        buttons.addWidget(self._close_button)
        layout.addLayout(buttons)

    def closeEvent(self, event):
        # Never let the dialog be destroyed under a running QThread.
        if self._busy():
            event.ignore()
            return
        super().closeEvent(event)

    def _busy(self):
        """True while a background thread is running."""
        return self._worker is not None and self._worker.isRunning()

    def accept(self):
        """Closing must wait for the thread too: accept is not closeEvent."""
        if self._busy():
            return
        super().accept()

    def reject(self):
        """Esc bypasses closeEvent, so it needs the same guard."""
        if self._busy():
            return
        super().reject()

    def _game_domain(self):
        game = self._organizer.managedGame()
        name = str(_value(game, "gameNexusName")) if game else ""
        return name or core.DEFAULT_GAME_DOMAIN

    # -- the check ---------------------------------------------------------
    def _start_check(self):
        if self._busy():
            return
        if self._worker is not None:
            # The previous check finished; let Qt delete that thread object.
            self._worker.deleteLater()
            self._worker = None
        try:
            mods = _conflict_mods(self._organizer)
        except Exception as exc:
            message = "%s: %s" % (type(exc).__name__, exc)
            self._summary.setText("Conflict check failed: %s" % message)
            QMessageBox.critical(self, CONFLICTS_NAME,
                                 "Conflict check failed:\n\n%s" % message)
            return
        key, source = core.get_api_key(plugin_setting=self._plugin_setting)
        self._key_source = source or ""
        self._check_button.setEnabled(False)
        self._fix_all_button.setEnabled(False)
        self._close_button.setEnabled(False)
        self._summary.setText("Checking conflicts...")
        self._worker = _ConflictsWorker(
            mods, key, self._game_domain(), self._cache_path, self)
        self._worker.done.connect(self._on_done)
        self._worker.start()

    def _on_done(self, result, error):
        self._check_button.setEnabled(True)
        self._close_button.setEnabled(True)
        if error:
            self._summary.setText("Conflict check failed: %s" % error)
            QMessageBox.critical(self, CONFLICTS_NAME,
                                 "Conflict check failed:\n\n%s" % error)
            return
        self._results = result or {}
        self._populate()
        self._summary.setText(_conflicts_summary(self._results, self._key_source))

    # -- rows --------------------------------------------------------------
    def _populate(self):
        result = self._results or {}
        pairs = result.get("pairs") or []
        self._suggestions = result.get("suggestions") or []
        show_all = self._show_all.isChecked()
        visible = [pair for pair in pairs
                   if show_all or pair["severity"] in conflicts.DEFAULT_SEVERITIES]
        self._table.setRowCount(0)
        self._row_pairs = []
        for pair in visible:
            index = self._table.rowCount()
            self._table.insertRow(index)
            self._row_pairs.append(pair)
            try:
                self._fill_pair_row(index, pair)
            except Exception as exc:
                # One bad row must never hide the rest of the table.
                qWarning("[Smart Conflicts] row %r could not be filled: %s: %s"
                         % (pair.get("loser", "?"), type(exc).__name__, exc))
            key = (pair["winner"], pair["loser"])
            if key in self._expanded:
                try:
                    self._insert_detail_row(pair)
                except Exception as exc:
                    qWarning("[Smart Conflicts] details for %r failed: %s: %s"
                             % (pair.get("loser", "?"), type(exc).__name__, exc))
        self._fill_suggestions()

    def _fill_pair_row(self, index, pair):
        _set_cell(self._table, index, 0, pair["severity"])
        _set_cell(self._table, index, 1, pair["winner"])
        _set_cell(self._table, index, 2, pair["loser"])
        for column, name in ((3, conflicts.DATA), (4, conflicts.SCRIPT),
                             (5, conflicts.ART), (6, conflicts.AUDIO)):
            _set_cell(self._table, index, column, str(pair["counts"].get(name, 0)))
        _set_cell(self._table, index, 7, self._hint_item(pair))

    def _hint_item(self, pair):
        """The Hint column: an icon whose tooltip carries the author sentences."""
        item = QTableWidgetItem("")
        if not pair.get("hints"):
            return item
        item.setIcon(self.style().standardIcon(
            QStyle.StandardPixmap.SP_MessageBoxInformation))
        item.setToolTip("\n".join("%s: %s" % (hint["from"], hint["text"])
                                  for hint in pair["hints"]))
        return item

    def _on_cell_clicked(self, row, _column):
        if not 0 <= row < len(self._row_pairs):
            return
        pair = self._row_pairs[row]
        if pair is not None:
            self._toggle_pair(pair)

    def _toggle_pair(self, pair):
        """Show or hide this pair's losing paths and author hints."""
        key = (pair["winner"], pair["loser"])
        if key in self._expanded:
            self._expanded.discard(key)
        else:
            self._expanded.add(key)
        self._populate()

    def _insert_detail_row(self, pair):
        lines = []
        if pair["paths"]:
            lines.append("Losing files (%d) - %s wins them:"
                         % (len(pair["paths"]), pair["winner"]))
            lines.extend(self._listed(pair["paths"]))
        if pair.get("identical_paths"):
            lines.append("Identical files (%d) - nothing is lost:"
                         % len(pair["identical_paths"]))
            lines.extend(self._listed(pair["identical_paths"]))
        if pair.get("hints"):
            lines.append("Author hints:")
            lines.extend("  %s: %s" % (hint["from"], hint["text"])
                         for hint in pair["hints"])
        index = self._table.rowCount()
        self._table.insertRow(index)
        self._row_pairs.append(None)
        text = "\n".join(lines) or "Nothing to show for this pair."
        _set_cell(self._table, index, 0, QTableWidgetItem(text))
        self._table.setSpan(index, 0, 1, len(CONFLICTS_COLUMNS))
        self._table.setRowHeight(index, self._detail_height(text))

    def _detail_height(self, text):
        """Pixels the wrapped detail text needs; a tall row beats a clipped one."""
        metrics = self._table.fontMetrics()
        width = self._table.viewport().width() - 12
        if width < 200:
            width = 800
        bounds = metrics.boundingRect(QRect(0, 0, width, 20000),
                                      Qt.TextFlag.TextWordWrap, text)
        return bounds.height() + 8

    def _listed(self, paths):
        lines = ["  " + path for path in paths[:self.DETAIL_LIMIT]]
        if len(paths) > self.DETAIL_LIMIT:
            lines.append("  ... and %d more" % (len(paths) - self.DETAIL_LIMIT))
        return lines

    # -- order suggestions -------------------------------------------------
    def _fill_suggestions(self):
        self._suggestions_table.setRowCount(0)
        for suggestion in self._suggestions:
            index = self._suggestions_table.rowCount()
            self._suggestions_table.insertRow(index)
            try:
                _set_cell(self._suggestions_table, index, 0,
                          "Move %r just above %r"
                          % (suggestion["patch"], suggestion["parent"]))
                button = QPushButton("Fix order")
                button.clicked.connect(
                    lambda _checked=False, target=suggestion: self._fix_one(target)
                )
                _set_cell(self._suggestions_table, index, 1, button)
            except Exception as exc:
                qWarning("[Smart Conflicts] suggestion %r could not be shown: %s: %s"
                         % (suggestion.get("patch", "?"), type(exc).__name__, exc))
        count = len(self._suggestions)
        self._fix_all_button.setEnabled(bool(count))
        self._suggestions_label.setText(
            "Order suggestions: none - no patch mod sits below the mod it patches."
            if not count else
            "Order suggestions: %d patch mod(s) sit below the mod they patch."
            % count
        )

    def _fix_one(self, suggestion):
        if self._busy():
            return
        moved, failed = self._apply_suggestions([suggestion])
        if failed or not moved:
            self._summary.setText(
                "Could not move %r; MO2 refused the priority change."
                % suggestion["patch"])
            return
        self._start_check()
        self._summary.setText("Moved %r above %r; re-checking..."
                              % (suggestion["patch"], suggestion["parent"]))

    def _fix_all(self):
        if self._busy():
            return
        if not self._suggestions:
            QMessageBox.information(
                self, CONFLICTS_NAME,
                "There is no order suggestion to apply. Run the check first.")
            return
        answer = QMessageBox.question(
            self, CONFLICTS_NAME,
            "Move %d patch mod(s) just above the mod each one patches?\n\n"
            "Only those priorities change, through MO2's own API."
            % len(self._suggestions),
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        moved, failed = self._apply_suggestions(self._suggestions)
        self._start_check()
        self._summary.setText("%d suggestion(s) applied, %d failed; re-checking..."
                              % (moved, failed))

    def _apply_suggestions(self, suggestions):
        """Move each patch just above its parent, through the MO2 API only.

        ``setPriority`` shifts the mods in between down one, so setting the
        patch to the parent's current priority lands it directly above the
        parent and keeps every other mod's order.
        """
        mod_list = self._organizer.modList()
        moved = failed = 0
        for suggestion in suggestions:
            try:
                parent_priority = int(mod_list.priority(suggestion["parent"]))
                patch_priority = int(mod_list.priority(suggestion["patch"]))
                if patch_priority >= parent_priority:
                    failed += 1
                elif mod_list.setPriority(suggestion["patch"], parent_priority):
                    moved += 1
                else:
                    failed += 1
            except Exception as exc:
                failed += 1
                qWarning("[Smart Conflicts] could not move %r: %s: %s"
                         % (suggestion.get("patch", "?"), type(exc).__name__, exc))
        self._refresh_mod_list()
        return moved, failed

    def _refresh_mod_list(self):
        refresh = getattr(self._organizer, "refresh", None)
        if callable(refresh):
            try:
                refresh(False)
            except Exception:
                pass


class SmartUpdatesPlugin(mobase.IPluginTool):
    def __init__(self):
        super().__init__()
        self._organizer = None
        self._parent_widget = None
        self._startup_worker = None

    def init(self, organizer):
        self._organizer = organizer
        try:
            organizer.onUserInterfaceInitialized(self._on_user_interface_ready)
        except Exception:
            pass
        return True

    def name(self):
        return PLUGIN_NAME

    def author(self):
        return "alazlam-labs"

    def description(self):
        return ("Checks for updates per installed Nexus file, so a new upload "
                "for another variant is not reported as an update.")

    def version(self):
        return _version_info()

    def settings(self):
        return [
            mobase.PluginSetting(
                "apiKey",
                "Nexus API key. Optional: MO2's own stored key is used first, "
                "then NEXUS_API_KEY.",
                "",
            ),
            mobase.PluginSetting(
                "autoCheck",
                "Run the check when MO2 starts and write a one-line summary to "
                "MO2's log.",
                False,
            ),
        ]

    def displayName(self):
        return PLUGIN_NAME

    def tooltip(self):
        return "Check updates per installed file and clear false update flags"

    def icon(self):
        return QIcon()

    def setParentWidget(self, widget):
        self._parent_widget = widget

    def display(self):
        _Dialog(self._organizer, self._setting("apiKey"), self._parent_widget).exec()

    # -- automatic check ---------------------------------------------------
    def _setting(self, key, default=""):
        try:
            value = self._organizer.pluginSetting(PLUGIN_NAME, key)
        except Exception:
            return default
        return default if value is None else value

    def _on_user_interface_ready(self, main_window=None):
        if not self._setting("autoCheck", False):
            return
        key, _source = core.get_api_key(plugin_setting=self._setting("apiKey"))
        if not key:
            qInfo("[Smart Updates] automatic check skipped: no Nexus API key")
            return
        try:
            entries = _snapshot_mod_entries(self._organizer)
        except Exception as exc:
            qInfo("[Smart Updates] automatic check skipped: %s: %s"
                  % (type(exc).__name__, exc))
            return
        game = self._organizer.managedGame()
        domain = str(_value(game, "gameNexusName")) if game else ""
        parent = main_window if isinstance(main_window, QObject) else None
        self._startup_worker = _CheckWorker(
            entries, key, domain or core.DEFAULT_GAME_DOMAIN,
            core.FileIdCache.load(_cache_path(self._organizer)),
            _downloads_path(self._organizer), parent,
        )
        self._startup_worker.done.connect(self._log_startup_summary)
        self._startup_worker.start()

    def _log_startup_summary(self, results, error):
        if error:
            qInfo("[Smart Updates] automatic check failed: %s" % error)
        else:
            qInfo("[Smart Updates] %s" % core.counts_summary(results))


class SmartConflictsPlugin(mobase.IPluginTool):
    def __init__(self):
        super().__init__()
        self._organizer = None
        self._parent_widget = None

    def init(self, organizer):
        self._organizer = organizer
        return True

    def name(self):
        return CONFLICTS_NAME

    def author(self):
        return "alazlam-labs"

    def description(self):
        return ("Shows which mod conflicts actually matter (gameplay data lost, "
                "cosmetic overwrite, identical files), which mod wins each one, "
                "what mod authors say about compatibility, and moves a patch mod "
                "above the mod it patches.")

    def version(self):
        return _version_info()

    def settings(self):
        return []

    def displayName(self):
        return CONFLICTS_NAME

    def tooltip(self):
        return "Which conflicts matter, who wins, and the fix for a patch in the wrong order"

    def icon(self):
        return QIcon()

    def setParentWidget(self, widget):
        self._parent_widget = widget

    def display(self):
        _ConflictsDialog(self._organizer, self._api_key_setting(),
                         self._parent_widget).exec()

    def _api_key_setting(self):
        """The apiKey setting Smart Updates registers; one Nexus key for both."""
        try:
            value = self._organizer.pluginSetting(PLUGIN_NAME, "apiKey")
        except Exception:
            return ""
        return "" if value is None else value


def createPlugins():
    """One MO2 plugin package, two tool plugins in the Tools menu."""
    return [SmartUpdatesPlugin(), SmartConflictsPlugin()]
