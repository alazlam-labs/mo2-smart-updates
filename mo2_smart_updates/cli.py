"""Read-only dry run over an MO2 mods folder.

Reads each mod's meta.ini, asks Nexus for its file list and prints status
counts. ``--conflicts`` instead reports which mod conflicts matter (counts per
severity and per file class, never a mod or file name). It never reorders
anything: the priority fix belongs to the plugin, through MO2's API.

Nothing is written to the MO2 folder: the only files it writes are its own
caches under .cache in the current directory (override with
MO2_SMART_UPDATES_CACHE). Used for testing only.

    python -m mo2_smart_updates.cli --mo2-dir <path-to-MO2>
    python -m mo2_smart_updates.cli --mods "<MO2>/mods" --conflicts
    python -m mo2_smart_updates.cli --mods "<MO2>/mods" --show-mods
"""

import argparse
import os
import sys

from . import conflicts, core

# The CLI's own caches; the plugin keeps its under MO2's pluginDataPath.
_CACHE_DIR = (os.environ.get("MO2_SMART_UPDATES_CACHE")
              or os.path.join(os.getcwd(), ".cache"))
CACHE_PATH = os.path.join(_CACHE_DIR, core.CACHE_FILENAME)
COMPAT_CACHE_PATH = os.path.join(_CACHE_DIR, conflicts.COMPAT_CACHE_FILENAME)


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mo2-dir", default=None,
                        help="MO2 install folder; sets the default mods and "
                             "downloads folders")
    parser.add_argument("--mods", default=None,
                        help="MO2 mods folder (default: <mo2-dir>/mods, "
                             "else ./mods)")
    parser.add_argument("--downloads", default=None,
                        help="MO2 downloads folder (default: next to the mods folder)")
    parser.add_argument("--game-domain", default=core.DEFAULT_GAME_DOMAIN,
                        help="Nexus game domain (default: finalfantasy12)")
    parser.add_argument("--api-key", default=None,
                        help="Nexus API key (prefer NEXUS_API_KEY; this value "
                             "is visible in shell history and the process list)")
    parser.add_argument("--limit", type=int, default=0, help="stop after N mods")
    parser.add_argument("--show-mods", action="store_true",
                        help="also list each mod and its status")
    parser.add_argument("--check-downloads", action="store_true",
                        help="also call download_link.json for every UPDATE/"
                             "PROBABLE target; the file itself is not downloaded")
    parser.add_argument("--conflicts", action="store_true",
                        help="report which mod conflicts matter (counts only); "
                             "reads the profile's modlist.txt for priorities")
    parser.add_argument("--modlist", default=None,
                        help="modlist.txt for --conflicts (default: the Default "
                             "profile next to the mods folder)")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    return parser.parse_args(argv)


def resolve_paths(args):
    """Fill in the mods and downloads folders from --mo2-dir or the cwd."""
    if args.mo2_dir:
        mo2 = os.path.abspath(args.mo2_dir)
        if args.mods is None:
            args.mods = os.path.join(mo2, "mods")
        if args.downloads is None:
            args.downloads = os.path.join(mo2, "downloads")
    if args.mods is None:
        args.mods = os.path.join(os.getcwd(), "mods")
    return args


def collect_mods(mods_folder, limit=0):
    """Yield (folder name, meta.ini text) for every mod that has a meta.ini."""
    if not os.path.isdir(mods_folder):
        raise SystemExit("mods folder not found: %s" % mods_folder)
    found = 0
    for name in sorted(os.listdir(mods_folder)):
        folder = os.path.join(mods_folder, name)
        meta = os.path.join(folder, "meta.ini")
        if not os.path.isdir(folder) or not os.path.isfile(meta):
            continue
        with open(meta, "r", encoding="utf-8", errors="replace") as handle:
            yield name, handle.read()
        found += 1
        if limit and found >= limit:
            return


def check_downloads(client, metas, rows, stream=sys.stdout):
    """Ask Nexus for a download link on every actionable row; download nothing.

    Uses the same mod-id resolution as core.download_target, so this exercises
    the download path itself: only the file transfer is skipped.
    """
    actionable = [row for row in rows if row["status"] in core.DOWNLOADABLE]
    ok = failed = 0
    for row in actionable:
        modid = core.mod_id_for_download(metas.get(row["mod_name"], ""))
        fileid = row["target_file_id"]
        try:
            if not modid:
                raise core.NexusError("no modid in meta.ini")
            page = client.files(modid)
            entry = next((item for item in page.get("files") or []
                          if core.file_id(item) == fileid), None)
            if entry is None:
                raise core.NexusError("file %d is not on the mod page" % fileid)
            client.download_link(modid, fileid)
        except core.NexusError as exc:
            failed += 1
            print("  FAIL mod %d file %d: %s" % (modid, fileid, exc), file=stream)
            continue
        ok += 1
        print("  OK   mod %d file %d (%s)"
              % (modid, fileid, core.file_category(entry)), file=stream)
    print("download links: %d/%d OK, %d FAIL" % (ok, len(actionable), failed),
          file=stream)
    return ok, failed


def default_modlist(mods_folder):
    """The Default profile's modlist.txt next to a mods folder."""
    root = os.path.dirname(os.path.abspath(mods_folder))
    return os.path.join(root, "profiles", "Default", "modlist.txt")


