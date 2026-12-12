"""Privacy checks for the release tree. Never print matched content."""
from __future__ import annotations

import os
from pathlib import Path
import re
import stat
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
M1_FILES = (
    "skills/agy-codex-relay/scripts/handoff_write.py",
    "tests/test_handoff_write.py",
    "tests/test_sanitization.py",
    ".github/workflows/ci.yml",
    ".gitignore",
)
PATTERNS = {
    "user directory": re.compile(
        r"(?i)(?:[a-z]:[\\/]+(?:users|documents and settings)[\\/]+|"
        r"/(?:home|users)/|file:/+(?:home|users)/)[^/\\\s]+"),
    "email": re.compile(r"[\w.+%-]{1,64}@[\w.-]{1,253}\.[a-zA-Z]{2,63}\b"),
    "credential": re.compile(
        r"(?:gh[pousr]_|github_pat_|glpat-|sk-|AIza|xox[baprs]-)[A-Za-z0-9_-]{16,}"
        r"|(?:AKIA|ASIA)[A-Z0-9]{16}\b"
        r"|-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"
        r"|(?i:\bbearer\s+[A-Za-z0-9._~+/-]{16,})"),
}


def issues(data):
    candidates = []
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        candidates.append(data.decode("utf-16", errors="replace"))
    else:
        # Keep scanning the rest of a file even if one byte is malformed.
        candidates.append(data.decode("utf-8-sig", errors="replace"))
        if b"\x00" in data:
            # Also scan BOM-less UTF-16LE / UTF-16BE text files.
            even = data[:len(data) - (len(data) % 2)]
            if even:
                candidates.append(even.decode("utf-16-le", errors="replace"))
                candidates.append(even.decode("utf-16-be", errors="replace"))
    found = set()
    for text in candidates:
        for label, pattern in PATTERNS.items():
            if pattern.search(text):
                found.add(label)
    return found


def file_mode(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise AssertionError("Refusing link in release tree")
    return info.st_mode


def release_files(directory):
    for path in directory.iterdir():
        if path.name == ".git":
            continue
        mode = file_mode(path)
        if stat.S_ISDIR(mode):
            yield from release_files(path)
        elif stat.S_ISREG(mode):
            if path.parent.name == "__pycache__" and path.suffix in (".pyc", ".pyo"):
                continue
            yield path
        else:
            raise AssertionError("Unexpected special file in release tree")


def scoped_files():
    # Restricted local runs may only inspect the five M1 deliverables.
    # The default and all GitHub Actions runs always scan the full tree.
    if not os.environ.get("GITHUB_ACTIONS") and os.environ.get("RELAY_TEST_M1_ONLY") == "1":
        for name in M1_FILES:
            path = ROOT
            for part in Path(name).parts:
                path /= part
                file_mode(path)
            yield path
    else:
        yield from release_files(ROOT)


class SanitizationTests(unittest.TestCase):
    def test_ci_timeout_and_migration_exclusion(self):
        workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        self.assertRegex(workflow, r"(?m)^    timeout-minutes: 10$")
        ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn(".relay-migrating", ignored)

    def test_cache_directory_is_excluded(self):
        with tempfile.TemporaryDirectory(dir=ROOT, prefix=".relay-test-") as tmp:
            base = Path(tmp)
            cache = base / "scripts" / "__pycache__"
            cache.mkdir(parents=True)
            (cache / "module.pyc").write_bytes(b"cache")
            (cache / "module.pyo").write_bytes(b"cache")
            stray = cache / "notes.txt"
            stray.write_text("plain text inside pycache must still be scanned\n", encoding="utf-8")
            module = cache.parent / "module.py"
            module.touch()
            self.assertEqual(set(release_files(base)), {module, stray})

    def test_release_tree(self):
        problems = []
        count = 0
        for path in scoped_files():
            count += 1
            relative = path.relative_to(ROOT).as_posix()
            name_issues = issues(relative.encode("utf-8"))
            labels = issues(path.read_bytes()) | name_issues
            if labels:
                display = "<redacted>" if name_issues else relative
                problems.append(f"{display}: {', '.join(sorted(labels))}")
        self.assertGreaterEqual(count, len(M1_FILES))
        self.assertFalse(problems, "\n".join(problems))

    def test_synthetic_examples(self):
        for example, label in [
            ("Q:" + "\\Users\\" + "sample", "user directory"),
            ("/" + "home/" + "sample", "user directory"),
            ("/" + "Users/" + "sample", "user directory"),
            ("sample" + "@" + "example.invalid", "email"),
            ("ghp_" + "a" * 36, "credential"),
            ("glpat-" + "d" * 20, "credential"),
            ("sk-" + "b" * 36, "credential"),
            ("Bearer " + "c" * 30, "credential"),
        ]:
            for encoding in ("utf-8", "utf-16", "utf-16-le", "utf-16-be"):
                self.assertIn(label, issues(example.encode(encoding)))
        self.assertFalse(issues(b"actions/checkout@v4\n"))


if __name__ == "__main__":
    unittest.main()
