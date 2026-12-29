"""Smart Updates core logic.

Nexus returns per-file data; MO2 ignores it and compares only the mod version.
This module decides, per mod, whether the *installed file* is still current.

Stdlib only and no ``mobase`` import, so it runs outside MO2 for the fixture
tests and for ``cli.py``.
"""

import ctypes
import difflib
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from ._version import __version__

# --- Nexus file categories -------------------------------------------------
# Mirrors NexusInterface::FileStatus in MO2's src/nexusinterface.h.
# nexusFileStatus MO2 stores for a mod whose page is archived or hidden.
ARCHIVED_HIDDEN = 1000

CATEGORY_NAMES = {
    1: "MAIN",
    2: "UPDATE",
    3: "OPTIONAL",
    4: "OLD_VERSION",
    5: "MISCELLANEOUS",
    6: "REMOVED",
    7: "ARCHIVED",
    ARCHIVED_HIDDEN: "ARCHIVED_HIDDEN",
}
# File categories that MO2 treats as "still listed and current on the page".
ACTIVE_CATEGORIES = {"MAIN", "UPDATE", "OPTIONAL", "MISCELLANEOUS"}
# Only these two make the installed file count as current (core logic step 4).
CURRENT_CATEGORIES = {"MAIN", "OPTIONAL"}

# --- Statuses --------------------------------------------------------------
UPDATE = "UPDATE"
PROBABLE = "PROBABLE"
CHECK_MANUALLY = "CHECK_MANUALLY"
UP_TO_DATE = "UP_TO_DATE"
NO_INFO = "NO_INFO"
ERROR = "ERROR"
# The mod page itself is archived or hidden on Nexus, so MO2's own update flag
# can never be cleared: it gets its own status rather than CHECK_MANUALLY.
PAGE_HIDDEN = "PAGE_HIDDEN"

STATUSES = (UPDATE, PROBABLE, CHECK_MANUALLY, ERROR, PAGE_HIDDEN, UP_TO_DATE, NO_INFO)
# Table/print order: the ones needing action first, PAGE_HIDDEN straight after
# ERROR because nothing can clear it.
SORT_ORDER = (UPDATE, PROBABLE, CHECK_MANUALLY, ERROR, PAGE_HIDDEN, UP_TO_DATE, NO_INFO)
# Rows whose target file can be offered as a download.
DOWNLOADABLE = (UPDATE, PROBABLE)

PAGE_HIDDEN_REASON = "Mod page archived or hidden on Nexus; MO2 will keep flagging it"
NO_MODID_REASON = "no modid in meta.ini (manual install)"
NO_MATCH_REASON = "no file on the mod page matches the archive it was installed from"
REJECTED_REASON = "marked not this file (right-click); will not be guessed again"
# Nexus answered download_link.json with an empty list: no direct link on offer.
NO_LINK_REASON = "Nexus returned no download link"

# --- How a mod's installed file id was worked out --------------------------
# See resolve order in check_mod(): [installedFiles], cache, .meta, exact file
# name, normalized name, version.
BY_META = "meta"
BY_CACHE = "cache"
BY_DOTMETA = "dotmeta"
BY_EXACT = "exact"
BY_NAME = "name"
BY_VERSION = "version"
RESOLVERS = (BY_META, BY_CACHE, BY_DOTMETA, BY_EXACT, BY_NAME, BY_VERSION)
# Steps that pick a file by resemblance rather than by an exact record.
GUESSED_RESOLVERS = (BY_NAME, BY_VERSION)

MATCH_THRESHOLD = 0.80
# Step 5 accepts one clear winner only: this ratio, and this much ahead of the
# runner-up.
NAME_MATCH_THRESHOLD = 0.85
NAME_MATCH_MARGIN = 0.05
API_BASE = "https://api.nexusmods.com/v1"
DEFAULT_GAME_DOMAIN = "finalfantasy12"
MIN_HOURLY_REMAINING = 50
CACHE_FILENAME = "fileid_cache.json"
USER_AGENT = "mo2-smart-updates/%s" % __version__

# Target names MO2 uses for the Nexus key in Windows Credential Manager.
CREDENTIAL_TARGETS = ("ModOrganizer2_APIKEY", "ModOrganizer2_APIKey")
CRED_TYPE_GENERIC = 1


class NexusError(Exception):
    """An API call failed. The message is safe to show; it never holds a key."""

    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


