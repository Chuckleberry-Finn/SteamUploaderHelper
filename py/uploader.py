import argparse
import json
import os
import platform
import re
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

PZ_APP_ID = 108600
B42_MIN_VERSION = 42000
STEAM_PREVIEW_MAX = 1024 * 1024
GAME_PREVIEW_MAX = 1024000
STEAM_DESCRIPTION_MAX = 8000
BLOCKED_EXTENSIONS = (".exe", ".dll", ".bat", ".app", ".dylib", ".sh", ".so", ".zip")
CONTENTS_ALLOWED = {"buildings", "creative", "mods"}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

NEW_ITEM_ID_RE = re.compile(r"item created successfully at workshop (\d+)", re.IGNORECASE)

VISIBILITY_MAP = {
    "public": 0, "0": 0,
    "friends": 1, "friendsonly": 1, "1": 1,
    "private": 2, "hidden": 2, "2": 2,
    "unlisted": 3, "3": 3,
}

SCRIPT_DIR = (Path(sys.executable).parent if getattr(sys, "frozen", False)
              else Path(__file__).parent.parent)
CONFIG_PATH = SCRIPT_DIR / "config.json"
DEFAULT_UPLOADER = SCRIPT_DIR / "steamUploader" / "SteamUploader.exe"


# --- Config -------------------------------------------------------------------

CONFIG_SCHEMA = [
    {
        "key": "workshop_dir",
        "label": "Workshop folder",
        "prompt": "Path to your Zomboid/Workshop folder",
        "default": None,
        "type": "path",
    },
    {
        "key": "uploader_exe",
        "label": "SteamUploader.exe",
        "prompt": "Path to SteamUploader.exe\n    (leave blank to skip)",
        "default": None,
        "type": "file",
    },
]


def _fill_runtime_defaults():
    for entry in CONFIG_SCHEMA:
        if entry["default"] is not None:
            continue
        if entry["key"] == "workshop_dir":
            base = (Path(os.environ.get("USERPROFILE", Path.home()))
                    if platform.system() == "Windows" else Path.home())
            entry["default"] = str(base / "Zomboid" / "Workshop")
        elif entry["key"] == "uploader_exe":
            entry["default"] = str(DEFAULT_UPLOADER) if DEFAULT_UPLOADER.exists() else ""


