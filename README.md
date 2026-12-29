# MO2 Smart Updates

A Mod Organizer 2 plugin package with two tools:

- **Smart Updates** checks Nexus Mods per installed file instead of comparing only mod versions, so a new upload for another variant is not reported as your update.
- **Smart Conflicts** ranks file-level mod conflicts by what is lost, shows compatibility hints written by mod authors, and moves patch mods above the mod they patch.

Both tools run their checks in a background thread and change nothing until you press a button that writes. The only writes are the plugin caches under MO2's plugin data folder, update archives you ask to download into MO2's Downloads folder, and MO2 update flags or mod priorities changed through MO2's own API.

## Requirements

- Mod Organizer 2 2.5 or newer (PyQt6 based).
- A Nexus Mods API key.
- Python 3.10 or newer for the standalone CLI and the tests.

## Install into MO2

Manual install:

1. Copy the `mo2_smart_updates` folder from this repository into `<MO2>/plugins/`.
2. Confirm that `<MO2>/plugins/mo2_smart_updates/__init__.py` exists.
3. Restart MO2.
4. Open `Tools -> Smart Updates` or `Tools -> Smart Conflicts`.

Installer script:

```text
python scripts/install_to_mo2.py --mo2-dir "<MO2>"
```

The script copies the plugin files into `<MO2>/plugins/mo2_smart_updates` and touches nothing else in the MO2 folder. Restart MO2 afterwards.

For the standalone CLI, either run it from a checkout with `python -m mo2_smart_updates.cli` or install the package:

```text
python -m pip install --progress-bar off -e .
mo2-smart-updates --help
```

## Smart Updates

Open `Tools -> Smart Updates` and press **Check updates**. The table has one row per mod with these columns: Mod, Installed file, Status, Resolved, New file, Nexus, Download. Hover a row to see the reason behind its status.

| Status | Meaning |
| --- | --- |
| `UPDATE` | The installed file is followed by a Nexus file update chain that ends at an existing target file. Install the target shown in the New file column. |
| `PROBABLE` | The installed file is no longer current, and a current MAIN or OPTIONAL file has a close name match. Check it before installing. |
| `UP_TO_DATE` | The installed file is still a current MAIN or OPTIONAL file. New uploads of other variants do not count as your update. |
| `CHECK_MANUALLY` | The installed file is not current and no similar current file was found. |
| `NO_INFO` | No mod id, or no installed file id could be worked out, or a guessed match was rejected. |
| `PAGE_HIDDEN` | The mod page is archived or hidden on Nexus, so MO2 will keep flagging it. |
| `ERROR` | Nexus could not be asked. The tooltip has the reason. |

### How the installed file is identified

The tool stops at the first step that gives a file id and records the step in the Resolved column:

1. `meta`: the mod's `[installedFiles]` record in `meta.ini`.
2. `cache`: a previous resolution stored under MO2's plugin data folder.
3. `dotmeta`: the `.meta` file beside the downloaded archive, or beside it in MO2's downloads folder.
4. `exact`: the archive name matches a `file_name` on the mod page exactly.
5. `name`: a normalized name match against the files on the mod page. Marked as guessed.
6. `version`: a single file whose version matches the mod version. Marked as guessed.

Name and version matches are clearly marked with `(guessed)`. Right-click a guessed row and choose **Not this file** to reject the guess. The rejection is cached until the mod's `installationFile` changes.

### Actions

- **Open on Nexus** opens the mod page focused on the target file.
- **Download** fetches the target file into MO2's downloads folder and writes the `.meta` file MO2 uses to link the download to the mod. It never installs or replaces a mod. Direct download uses Nexus's Premium download link endpoint, so it requires Nexus Premium. Without Premium (or when Nexus otherwise offers no direct link), the tool treats the response as no direct link and opens the Nexus file page so its Mod Manager download can be used.
- **Clear false flags** calls MO2's API for every `UP_TO_DATE` mod. It uses `ignoreUpdate` when MO2 exposes it and otherwise calls `setNewestVersion`. MO2's own update checker may flag the mod again on its next run.
- **autoCheck** is an optional plugin setting that runs the check on MO2 startup and writes a one-line summary to MO2's log.

## Smart Conflicts

Open `Tools -> Smart Conflicts` and press **Check conflicts**. MO2 already shows that two mods provide the same file. This table shows which overwrites matter:

- `HIGH`: non-identical gameplay DATA files conflict and one mod's gameplay changes are lost.
- `MEDIUM`: a Lua script conflicts.
- `LOW`: an art or audio file conflicts. You keep the overwrite you prefer.
- `IDENTICAL`: every copy is the same, so nothing is lost. These rows are hidden along with `LOW` rows until **Show identical / LOW** is enabled.

