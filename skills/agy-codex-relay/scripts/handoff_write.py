#!/usr/bin/env python3
"""Local relay handoff store. Python 3.10+, standard library only."""
from __future__ import annotations

import argparse
import errno
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timezone

MARKER = ".relay-handoff.json"
BOARD = "HANDOFF_LOG.md"
LOCK = ".handoff.lock"
REGISTRY = "registry.json"
MIGRATING = ".relay-migrating"
MIGRATING_BODY = b"migrate-v1\n"
WRITE_PREFIX = ".handoff-write-"
LOCK_PREFIX = ".handoff-lock-"
FORMAT = "agy-codex-relay-handoff"
PID = r"[A-Za-z][A-Za-z0-9_-]{1,47}"
DEVICE = re.compile(r"(?:CON|CONIN\$|CONOUT\$|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])", re.I)
SPACE = r"[ \t\u3000]"
SUMMARY = {"en": "- Summary: ", "zh": "- 摘要："}


class Invalid(ValueError):
    pass


class Busy(Exception):
    pass


class Committed(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Invalid(message)


def safe_name(name):
    stem = name.split(".", 1)[0].rstrip(" ")
    require(name and not name.endswith((" ", ".")) and ":" not in name
            and not DEVICE.fullmatch(stem), f"Unsafe name: {name!r}")


def kind(path):
    """Never follow an existing link, including a broken symlink or junction."""
    if os.name == "nt":
        # Some reparse tags are resolved by lstat. Check the entry itself first.
        attrs = kernel.GetFileAttributesW(os.fspath(path))
        if attrs == 0xFFFFFFFF:
            error = ctypes.get_last_error()
            if error in (2, 3):
                return None
            raise ctypes.WinError(error)
        require(not attrs & 0x400, f"Link or reparse point: {path}")
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    require(not stat.S_ISLNK(info.st_mode) and not
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
            f"Link or reparse point: {path}")
    if stat.S_ISDIR(info.st_mode):
        return "dir"
    require(stat.S_ISREG(info.st_mode), f"Not a regular file: {path}")
    return "file"


def checked(value):
    raw = os.fspath(value)
    require(raw.strip() and not raw.replace("/", "\\").startswith(("\\\\?\\", "\\\\.\\")),
            "Empty or unsupported path")
    # GetFullPathNameW can silently remove trailing dots and spaces.
    original = Path(raw)
    for name in original.parts:
        if name != original.anchor and name != "..":
            safe_name(name)
    if ".." in original.parts:
        # abspath discards the component before "..". Inspect it before
        # collapsing the path, so a junction cannot change the destination.
        cursor = Path(os.path.abspath(original.anchor or "."))
        for name in original.parts:
            if name == original.anchor:
                continue
            if name == "..":
                require(kind(cursor) != "file", f"Not a directory: {cursor}")
                cursor = cursor.parent
            else:
                cursor /= name
                kind(cursor)
    path = Path(os.path.abspath(raw))
    for component in (*reversed(path.parents), path):
        if component.name:
            safe_name(component.name)
        item = kind(component)
        if component != path:
            require(item != "file", f"Not a directory: {component}")
    return path


def regular(path):
    require(kind(path) == "file", f"Expected file: {path}")
    return path


def cleanup_file(path):
    """A cleanup error must not change the result of a publication."""
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        print(f"Warning: could not remove {path}: {exc}", file=sys.stderr)


def atomic_write(path, data, exclusive=False, temp_prefix=WRITE_PREFIX):
    path = checked(path)
    require(temp_prefix in (WRITE_PREFIX, LOCK_PREFIX), "Invalid temporary prefix")
    tmp = path.with_name(f"{temp_prefix}{os.getpid()}-{uuid.uuid4().hex}.tmp")
    stream = tmp.open("xb")
    try:
        with stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if not exclusive:
            os.replace(tmp, path)
        elif os.name == "nt":
            os.rename(tmp, path)
        else:
            os.link(tmp, path)
    finally:
        cleanup_file(tmp)


if os.name == "nt":
    import ctypes
    from ctypes import wintypes
    import msvcrt

    class OVERLAPPED(ctypes.Structure):
        _fields_ = [("Internal", ctypes.c_size_t),
                    ("InternalHigh", ctypes.c_size_t),
                    ("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD),
                    ("hEvent", wintypes.HANDLE)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetFileAttributesW.argtypes = [wintypes.LPCWSTR]
    kernel.GetFileAttributesW.restype = wintypes.DWORD
    signature = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                 wintypes.DWORD, ctypes.POINTER(OVERLAPPED)]
    kernel.LockFileEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, *signature[1:]]
    kernel.UnlockFileEx.argtypes = signature
    kernel.LockFileEx.restype = kernel.UnlockFileEx.restype = wintypes.BOOL

    def try_lock(fd):
        handle = msvcrt.get_osfhandle(fd)
        # LOCKFILE_EXCLUSIVE_LOCK | LOCKFILE_FAIL_IMMEDIATELY
        if kernel.LockFileEx(handle, 3, 0, 1, 0, ctypes.byref(OVERLAPPED())):
            return True
        error = ctypes.get_last_error()
        if error == 33:
            return False
        raise ctypes.WinError(error)

    def unlock(fd):
        handle = msvcrt.get_osfhandle(fd)
        if not kernel.UnlockFileEx(handle, 0, 1, 0, ctypes.byref(OVERLAPPED())):
            raise ctypes.WinError(ctypes.get_last_error())

else:
    import fcntl

    def try_lock(fd):
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                return False
            raise
        return True

    def unlock(fd):
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextmanager
def exclusive_lock(root, timeout=10.0):
    path = regular(checked(root / "logs" / LOCK))
    deadline = time.monotonic() + timeout
    stream = path.open("r+b", buffering=0)
    try:
        fd = stream.fileno()
        while not try_lock(fd):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Busy(f"Busy: {path}")
            time.sleep(min(0.02, remaining))
            if time.monotonic() >= deadline:
                raise Busy(f"Busy: {path}")
        try:
            require(os.fstat(fd).st_size == 1 and stream.read(1) == b"\n",
                    f"Invalid lock contents: {path}")
            yield
        finally:
            try:
                unlock(fd)
            except OSError as exc:
                # Closing the handle also releases the lock. Preserve any
                # primary failure, especially a committed write with a stale view.
                print(f"Warning: could not unlock {path}: {exc}", file=sys.stderr)
    finally:
        try:
            stream.close()
        except OSError as exc:
            print(f"Warning: could not close {path}: {exc}", file=sys.stderr)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def timestamp(value):
    line(value, "ISO timestamp")
    # fromisoformat accepts *any* single character as the separator.
    require(re.match(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt ]", value), "Expected ISO timestamp")
    # Python 3.10 does not accept a terminal Z.
    parsed = datetime.fromisoformat(value.removesuffix("Z") + "+00:00"
                                    if value.endswith("Z") else value)
    require(parsed.tzinfo is not None, "Timestamp requires a time zone")


def line(value, label):
    require(isinstance(value, str) and value.strip()
            and not re.search(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", value),
            f"Invalid single-line {label}")
    value.encode("utf-8")
    return value


def summary(value):
    value = line(value, "summary").strip()
    require(len(value) <= 160, "Summary exceeds 160 code points")
    return value


def project_id(value):
    require(isinstance(value, str) and re.fullmatch(PID, value),
            f"Invalid project ID: {value!r}")
    safe_name(value)
    return value


def unique_object(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "Duplicate JSON key")
    return obj


def read_json(path):
    try:
        obj = json.loads(regular(path).read_bytes().decode("utf-8"),
                         object_pairs_hook=unique_object)
        require(isinstance(obj, dict), "Expected JSON object")
        return obj
    except (ValueError, RecursionError) as exc:
        raise Invalid(f"{path}: {exc}") from exc


def encoded(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def new_marker(lang):
    return dict(format=FORMAT, format_version=1, schema_version=2,
                instance_id=str(uuid.uuid4()), created_at=now(), language=lang)


def version(obj, field, expected):
    require(type(obj[field]) is int and obj[field] == expected, f"Invalid {field}")


def marker(root):
    obj = read_json(root / MARKER)
    require(obj.keys() == {"format", "format_version", "schema_version", "instance_id",
                           "created_at", "language"} and obj["format"] == FORMAT,
            "Invalid relay marker")
    version(obj, "format_version", 1)
    version(obj, "schema_version", 2)
    identity = obj["instance_id"]
    require(isinstance(identity, str) and str(uuid.UUID(identity)) == identity,
            "Invalid instance_id")
    timestamp(obj["created_at"])
    require(obj["language"] in ("en", "zh"), "Invalid language")
    return obj


def registry(logs, *, legacy=False):
    obj = read_json(logs / REGISTRY)
    keys = {"projects", "archive_files"}
    if not legacy:
        keys.add("schema_version")
    require(obj.keys() == keys and isinstance(obj["projects"], list)
            and isinstance(obj["archive_files"], list), "Invalid registry structure")
    if not legacy:
        version(obj, "schema_version", 2)
    names = set()
    required = {"id", "scope", "status", "status_updated_at"}
    for p in obj["projects"]:
        require(isinstance(p, dict) and p.keys() in (required, required | {"baseline"}),
                "Invalid project fields")
        names.add(project_id(p["id"]).casefold() + ".md")
        line(p["scope"], "scope")
        if "baseline" in p:
            line(p["baseline"], "baseline")
        require(p["status"] in ("active", "archived"), "Invalid status")
        timestamp(p["status_updated_at"])
    for name in obj["archive_files"]:
        require(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_-]+\.[mM][dD]", name),
                f"Invalid archive name: {name!r}")
        safe_name(name)
        names.add(name.casefold())
    require(len(names) == len(obj["projects"]) + len(obj["archive_files"]),
            "Case-insensitive registry name collision")
    return obj


def locate(explicit):
    if explicit is not None:
        return checked(explicit)
    if "RELAY_HANDOFF_ROOT" in os.environ:
        return checked(os.environ["RELAY_HANDOFF_ROOT"])
    cwd = checked(Path.cwd())
    ancestors = (cwd, *cwd.parents)
    limit = 1
    for level, parent in enumerate(ancestors, 1):
        if kind(parent / ".git"):
            limit = level
            break
    for candidate in ancestors[:limit]:
        if kind(candidate / MARKER):
            return candidate
    raise Invalid("No relay marker found. Specify --root.")


@dataclass
class Entry:
    day: str
    description: str
    block: str


@dataclass
class Book:
    header: str
    entries: list[Entry]
    raw: bytes


def outside_fences(lines):
    """Yield nonblank prose lines with offsets, including nested list items."""
    fence = None
    list_columns = []
    for index, text in enumerate(lines):
        expanded = text.expandtabs(4)
        content = expanded.lstrip(" ")
        column = len(expanded) - len(content)
        if fence:
            # A delimiter more than three columns inside the list content
            # is literal code, even when it matches the opening delimiter.
            if column <= closing_limit and fence.fullmatch(content):
                fence = None
            continue
        if not content:
            continue
        while list_columns and column < list_columns[-1]:
            list_columns.pop()
        while match := re.match(r"(?:[-*+]|\d{1,9}[.)]) +", content):
            column += match.end()
            list_columns.append(column)
            content = content[match.end():]
        opening_limit = (list_columns[-1] if list_columns else 0) + 3
        opening = re.match(r"(\x60{3,}|~{3,})(.*)", content) if column <= opening_limit else None
        if opening and not (opening[1][0] == "\x60" and "\x60" in opening[2]):
            token = opening[1]
            fence = re.compile(re.escape(token[0]) + r"{%d,} *" % len(token))
            closing_limit = max(column, opening_limit)
        else:
            yield index, text
    require(fence is None, "Unclosed code fence")


def headings(lines):
    for index, text in outside_fences(lines):
        if re.match(r"^[ \t]*##(?=[ \t\u3000]|$)", text):
            yield index


def title(text, pid):
    cleaned = text.lstrip(" \t")[2:].lstrip(" \t\u3000")
    match = re.fullmatch(r"([0-9]{4}-[0-9]{2}-[0-9]{2})(?:" + SPACE + r"+(.*))?", cleaned)
    require(match, f"Invalid date heading: {text}")
    date.fromisoformat(match[1])
    # Stripping arbitrary Unicode whitespace here would promote a historical
    # title with a nonbreaking space into a tagged entry.
    tail = match[2] or ""
    tag = re.match(r"\[(" + PID + r")\](?=" + SPACE + r"|$)", tail)
    if tag:
        require(tag[1] == pid and tail[tag.end():].strip(),
                f"Expected [{pid}] followed by writer and topic")
    return match[1], bool(tag), tail


def fixed(text):
    return next((prefix for prefix in SUMMARY.values() if text.startswith(prefix)), None)


def summary_count(lines):
    return sum(fixed(text.lstrip()) is not None for _, text in outside_fences(lines))


def normalized(text):
    return text.replace("\r\n", "\n").replace("\r", "\n")


def block(text):
    lines = normalized(text).split("\n")
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


def parse_book(raw, pid, lang):
    text = raw.decode("utf-8")
    # Keep the exact original separators in the header and in the byte suffix.
    parts = re.findall(r"[^\r\n]*(?:\r\n?|\n|$)", text)
    lines = [part.rstrip("\r\n") for part in parts]
    require(lines[0] == "# " + pid, f"Invalid first line in {pid}.md")
    starts = [*headings(lines), len(lines)]
    header = "".join(parts[:starts[0]])
    entries = []
    for start, end in zip(starts, starts[1:]):
        day, tagged, tail = title(lines[start], pid)
        body = lines[start + 1:end]
        first = next((s for s in body if s.strip()), "")
        prefix = fixed(first)
        count = summary_count(body)
        if tagged:
            require(prefix, f"Missing summary in {pid}.md: {day}")
            require(count == 1, f"Duplicate summary: {pid}.md")
            note = summary(first[len(prefix):])
        else:
            require(not count, "Summary on a historical entry")
            note = tail.strip() or ("Historical entry" if lang == "en" else "历史记录")
        entries.append(Entry(day, note, block("\n".join(lines[start:end]))))
    return Book(header, entries, raw)


def submitted(args, lang):
    path = regular(checked(args.entry_file))
    text = block(path.read_bytes().decode("utf-8-sig"))
    lines = text.split("\n")
    require(list(headings(lines)) == [0] and title(lines[0], args.project)[1],
            "Expected exactly one dated heading with [project ID]")
    require(not summary_count(lines[1:]),
            "Use --summary instead of embedding a summary")
    lines.insert(1, SUMMARY[lang] + summary(args.summary))
    return "\n".join(lines)


def new_project(pid, scope, baseline=None):
    obj = dict(id=project_id(pid), scope=line(scope, "scope"),
               status="active", status_updated_at=now())
    if baseline is not None:
        obj["baseline"] = line(baseline, "baseline")
    return obj


def header(p, lang):
    scope, base = ("Scope: ", "Baseline: ") if lang == "en" else ("适用范围：", "基线入口：")
    lines = ["# " + p["id"], "", scope + p["scope"]]
    if "baseline" in p:
        lines.append(base + p["baseline"])
    return ("\n".join(lines) + "\n\n").encode("utf-8")


def escape(value):
    return re.sub(r"([\\|\x60*_\[\]<>~&])", r"\\\1", value)


def render(reg, books, lang):
    en = lang == "en"
    lines = ["# Handoff log" if en else "# 项目交接看板", ""]
    for status, label in (("active", "Active" if en else "进行中"),
                          ("archived", "Archived" if en else "已归档")):
        lines.extend(["## " + label, "",
                      "| Project | Scope | Date | Summary |" if en else
                      "| 项目 | 适用范围 | 日期 | 摘要 |", "| --- | --- | --- | --- |"])
        for p in reg["projects"]:
            if p["status"] != status:
                continue
            pid = p["id"]
            entries = books[pid].entries
            if entries:
                day, note = entries[0].day, entries[0].description
            else:
                day, note = ("None", "No entries yet") if en else ("暂无记录", "暂无记录")
                if "baseline" in p:
                    note += (" (Baseline: " if en else " (基线入口：") + p["baseline"] + ")"
            cells = [f"[{escape(pid)}](logs/{pid}.md)", escape(p["scope"]), day, escape(note)]
            lines.append("| " + " | ".join(cells) + " |")
        lines.append("")
    return ("\n".join(lines) + "\n").encode("utf-8")


def temporary(name, prefix):
    # Never claim arbitrary user files on the strength of a prefix alone.
    return bool(re.fullmatch(re.escape(prefix) + r"[0-9]+-[0-9a-f]+\.tmp", name))


def inventory(directory, *, logs=False):
    """Inspect exact spelling even on case-insensitive file systems."""
    names = set()
    seen = set()
    for path in directory.iterdir():
        name = path.name
        item = kind(path)
        if not item:  # A concurrent publisher removed its temporary file.
            continue
        safe_name(name)
        require(name.casefold() not in seen, f"Case collision: {name}")
        seen.add(name.casefold())
        if not logs and name == "logs":
            require(item == "dir", "Expected logs directory")
        else:
            require(item == "file", f"Unexpected directory: {path}")
        names.add(name)
    return names


def data_names(logs):
    return {s for s in inventory(logs, logs=True)
            if s not in (REGISTRY, LOCK) and not temporary(s, LOCK_PREFIX)
            and not temporary(s, WRITE_PREFIX)}


def read_books(logs, reg, lang, *, partial=False, archives=None):
    names = data_names(logs)
    expected = {p["id"] + ".md" for p in reg["projects"]} | set(reg["archive_files"])
    extra = sorted(names - expected)
    require(not extra, f"Orphan or unknown files: {', '.join(extra)}")
    books = {}
    for name in reg["archive_files"]:
        raw = regular(logs / name).read_bytes()
        raw.decode("utf-8-sig")
        if archives is not None:
            archives[name] = raw
    for p in reg["projects"]:
        pid = p["id"]
        name = pid + ".md"
        if partial and name not in names:
            continue
        require(name in names, f"Missing project: {name}")
        books[pid] = parse_book(regular(logs / name).read_bytes(), pid, lang)
    require(set(reg["archive_files"]) <= names, "Archive spelling mismatch")
    return books


def load_locked(root, lang):
    logs = root / "logs"
    reserved = {s.casefold(): s for s in (MARKER, BOARD, "logs", MIGRATING)}
    for name in os.listdir(root):
        require(reserved.get(name.casefold(), name) == name,
                f"Root name has unexpected casing: {name}")
    # A missing or stale index is repairable. A link must never be published over.
    require(kind(root / BOARD) != "dir", "Expected an index file")
    reg = registry(logs)
    return reg, read_books(logs, reg, lang)


def verify_locked(root, lang):
    reg, books = load_locked(root, lang)
    require(regular(root / BOARD).read_bytes() == render(reg, books, lang),
            "Index out of date. Run rebuild-index.")
    return reg, books


def bootstrap(root):
    root.mkdir(parents=True, exist_ok=True)
    logs = root / "logs"
    logs.mkdir(exist_ok=True)
    require(kind(root) == kind(logs) == "dir", "Invalid store directories")
    lock = logs / LOCK
    if not kind(lock):
        if kind(root / MARKER):
            # Another initializer may have finished between the two probes.
            regular(lock)
            return
        try:
            atomic_write(lock, b"\n", exclusive=True, temp_prefix=LOCK_PREFIX)
        except FileExistsError:
            regular(lock)


def remove_migrating(path):
    if kind(path) == "file" and path.read_bytes() == MIGRATING_BODY:
        cleanup_file(path)


def inspect_init(root, *, locked=True):
    """Preflight checks. When unlocked, never read authoritative data files once lock appears."""
    if not kind(root):
        return None, []
    names = inventory(root)
    logs = root / "logs"
    files = inventory(logs, logs=True) if "logs" in names else set()
    if not locked and (LOCK in files or kind(logs / LOCK)):
        # A concurrent process created the permanent lock; acquire it before
        # reading registry.json or any journal files.
        return None, []
    temps = [root / n for n in names if temporary(n, WRITE_PREFIX)]
    for name in names:
        require(name in ("logs", MARKER, BOARD, MIGRATING) or temporary(name, WRITE_PREFIX),
                f"Unknown file: {name}")
    if MARKER in names:
        require(LOCK in files, "Initialized store missing lock")
    if MIGRATING in names:
        require(regular(root / MIGRATING).read_bytes() == MIGRATING_BODY,
                f"Unknown file: {MIGRATING}")
        require(MARKER in names,
                "Incomplete migration. Retry migrate-v1 in an empty target.")
    if not locked and kind(logs / LOCK):
        return None, []
    reg = registry(logs) if REGISTRY in files else None
    archives = set(reg["archive_files"]) if reg else set()
    for name in files:
        if name in (LOCK, REGISTRY) or temporary(name, LOCK_PREFIX):
            continue
        if temporary(name, WRITE_PREFIX):
            temps.append(logs / name)
        elif name not in archives:
            require(name.endswith(".md"), f"Unknown file: {name}")
            pid = project_id(name[:-3])
            if not locked and kind(logs / LOCK):
                return None, []
            parse_book(regular(logs / name).read_bytes(), pid, "en")
    return reg, temps


def recover_project(pid, book, seed=None):
    values = {}
    for _, text in outside_fences(normalized(book.header).split("\n")):
        for prefix, key in (("Scope: ", "scope"), ("适用范围：", "scope"),
                            ("Baseline: ", "baseline"), ("基线入口：", "baseline")):
            if text.startswith(prefix):
                require(key not in values, f"Ambiguous metadata in {pid}.md")
                values[key] = text[len(prefix):]
    if seed and pid == seed["id"]:
        values.setdefault("scope", seed["scope"])
    require("scope" in values, f"Missing scope in {pid}.md. Supply --project and --scope.")
    return new_project(pid, **values)


def finish(root, reg, books, lang):
    atomic_write(root / BOARD, render(reg, books, lang))
    atomic_write(root / MARKER, encoded(new_marker(lang)), exclusive=True)


def check_identity(root, expected):
    current = marker(root)
    require(all(current[k] == expected[k] for k in ("instance_id", "language")),
            "Relay identity changed while acquiring the lock")


def initialize(args):
    root = checked(args.root)
    require((args.project is None) == (args.scope is None), "Pair --project with --scope")
    seed = new_project(args.project, args.scope) if args.project is not None else None
    expected = marker(root) if kind(root / MARKER) else None
    logs = root / "logs"
    # Only bootstrap needs an unlocked inventory. If the permanent lock
    # exists, another writer may be between the book and registry commits.
    if kind(logs) != "dir" or not kind(logs / LOCK):
        inspect_init(root, locked=False)
        bootstrap(root)
    with exclusive_lock(root, args.lock_timeout):
        if expected:
            check_identity(root, expected)
        reg, temps = inspect_init(root, locked=True)
        if kind(root / MARKER):
            lang = marker(root)["language"]
            reg, _ = verify_locked(root, lang)
            require(args.lang in (None, lang), "Language conflict")
            require(not seed or any(p["id"] == args.project and p["scope"] == args.scope
                                    and p["status"] == "active" for p in reg["projects"]),
                    "Project conflict. Use create for new projects.")
            remove_migrating(root / MIGRATING)
            return "already_initialized"

        lang = args.lang or "en"
        names = data_names(logs)
        partial = bool(reg or names or kind(root / BOARD) or temps)
        require(not partial or args.recover, "Incomplete store. Run init --recover.")
        if reg is None:
            projects = []
            for name in sorted(names):
                pid = name[:-3]
                book = parse_book((logs / name).read_bytes(), pid, lang)
                projects.append(recover_project(pid, book, seed))
            if seed and not projects:
                projects.append(seed)
            reg = dict(schema_version=2, projects=projects, archive_files=[])
        require(not seed or any(p["id"] == args.project and p["scope"] == args.scope
                                and p["status"] == "active" for p in reg["projects"]),
                "Recovery project conflict")
        books = read_books(logs, reg, lang, partial=True)
        for tmp in temps:
            tmp.unlink()
        if not kind(logs / REGISTRY):
            atomic_write(logs / REGISTRY, encoded(reg), exclusive=True)
        for p in reg["projects"]:
            pid = p["id"]
            if pid not in books:
                raw = header(p, lang)
                books[pid] = parse_book(raw, pid, lang)
                atomic_write(logs / (pid + ".md"), raw, exclusive=True)
        finish(root, reg, books, lang)
        return "recovered" if partial else "initialized"


def migrate(args):
    source, target = checked(args.source), checked(args.target)
    require(source != target and source not in target.parents and target not in source.parents,
            "Source and target overlap")
    require(kind(source) == "dir" and not kind(source / MARKER), "Expected a v1 source")
    require(not kind(target) or not any(target.iterdir()), "Target must be empty")
    # samefile also detects alternate spellings on case-insensitive volumes.
    for ancestor in (target, *target.parents):
        if kind(ancestor):
            require(not source.samefile(ancestor), "Source and target overlap")
    old = checked(source / "logs")
    lang = args.lang or "en"
    reg = registry(old, legacy=True)
    archives = {}
    books = read_books(old, reg, lang, archives=archives)
    reg["schema_version"] = 2
    target.mkdir(parents=True, exist_ok=True)
    require(kind(target) == "dir" and not any(target.iterdir()), "Target must be empty")
    # Claim the empty target before even creating logs. An interrupted
    # migration must never be mistaken for an incomplete blank init.
    pending = target / MIGRATING
    atomic_write(pending, MIGRATING_BODY, exclusive=True)
    logs = target / "logs"
    if kind(target / MARKER):
        # A competing initializer finished before our exclusive claim.
        remove_migrating(pending)
        raise Invalid("Target already initialized")
    bootstrap(target)
    with exclusive_lock(target, args.lock_timeout):
        if inventory(target) != {"logs", MIGRATING} or inventory(logs, logs=True) != {LOCK}:
            # No migration data has been published. Leave the winner intact.
            remove_migrating(pending)
            raise Invalid("Target changed")
        atomic_write(logs / REGISTRY, encoded(reg), exclusive=True)
        for pid, book in books.items():
            atomic_write(logs / (pid + ".md"), book.raw, exclusive=True)
        for name, data in archives.items():
            atomic_write(logs / name, data, exclusive=True)
        atomic_write(target / BOARD, render(reg, books, lang), exclusive=True)
        atomic_write(target / MARKER, encoded(new_marker(lang)), exclusive=True)
        remove_migrating(pending)
    return "migrated"


def update_locked(root, args, lang, reg, books):
    command = args.command
    pid = project_id(args.project)
    logs = root / "logs"
    path = logs / (pid + ".md")
    project = next((p for p in reg["projects"] if p["id"] == pid), None)
    result = "already_present"
    changed = False
    if command == "create":
        names = [*reg["archive_files"], *(key + ".md" for key in books)]
        require(all(name.casefold() != path.name.casefold() for name in names),
                "Name already registered")
        project = new_project(pid, args.scope, args.baseline)
        raw = header(project, lang)
        if args.entry_file is not None:
            raw += (submitted(args, lang) + "\n").encode("utf-8")
        books[pid] = parse_book(raw, pid, lang)
        reg["projects"].append(project)
        atomic_write(path, raw, exclusive=True)
        atomic_write(logs / REGISTRY, encoded(reg))
        result, changed = "created", True
    else:
        require(project is not None, f"Unknown project: {pid}")
        if command == "add":
            require(project["status"] == "active", "Project is archived. Run reopen first.")
            book = books[pid]
            entry = submitted(args, lang)
            if not any(e.block == entry for e in book.entries):
                prefix = book.header.encode("utf-8")
                gap = b"" if prefix.endswith((b"\n", b"\r")) else b"\n"
                raw = prefix + gap + (entry + "\n\n").encode("utf-8") + book.raw[len(prefix):]
                books[pid] = parse_book(raw, pid, lang)
                atomic_write(path, raw)
                result, changed = "added", True
        else:
            status = "active" if command == "reopen" else "archived"
            if project["status"] == status:
                return "already_" + status
            project.update(status=status, status_updated_at=now())
            atomic_write(logs / REGISTRY, encoded(reg))
            result, changed = status, True
    try:
        atomic_write(root / BOARD, render(reg, books, lang))
    except (OSError, ValueError) as exc:
        if changed:
            raise Committed(f"Committed. Run rebuild-index: {exc}") from exc
        raise
    return result


def list_json(reg, books):
    rows = []
    for project in reg["projects"]:
        pid = project["id"]
        entries = books[pid].entries
        row = {key: project[key] for key in ("id", "status", "scope", "baseline")
               if key in project}
        row.update(path=f"logs/{pid}.md",
                   latest_date=entries[0].day if entries else None,
                   summary=entries[0].description if entries else None)
        rows.append(row)
    return json.dumps(rows, ensure_ascii=False, indent=2)


def run(args):
    require(math.isfinite(args.lock_timeout) and args.lock_timeout > 0,
            "Expected a positive finite lock timeout")
    if args.command == "init":
        return initialize(args)
    if args.command == "migrate-v1":
        return migrate(args)
    root = locate(args.root)
    expected = marker(root)
    lang = expected["language"]
    with exclusive_lock(root, args.lock_timeout):
        check_identity(root, expected)
        if args.command == "verify":
            verify_locked(root, lang)
            return "verified"
        reg, books = load_locked(root, lang)
        if args.command == "list":
            if args.json:
                return list_json(reg, books)
            return "\n".join(f"{p['id']}\t{p['status']}\t{p['scope']}" for p in reg["projects"])
        if args.command == "rebuild-index":
            atomic_write(root / BOARD, render(reg, books, lang))
            return "rebuilt"
        return update_locked(root, args, lang, reg, books)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Invalid(message)


def parser():
    cli = Parser(allow_abbrev=False, description=__doc__)
    cli.add_argument("--lock-timeout", type=float, default=10.0)
    cli.add_argument("--root", dest="global_root")
    commands = cli.add_subparsers(dest="command", required=True)
    for name in ("init", "migrate-v1", "list", "verify", "rebuild-index",
                 "add", "create", "archive", "reopen"):
        cmd = commands.add_parser(name, allow_abbrev=False)
        cmd.add_argument("--lock-timeout", type=float, default=argparse.SUPPRESS)
        if name == "migrate-v1":
            cmd.add_argument("--source", required=True)
            cmd.add_argument("--target", required=True)
        else:
            cmd.add_argument("--root")
        if name in ("init", "migrate-v1"):
            cmd.add_argument("--lang", choices=("en", "zh"))
        if name == "init":
            cmd.add_argument("--recover", action="store_true")
        if name == "list":
            cmd.add_argument("--json", action="store_true",
                             help="Use relative paths and null date/summary for empty projects")
        if name in ("init", "create", "add", "archive", "reopen"):
            cmd.add_argument("--project", required=name != "init")
        if name in ("init", "create"):
            cmd.add_argument("--scope", required=name == "create")
        if name == "create":
            cmd.add_argument("--baseline")
        if name in ("add", "create"):
            cmd.add_argument("--entry-file", required=name == "add")
            cmd.add_argument("--summary", required=name == "add")
    return cli


def main(argv=None):
    try:
        args = parser().parse_args(argv)
        if args.global_root is not None:
            require(args.command != "migrate-v1" and args.root is None, "Unexpected --root")
            args.root = args.global_root
        if args.command == "init":
            require(args.root is not None, "init requires --root")
        if args.command == "create":
            require((args.entry_file is None) == (args.summary is None),
                    "Pair --entry-file with --summary")
        result = run(args)
        if result:
            print(result)
        return 0
    except Busy as exc:
        print(exc, file=sys.stderr)
        return 4
    except Committed as exc:
        print(exc, file=sys.stderr)
        return 3
    except (ValueError, OSError, OverflowError, RecursionError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    for output in (sys.stdout, sys.stderr):
        output.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.exit(main())