def require_https(url):
    """Refuse anything except an https URL with a host.

    Nexus API responses and download links are data, so a malformed or
    redirected value must never make this plugin fetch a file:// or http:// URL.
    """
    try:
        parsed = urllib.parse.urlsplit(str(url or ""))
    except ValueError:
        raise NexusError("invalid URL")
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        raise NexusError("refusing non-https URL")
    return url


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse non-https redirects and drop the API key on a host change."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        newurl = urllib.parse.urljoin(req.full_url, newurl)
        require_https(newurl)
        new_request = super().redirect_request(
            req, fp, code, msg, headers, newurl
        )
        if new_request is None:
            return None
        old_host = urllib.parse.urlsplit(req.full_url).netloc.lower()
        new_host = urllib.parse.urlsplit(new_request.full_url).netloc.lower()
        if old_host != new_host:
            for mapping in (new_request.headers, new_request.unredirected_hdrs):
                for key in list(mapping):
                    if key.lower() == "apikey":
                        del mapping[key]
        return new_request


OPENER = urllib.request.build_opener(SafeRedirectHandler())


def urlopen(request, timeout):
    """Open a request through the redirect-safe opener."""
    return OPENER.open(request, timeout=timeout)


# ---------------------------------------------------------------------------
# meta.ini
# ---------------------------------------------------------------------------
# MO2 writes [installedFiles] as an INI array (size=N, then N\modid / N\fileid).
# The rest of meta.ini cannot be handed to configparser: multi-line
# nexusDescription values leave continuation lines at column 0.


def _unquote(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def parse_meta(text):
    """Tolerant section -> {key: value} reader for an MO2 meta.ini."""
    sections = {}
    current = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1].strip().lower()
            sections.setdefault(current, {})
            continue
        if current is None or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().lower()
        # Skip continuation lines of a multi-line value: real keys have no space.
        if not key or " " in key:
            continue
        sections[current][key] = _unquote(value)
    return sections


def installed_file(text):
    """Return (modid, fileid) from [installedFiles], or (0, 0) when absent."""
    section = parse_meta(text).get("installedfiles", {})
    pairs = {}
    for key, value in section.items():
        match = re.match(r"^(\d+)\\(modid|fileid)$", key)
        if not match:
            continue
        try:
            pairs.setdefault(int(match.group(1)), {})[match.group(2)] = int(value)
        except ValueError:
            continue
    for index in sorted(pairs):
        entry = pairs[index]
        if entry.get("modid", 0) > 0 and entry.get("fileid", 0) > 0:
            return entry["modid"], entry["fileid"]
    return 0, 0


def mod_info(text):
    """Return the [General] facts this module needs from a meta.ini."""
    general = parse_meta(text).get("general", {})

    def as_int(key, default=0):
        try:
            return int(general.get(key, "") or default)
        except ValueError:
            return default

    return {
        "modid": as_int("modid"),
        "version": general.get("version", ""),
        "newest_version": general.get("newestversion", ""),
        "ignored_version": general.get("ignoredversion", ""),
        "nexus_file_status": as_int("nexusfilestatus", 1),
        "installation_file": general.get("installationfile", ""),
        "game_name": general.get("gamename", ""),
    }


def installation_basename(path):
    """Archive file name from an installationFile value, without directories."""
    if not path:
        return ""
    return re.split(r"[\\/]", path.strip())[-1]


# ---------------------------------------------------------------------------
# Name matching
# ---------------------------------------------------------------------------
# "Outfit A v1.2", "Outfit A 1-2-0" and "Outfit_A_1_2.zip" all become "outfit a".
_VERSION_RUN = re.compile(r"(?<![a-z0-9])v?\d+(?:\.\d+)+")
_SEPARATOR_BETWEEN_DIGITS = re.compile(r"(?<=\d)[._-](?=\d)")
_BRACKETS = re.compile(r"[\[\]\(\)\{\}]")
_NON_WORD = re.compile(r"[^a-z0-9]+")


def normalize_name(name):
    """Lowercase, drop extension, brackets and version tokens."""
    text = (name or "").strip().lower()
    stem, extension = os.path.splitext(text)
    # ".zip" is an extension; ".0" in "v1.2.0" is a version component.
    if extension and len(extension) <= 6 and not extension[1:].isdigit():
        text = stem
    text = _BRACKETS.sub(" ", text)
    # 1-2-0 and 1_2 are the same shape as 1.2.0, so fold them before matching.
    text = _SEPARATOR_BETWEEN_DIGITS.sub(".", text)
    text = _VERSION_RUN.sub(" ", text)
    text = _NON_WORD.sub(" ", text)
    return " ".join(text.split())


def file_name(entry):
    """Display name for a Nexus file entry."""
    for key in ("name", "file_name"):
        value = entry.get(key)
        if value:
            return str(value)
    return ""


