# PZ SteamUploader Helper

Batch regex and Steam Workshop uploading for Project Zomboid mods utilizing SteamUploader as a base.

---

## Setup

1. Download `PZ-SteamUploader-Helper.exe` from the [Releases](../../releases) page, or run from source with Python 3.10+ (`python py/app.py`, no extra packages needed).
2. Grab a copy of [SteamUploader (C++)](https://github.com/SimKDT/Steam-Uploader) and place its folder (with `steam_appid.txt` containing `108600`) alongside the helper.
3. Have Steam running, then launch the helper.

```text
PZ SteamUploader Helper.exe
SteamUploader/
```
or, running from source:
```text
py/
SteamUploader/
```

Open **Settings** (the gear icon) and set the `workshop folder` and `steamUploader.exe` paths.

---

## Key Features

| Feature                             | Description                                                                                                                                                                   |
|-------------------------------------|-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| **Batch Regex**                     | Find/replace across file contents, and batch file renaming. Target mods with **+ Mods** (picker with filter, or copy the Upload tab's selection) or any folder. Recursive, with exclude patterns. |
| **Pick what gets changed**          | After a preview, click a row's ✓ to skip that file, or its Mod cell to skip the whole mod. Apply only touches ticked files, and keeps each file's encoding and line endings. |
| **Batch upload (full)**             | Uploads content, preview image, description, tags, and visibility for selected mods, with an optional patch note.                                                         |
| **Batch upload (desc + tags only)** | Pushes metadata updates without re-uploading content.                                                                                                                         |
| **Auto Info Pull/Write**            | Title, description, tags, and visibility are read from each mod's `workshop.txt`. New uploads write back the new Workshop ID.                                                 |
| **B42-aware mod IDs**               | Mod IDs come from B42 `mod.info` files (`common/` and `42*/`), like the game. B41 IDs that differ are listed after them as `Mod ID (B41): …`. Map folders are included too.      |
| **Preview preference**              | "Prefer preview as .gif" swaps any preview for a same-named file with that extension (e.g. `ARTWORK.png` → `ARTWORK.gif`). Sources: `mod.info` `preview=`, `preview.*`, then `poster=`. |
| **Changelog patch notes**          | With the Patch note box empty, Contents uploads send each mod's latest `ChangeLog.txt` / `.md` / `.bbcode` entry (same format as the Mod Update and Alert System). Items with several mods get one labelled entry per mod. |
| **Pre-upload checks**               | Flags what the in-game uploader would reject (blocked file types, stray files, missing B42 `mod.info`) and blocks previews Steam itself won't take (over 1 MiB, not PNG/JPG/GIF).  |
| **Regex to Upload Workflow**        | Files changed by a regex operation auto-flag/select their mod in the Upload tab.                                                                                              |
| **Live theme editor**               | Not related to the uploader process. Click any color swatch in the topbar to recolor that UI element via a color picker, also saved to `config.json`, with a one-click reset. |

---

### Building the exe

Every push to `main` builds the exe on GitHub Actions and publishes it as a release. To build locally, run `build_exe.bat` from the project root, on Windows.

> [!NOTE]
> PyInstaller can't cross-compile, this must be run on Windows, not Linux/macOS.

The built exe lands in the project root, so it shares the same `config.json` and `steamUploader/` folder as running `python py/app.py` directly.

---

### Troubleshooting

**A mod isn't showing up in the list:** It needs either a `Contents/` folder or a `workshop.txt` file to be recognized as a mod at all.

**Mod ID shows "(no B42 mod.info)":** B42 only reads `mod.info` from `Contents/mods/<Mod>/common/` or a `42`/`42.x` folder. The root `mod.info` is B41-only and is shown as `Mod ID (B41)`.

**Preview is GIF / not 256 or 512 square:** That's fine for Steam (up to 1 MiB, PNG/JPG/GIF). The in-game uploader is stricter (PNG only, 256/512 square, `preview.png`), which is why the helper just notes it in the log.

**"NOT confirmed" after an upload:** SteamUploader exits before Steam answers, so the helper checks Steam's public item details for a newer update time. "NOT confirmed" means Steam's time didn't change within 45 seconds; check the item's Change Notes page. Hidden and friends-only items can't be checked.

**Title or tags "not sent":** SteamUploader reads its command line in Windows' legacy code page, so non-ASCII text (e.g. `™`) would reach Steam garbled. The helper leaves those off; descriptions and patch notes are sent as files and keep every character.

**Upload fails to initialise Steam:** Steam must be running, and `steamUploader/` must contain `steam_appid.txt`. The helper runs SteamUploader from its own folder.

---

### Config

`config.json` is created automatically on first run and stores your Workshop folder path, `SteamUploader.exe` path, preview preference, and any custom theme colors.