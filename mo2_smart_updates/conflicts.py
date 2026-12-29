"""Smart Conflicts: which mod conflicts actually matter.

MO2 shows that two mods provide the same file. It does not show whether that
matters: a texture overwrite is harmless, but two mods replacing the same
gameplay data file means one mod's gameplay changes are silently lost.

Loose-file mods override files in a game data tree. The only load order is
MO2's mod priority: the higher priority mod wins the whole file.

Stdlib only and no ``mobase`` import, so the fixture tests and ``cli.py`` run
outside MO2.
"""

import difflib
import hashlib
import json
import os
import re
import time

from . import core

# ---------------------------------------------------------------------------
# File classes
# ---------------------------------------------------------------------------
DATA = "DATA"
SCRIPT = "SCRIPT"
ART = "ART"
AUDIO = "AUDIO"
CLASSES = (DATA, SCRIPT, ART, AUDIO)
# Every copy of the file is the same, so nothing is lost: harmless, and hidden
# from the table by default.
IDENTICAL = "IDENTICAL"

# ---------------------------------------------------------------------------
# Severity
# ---------------------------------------------------------------------------
# HIGH: gameplay data is lost. MEDIUM: a script is. LOW: art or audio, where
# the user simply keeps the overwrite they prefer.
HIGH = "HIGH"
MEDIUM = "MEDIUM"
LOW = "LOW"
SEVERITY_ORDER = (HIGH, MEDIUM, LOW, IDENTICAL)
SEVERITY_RANK = {severity: rank for rank, severity in enumerate(SEVERITY_ORDER)}
CLASS_SEVERITY = {DATA: HIGH, SCRIPT: MEDIUM, ART: LOW, AUDIO: LOW}
# Rows worth showing before the user asks for everything.
DEFAULT_SEVERITIES = (HIGH, MEDIUM)

# Loose-tree folders that carry gameplay data: the folder decides before the
# extension does, so a .mot under a data folder still counts as data.
DATA_FOLDERS = ("binaryfile", "plan_master", "battle", "test_battle")
# Finished art (models and textures) lives in artdata.
ART_FOLDERS = ("artdata",)

# Common loose-file extensions, classified by format instead of falling through
# to "unknown, so important".
EXTENSION_CLASSES = {
    # gameplay data tables
    ".bin": DATA,
    ".ebp": DATA,
    ".fst": DATA,
    # Lua Loader scripts
    ".lua": SCRIPT,
    # textures, models, animation, effects, menu graphics
    ".dds": ART,
    ".png": ART,
    ".phyre": ART,
    ".tga": ART,
    ".tm2": ART,   # PS2 texture
    ".ca": ART,    # character model/animation data
    ".as7": ART,   # menu and item graphics
    ".mrp": ART,   # packed menu resources
    ".efx": ART,   # effect definitions
    ".mot": ART,   # motion data
    # audio
    ".ogg": AUDIO,
    ".wav": AUDIO,
    ".bnk": AUDIO,
    ".sab": AUDIO,
    ".mab": AUDIO,
    ".scd": AUDIO,
}
# An unknown extension counts as important: better one look too many than a
# silently lost gameplay change.
UNKNOWN_CLASS = DATA

# MO2's own per-mod metadata is never deployed, so it cannot conflict. Docs
# and installer metadata are not gameplay files either, so they are skipped.
SKIP_FILES = ("meta.ini",)
SKIP_DIRS = ("fomod",)
SKIP_EXTENSIONS = (".txt", ".md", ".rst", ".pdf", ".log")

# ---------------------------------------------------------------------------
# Author compatibility hints
# ---------------------------------------------------------------------------
# A sentence needs one of these and the name of another installed mod.
HINT_KEYWORDS = (
    "incompatible",
    "not compatible",
    "conflict",
    "compatible with",
    "load after",
    "load before",
    "overwrite",
    "place above",
    "place below",
    "requires",
    "patch",
)
# Fuzzy name match for a mod mentioned in a sentence.
NAME_HINT_THRESHOLD = 0.85
# A patch or compatibility mod says so in its name or its Nexus summary.
PATCH_WORDS = ("patch", "compat")