def load_config() -> dict:
    if CONFIG_PATH.exists():
        try:
            with CONFIG_PATH.open(encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            print("  Warning: could not read config.json, starting fresh.")
    return {}


def save_config(config: dict) -> None:
    with CONFIG_PATH.open("w", encoding="utf-8") as f:
        json.dump(config, f, indent=2, ensure_ascii=False)
        f.write("\n")


def _prompt_value(entry: dict, current) -> str:
    display = str(current) if current not in (None, "") else "(none)"
    while True:
        print("\n  " + entry["prompt"])
        print("  Current: " + display)
        raw = input("  New value (Enter to keep): ").strip()
        chosen = raw if raw else (str(current) if current not in (None, "") else "")
        if entry.get("type") != "path":
            return chosen
        if chosen and Path(chosen).is_dir():
            return chosen
        print("  Directory not found: " + (chosen or "(empty)"))


def resolve_config(saved: dict, force_prompt: bool, silent: bool = False) -> tuple:
    _fill_runtime_defaults()
    config = dict(saved)
    changed = False
    missing = [e["key"] for e in CONFIG_SCHEMA if e["key"] not in config]

    if not silent and (force_prompt or missing):
        print("\nConfigure settings  (Enter to keep current value):")
        print("-" * 50)

    for entry in CONFIG_SCHEMA:
        key = entry["key"]
        raw_current = config.get(key, entry.get("default", ""))
        if key not in config or force_prompt:
            if silent:
                config[key] = str(raw_current or "")
            else:
                new_val = _prompt_value(entry, raw_current)
                changed |= new_val != str(raw_current or "")
                config[key] = new_val

    return config, changed


def config_to_settings(config: dict) -> dict:
    exe_raw = config.get("uploader_exe", "").strip()
    return {
        "workshop_dir": Path(config["workshop_dir"]) if config.get("workshop_dir") else None,
        "uploader_exe": Path(exe_raw) if exe_raw else None,
    }


# --- PZ file parsing ----------------------------------------------------------

def parse_kv_file(path: Path) -> dict:
    result = {}
    desc_lines = []
    current_key = None

    if not path.exists():
        return result

    with path.open(encoding="utf-8", errors="replace") as f:
        for raw_line in f:
            line = raw_line.rstrip("\r\n")

            if current_key and current_key != "description" and line and line[0] in (" ", "\t"):
                result[current_key] += "\n" + line.strip()
                continue

            stripped = line.strip()
            if not stripped or stripped.startswith(("#", "//")):
                current_key = None
                continue

            if "=" in stripped:
                key, _, value = stripped.partition("=")
                key = key.strip().lower()
                value = value.strip()
                if key == "description":
                    desc_lines.append(value)
                elif key == "id":
                    result.setdefault(key, value)
                else:
                    result[key] = value
                current_key = key
            else:
                current_key = None

    if desc_lines:
        result["description"] = "\n".join(desc_lines)
    return result


def parse_tags(raw: str) -> list:
    if not raw:
        return []
    sep = ";" if ";" in raw else ","
    return [t.strip() for t in raw.split(sep) if t.strip()]


def write_workshop_id(workshop_txt: Path, new_id: str) -> None:
    if not workshop_txt.exists():
        workshop_txt.write_text("id=" + new_id + "\n", encoding="utf-8")
        return

    lines = workshop_txt.read_text(encoding="utf-8", errors="replace").splitlines()
    for i, line in enumerate(lines):
        if line.strip().lower().startswith("id="):
            lines[i] = "id=" + new_id
            break
    else:
        insert_at = next((i + 1 for i, line in enumerate(lines)
                          if line.strip().lower().startswith("version=")), 0)
        lines.insert(insert_at, "id=" + new_id)

    workshop_txt.write_text("\n".join(lines) + "\n", encoding="utf-8")


def is_mod_dir(path: Path) -> bool:
    return (path / "Contents").is_dir() or (path / "workshop.txt").exists()


def get_all_mod_dirs(workshop_dir: Path) -> list:
    return sorted(p for p in workshop_dir.iterdir() if p.is_dir() and is_mod_dir(p))


def version_from_name(name: str) -> int:
    def to_int(s):
        try:
            return int(s)
        except ValueError:
            return 0
    parts = name.split(".")
    if len(parts) == 1:
        return to_int(parts[0]) * 1000
    return to_int(parts[0]) * 1000 + min(to_int(parts[1]), 999)


def _mod_id(kv: dict) -> str:
    return (kv.get("id") or kv.get("modid") or "").strip()


def _map_folders(media_dir: Path) -> list:
    maps_dir = media_dir / "maps"
    if not maps_dir.is_dir():
        return []
    return [d.name for d in sorted(maps_dir.iterdir()) if (d / "map.info").is_file()]


@dataclass
class ModFolder:
    folder: str
    root: Path
    name: str
    b42_ids: list
    b42_infos: list
    b42_maps: list
    b41_id: str
    b41_info: Path | None
    b41_maps: list


def collect_mods(mod_dir: Path) -> list:
    """Mirrors the game's Contents/mods scan: B42 reads common/ and 42+ version folders, B41 the root mod.info."""
    mods_root = mod_dir / "Contents" / "mods"
    if not mods_root.is_dir():
        return []

    mods = []
    for root in sorted(p for p in mods_root.iterdir() if p.is_dir()):
        b42_ids, b42_infos, b42_maps = [], [], []
        name = None
        for sub in sorted(p for p in root.iterdir() if p.is_dir()):
            if sub.name != "common" and version_from_name(sub.name) < B42_MIN_VERSION:
                continue
            info_path = sub / "mod.info"
            if info_path.is_file():
                kv = parse_kv_file(info_path)
                b42_infos.append(info_path)
                mid = _mod_id(kv)
                if mid and mid not in b42_ids:
                    b42_ids.append(mid)
                if sub.name != "common" or name is None:
                    name = kv.get("name") or name
            b42_maps += [m for m in _map_folders(sub / "media") if m not in b42_maps]

        legacy = root / "mod.info"
        legacy_kv = parse_kv_file(legacy) if legacy.is_file() else {}
        mods.append(ModFolder(
            folder=root.name, root=root,
            name=name or legacy_kv.get("name") or root.name,
            b42_ids=b42_ids, b42_infos=b42_infos, b42_maps=b42_maps,
            b41_id=_mod_id(legacy_kv), b41_info=legacy if legacy_kv else None,
            b41_maps=_map_folders(root / "media"),
        ))
    return mods


def footer_lines(workshop_id, mods: list) -> list:
    """[(text, is_legacy)] in the game's footer order, with B41-only entries after the B42 ones."""
    lines = [("Workshop ID: " + str(workshop_id), False)] if workshop_id else []

    b42_ids, b42_maps, legacy_ids, legacy_maps = [], [], [], []
    for mod in mods:
        b42_ids += [i for i in mod.b42_ids if i not in b42_ids]
        b42_maps += [m for m in mod.b42_maps if m not in b42_maps]
    for mod in mods:
        if mod.b41_id and mod.b41_id not in b42_ids and mod.b41_id not in legacy_ids:
            legacy_ids.append(mod.b41_id)
        legacy_maps += [m for m in mod.b41_maps if m not in b42_maps and m not in legacy_maps]

    lines += [("Mod ID: " + i, False) for i in b42_ids]
    lines += [("Mod ID (B41): " + i, True) for i in legacy_ids]
    lines += [("Map Folder: " + m, False) for m in b42_maps]
    lines += [("Map Folder (B41): " + m, True) for m in legacy_maps]
    return lines


def submit_description(desc: str, workshop_id, mods: list) -> str:
    footer = "\n".join(text for text, _ in footer_lines(workshop_id, mods))
    desc = desc.rstrip()
    return desc + "\n\n" + footer if desc else footer


class ModInfo:
    def __init__(self, mod_dir: Path):
        self.path = mod_dir
        self.name = mod_dir.name

        kv = parse_kv_file(mod_dir / "workshop.txt")
        self.title = kv.get("title", mod_dir.name)
        self.workshop_id = kv.get("id", "")

        self.mods = collect_mods(mod_dir)
        self.b42_ids = list(dict.fromkeys(i for m in self.mods for i in m.b42_ids))
        self.b41_ids = list(dict.fromkeys(
            m.b41_id for m in self.mods if m.b41_id and m.b41_id not in self.b42_ids))

    @property
    def mod_id(self) -> str:
        return ", ".join(self.b42_ids or self.b41_ids)

    def matches(self, pattern: str, field: str) -> bool:
        terms = pattern.strip()
        if not terms:
            return True
        targets = self.b42_ids + self.b41_ids if field == "modid" else [self.name, self.title]
        try:
            return all(any(re.search(t, s, re.IGNORECASE) for s in targets) for t in terms.split())
        except re.error:
            return True

    def __repr__(self) -> str:
        return "ModInfo(%s)" % self.name


# --- Changelog (mirrors chuckleberryFinnModding_modChangelog.lua) -------------

CHANGELOG_NAMES = ("ChangeLog.txt", "ChangeLog.md", "ChangeLog.bbcode")
_TXT_ENTRY = re.compile(r"\[ ([^\]]+) \](.*?)\[ ------ \]", re.DOTALL)
_MD_ENTRY = re.compile(r"###\s*(.*?)\s*###\s*(.*?)\s*#", re.DOTALL)
_BB_CONFIG = re.compile(r"\[alert_config\].*?\n?\[/alert_config\]\n?", re.DOTALL | re.IGNORECASE)


def _find_case_insensitive(folder: Path, name: str) -> Path | None:
    if not folder.is_dir():
        return None
    target = name.lower()
    return next((p for p in folder.iterdir() if p.is_file() and p.name.lower() == target), None)


def find_changelog(mod: ModFolder) -> Path | None:
    """B42 locations (newest version folder, then common/) first; the B41 root only as a fallback."""
    versions = sorted((p for p in mod.root.iterdir()
                       if p.is_dir() and p.name != "common" and version_from_name(p.name) >= B42_MIN_VERSION),
                      key=lambda p: version_from_name(p.name), reverse=True)
    for roots in (versions + [mod.root / "common"], [mod.root]):
        for name in CHANGELOG_NAMES:
            for root in roots:
                for folder in (root / "media", root):
                    found = _find_case_insensitive(folder, name)
                    if found:
                        return found
    return None


def latest_changelog_entry(path: Path) -> tuple | None:
    """(title, contents) of the newest entry, or None."""
    text = path.read_text(encoding="utf-8-sig", errors="replace").replace("\r\n", "\n")
    suffix = path.suffix.lower()

    if suffix == ".bbcode":
        text = _BB_CONFIG.sub("", text)
        m = re.search(r"\[quote\]\s*\n?([^\n]+)", text, re.IGNORECASE) or re.search(r"^\s*([^\n]+)", text)
        title = m.group(1).strip() if m else ""
        if title:
            text = text.replace(title + "\n", "", 1) if title + "\n" in text else text.replace(title, "", 1)
        contents = text.strip()
        return (title, contents) if title or contents else None

    pattern = _MD_ENTRY if suffix == ".md" else _TXT_ENTRY
    entries = [(t.strip(), re.sub(r"^\s*\n", "", c, count=1).rstrip())
               for t, c in pattern.findall(text) if t.strip() != "ALERT_CONFIG"]
    return entries[-1] if entries else None


def changelog_note(mods: list) -> str:
    """Latest changelog entry per mod; labelled by mod name when an item has more than one."""
    notes = []
    for mod in mods:
        path = find_changelog(mod)
        entry = latest_changelog_entry(path) if path else None
        if entry:
            note = (entry[0] + "\n" + entry[1]).strip()
            if note and note not in (n for _, n in notes):
                notes.append((mod.name, note))
    if len(notes) == 1:
        return notes[0][1]
    return "\n\n".join("[b]%s[/b]\n%s" % (name, note) for name, note in notes)


# --- Preview ------------------------------------------------------------------

def image_info(path: Path) -> dict | None:
    """Format and dimensions from the file header (PNG, GIF, JPEG)."""
    try:
        with path.open("rb") as f:
            head = f.read(32)
            if head.startswith(b"\x89PNG\r\n\x1a\n"):
                w, h = struct.unpack(">II", head[16:24])
                return {"format": "PNG", "width": w, "height": h}
            if head[:6] in (b"GIF87a", b"GIF89a"):
                w, h = struct.unpack("<HH", head[6:10])
                return {"format": "GIF", "width": w, "height": h}
            if head[:2] == b"\xff\xd8":
                f.seek(2)
                while True:
                    marker = f.read(2)
                    if len(marker) < 2 or marker[0] != 0xFF:
                        return {"format": "JPEG", "width": 0, "height": 0}
                    length = struct.unpack(">H", f.read(2))[0]
                    if 0xC0 <= marker[1] <= 0xCF and marker[1] not in (0xC4, 0xC8, 0xCC):
                        h, w = struct.unpack(">xHH", f.read(5))
                        return {"format": "JPEG", "width": w, "height": h}
                    f.seek(length - 2, 1)
    except OSError:
        pass
    return None


def preview_candidates(mod_dir: Path, mods: list) -> list:
    """Ordered (path, source): mod.info preview=, workshop preview.*, mod.info poster=."""
    def from_mod_infos(key):
        found = []
        for mod in mods:
            for info_path in mod.b42_infos + ([mod.b41_info] if mod.b41_info else []):
                value = parse_kv_file(info_path).get(key)
                if value:
                    for base in (info_path.parent, mod.root / "common", mod_dir):
                        found.append((base / value, "mod.info %s= (%s)" % (key, mod.folder)))
        return found

    root = [(mod_dir / n, "workshop " + n)
            for n in ("preview.png", "preview.jpg", "preview.jpeg", "preview.gif")]
    return from_mod_infos("preview") + root + from_mod_infos("poster")


def resolve_preview(mod_dir: Path, mods: list, prefer_ext: str | None = None) -> tuple:
    candidates = preview_candidates(mod_dir, mods)
    if prefer_ext:
        ext = "." + prefer_ext.strip().lstrip(".")
        for path, source in candidates:
            alt = path.with_suffix(ext)
            if alt.is_file():
                return alt, source + ", " + ext + " preferred"
    for path, source in candidates:
        if path.is_file():
            return path, source
    return None, ""


def check_preview(path: Path) -> tuple:
    """(steam_errors, game_notes, info). Steam errors block the preview; game notes are informational."""
    if not path or not path.is_file():
        return ["Preview image not found."], [], None

    size = path.stat().st_size
    info = image_info(path)
    errors, notes = [], []
    if info is None:
        return ["Not a PNG, JPG or GIF (Steam's accepted preview formats)."], [], None
    info["size"] = size

    if size > STEAM_PREVIEW_MAX:
        errors.append("%d KB is over Steam's 1 MiB preview limit." % (size // 1024))
    if info["format"] != "PNG":
        notes.append(info["format"] + " (game requires PNG)")
    w, h = info["width"], info["height"]
    if w and (w != h or w not in (256, 512)):
        notes.append("%dx%d (game requires 256x256 or 512x512)" % (w, h))
    if GAME_PREVIEW_MAX < size <= STEAM_PREVIEW_MAX:
        notes.append("over the game's 1,024,000 byte cap")
    if path.name != "preview.png":
        notes.append("named " + path.name + " (game only uploads preview.png)")
    return errors, notes, info


# --- Content checks (mirrors SteamWorkshopItem.validateContents) --------------

def check_contents(mod_dir: Path, mods: list) -> list:
    contents = mod_dir / "Contents"
    if not contents.is_dir():
        return ["Missing Contents folder."]

    issues = []
    for entry in sorted(contents.iterdir()):
        if not entry.is_dir():
            issues.append("File not allowed directly in Contents: " + entry.name)
        elif entry.name not in CONTENTS_ALLOWED:
            issues.append("Folder not allowed in Contents: %s (allowed: buildings, creative, mods)" % entry.name)

    mods_root = contents / "mods"
    if mods_root.is_dir():
        issues += ["File not allowed in Contents/mods: " + p.name
                   for p in sorted(mods_root.iterdir()) if not p.is_dir()]
    for mod in mods:
        if not mod.b42_infos:
            issues.append(mod.folder + ": no B42 mod.info (common/ or 42/), B42 won't load it.")
        elif not mod.b42_ids:
            issues.append(mod.folder + ": B42 mod.info has no id= line.")

    for dirpath, _, files in os.walk(contents):
        for name in files:
            if name.endswith(BLOCKED_EXTENSIONS) and not name.lower().endswith("pyramid.zip"):
                issues.append("Blocked file type: " + os.path.relpath(os.path.join(dirpath, name), contents))
    return issues


# --- Upload -------------------------------------------------------------------

UPLOAD_COMPONENTS = ("contents", "desc_tags", "preview")

_COMPONENT_LABELS = {
    "contents": "Contents",
    "desc_tags": "Description + Tags",
    "preview": "Preview",
}


@dataclass
class UploadOptions:
    prefer_ext: str | None = None
    patch_note: str = ""
    use_changelog: bool = True


def resolve_patch_note(mods: list, options: UploadOptions) -> tuple:
    """(note, source): the typed note wins, otherwise the latest ChangeLog entry."""
    if options.patch_note.strip():
        return options.patch_note.strip(), "typed"
    if options.use_changelog:
        note = changelog_note(mods)
        if note:
            return note, "changelog"
    return "", ""


def describe_components(components) -> str:
    comp_set = set(components)
    if comp_set >= set(UPLOAD_COMPONENTS):
        return "Full (Contents + Description/Tags + Preview)"
    labels = [_COMPONENT_LABELS[c] for c in UPLOAD_COMPONENTS if c in comp_set]
    return " + ".join(labels) if labels else "(nothing selected)"


def _write_temp(text: str, suffix: str) -> Path:
    tmp = tempfile.NamedTemporaryFile(mode="w", suffix=suffix, delete=False, encoding="utf-8")
    tmp.write(text)
    tmp.close()
    return Path(tmp.name)


def preflight(mod_dir: Path, components, options: UploadOptions) -> tuple:
    """(problems, notes) for one mod before uploading."""
    mods = collect_mods(mod_dir)
    problems, notes = [], []
    if "contents" in components:
        problems += check_contents(mod_dir, mods)
    if "desc_tags" in components:
        kv = parse_kv_file(mod_dir / "workshop.txt")
        desc = submit_description(kv.get("description", ""), kv.get("id"), mods)
        if len(desc.encode("utf-8")) > STEAM_DESCRIPTION_MAX:
            problems.append("Description + footer is over Steam's 8000 byte limit.")
    if "preview" in components:
        preview, _ = resolve_preview(mod_dir, mods, options.prefer_ext)
        errors, game_notes, _ = check_preview(preview)
        problems += ["Preview: " + e + " It will be skipped." for e in errors]
        if game_notes:
            notes.append("Preview would fail the in-game uploader: " + "; ".join(game_notes))
    return problems, notes


# --- Command-line safety -----------------------------------------------------

def _argv_is_utf8() -> bool:
    """SteamUploader reads argv in the Windows ANSI code page, so non-ASCII only survives if that page is UTF-8."""
    if os.name != "nt":
        return True
    try:
        import ctypes
        return ctypes.windll.kernel32.GetACP() == 65001
    except Exception:
        return False


ARGV_UTF8 = _argv_is_utf8()


def argv_safe(text: str) -> bool:
    return ARGV_UTF8 or text.isascii()


def argv_path(path: Path) -> str | None:
    """Path usable on SteamUploader's command line: as-is if ASCII, else the Windows 8.3 short form, else None."""
    text = str(path)
    if argv_safe(text):
        return text
    if os.name == "nt":
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(32768)
            if ctypes.windll.kernel32.GetShortPathNameW(text, buf, len(buf)) and buf.value.isascii():
                return buf.value
        except Exception:
            pass
    return None


class UploadSkipped(Exception):
    pass


def _require_path(path: Path, what: str) -> str:
    safe = argv_path(path)
    if safe is None:
        raise UploadSkipped("%s path has characters SteamUploader can't receive: %s" % (what, path))
    return safe


def _workshop_id(workshop_kv: dict) -> str | None:
    raw = workshop_kv.get("id") or workshop_kv.get("publishedfileid")
    return raw if raw and raw.isdigit() else None


# --- Steam confirmation -------------------------------------------------------

STEAM_DETAILS_URL = "https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/"
CONFIRM_WAIT_SECONDS = 45
CONFIRM_POLL_SECONDS = 5


def fetch_item_details(workshop_id: str) -> dict | None:
    """Public item details from Steam, or None if unreachable, hidden or not found."""
    import urllib.parse
    import urllib.request
    data = urllib.parse.urlencode({"itemcount": 1, "publishedfileids[0]": workshop_id}).encode()
    try:
        with urllib.request.urlopen(STEAM_DETAILS_URL, data=data, timeout=15) as resp:
            details = json.load(resp)["response"]["publishedfiledetails"][0]
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return None
    return details if details.get("result") == 1 and "time_updated" in details else None


def _fmt_time(ts) -> str:
    import datetime
    return datetime.datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M:%S")


def confirm_update(workshop_id: str, before: dict | None, sleep=None) -> tuple:
    """('confirmed'|'unchanged'|'unchecked', message) by watching Steam's time_updated."""
    import time
    sleep = sleep or time.sleep
    if before is None:
        return "unchecked", "not checked on Steam (details not public: hidden/friends-only item, or Steam unreachable)"
    waited = 0
    after = before
    while True:
        latest = fetch_item_details(workshop_id)
        if latest:
            after = latest
            if int(latest["time_updated"]) > int(before["time_updated"]):
                return "confirmed", "confirmed on Steam (updated %s)" % _fmt_time(latest["time_updated"])
        if waited >= CONFIRM_WAIT_SECONDS:
            return "unchanged", ("NOT confirmed: Steam still shows the last update at %s. "
                                 "Check the item's Change Notes page." % _fmt_time(after["time_updated"]))
        sleep(CONFIRM_POLL_SECONDS)
        waited += CONFIRM_POLL_SECONDS


_SU_FAILURE = re.compile(r"\[(error|critical)\]|Failed to submit item update", re.IGNORECASE)
_SU_SUCCESS = re.compile(r"Item update submitted successfully", re.IGNORECASE)


# --- Upload -------------------------------------------------------------------

def build_command(exe: Path, mod_dir: Path, components, options: UploadOptions, temp_files: list) -> list:
    workshop_kv = parse_kv_file(mod_dir / "workshop.txt")
    mods = collect_mods(mod_dir)
    workshopid = _workshop_id(workshop_kv)

    cmd = [str(exe), "-a", str(PZ_APP_ID)]
    cmd += ["-w", workshopid] if workshopid else ["--new"]
    title = workshop_kv.get("title", "").strip() or mod_dir.name
    if argv_safe(title):
        cmd += ["-t", title]
    elif workshopid:
        print("    Title not sent: %r has non-ASCII characters SteamUploader can't receive. "
              "Steam keeps the current title." % title)
    else:
        print("    Title not sent: %r has non-ASCII characters SteamUploader can't receive. "
              "Set the title on the item's Steam page after it's created." % title)

    if "desc_tags" in components:
        desc = submit_description(workshop_kv.get("description", ""), workshopid, mods)
        for text, _ in footer_lines(workshopid, mods):
            print("    Footer: " + text)
        desc_file = _write_temp(desc + "\n", ".bbcode")
        temp_files.append(desc_file)
        cmd += ["-d", _require_path(desc_file, "Temp description")]

        tags = parse_tags(workshop_kv.get("tags", ""))
        unsafe = [t for t in tags if not argv_safe(t)]
        if unsafe:
            print("    Tags not sent (non-ASCII): " + ", ".join(unsafe))
        tags = [t for t in tags if argv_safe(t)]
        if tags:
            cmd += ["-T", ",".join(tags)]

        if title == "Mod Template":
            cmd += ["--visibility", "2"]
        elif workshop_kv.get("visibility", "").lower() in VISIBILITY_MAP:
            cmd += ["--visibility", str(VISIBILITY_MAP[workshop_kv["visibility"].lower()])]

    if "contents" in components:
        contents = mod_dir / "Contents"
        if contents.is_dir():
            cmd += ["-c", _require_path(contents, "Contents")]
        note, source = resolve_patch_note(mods, options)
        if note:
            print("    Patch note (%s):" % ("latest ChangeLog entry" if source == "changelog" else "typed"))
            for line in note.splitlines():
                print("      | " + line)
            note_file = _write_temp(note + "\n", ".bbcode")
            temp_files.append(note_file)
            cmd += ["--patchNote", _require_path(note_file, "Temp patch note")]
        else:
            print("    Patch note: none (box empty and no ChangeLog.txt/.md/.bbcode found)")

    if "preview" in components:
        preview, source = resolve_preview(mod_dir, mods, options.prefer_ext)
        errors, notes, info = check_preview(preview)
        safe_preview = argv_path(preview) if not errors else None
        if not errors and safe_preview is None:
            errors = ["path has characters SteamUploader can't receive."]
        if errors:
            print("    Preview skipped: " + " ".join(errors))
        else:
            print("    Preview: %s  [%s, %s %dx%d, %d KB]" % (
                preview, source, info["format"], info["width"], info["height"], info["size"] // 1024))
            if notes:
                print("      In-game uploader would reject: " + "; ".join(notes))
            cmd += ["-p", safe_preview]

    return cmd


def run_direct_upload(mod_dirs: list, uploader_exe: Path | None, dry_run: bool,
                      components=frozenset(UPLOAD_COMPONENTS), options: UploadOptions | None = None) -> None:
    options = options or UploadOptions()
    if uploader_exe is None:
        print("  No SteamUploader.exe configured.\n")
        return
    if not uploader_exe.exists() and not dry_run:
        print("  ERROR: Uploader not found at " + str(uploader_exe) + "\n")
        return
    if not components:
        print("  Nothing selected to upload (Contents / Desc+Tags / Preview are all unchecked).\n")
        return

    print("  Uploading %d mod(s)\n" % len(mod_dirs))
    counts = {"confirmed": 0, "unchecked": 0, "unchanged": 0, "failed": 0, "skipped": 0}
    label = describe_components(components)

    for mod_dir in mod_dirs:
        print("  [" + mod_dir.name + "]")
        temp_files = []
        try:
            cmd = build_command(uploader_exe, mod_dir, components, options, temp_files)
            if dry_run:
                print("    DRY RUN (" + label + ") - would run:")
                print("      " + subprocess.list2cmdline(cmd))
                counts["unchecked"] += 1
                continue

            workshopid = _workshop_id(parse_kv_file(mod_dir / "workshop.txt"))
            before = fetch_item_details(workshopid) if workshopid else None

            print("    Mode: " + label)
            print("    Command: " + subprocess.list2cmdline(cmd))
            result = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                                    cwd=uploader_exe.parent, stdin=subprocess.DEVNULL,
                                    creationflags=NO_WINDOW, timeout=60 * 30)
            out = (result.stdout + result.stderr).strip()
            for line in out.splitlines():
                print("      " + line)
            if result.returncode != 0 or _SU_FAILURE.search(out):
                print("    FAILED" + (" (exit %d)" % result.returncode if result.returncode else
                                      ": SteamUploader reported an error above"))
                counts["failed"] += 1
                continue

            if "--new" in cmd:
                match = NEW_ITEM_ID_RE.search(out)
                if match:
                    write_workshop_id(mod_dir / "workshop.txt", match.group(1))
                    print("    OK: new item created, Workshop ID " + match.group(1) + " saved to workshop.txt")
                    counts["confirmed"] += 1
                else:
                    print("    NOT confirmed: no new Workshop ID in the output. Check your Workshop items "
                          "before retrying, or the next upload creates a duplicate.")
                    counts["unchanged"] += 1
                continue

            if _SU_SUCCESS.search(out):
                status, message = "confirmed", "confirmed by SteamUploader"
            else:
                print("    Checking Steam...")
                status, message = confirm_update(workshopid, before)
            print("    " + ("OK: " if status != "unchanged" else "") + message)
            counts[status] += 1
        except UploadSkipped as e:
            print("    SKIPPED: " + str(e))
            counts["skipped"] += 1
        except subprocess.TimeoutExpired:
            print("    FAILED: SteamUploader timed out after 30 minutes")
            counts["failed"] += 1
        except Exception as e:
            print("    ERROR: " + str(e))
            counts["failed"] += 1
        finally:
            for tmp in temp_files:
                tmp.unlink(missing_ok=True)
            print()

    print("-" * 50)
    if dry_run:
        print("  Dry run   : " + str(counts["unchecked"]))
    else:
        print("  Confirmed     : " + str(counts["confirmed"]))
        for key, name in (("unchecked", "Not checkable"), ("unchanged", "NOT confirmed"),
                          ("skipped", "Skipped"), ("failed", "FAILED")):
            if counts[key]:
                print("  %-14s: %d" % (name, counts[key]))
    print()


def main():
    parser = argparse.ArgumentParser(description="Upload Project Zomboid mods to the Steam Workshop.")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--reset", action="store_true")
    parser.add_argument("--prefer", metavar="EXT", help="prefer this preview extension, e.g. gif")
    parser.add_argument("--note", default="", help="patch note for content uploads")
    parser.add_argument("--no-changelog", action="store_true",
                        help="don't fill an empty patch note from ChangeLog.txt/.md/.bbcode")
    args = parser.parse_args()

    print("=" * 50)
    print("  PZ Mod Uploader")
    print("=" * 50)

    if args.reset and CONFIG_PATH.exists():
        CONFIG_PATH.unlink()
        print("\n  Config reset.\n")

    saved = load_config()
    config, changed = resolve_config(saved, force_prompt=args.reset)

    print("\nSettings:")
    for entry in CONFIG_SCHEMA:
        print("  %-22s : %s" % (entry["label"], config.get(entry["key"]) or "(not set)"))

    if changed or any(e["key"] not in saved for e in CONFIG_SCHEMA):
        save_config(config)
        print("  Config saved to " + str(CONFIG_PATH))

    settings = config_to_settings(config)
    workshop_dir = settings["workshop_dir"]
    if not workshop_dir or not workshop_dir.is_dir():
        print("\nERROR: Workshop directory not found: " + str(workshop_dir))
        sys.exit(1)

    mod_dirs = get_all_mod_dirs(workshop_dir)
    print("\n  Found %d mod(s).\n" % len(mod_dirs))
    run_direct_upload(mod_dirs, settings["uploader_exe"], args.dry_run,
                      options=UploadOptions(prefer_ext=args.prefer, patch_note=args.note,
                                          use_changelog=not args.no_changelog))


if __name__ == "__main__":
    main()