Each row shows the winner (higher MO2 priority), the loser, and counts by class: DATA, SCRIPT, ART, AUDIO. Click a row to expand it and see the losing paths and any compatibility hints written by the authors on Nexus.

Path classification uses loose-file folder hints and extension rules:

- `binaryfile`, `plan_master`, `battle`, and `test_battle` folders count as DATA.
- `artdata` counts as ART.
- Extension rules then cover `.bin`, `.ebp`, `.fst` as DATA, `.lua` as SCRIPT, the common texture/model/menu formats as ART, and the common audio formats as AUDIO.
- Unknown extensions count as DATA so a gameplay change is not hidden.
- Documentation and installer metadata (`.txt`, `.md`, `.rst`, `.pdf`, `.log`, `meta.ini`, and files under `fomod/`) are skipped.

### Order suggestions

A mod whose name or Nexus summary contains `patch` or `compat` and names another installed mod is treated as a patch for that mod. When the patch sits below its parent, the tool shows an order suggestion. **Fix order** moves that patch just above its parent through MO2's `setPriority` call and re-runs the check. **Fix all order suggestions** applies every suggestion after a confirmation. Patch detection is a heuristic: a mod that merely mentions a compatibility patch for another mod can be suggested too, so review the suggestions before using **Fix all**. No other mod order is changed.

### Author hints

For mods with a Nexus mod id, Smart Conflicts reads the mod summary and description, strips BBCode and HTML, and extracts sentences that contain a compatibility keyword and the name of another installed mod. Pages are cached for 24 hours under MO2's plugin data folder and refreshed when the cache entry expires. Hints are display only; they never reorder anything.

## Standalone CLI

The CLI works outside MO2 and is read-only on the MO2 folder. It writes only its own caches under `.cache` in the current directory, or under the folder named by `MO2_SMART_UPDATES_CACHE`.

```text
python -m mo2_smart_updates.cli --mo2-dir "<MO2>"
python -m mo2_smart_updates.cli --mods "<MO2>/mods" --show-mods
python -m mo2_smart_updates.cli --mods "<MO2>/mods" --game-domain finalfantasy12
python -m mo2_smart_updates.cli --mods "<MO2>/mods" --check-downloads
python -m mo2_smart_updates.cli --mods "<MO2>/mods" --conflicts
python -m mo2_smart_updates.cli --mods "<MO2>/mods" --conflicts --json
```

- `--mo2-dir` fills in the default `mods` and `downloads` folders.
- `--game-domain` sets the Nexus game domain. The default is `finalfantasy12`.
- `--show-mods` lists each mod and its status.
- `--check-downloads` asks Nexus for a download link for every `UPDATE` or `PROBABLE` target without downloading a file.
- `--conflicts` reports counts per severity and class without mod or file names. It reads `<mods parent>/profiles/Default/modlist.txt` by default; use `--modlist` for another profile.
- `--json` prints machine-readable output for either mode.
- `--api-key` sets a key for this run. It is visible in shell history and process lists; prefer `NEXUS_API_KEY` or MO2's stored key.

## API key and privacy

The Nexus API key is read at runtime in this order:

1. Windows Credential Manager entries `ModOrganizer2_APIKEY` and `ModOrganizer2_APIKey`, which is where MO2 stores a Nexus login.
2. The optional Smart Updates plugin setting `apiKey`.
3. The `NEXUS_API_KEY` environment variable.

The key is sent only to `https://api.nexusmods.com` in the `apikey` request header. Redirects to a different host drop the `apikey` header. Download links returned by Nexus are validated as `https://` URLs before anything is fetched, and redirects to non-https URLs are refused. Plain HTTP and `file://` URLs are refused. The key is never logged and never written to a cache file. Caches hold file ids, resolution metadata, and cached Nexus page text for hints, no credentials.

The optional `apiKey` plugin setting is stored by MO2 with the rest of the plugin settings. Prefer MO2's stored Nexus login or `NEXUS_API_KEY` when you can.

The tools make network requests only when you run a check, open a download link, or download an update. They read `meta.ini` files and mod folders locally. There is no telemetry.

## Tests

```text
python -m pip install --progress-bar off -e ".[test]"
python -m unittest discover -s tests -t . -v
```

The UI tests use `QT_QPA_PLATFORM=offscreen` and real PyQt6 with MO2's `mobase` stubbed in `tests/stubs`. They skip cleanly when PyQt6 is not installed. The CI workflow runs the suite on Ubuntu and Windows with Python 3.10, 3.11, and 3.12. The `test` extra installs PyQt6; the `dev` extra adds pytest, so `pytest -v` works after installing `".[dev]"`.

## License

MIT. See `LICENSE`.