COMPAT_CACHE_FILENAME = "compat_cache.json"
# Pages are re-read once a day; a changed updated_timestamp replaces the entry.
COMPAT_CACHE_TTL = 24 * 60 * 60


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------
def classify(relative_path):
    """Gameplay data, script, art or audio for one relative file path."""
    parts = [part for part in relative_path.replace("\\", "/").lower().split("/")
             if part]
    for folder in DATA_FOLDERS:
        if folder in parts:
            return DATA
    for folder in ART_FOLDERS:
        if folder in parts:
            return ART
    extension = os.path.splitext(parts[-1])[1] if parts else ""
    return EXTENSION_CLASSES.get(extension, UNKNOWN_CLASS)


# ---------------------------------------------------------------------------
# Reading a mod folder and a profile
# ---------------------------------------------------------------------------
def read_modlist(path):
    """[(name, enabled, priority)] from an MO2 modlist.txt.

    MO2 writes the highest priority mod on the first line (``profile.cpp``
    numbers the lines as it reads them and inverts the order afterwards), so
    the top line gets the highest number and priority 0 is the last line.
    """
    entries = []
    seen = set()
    for raw in core.read_text(path).splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        marker = line[0]
        if marker in ("+", "-", "*"):
            name = line[1:].strip()
            enabled = marker != "-"
        else:
            name, enabled = line, True
        if not name or name in seen:
            # MO2 reads a repeated name once, so a duplicate line must not
            # become a second priority slot (or a mod conflicting with itself).
            continue
        seen.add(name)
        entries.append((name, enabled))
    total = len(entries)
    return [(name, enabled, total - index - 1)
            for index, (name, enabled) in enumerate(entries)]


def scan_mod(mod_path):
    """{relative path (lower case, '/'): absolute path} for one mod folder."""
    files = {}
    root = os.path.abspath(mod_path)
    for folder, _dirs, names in os.walk(root):
        for name in names:
            absolute = os.path.join(folder, name)
            relative = os.path.relpath(absolute, root).replace("\\", "/").lower()
            parts = relative.split("/")
            if relative in SKIP_FILES:
                continue
            if any(part in SKIP_DIRS for part in parts[:-1]):
                continue
            if os.path.splitext(parts[-1])[1] in SKIP_EXTENSIONS:
                continue
            files[relative] = absolute
    return files


def meta_modid(mod_path):
    """Nexus mod id from the mod's meta.ini, or 0 when it has none."""
    return core.mod_info(core.read_text(os.path.join(mod_path, "meta.ini")))["modid"]


def mods_from_disk(mods_folder, modlist_path):
    """Enabled mods with their priority, ready for analyse()."""
    mods = []
    for name, enabled, priority in read_modlist(modlist_path):
        if not enabled:
            continue
        path = os.path.join(mods_folder, name)
        if not os.path.isdir(path):
            continue
        mods.append({
            "name": name,
            "priority": priority,
            "path": path,
            "modid": meta_modid(path),
        })
    return mods


# ---------------------------------------------------------------------------
# Hashing
# ---------------------------------------------------------------------------
def _sha1(path):
    digest = hashlib.sha1()
    try:
        with open(path, "rb") as handle:
            while True:
                chunk = handle.read(1048576)
                if not chunk:
                    break
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


def all_identical(paths):
    """True when every copy has the same size and the same SHA-1.

    Size first: files of different sizes cannot be the same, so a texture pack
    and a hand edit are never hashed. A copy that vanished mid-run counts as
    different, which fails safe (the conflict is still shown).
    """
    sizes = set()
    for path in paths:
        try:
            sizes.add(os.path.getsize(path))
        except OSError:
            return False
    if len(sizes) != 1:
        return False
    digests = set()
    for path in paths:
        digest = _sha1(path)
        if digest is None:
            return False
        digests.add(digest)
    return len(digests) == 1