def file_category(entry):
    """Category name for a Nexus file entry, falling back to category_id."""
    name = entry.get("category_name")
    if name:
        return str(name).strip().upper()
    try:
        return CATEGORY_NAMES.get(int(entry.get("category_id")), "")
    except (TypeError, ValueError):
        return ""


def file_id(entry):
    """File id of a Nexus file entry (the API has both file_id and id)."""
    for key in ("file_id", "id"):
        try:
            value = int(entry.get(key))
        except (TypeError, ValueError):
            continue
        if value > 0:
            return value
    return 0


def follow_updates(start, updates):
    """Walk the file_updates chain. Returns (final_file_id, loop_detected)."""
    seen = set()
    current = start
    while True:
        if current in seen:
            return current, True
        seen.add(current)
        following = updates.get(current)
        if following is None or following == current:
            return current, False
        current = following


def closest_match(stem, candidates):
    """Best (ratio, entry) among candidates at or above MATCH_THRESHOLD."""
    best = None
    for entry in candidates:
        other = normalize_name(file_name(entry))
        if not other:
            continue
        ratio = difflib.SequenceMatcher(None, stem, other).ratio()
        if ratio >= MATCH_THRESHOLD and (best is None or ratio > best[0]):
            best = (ratio, entry)
    return best


# ---------------------------------------------------------------------------
# Working out which Nexus file a loose-archive install came from
# ---------------------------------------------------------------------------
# Mods installed from an archive (not through MO2's Nexus download flow) have
# an empty [installedFiles], so the file id has to come from the archive name
# MO2 recorded in installationFile, or from a .meta beside it.

_DUPLICATE_MARKER = re.compile(r"\(\d+\)$")
_VORTEX_SUFFIX = re.compile(r"[-_ ]vortex$", re.IGNORECASE)
_VERSION_NUMBER = re.compile(r"^\s*\d+(?:\.\d+)*\s*$")
# Node categories a version match may pick from.
VERSION_CATEGORIES = {"MAIN", "OPTIONAL", "OLD_VERSION", "ARCHIVED"}


def strip_nexus_suffix(name, modid=0):
    """Drop the Nexus "-{modid}-{version}-{timestamp}" tail and "-vortex"."""
    text = os.path.splitext(name or "")[0].strip()
    text = _DUPLICATE_MARKER.sub("", text)
    if modid:
        pattern = (r"[-_]" + re.escape(str(modid))
                   + r"(?:[-_.]v?\d+(?:\.\d+)*)*(?:\(\d+\))?$")
        text = re.sub(pattern, "", text, flags=re.IGNORECASE)
    return _VORTEX_SUFFIX.sub("", text)


def normalize_archive_name(name, modid=0):
    """Normalized stem of an archive file name, for name matching."""
    return normalize_name(strip_nexus_suffix(name, modid))


def exact_file_match(archive_name, candidates):
    """The one candidate whose file_name equals the archive name (case-blind)."""
    wanted = (archive_name or "").strip().lower()
    if not wanted:
        return None
    hits = [entry for entry in candidates
            if str(entry.get("file_name") or "").strip().lower() == wanted]
    return hits[0] if len(hits) == 1 else None


def best_name_match(stem, candidates):
    """The one candidate clearly closest to ``stem``, or None.

    "Clearly" means NAME_MATCH_THRESHOLD or better and NAME_MATCH_MARGIN ahead
    of the runner-up, so a tie is never guessed at. The name ratio is the best
    of the entry's file_name and its display name.
    """
    if not stem:
        return None
    scored = []
    for entry in candidates:
        ratio = 0.0
        for key in ("file_name", "name"):
            value = normalize_name(entry.get(key) or "")
            if value:
                ratio = max(ratio, difflib.SequenceMatcher(None, stem, value).ratio())
        scored.append((ratio, entry))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    if not scored or scored[0][0] < NAME_MATCH_THRESHOLD:
        return None
    if len(scored) > 1 and scored[0][0] - scored[1][0] < NAME_MATCH_MARGIN:
        return None
    return scored[0][1]


