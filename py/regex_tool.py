import difflib
import fnmatch
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

_CI = os.name == "nt"


@dataclass
class RegexState:
    folders: list = field(default_factory=list)
    file_patterns: list = field(default_factory=list)
    recursive: bool = True
    exclude_patterns: list = field(default_factory=list)


@dataclass
class ContentMatch:
    filepath: str
    line_no: int
    original: str
    proposed: str


@dataclass
class RenamePreview:
    folder: str
    original: str
    proposed: str
    error: str = ""
    include: bool = True

    @property
    def changed(self) -> bool:
        return self.original != self.proposed

    @property
    def path_original(self) -> str:
        return os.path.join(self.folder, self.original)

    @property
    def path_proposed(self) -> str:
        return os.path.join(self.folder, self.proposed)


# --- Folder exclusion ---------------------------------------------------------

def _norm_pat(p: str) -> str:
    return p.replace("\\", "/").strip("/")


def compile_exclusions(patterns: list) -> list:
    compiled = []
    for raw in patterns:
        pat = raw.strip()
        if not pat or pat.startswith("#"):
            continue
        norm = _norm_pat(pat)
        pat_parts = tuple((p.lower() if _CI else p) for p in norm.split("/") if p)
        if pat_parts:
            compiled.append((pat.startswith("/"), "/" in norm, pat_parts))
    return compiled


def is_dir_excluded(rel_parts: tuple, compiled: list) -> bool:
    for anchored, has_slash, pat_parts in compiled:
        n = len(pat_parts)
        if anchored:
            if len(rel_parts) == n and all(fnmatch.fnmatch(rel_parts[i], pat_parts[i]) for i in range(n)):
                return True
        elif has_slash:
            for off in range(len(rel_parts) - n + 1):
                if all(fnmatch.fnmatch(rel_parts[off + i], pat_parts[i]) for i in range(n)):
                    return True
        elif any(fnmatch.fnmatch(part, pat_parts[0]) for part in rel_parts):
            return True
    return False


# --- File collection ----------------------------------------------------------

def matches_file_patterns(name: str, patterns: list) -> bool:
    if not patterns:
        return True
    target = name.lower() if _CI else name
    return any(fnmatch.fnmatch(target, p.lower() if _CI else p) for p in patterns)


def collect_files(state: RegexState) -> list:
    compiled = compile_exclusions(state.exclude_patterns)
    results = []
    for folder in state.folders:
        root = Path(folder)
        if state.recursive:
            for dirpath, dirnames, filenames in os.walk(root):
                dp = Path(dirpath)
                rel = dp.relative_to(root).parts
                dirnames[:] = [d for d in dirnames
                               if not is_dir_excluded(rel + ((d.lower() if _CI else d),), compiled)]
                results += [dp / f for f in filenames if matches_file_patterns(f, state.file_patterns)]
        else:
            results += [fp for fp in root.iterdir()
                        if fp.is_file() and matches_file_patterns(fp.name, state.file_patterns)]
    return sorted(set(results))


def safe_read(path: Path) -> tuple:
    """(text, encoding) with original line endings kept, or (None, None)."""
    for enc in ("utf-8", "utf-8-sig", "latin-1"):
        try:
            with path.open(encoding=enc, newline="") as f:
                text = f.read()
            if enc == "utf-8" and text.startswith("\ufeff"):
                return text[1:], "utf-8-sig"
            return text, enc
        except UnicodeDecodeError:
            continue
        except OSError:
            return None, None
    return None, None


def safe_write(path: Path, text: str, encoding: str) -> None:
    with path.open("w", encoding=encoding, newline="") as f:
        f.write(text)


# --- Regex helpers ------------------------------------------------------------

def expand_repl(repl: str):
    """Editor-style replacement ($1, ${name}, \\n) to re.sub syntax."""
    repl = repl.replace("\\n", "\n").replace("\\t", "\t").replace("\\r", "\r")
    repl = re.sub(r"\$\{([^}]+)\}", r"\\g<\1>", repl)
    return re.sub(r"\$(\d+)", r"\\\1", repl)