# ---------------------------------------------------------------------------
# Author compatibility hints
# ---------------------------------------------------------------------------
_BBCODE_TAG = re.compile(r"\[[^\[\]]*\]")
_HTML_TAG = re.compile(r"</?[a-zA-Z][^>]*>")
_HTML_SPACE = re.compile(r"&nbsp;|&#160;", re.IGNORECASE)
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+")


def strip_bbcode(text):
    """A Nexus description as plain text.

    Covers [b], [url=...], [list], [*], [line], and the plain HTML tags some
    authors paste instead (<br />, <p>, <b>).
    """
    plain = _BBCODE_TAG.sub(" ", text or "")
    plain = _HTML_TAG.sub(" ", plain)
    plain = _HTML_SPACE.sub(" ", plain)
    return re.sub(r"[ \t]+", " ", plain).strip()


def sentences(text):
    """Plain sentences: newlines folded into spaces, split at . ! ?"""
    flat = re.sub(r"\s+", " ", text or "").strip()
    return [sentence.strip() for sentence in _SENTENCE_BREAK.split(flat)
            if sentence.strip()]


def match_names(text, names, threshold=NAME_HINT_THRESHOLD):
    """Which of ``names`` this text mentions (normalized, fuzzy at threshold).

    A whole-name hit on word boundaries is exact; otherwise the closest
    same-length word window has to reach the threshold, so "Enhanced Clothing
    Pack" still names "Enhanced Clothing" while a short name such as "HD" is
    not found inside another word.
    """
    normalized = core.normalize_name(text)
    if not normalized:
        return []
    padded = " %s " % normalized
    words = normalized.split()
    found = []
    for name in names:
        target = core.normalize_name(name)
        if not target:
            continue
        if (" %s " % target) in padded:
            found.append(name)
            continue
        target_words = target.split()
        sizes = sorted({max(1, len(target_words) - 1), len(target_words),
                        len(target_words) + 1})
        best = 0.0
        for size in sizes:
            for start in range(max(1, len(words) - size + 1)):
                window = " ".join(words[start:start + size])
                best = max(best, difflib.SequenceMatcher(None, target, window).ratio())
                if best >= threshold:
                    break
            if best >= threshold:
                break
        if best >= threshold:
            found.append(name)
    return found


def compat_hints(text, mod_name, other_names, threshold=NAME_HINT_THRESHOLD):
    """Author sentences that say how this mod relates to another installed one."""
    hints = []
    for sentence in sentences(strip_bbcode(text)):
        lower = sentence.lower()
        if not any(keyword in lower for keyword in HINT_KEYWORDS):
            continue
        for mentioned in match_names(sentence, other_names, threshold):
            hints.append({"from": mod_name, "mentions": mentioned,
                          "text": sentence})
    return hints


def hints_from_pages(mods, pages):
    """Every mod's compatibility sentences that name another installed mod."""
    names = [mod["name"] for mod in mods]
    hints = []
    for mod in sorted(mods, key=lambda item: item["name"].lower()):
        page = pages.get(mod.get("modid") or 0)
        if not page:
            continue
        text = "%s\n%s" % (page.get("summary") or "", page.get("description") or "")
        if not text.strip():
            continue
        others = [name for name in names if name != mod["name"]]
        hints.extend(compat_hints(text, mod["name"], others))
    return hints