def version_numbers(text):
    """A version string as an int tuple with trailing zeros dropped, or None.

    Makes MO2's "2.5.0.0" and Nexus's "2.5" the same version.
    """
    text = str(text or "")
    if not _VERSION_NUMBER.match(text):
        return None
    parts = [int(part) for part in text.strip().split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def version_match(version, candidates):
    """The one candidate whose version equals ``version``, or None."""
    wanted = version_numbers(version)
    if not wanted:
        return None
    hits = [entry for entry in candidates
            if file_category(entry) in VERSION_CATEGORIES
            and version_numbers(entry.get("version")) == wanted]
    return hits[0] if len(hits) == 1 else None


def read_text(path):
    """Read a text file, returning "" when it cannot be read."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return ""


def dotmeta_file_id(installation_file, downloads_dir=None):
    """fileID from the .meta MO2 writes next to a downloaded archive."""
    archive = (installation_file or "").strip()
    basename = installation_basename(archive)
    if not basename:
        return 0
    candidates = []
    if archive:
        candidates.append(archive + ".meta")
    if downloads_dir:
        candidates.append(os.path.join(downloads_dir, basename + ".meta"))
    for path in candidates:
        if not os.path.isfile(path):
            continue
        general = parse_meta(read_text(path)).get("general", {})
        try:
            fileid = int(general.get("fileid", "") or 0)
        except ValueError:
            continue
        if fileid > 0:
            return fileid
    return 0


def needs_api(meta_text):
    """False when this mod can be classified from meta.ini alone."""
    info = mod_info(meta_text)
    if info["nexus_file_status"] == ARCHIVED_HIDDEN:
        return False
    return info["modid"] > 0


# ---------------------------------------------------------------------------
# File-id cache (never writes to meta.ini)
# ---------------------------------------------------------------------------
class FileIdCache:
    """Remembers which Nexus file each mod folder was installed from.

    Keyed by mod folder name; an entry is ignored as soon as the modid or the
    installationFile changes, so MO2 reinstalling the mod re-resolves it.
    """

    def __init__(self, path=None, entries=None):
        self._path = path
        self._entries = dict(entries or {})
        self._dirty = False
        self._revision = 0
        self._lock = threading.RLock()

    @classmethod
    def load(cls, path):
        data = {}
        if path:
            try:
                loaded = json.loads(read_text(path) or "{}")
            except ValueError:
                loaded = {}
            if isinstance(loaded, dict):
                data = {key: value for key, value in loaded.items()
                        if isinstance(value, dict)}
        return cls(path, data)

    def lookup(self, mod_name, modid, installation_file):
        """The entry for this mod, or None when it is absent or stale."""
        with self._lock:
            entry = self._entries.get(mod_name)
            if not isinstance(entry, dict):
                return None
            if entry.get("modid") != modid:
                return None
            if entry.get("installationFile") != installation_file:
                return None
            return entry

    def store(self, mod_name, modid, fileid, resolved_by, installation_file,
              guessed=False, rejected=False):
        with self._lock:
            self._entries[mod_name] = {
                "modid": modid,
                "fileid": fileid,
                "resolved_by": resolved_by,
                "installationFile": installation_file,
                "guessed": bool(guessed),
                "rejected": bool(rejected),
            }
            self._dirty = True
            self._revision += 1

    def drop(self, mod_name):
        with self._lock:
            if self._entries.pop(mod_name, None) is not None:
                self._dirty = True
                self._revision += 1

    def save(self):
        """Write the cache; never raises, a cache is not worth a crash."""
        if not self._path:
            return
        with self._lock:
            if not self._dirty:
                return
            snapshot = dict(self._entries)
            revision = self._revision
        try:
            folder = os.path.dirname(self._path)
            if folder:
                os.makedirs(folder, exist_ok=True)
            with open(self._path, "w", encoding="utf-8") as handle:
                json.dump(snapshot, handle, indent=1, sort_keys=True)
        except OSError:
            return
        with self._lock:
            if self._revision == revision:
                self._dirty = False


# ---------------------------------------------------------------------------
# The check
# ---------------------------------------------------------------------------
def _result(status, **fields):
    result = {
        "status": status,
        "modid": 0,
        "fileid": 0,
        "resolved_by": "",
        "guessed": False,
        "installed_name": "",
        "target_file_id": None,
        "target_name": "",
        "target_size": 0,
        "reason": "",
    }
    result.update(fields)
    return result


def mod_url(modid, game_domain=DEFAULT_GAME_DOMAIN, target_file_id=None):
    """Nexus mod page URL, focused on the target file when there is one."""
    url = "https://www.nexusmods.com/%s/mods/%d" % (game_domain, modid)
    if target_file_id:
        url += "?tab=files&file_id=%d" % target_file_id
    return url


def check_mod(meta_text, payload, game_domain=DEFAULT_GAME_DOMAIN, cache=None,
              mod_name="", downloads_dir=None):
    """Classify one mod.

    ``payload`` is a parsed files.json, or {"error": "..."} when the API failed.

    An archive install leaves [installedFiles] empty, so the installed file id
    is worked out in this order, stopping at the first step that gives one:
    [installedFiles], the cache, a .meta beside the archive (or in MO2's
    downloads folder), an exact file_name match, a normalized name match
    (a guess), then the single file whose version equals the mod's (a guess).

    ``cache`` is a FileIdCache, ``mod_name`` is its key (the mod folder name)
    and ``downloads_dir`` is MO2's downloads folder.
    """
    info = mod_info(meta_text)
    installation_file = info["installation_file"]
    # The modid MO2 flags the mod with is [General] modid; [installedFiles] only
    # says which file of it was installed.
    installed_modid, fileid = installed_file(meta_text)
    modid = info["modid"] or installed_modid
    resolved_by = BY_META if fileid else ""
    guessed = False

    # A page archived or hidden on Nexus can never be cleared by a reset.
    if info["nexus_file_status"] == ARCHIVED_HIDDEN:
        return _result(PAGE_HIDDEN, modid=modid, fileid=fileid,
                       resolved_by=resolved_by, reason=PAGE_HIDDEN_REASON)

    if not modid:
        return _result(NO_INFO, reason=NO_MODID_REASON)

    if not fileid and cache is not None:
        entry = cache.lookup(mod_name, modid, installation_file)
        if entry is not None:
            if entry.get("rejected"):
                return _result(NO_INFO, modid=modid, reason=REJECTED_REASON)
            fileid = int(entry.get("fileid") or 0)
            if fileid:
                resolved_by = BY_CACHE
                guessed = bool(entry.get("guessed"))

    if not fileid:
        found = dotmeta_file_id(installation_file, downloads_dir)
        if found:
            fileid = found
            resolved_by = BY_DOTMETA

    def finish(status, **fields):
        fields.setdefault("resolved_by", resolved_by)
        fields.setdefault("guessed", guessed)
        return _result(status, modid=modid, fileid=fileid, **fields)

    if isinstance(payload, dict) and payload.get("error"):
        return finish(ERROR,
                      installed_name=installation_basename(installation_file),
                      reason=str(payload["error"]))

    payload = payload or {}
    files = {}
    for entry in payload.get("files") or []:
        this_id = file_id(entry)
        if this_id:
            files[this_id] = entry

    updates = {}
    update_names = {}
    for entry in payload.get("file_updates") or []:
        try:
            old = int(entry.get("old_file_id"))
            new = int(entry.get("new_file_id"))
        except (TypeError, ValueError):
            continue
        if old and new:
            updates[old] = new
        if old and entry.get("old_file_name"):
            update_names[old] = str(entry["old_file_name"])

    # 4/5/6: still nothing, so match the archive name against the mod page.
    archive = installation_basename(installation_file)
    if not fileid:
        target = exact_file_match(archive, files.values())
        if target is not None:
            fileid = file_id(target)
            resolved_by = BY_EXACT
        else:
            target = best_name_match(normalize_archive_name(archive, modid),
                                     files.values())
            if target is not None:
                fileid = file_id(target)
                resolved_by = BY_NAME
                guessed = True
            else:
                target = version_match(info["version"], files.values())
                if target is not None:
                    fileid = file_id(target)
                    resolved_by = BY_VERSION
                    guessed = True
        if not fileid:
            return finish(NO_INFO, installed_name=archive, reason=NO_MATCH_REASON)

    # Remember anything worked out here, so later runs do not have to.
    if cache is not None and mod_name and resolved_by in (
            BY_DOTMETA, BY_EXACT, BY_NAME, BY_VERSION):
        cache.store(mod_name, modid, fileid, resolved_by, installation_file,
                    guessed)

    # Installed file name, for the "New file" column and name matching. A file
    # that is gone from the page has no entry, so fall back to the update chain
    # and then to the archive MO2 recorded.
    installed = files.get(fileid)
    installed_name = file_name(installed) if installed else ""
    if not installed_name:
        installed_name = update_names.get(fileid) or archive

    # 3. follow the update chain
    final, _looped = follow_updates(fileid, updates)
    if final != fileid and final in files:
        target = files[final]
        return finish(
            UPDATE,
            installed_name=installed_name,
            target_file_id=final,
            target_name=file_name(target),
            target_size=file_size_bytes(target),
            reason="file_updates chain ends at file %d" % final,
        )

    # 4. installed file is still a current MAIN/OPTIONAL file
    if installed is not None and file_category(installed) in CURRENT_CATEGORIES:
        return finish(UP_TO_DATE, installed_name=installed_name)

    # 5. archived / removed / gone: match the name against current files
    candidates = [
        entry
        for entry in files.values()
        if file_category(entry) in CURRENT_CATEGORIES
    ]
    stem = normalize_name(installed_name)
    best = closest_match(stem, candidates) if stem else None
    if best:
        ratio, target = best
        return finish(
            PROBABLE,
            installed_name=installed_name,
            target_file_id=file_id(target),
            target_name=file_name(target),
            target_size=file_size_bytes(target),
            reason="name match %.2f" % ratio,
        )
    return finish(
        CHECK_MANUALLY,
        installed_name=installed_name,
        reason="installed file is not current and no similar current file",
    )


# ---------------------------------------------------------------------------
# Nexus API key
# ---------------------------------------------------------------------------
def _decode_blob(blob):
    """MO2 stores the key as UTF-16LE; fall back to UTF-8 if that looks wrong."""
    try:
        text = blob.decode("utf-16-le")
        if text and all(32 <= ord(ch) < 127 for ch in text):
            return text.strip("\x00").strip()
    except UnicodeDecodeError:
        pass
    return blob.decode("utf-8", "replace").strip("\x00").strip()


if sys.platform == "win32":
    import ctypes.wintypes

    class _Credential(ctypes.Structure):
        _fields_ = [
            ("Flags", ctypes.wintypes.DWORD),
            ("Type", ctypes.wintypes.DWORD),
            ("TargetName", ctypes.wintypes.LPWSTR),
            ("Comment", ctypes.wintypes.LPWSTR),
            ("LastWritten", ctypes.wintypes.FILETIME),
            ("CredentialBlobSize", ctypes.wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_byte)),
            ("Persist", ctypes.wintypes.DWORD),
            ("AttributeCount", ctypes.wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", ctypes.wintypes.LPWSTR),
            ("UserName", ctypes.wintypes.LPWSTR),
        ]

    def credential_api_key(targets=CREDENTIAL_TARGETS):
        """Read the Nexus API key MO2 stored in Windows Credential Manager."""
        advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        advapi.CredReadW.argtypes = [
            ctypes.wintypes.LPCWSTR,
            ctypes.wintypes.DWORD,
            ctypes.wintypes.DWORD,
            ctypes.POINTER(ctypes.POINTER(_Credential)),
        ]
        advapi.CredReadW.restype = ctypes.wintypes.BOOL
        advapi.CredFree.argtypes = [ctypes.c_void_p]

        for target in targets:
            handle = ctypes.POINTER(_Credential)()
            if not advapi.CredReadW(target, CRED_TYPE_GENERIC, 0,
                                    ctypes.byref(handle)):
                continue
            try:
                credential = handle.contents
                blob = ctypes.string_at(
                    credential.CredentialBlob, credential.CredentialBlobSize
                )
                key = _decode_blob(blob)
                if key:
                    return key
            finally:
                advapi.CredFree(handle)
        return None

else:

    def credential_api_key(targets=CREDENTIAL_TARGETS):
        """Credential Manager is Windows only; other platforms use env/setting."""
        return None


def get_api_key(plugin_setting=None, environ=None):
    """Return (key, source). Source is a short label, never the key itself."""
    environ = os.environ if environ is None else environ
    from_credential = credential_api_key()
    if from_credential:
        return from_credential, "Windows Credential Manager"
    if plugin_setting and plugin_setting.strip():
        return plugin_setting.strip(), "plugin setting apiKey"
    from_env = (environ.get("NEXUS_API_KEY") or "").strip()
    if from_env:
        return from_env, "NEXUS_API_KEY"
    return None, None


# ---------------------------------------------------------------------------
# Nexus API
# ---------------------------------------------------------------------------
class NexusClient:
    """Minimal read-only Nexus API v1 client with per-run caching."""

    def __init__(
        self,
        api_key,
        game_domain=DEFAULT_GAME_DOMAIN,
        logger=None,
        min_hourly=MIN_HOURLY_REMAINING,
    ):
        if not api_key:
            raise NexusError("no Nexus API key")
        self._key = api_key
        self._domain = game_domain
        self._log = logger or (lambda message: None)
        self._min_hourly = min_hourly
        self._cache = {}
        self._throttled = False
        self.hourly_remaining = None
        self.daily_remaining = None

    @property
    def game_domain(self):
        return self._domain

    def _throttle(self):
        """Back off once the hourly budget runs low."""
        if self.hourly_remaining is not None and self.hourly_remaining < self._min_hourly:
            if not self._throttled:
                self._log(
                    "hourly Nexus requests left: %d, backing off"
                    % self.hourly_remaining
                )
                self._throttled = True
            time.sleep(1.0)

    def _get(self, path):
        self._throttle()
        url = require_https(API_BASE + path)
        request = urllib.request.Request(
            url,
            headers={
                "apikey": self._key,
                "User-Agent": USER_AGENT,
                "Application-Name": "MO2 Smart Updates",
                "Application-Version": __version__,
                "Protocol-Version": "1.0",
            },
        )
        try:
            with urlopen(request, timeout=30) as response:
                payload = json.loads(response.read().decode("utf-8"))
                self._read_limits(response.headers)
        except urllib.error.HTTPError as exc:
            raise NexusError(_http_reason(exc.code), code=exc.code)
        except urllib.error.URLError as exc:
            raise NexusError("network error: %s" % exc.reason)
        except TimeoutError:
            raise NexusError("network error: timed out")
        except OSError as exc:
            raise NexusError("network error: %s" % exc)
        except ValueError:
            raise NexusError("malformed response from Nexus")
        return payload

    def _read_limits(self, headers):
        for header, attribute in (
            ("x-rl-hourly-remaining", "hourly_remaining"),
            ("x-rl-daily-remaining", "daily_remaining"),
        ):
            value = headers.get(header)
            if value is None:
                continue
            try:
                setattr(self, attribute, int(value))
            except ValueError:
                pass

    def files(self, modid):
        """GET .../mods/{modid}/files.json, cached for this run."""
        if modid in self._cache:
            return self._cache[modid]
        payload = self._get("/games/%s/mods/%d/files.json" % (self._domain, modid))
        self._cache[modid] = payload
        return payload

    def mod_page(self, modid):
        """GET .../mods/{modid}.json: the summary and description of the page."""
        return self._get("/games/%s/mods/%d.json" % (self._domain, modid))

    def check(self, meta_text, mod_name="", cache=None, downloads_dir=None):
        """Full check for one mod: fetch its files.json and classify it.

        A mod that can be classified from meta.ini alone (no modid, or a page
        archived/hidden on Nexus) is never sent to the API.
        """
        if not needs_api(meta_text):
            return check_mod(meta_text, None, self._domain, cache, mod_name,
                             downloads_dir)
        modid = mod_info(meta_text)["modid"]
        try:
            payload = self.files(modid)
        except NexusError as exc:
            payload = {"error": str(exc)}
        return check_mod(meta_text, payload, self._domain, cache, mod_name,
                         downloads_dir)

    def download_link(self, modid, fileid):
        """Premium download_link.json -> one CDN URL."""
        try:
            payload = self._get(
                "/games/%s/mods/%d/files/%d/download_link.json"
                % (self._domain, modid, fileid)
            )
        except NexusError as exc:
            if exc.code == 403:
                # Non-Premium accounts get 403 here: treat it as "no direct
                # link" so the UI can fall back to the Nexus file page.
                raise NexusError(
                    "%s for file %d" % (NO_LINK_REASON, fileid), code=403
                )
            raise
        for entry in payload if isinstance(payload, list) else []:
            if entry.get("URI"):
                return entry["URI"]
        raise NexusError("%s for file %d" % (NO_LINK_REASON, fileid))


def counts_summary(results):
    """One-line status summary, for the dialog and the MO2 log."""
    counts = {}
    for result in results:
        counts[result["status"]] = counts.get(result["status"], 0) + 1
    parts = ["%s %d" % (status, counts[status])
             for status in SORT_ORDER if counts.get(status)]
    return "%d mod(s): %s" % (len(results), ", ".join(parts) or "none")


def resolver_counts(results):
    """How many rows each resolution step accounted for."""
    counts = {}
    for result in results:
        key = result.get("resolved_by") or "unresolved"
        counts[key] = counts.get(key, 0) + 1
    return counts


def guessed_count(results):
    """How many rows were guessed from a name or a version."""
    return sum(1 for result in results if result.get("guessed"))


# ---------------------------------------------------------------------------
# Downloading an update (optional; never installs anything)
# ---------------------------------------------------------------------------
def _safe_download_name(entry, modid, fileid):
    """The file name Nexus itself would use, with no directory parts."""
    name = str(entry.get("file_name") or "").strip()
    name = re.split(r"[\\/]", name)[-1] if name else ""
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name).strip(" .")
    if not name:
        stem = re.sub(r"[^A-Za-z0-9._ -]+", "", str(entry.get("name") or "")).strip()
        name = "%s-%d-%d" % (stem or "download", modid, fileid)
    reserved = {"CON", "PRN", "AUX", "NUL"}
    reserved.update("COM%d" % number for number in range(1, 10))
    reserved.update("LPT%d" % number for number in range(1, 10))
    if name.split(".", 1)[0].upper() in reserved:
        name = "_" + name
    return name


def _meta_value(value):
    """One-line value for the .meta file, so Nexus text cannot add INI keys."""
    return str(value or "").replace("\r", " ").replace("\n", " ")


def write_download_meta(meta_path, game_domain, modid, fileid, entry, url):
    """Write the .meta MO2 reads to link a download to its mod.

    Same [General] keys MO2 2.5 writes itself (minus the Qt-serialised
    fileTime/userData blobs), so the download shows up with its real name.
    """
    lines = [
        "[General]",
        "gameName=%s" % _meta_value(game_domain),
        "modID=%d" % modid,
        "fileID=%d" % fileid,
        "name=%s" % _meta_value(entry.get("name")),
        "modName=%s" % _meta_value(entry.get("mod_name")),
        "version=%s" % _meta_value(entry.get("version")),
        "fileCategory=%s" % _meta_value(entry.get("category_id")),
        "repository=Nexus",
        'url="%s"' % _meta_value(url),
        "installed=false",
        "uninstalled=false",
        "paused=false",
        "removed=false",
    ]
    with open(meta_path, "w", encoding="utf-8", newline="\r\n") as handle:
        handle.write("\n".join(lines) + "\n")


def file_size_bytes(entry):
    """Best-effort size of a Nexus file entry."""
    for key, factor in (("size_in_bytes", 1), ("size_kb", 1024), ("size", 1024)):
        try:
            value = float(entry.get(key) or 0)
        except (TypeError, ValueError):
            continue
        if value > 0:
            return int(value * factor)
    return 0


def request_url(url):
    """Quote a URL for urllib; Nexus CDN URLs contain raw spaces."""
    return urllib.parse.quote(url, safe="/:?&=%#@[]!$'()*,;~+-._")


def mod_id_for_download(meta_text):
    """Nexus mod id for a download: [General] modid, else [installedFiles].

    A loose-archive install has an empty [installedFiles], so [General] modid is
    the normal source: the installed file id says which file, never which mod.
    """
    return mod_info(meta_text)["modid"] or installed_file(meta_text)[0]


def download_target(client, meta_text, target_file_id, downloads_dir, progress=None):
    """Download the target file into downloads_dir and write its .meta.

    Never installs or replaces anything: an existing file of the same name is
    left alone, and the transfer lands as a .part file first.
    """
    modid = mod_id_for_download(meta_text)
    if not modid or not target_file_id:
        raise NexusError("nothing to download")

    payload = client.files(modid)
    entry = None
    for candidate in payload.get("files") or []:
        if file_id(candidate) == target_file_id:
            entry = candidate
            break
    if entry is None:
        raise NexusError("file %d is no longer on the mod page" % target_file_id)

    url = require_https(client.download_link(modid, target_file_id))
    filename = _safe_download_name(entry, modid, target_file_id)
    os.makedirs(downloads_dir, exist_ok=True)
    path = os.path.join(downloads_dir, filename)
    if os.path.exists(path):
        raise NexusError("already in the downloads folder: %s" % filename)

    part = path + ".part"
    request = urllib.request.Request(
        request_url(url),
        headers={"User-Agent": USER_AGENT,
                 "Application-Name": "MO2 Smart Updates",
                 "Application-Version": __version__},
    )
    try:
        with urlopen(request, timeout=60) as response, \
                open(part, "wb") as handle:
            try:
                total = int(response.headers.get("content-length") or 0)
            except (TypeError, ValueError):
                total = 0
            written = 0
            while True:
                chunk = response.read(262144)
                if not chunk:
                    break
                handle.write(chunk)
                written += len(chunk)
                if progress:
                    progress(written, total)
    except urllib.error.HTTPError as exc:
        _remove_quietly(part)
        raise NexusError(_http_reason(exc.code), code=exc.code)
    except urllib.error.URLError as exc:
        _remove_quietly(part)
        raise NexusError("network error: %s" % exc.reason)
    except TimeoutError:
        _remove_quietly(part)
        raise NexusError("network error: timed out")
    except OSError as exc:
        _remove_quietly(part)
        raise NexusError("download error: %s" % exc)
    except BaseException:
        _remove_quietly(part)
        raise

    os.replace(part, path)
    write_download_meta(path + ".meta", client.game_domain, modid,
                        target_file_id, entry, url)
    return path


def _remove_quietly(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _http_reason(code):
    if code == 401:
        return "Nexus rejected the API key (401)"
    if code == 403:
        return "mod hidden, deleted, or no access (403)"
    if code == 404:
        return "mod not found (404)"
    if code == 429:
        return "rate limited by Nexus (429)"
    return "Nexus returned HTTP %d" % code