def literal_repl(repl: str):
    return lambda _m: repl


def build_flags(ignorecase: bool = False, multiline: bool = False, dotall: bool = False) -> int:
    f = 0
    if ignorecase:
        f |= re.IGNORECASE
    if multiline:
        f |= re.MULTILINE
    if dotall:
        f |= re.DOTALL
    return f


def compile_pattern(pattern: str, flags: int):
    try:
        return re.compile(pattern, flags), None
    except re.error as e:
        return None, str(e)


def parse_file_filter(raw: str) -> list:
    patterns = []
    for tok in raw.split(","):
        tok = tok.strip()
        if not tok:
            continue
        if tok.startswith(".") and "*" not in tok and "?" not in tok:
            tok = "*" + tok
        patterns.append(tok)
    return patterns


# --- Content find & replace ---------------------------------------------------

def _changed_lines(filepath: str, old: str, new: str) -> list:
    a, b = old.splitlines(), new.splitlines()
    out = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        for k in range(max(i2 - i1, j2 - j1)):
            orig = a[i1 + k] if i1 + k < i2 else ""
            prop = b[j1 + k] if j1 + k < j2 else ""
            out.append(ContentMatch(filepath, min(i1 + k, max(i2 - 1, i1)) + 1, orig, prop))
    return out


def scan_content(state: RegexState, rx, replacement) -> list:
    """Changed lines per file, computed with the same whole-file substitution apply uses."""
    matches = []
    for fp in collect_files(state):
        text, _ = safe_read(fp)
        if text is None or not rx.search(text):
            continue
        new_text = rx.sub(replacement, text)
        if new_text != text:
            matches += _changed_lines(str(fp), text, new_text)
    return matches


def apply_content(files: list, rx, replacement, backup: bool = False) -> tuple:
    changed_paths = []
    skipped = errors = 0
    for fp in map(Path, files):
        text, enc = safe_read(fp)
        if text is None:
            skipped += 1
            continue
        new_text = rx.sub(replacement, text)
        if new_text == text:
            continue
        try:
            if backup:
                shutil.copy2(fp, str(fp) + ".bak")
            safe_write(fp, new_text, enc)
            changed_paths.append(str(fp))
        except OSError:
            errors += 1
    return changed_paths, skipped, errors


# --- File rename --------------------------------------------------------------

def scan_renames(state: RegexState, rx, replacement, scope: str) -> list:
    previews = []
    for p in collect_files(state):
        if scope == "stem":
            new_name = rx.sub(replacement, p.stem) + p.suffix
        elif scope == "ext":
            suf = p.suffix.lstrip(".")
            new_name = p.stem + "." + rx.sub(replacement, suf) if suf else p.name
        else:
            new_name = rx.sub(replacement, p.name)
        previews.append(RenamePreview(folder=str(p.parent), original=p.name, proposed=new_name))

    seen: dict = {}
    for i, pv in enumerate(previews):
        if not pv.changed:
            continue
        key = (pv.folder, pv.proposed.lower() if _CI else pv.proposed)
        if key in seen:
            pv.error = "conflict"
            previews[seen[key]].error = "conflict"
        else:
            seen[key] = i
    return previews


def apply_renames(previews: list, backup: bool = False) -> tuple:
    renamed_paths = []
    errors = 0
    for pv in previews:
        if not pv.changed or pv.error or not pv.include:
            continue
        try:
            src, dst = Path(pv.path_original), Path(pv.path_proposed)
            if dst.exists() and not (_CI and src.name.lower() == dst.name.lower()):
                raise FileExistsError("Target already exists: " + dst.name)
            if backup:
                shutil.copy2(src, str(src) + ".bak")
            src.rename(dst)
            renamed_paths.append(str(dst))
        except OSError as e:
            pv.error = str(e)
            errors += 1
    return renamed_paths, errors