# ---------------------------------------------------------------------------
# Nexus pages (summary and description), cached by updated_timestamp
# ---------------------------------------------------------------------------
class CompatCache:
    """Remembered Nexus mod pages, keyed by mod id.

    An entry is reused for COMPAT_CACHE_TTL and then fetched again; the new page
    replaces the entry together with its updated_timestamp, so every entry
    records the version of the page it came from and an edited description never
    stays stale longer than one TTL.
    """

    def __init__(self, path=None, entries=None, ttl=COMPAT_CACHE_TTL):
        self._path = path
        self._entries = dict(entries or {})
        self._ttl = ttl
        self._dirty = False

    @classmethod
    def load(cls, path, ttl=COMPAT_CACHE_TTL):
        data = {}
        if path:
            try:
                loaded = json.loads(core.read_text(path) or "{}")
            except ValueError:
                loaded = {}
            if isinstance(loaded, dict):
                data = {key: value for key, value in loaded.items()
                        if isinstance(value, dict)}
        return cls(path, data, ttl)

    def entry(self, modid):
        """The stored page for a mod id, or None."""
        entry = self._entries.get(str(modid))
        return entry if isinstance(entry, dict) else None

    def lookup(self, modid, now=None):
        """The stored page, or None when it is missing or older than the TTL."""
        entry = self.entry(modid)
        if entry is None:
            return None
        now = time.time() if now is None else now
        try:
            fetched_at = float(entry.get("fetched_at") or 0)
        except (TypeError, ValueError):
            return None
        if now - fetched_at > self._ttl:
            return None
        return entry

    def store(self, modid, page, now=None):
        stored = dict(page)
        stored["fetched_at"] = time.time() if now is None else now
        self._entries[str(modid)] = stored
        self._dirty = True

    def save(self):
        """Write the cache; never raises, a cache is not worth a crash."""
        if not self._dirty or not self._path:
            return
        try:
            folder = os.path.dirname(self._path)
            if folder:
                os.makedirs(folder, exist_ok=True)
            with open(self._path, "w", encoding="utf-8") as handle:
                json.dump(self._entries, handle, indent=1, sort_keys=True)
            self._dirty = False
        except OSError:
            pass


def _as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def fetch_pages(client, modids, cache, now=None):
    """{modid: page} with summary and description, from the cache or Nexus.

    One request per mod at most, and only when the cached page is missing or
    older than COMPAT_CACHE_TTL. A refetch stores the page's updated_timestamp,
    so a changed page replaces the old entry. An API error becomes an entry with
    ``error`` and empty text, so one hidden or deleted page cannot stop the scan.
    """
    now = time.time() if now is None else now
    pages = {}
    for modid in modids:
        if not modid:
            continue
        cached = cache.lookup(modid, now)
        if cached is not None:
            pages[modid] = cached
            continue
        try:
            payload = client.mod_page(modid)
        except core.NexusError as exc:
            pages[modid] = {"error": str(exc), "summary": "", "description": ""}
            continue
        cache.store(modid, {
            "updated_timestamp": _as_int(payload.get("updated_timestamp")),
            "summary": str(payload.get("summary") or ""),
            "description": str(payload.get("description") or ""),
        }, now)
        pages[modid] = cache.entry(modid)
    cache.save()
    return pages


# ---------------------------------------------------------------------------
# Order suggestions: the one rule, kept simple on purpose
# ---------------------------------------------------------------------------
def suggest_orders(mods, threshold=NAME_HINT_THRESHOLD):
    """Patch mods that sit below the mod they patch.

    A mod whose name or Nexus summary says "patch" or "compat" and names
    another installed mod is a patch for that mod. A patch has to win its
    parent's files, so it belongs just above the parent: only a patch that
    currently sits below one is suggested. Nothing else is ever reordered.
    """
    by_name = {mod["name"]: mod for mod in mods}
    names = sorted(by_name)
    suggestions = []
    for mod in sorted(mods, key=lambda item: item["name"].lower()):
        text = " ".join([mod["name"], mod.get("summary") or ""]).strip()
        if not any(word in text.lower() for word in PATCH_WORDS):
            continue
        others = [name for name in names if name != mod["name"]]
        mentioned = match_names(text, others, threshold)
        if not mentioned:
            continue
        # With several candidates, the highest priority one is the mod this
        # patch was written for.
        parent = max(mentioned, key=lambda name: (by_name[name]["priority"], name))
        parent_priority = by_name[parent]["priority"]
        if mod["priority"] >= parent_priority:
            continue
        suggestions.append({
            "patch": mod["name"],
            "parent": parent,
            "patch_priority": mod["priority"],
            "parent_priority": parent_priority,
        })
    return suggestions