def run_conflicts(args, stream=None):
    """Read-only conflict report: counts per severity and class, no names.

    Fetches Nexus summaries for the author hints (one call per mod, cached), so
    the report also says how many mods have hints, but never prints one.
    """
    if stream is None:
        stream = sys.stderr if args.json else sys.stdout
    modlist = args.modlist or default_modlist(args.mods)
    if not os.path.isdir(args.mods):
        print("mods folder not found: %s" % args.mods, file=stream)
        return 2
    if not os.path.isfile(modlist):
        print("modlist.txt not found: %s" % modlist, file=stream)
        return 2

    mods = conflicts.mods_from_disk(args.mods, modlist)
    pages = {}
    key, _source = core.get_api_key(plugin_setting=args.api_key)
    if key:
        client = core.NexusClient(key, args.game_domain)
        cache = conflicts.CompatCache.load(COMPAT_CACHE_PATH)
        pages = conflicts.fetch_pages(
            client, [mod["modid"] for mod in mods if mod["modid"]], cache)
    result = conflicts.run(mods, pages)

    severities = result["severity_counts"]
    classes = result["path_classes"]
    if args.json:
        import json
        print(json.dumps({
            "mods_folder": args.mods,
            "modlist": modlist,
            "mods": result["mods"],
            "contested_paths": result["contested_paths"],
            "identical_paths": result["identical_paths"],
            "severity": severities,
            "paths_by_class": classes,
            "conflict_rows": len(result["pairs"]),
            "order_suggestions": len(result["suggestions"]),
            "hint_mods": result["hint_mods"],
            "hints": result["hints"],
            "author_hints_fetched": bool(pages),
        }, indent=2, sort_keys=True))
        return 0

    print("")
    print("mods folder       : %s" % args.mods)
    print("modlist           : %s" % modlist)
    print("mods scanned      : %d" % result["mods"])
    print("contested paths   : %d (%d identical)"
          % (result["contested_paths"], result["identical_paths"]))
    print("conflict rows     : %d" % len(result["pairs"]))
    print("severity (rows)   : %s" % ", ".join(
        "%s %d" % (severity, severities.get(severity, 0))
        for severity in conflicts.SEVERITY_ORDER))
    print("paths by class    : %s" % ", ".join(
        "%s %d" % (name, classes.get(name, 0)) for name in conflicts.CLASSES))
    print("order suggestions : %d" % len(result["suggestions"]))
    if pages:
        print("author hints      : %d on a conflict row (%d sentence(s) found in "
              "%d mod(s))" % (result["hints"], result["hints_found"],
                              result["hint_mods_found"]))
    else:
        print("author hints      : skipped (no Nexus API key)")
    return 0


def main(argv=None):
    args = resolve_paths(parse_args(sys.argv[1:] if argv is None else argv))

    if args.conflicts:
        return run_conflicts(args)

    key, source = core.get_api_key(plugin_setting=args.api_key)
    if not key:
        error_stream = sys.stderr if args.json else sys.stdout
        print("No Nexus API key found in Credential Manager, the apiKey "
              "setting, or NEXUS_API_KEY.", file=error_stream)
        print("Set NEXUS_API_KEY and re-run.", file=error_stream)
        return 2

    downloads = args.downloads
    if downloads is None:
        downloads = os.path.join(os.path.dirname(os.path.abspath(args.mods)),
                                 "downloads")

    cache = core.FileIdCache.load(CACHE_PATH)
    log_stream = sys.stderr if args.json else sys.stdout
    client = core.NexusClient(
        key, args.game_domain, logger=lambda m: print("  " + m, file=log_stream)
    )
    counts = {status: 0 for status in core.STATUSES}
    rows = []
    metas = {}
    total = 0
    try:
        for name, meta in collect_mods(args.mods, args.limit):
            total += 1
            metas[name] = meta
            result = client.check(meta, name, cache, downloads)
            result["mod_name"] = name
            counts[result["status"]] = counts.get(result["status"], 0) + 1
            rows.append(result)
            if not args.json:
                print("  [%d] %s" % (total, result["status"]))
    finally:
        cache.save()

    download_ok = download_failures = 0
    if args.check_downloads:
        report_stream = sys.stderr if args.json else sys.stdout
        print("", file=report_stream)
        print("download link check (no file is downloaded):",
              file=report_stream)
        download_ok, download_failures = check_downloads(
            client, metas, rows, stream=report_stream)

    resolvers = core.resolver_counts(rows)
    guessed = core.guessed_count(rows)

    if args.json:
        import json
        print(json.dumps({
            "mods_folder": args.mods,
            "key_source": source,
            "total": total,
            "counts": counts,
            "resolved_by": resolvers,
            "guessed": guessed,
            "hourly_remaining": client.hourly_remaining,
            "download_check": ({"ok": download_ok, "fail": download_failures}
                               if args.check_downloads else None),
            "rows": rows,
        }, indent=2))
        return 3 if download_failures else 0

    print("")
    print("mods folder : %s" % args.mods)
    print("downloads   : %s" % downloads)
    print("cache       : %s" % CACHE_PATH)
    print("key source  : %s" % source)
    print("mods checked: %d" % total)
    for status in core.SORT_ORDER:
        print("  %-15s %d" % (status, counts.get(status, 0)))
    print("")
    print("resolved by :")
    for resolver in core.RESOLVERS:
        if resolvers.get(resolver):
            print("  %-15s %d" % (resolver, resolvers[resolver]))
    print("  %-15s %d" % ("unresolved", resolvers.get("unresolved", 0)))
    print("guessed rows: %d" % guessed)
    if client.hourly_remaining is not None:
        print("hourly requests left: %d" % client.hourly_remaining)

    if args.show_mods:
        print("")
        rows.sort(key=lambda r: (core.SORT_ORDER.index(r["status"]), r["mod_name"].lower()))
        for row in rows:
            print("  %-15s %-14s %-40s -> %s%s" % (
                row["status"], row["resolved_by"] or "-", row["mod_name"],
                row["target_name"] or "-",
                " (guessed)" if row.get("guessed") else ""))
    return 3 if download_failures else 0


if __name__ == "__main__":
    sys.exit(main())