# ---------------------------------------------------------------------------
# The analysis
# ---------------------------------------------------------------------------
def _providers(mods):
    """{relative path: [(mod, absolute path)]} for every path 2+ mods provide.

    Each list is ordered by priority, highest first, so index 0 is the winner.
    """
    by_path = {}
    for mod in mods:
        files = mod.get("files")
        if files is None:
            files = mod["files"] = scan_mod(mod.get("path") or "")
        for relative, absolute in files.items():
            by_path.setdefault(relative, []).append((mod, absolute))
    return {
        relative: sorted(entries, key=lambda entry: (-entry[0]["priority"],
                                                    entry[0]["name"].lower()))
        for relative, entries in by_path.items() if len(entries) > 1
    }


def _pair_for(pairs, winner, loser):
    key = (winner["name"], loser["name"])
    pair = pairs.get(key)
    if pair is None:
        pair = pairs[key] = {
            "winner": winner["name"],
            "loser": loser["name"],
            "winner_priority": winner["priority"],
            "loser_priority": loser["priority"],
            "severity": IDENTICAL,
            "counts": {name: 0 for name in CLASSES},
            "paths": [],
            "identical_paths": [],
            "hints": [],
        }
    return pair


def _attach_hints(pairs, hints):
    index = {}
    for hint in hints:
        key = frozenset((hint["from"], hint["mentions"]))
        index.setdefault(key, []).append(hint)
    for pair in pairs:
        found = index.get(frozenset((pair["winner"], pair["loser"])), [])
        pair["hints"] = sorted(found, key=lambda hint: (hint["from"], hint["text"]))


def _severity_of(pair):
    best = None
    for name in CLASSES:
        if pair["counts"][name]:
            severity = CLASS_SEVERITY[name]
            if best is None or SEVERITY_RANK[severity] < SEVERITY_RANK[best]:
                best = severity
    return best or IDENTICAL


def analyse(mods, hints=None):
    """Every mod pair that shares a path, plus the counts per class and severity.

    ``mods`` is a list of {"name", "priority", "path"} (enabled mods only, and
    ``files`` may be given instead of a path). ``hints`` are
    compat_hints()/hints_from_pages() records.
    """
    pairs = {}
    path_classes = {name: 0 for name in CLASSES}
    identical_paths = 0

    for relative, entries in sorted(_providers(mods).items()):
        copies = [absolute for _mod, absolute in entries]
        winner = entries[0][0]
        if all_identical(copies):
            identical_paths += 1
            for mod, _absolute in entries[1:]:
                _pair_for(pairs, winner, mod)["identical_paths"].append(relative)
            continue
        name = classify(relative)
        path_classes[name] += 1
        for mod, _absolute in entries[1:]:
            pair = _pair_for(pairs, winner, mod)
            pair["counts"][name] += 1
            pair["paths"].append(relative)

    rows = sorted(pairs.values(), key=lambda pair: (
        SEVERITY_RANK[_severity_of(pair)],
        pair["winner"].lower(),
        pair["loser"].lower(),
    ))
    for pair in rows:
        pair["severity"] = _severity_of(pair)
        pair["paths"].sort()
        pair["identical_paths"].sort()
    _attach_hints(rows, hints or [])

    severity_counts = {severity: 0 for severity in SEVERITY_ORDER}
    for pair in rows:
        severity_counts[pair["severity"]] += 1

    return {
        "mods": len(mods),
        "pairs": rows,
        "path_classes": path_classes,
        "identical_paths": identical_paths,
        "contested_paths": sum(path_classes.values()),
        "severity_counts": severity_counts,
        "suggestions": suggest_orders(mods),
        "hint_mods": len({hint["from"] for pair in rows for hint in pair["hints"]}),
        "hints": sum(len(pair["hints"]) for pair in rows),
    }


def run(mods, pages=None):
    """analyse() plus the author hints from fetched Nexus pages."""
    pages = pages or {}
    for mod in mods:
        page = pages.get(mod.get("modid") or 0) or {}
        if page.get("summary"):
            mod["summary"] = page["summary"]
    hints = hints_from_pages(mods, pages) if pages else []
    result = analyse(mods, hints)
    # A hint only reaches the table when both mods share a file; these two count
    # what the author wrote, not what could be shown.
    result["hints_found"] = len(hints)
    result["hint_mods_found"] = len({hint["from"] for hint in hints})
    return result
