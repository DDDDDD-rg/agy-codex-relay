"""Synthetic stores only. All fixtures are isolated under the checkout."""
from __future__ import annotations

from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import json
import os
from pathlib import Path
from queue import Queue
import shutil
import subprocess
import sys
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills" / "agy-codex-relay" / "scripts" / "handoff_write.py"
sys.path.insert(0, str(SCRIPT.parent))
import handoff_write as h
sys.path.pop(0)

SEED = ("--project", "Demo", "--scope", "Example")
TITLE = "## 2026-12-12　[Demo]　Writer → Reviewer (topic)"
READY = """
import sys
sys.path.insert(0, sys.argv[1])
import handoff_write as h
"""
HOLD = READY + """
with h.exclusive_lock(h.Path(sys.argv[2])):
    print('locked', flush=True)
    sys.stdin.readline()
"""
GATE = READY + """
print('ready', flush=True)
sys.stdin.readline()
sys.exit(h.main(sys.argv[2:]))
"""


def snapshot(folder):
    return {p.relative_to(folder): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in folder.rglob("*") if p.is_file()}


def dump(path, data):
    path.write_bytes(h.encoded(data))


class RelayTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix=".relay-test-", dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "store"
        self.logs = self.root / "logs"
        self.reg = self.logs / h.REGISTRY
        self.mark = self.root / h.MARKER
        self.lock = self.logs / h.LOCK
        self.board = self.root / h.BOARD
        self.book = self.logs / "Demo.md"
        self.entry = self.base / "entry.md"
        self.entry.write_bytes(TITLE.encode())
        self.add = ("add", "--project", "Demo", "--entry-file", self.entry, "--summary", "note")

    def call(self, *args, code=0, root=True):
        argv = list(map(str, args))
        if root:
            argv += ["--root", str(self.root)]
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = h.main(argv)
        self.last_stderr = err.getvalue()
        self.assertEqual(result, code, f"{argv}: {out.getvalue()} {err.getvalue()}")
        return (err if code else out).getvalue().strip()

    def child(self, program, *args):
        p = subprocess.Popen([sys.executable, "-B", "-c", program, str(SCRIPT.parent),
                              *map(str, args)], cwd=self.base, stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        def cleanup():
            if p.poll() is None:
                p.kill()
            p.communicate(timeout=15)
        self.addCleanup(cleanup)
        return p

    def signal(self, proc, expected):
        q = Queue()
        Thread(target=lambda: q.put(proc.stdout.readline()), daemon=True).start()
        self.assertEqual(q.get(timeout=20).rstrip(b"\r\n"), expected)

    def race(self, commands):
        workers = [self.child(GATE, *args, "--root", self.root) for args in commands]
        for p in workers:
            self.signal(p, b"ready")
        for p in workers:
            p.stdin.write(b"go\n")
            p.stdin.flush()
        outputs = []
        for p in workers:
            out, err = p.communicate(timeout=30)
            self.assertEqual(p.returncode, 0, err)
            outputs.append(out.strip())
        return outputs

    def test_busy_kill_and_reacquire(self):
        self.call("init", *SEED)
        holder = self.child(HOLD, self.root)
        self.signal(holder, b"locked")
        for command in [("verify",), ("list",), self.add, ("archive", "--project", "Demo"),
                        ("rebuild-index",), ("init",)]:
            self.assertIn("Busy", self.call(*command, "--lock-timeout", ".05", code=4))
        holder.kill()
        holder.wait(timeout=10)
        self.call(*self.add, "--lock-timeout", "1")
        self.call("verify")

    def test_concurrent_init(self):
        outputs = self.race([("init", *SEED)] * 5)
        self.assertEqual(outputs.count(b"initialized"), 1)
        self.assertEqual(outputs.count(b"already_initialized"), 4)
        self.call("verify")

    def test_lock_timeout_after_sleep_never_retries(self):
        self.call("init")
        for wake in (11.0, 11.1):
            with patch.object(h.time, "monotonic", side_effect=[10.0, 10.99, wake]), \
                    patch.object(h.time, "sleep") as sleep, \
                    patch.object(h, "try_lock", side_effect=[False, True]) as attempt:
                self.call("verify", "--lock-timeout", "1", code=4)
                sleep.assert_called_once()
                attempt.assert_called_once()

    def test_temp_cleanup_warning_preserves_success(self):
        self.call("init", *SEED)
        original = Path.unlink
        def fail_cleanup(path, *args, **kwargs):
            if path.name.startswith(h.WRITE_PREFIX):
                raise PermissionError("temp cleanup failed")
            return original(path, *args, **kwargs)
        with patch.object(Path, "unlink", fail_cleanup):
            self.assertEqual(self.call(*self.add), "added")
            self.assertIn("Warning", self.last_stderr)
            self.assertIn("temp cleanup failed", self.last_stderr)
        self.call("verify")

    def test_unlock_warning_preserves_committed(self):
        self.call("init", *SEED)
        publish = h.atomic_write
        def fail_view(path, *args, **kwargs):
            if path == self.board:
                raise OSError("index blocked")
            publish(path, *args, **kwargs)
        with patch.object(h, "atomic_write", side_effect=fail_view), \
                patch.object(h, "unlock", side_effect=OSError("unlock failed")):
            message = self.call(*self.add, code=3)
        for expected in ("Warning", "unlock failed", "Committed", "index blocked"):
            self.assertIn(expected, message)
        self.assertIn(b"- Summary: note", self.book.read_bytes())
        self.call("rebuild-index")
        self.call("verify")

    def test_writers_and_verifiers(self):
        self.call("init", *SEED)
        commands = []
        for index in range(4):
            path = self.base / f"{index}.md"
            path.write_bytes((TITLE + f"\nbody-{index}").encode())
            commands.extend([("add", "--project", "Demo", "--entry-file", path,
                              "--summary", "note"), ("verify",)])
        outputs = self.race(commands + [commands[0]])
        self.assertEqual(outputs.count(b"added"), 4)
        self.assertEqual(outputs.count(b"already_present"), 1)
        self.assertEqual(outputs.count(b"verified"), 4)
        for index in range(4):
            self.assertEqual(self.book.read_bytes().count(f"body-{index}".encode()), 1)
        self.call("verify")

    def test_os_lock_error_is_not_busy(self):
        self.call("init")
        with patch.object(h, "try_lock", side_effect=PermissionError("denied")):
            self.assertIn("denied", self.call("verify", code=1))
        if os.name == "nt":
            with patch.object(h.kernel, "LockFileEx", return_value=0), \
                    patch.object(h.ctypes, "get_last_error", return_value=32):
                self.call("verify", code=1)
        else:
            with patch.object(h.fcntl, "flock", side_effect=PermissionError(13, "denied")):
                self.call("verify", code=1)

    def test_missing_and_bad_lock_never_repaired(self):
        self.call("init")
        self.lock.unlink()
        for value in (None, b"", b"x", b"\r\n", b"\n\n"):
            if value is not None:
                self.lock.write_bytes(value)
            before = snapshot(self.root)
            self.call("init", "--recover", code=1)
            self.call("verify", code=1)
            self.assertEqual(snapshot(self.root), before)

    def test_init_empty_logs_and_lock_only(self):
        self.logs.mkdir(parents=True)
        self.assertEqual(self.call("init"), "initialized")
        self.root = self.base / "second"
        h.bootstrap(self.root)
        lock = self.root / "logs" / h.LOCK
        original = lock.stat()
        self.assertEqual(self.call("init", "--recover"), "initialized")
        self.assertTrue(os.path.samestat(original, lock.stat()))
        self.assertEqual(lock.read_bytes(), b"\n")

    def test_init_interrupted_before_each_publish(self):
        real = h.atomic_write
        for i, fail in enumerate([h.LOCK, h.REGISTRY, "Demo.md", h.BOARD, h.MARKER]):
            with self.subTest(fail=fail):
                self.root = self.base / str(i)
                def interrupted(path, *args, **kwargs):
                    if path.name == fail:
                        raise OSError("interrupted")
                    real(path, *args, **kwargs)
                with patch.object(h, "atomic_write", side_effect=interrupted):
                    self.call("init", *SEED, code=1)
                self.assertFalse((self.root / h.MARKER).exists())
                if i < 2:
                    self.assertEqual(self.call("init", *SEED), "initialized")
                else:
                    before = snapshot(self.root)
                    self.assertIn("--recover", self.call("init", *SEED, code=1))
                    self.assertEqual(snapshot(self.root), before)
                    self.assertEqual(self.call("init", "--recover"), "recovered")
                    for name, value in before.items():
                        if name.name != h.BOARD:
                            self.assertEqual(snapshot(self.root)[name], value)
                self.call("verify")
                self.assertIn("Demo", self.call("list"))

    def test_init_recovery_temp_files_and_orphan(self):
        self.logs.mkdir(parents=True)
        boot = self.logs / ".handoff-lock-7-abc.tmp"
        boot.write_bytes(b"\n")
        temps = [parent / ".handoff-write-9-abc.tmp" for parent in (self.root, self.logs)]
        for path in temps:
            path.write_bytes(b"unfinished")
        self.call("init", code=1)
        self.assertEqual(self.call("init", "--recover"), "recovered")
        self.assertTrue(boot.exists())
        self.assertFalse(any(p.exists() for p in temps))
        self.mark.unlink()
        self.reg.unlink()
        raw = b"# Demo\r\nScope: example\r\n## 2020-01-01\r\n"
        self.book.write_bytes(raw)
        self.call("init", "--recover")
        self.assertEqual(self.book.read_bytes(), raw)
        self.call("verify")

    def test_init_conflicts_and_idempotence(self):
        self.call("init", *SEED, "--lang", "zh")
        before = snapshot(self.root)
        self.assertEqual(self.call("init", *SEED), "already_initialized")
        for args in [("--lang", "en"), ("--project", "New", "--scope", "x"),
                     ("--project", "Demo", "--scope", "other")]:
            self.call("init", "--recover", *args, code=1)
        self.assertEqual(snapshot(self.root), before)
        self.call("archive", "--project", "Demo")
        self.call("init", *SEED, code=1)

    def test_recovery_preserves_metadata_and_rejects_conflict(self):
        self.logs.mkdir(parents=True)
        self.lock.write_bytes(b"\n")
        self.book.write_bytes(b"# Demo\nScope: Example\nBaseline: recorded\n")
        before = snapshot(self.root)
        self.call("init", "--recover", "--project", "Demo", "--scope", "different", code=1)
        self.assertEqual(before, snapshot(self.root))
        self.call("init", "--recover", *SEED)
        self.assertEqual(h.registry(self.logs)["projects"][0]["baseline"], "recorded")
        self.call("verify")

    def test_recovery_ignores_fenced_metadata(self):
        self.logs.mkdir(parents=True)
        self.book.write_bytes(("# Demo\n- ~~~text\nScope: fake\n基线入口：fake\n"
                               "  ~~~\n适用范围：actual\nBaseline: first\n").encode())
        self.call("init", "--recover")
        project = h.registry(self.logs)["projects"][0]
        self.assertEqual((project["scope"], project["baseline"]), ("actual", "first"))
        self.call("verify")

    def test_fenced_summaries_and_indented_duplicates(self):
        self.call("init", *SEED)
        examples = "\n1. \x60\x60\x60md\n- Summary: sample\n- 摘要：示例\n   \x60\x60\x60\n"
        self.entry.write_bytes((TITLE + examples).encode())
        self.assertEqual(self.call(*self.add), "added")
        self.assertEqual(self.call(*self.add), "already_present")
        self.call("verify")
        entry = self.book.read_bytes()
        for prefix in h.SUMMARY.values():
            duplicate = ("  " + prefix + "duplicate\n").encode()
            self.entry.write_bytes((TITLE + examples).encode() + duplicate)
            self.call(*self.add, code=1)
            self.book.write_bytes(entry + duplicate)
            self.call("verify", code=1)
            self.book.write_bytes(entry)
        self.book.write_bytes(("# Demo\n## 2025-01-01 history" + examples).encode())
        self.call("rebuild-index")
        self.call("verify")

    def test_title_preserves_unrecognized_whitespace(self):
        self.call("init", *SEED)
        for sep in ("\u00a0", " \u00a0", "\t\u00a0 ", "\u3000\u00a0"):
            text = "## 2026-01-01" + sep + "[Demo] writer"
            self.entry.write_bytes(text.encode())
            self.call(*self.add, code=1)
        _, tagged, tail = h.title("## 2026-01-01 \u00a0[Demo] writer  ", "Demo")
        self.assertFalse(tagged)
        self.assertEqual(tail, "\u00a0[Demo] writer  ")
        self.assertTrue(h.title("## 2026-01-01 \t\u3000[Demo] writer", "Demo")[1])

    def test_initialized_store_checks_data_only_after_lock(self):
        self.call("init", *SEED)
        holder = self.child(HOLD, self.root)
        self.signal(holder, b"locked")
        with patch.object(h, "registry", side_effect=AssertionError("premature read")):
            self.call("init", "--lock-timeout", ".05", code=4)

    def test_normalization_cannot_hide_link(self):
        link = self.base / "link"
        link.mkdir()
        original = Path.lstat
        fake = type("Info", (), {"st_mode": h.stat.S_IFLNK})
        def metadata(path):
            return fake if path == link else original(path)
        with patch.object(Path, "lstat", metadata):
            self.call("init", "--root", link / ".." / "store", root=False, code=1)
        self.assertFalse(self.root.exists())

    def test_unsafe_timestamp_separator(self):
        self.call("init")
        original = h.marker(self.root)
        for separator in ("\n", "\x00", "X"):
            dump(self.mark, {**original, "created_at": "2026-01-02" + separator + "12:34:00+00:00"})
            self.call("verify", code=1)

    def test_unknown_or_corrupt_before_bootstrap(self):
        self.logs.mkdir(parents=True)
        for path, data in [(self.root / "notes.md", b"unrelated"),
                           (self.logs / "notes.md", b"# another"),
                           (self.logs / "extra.txt", b""),
                           (self.book, b"# Demo\n## bad"),
                           (self.reg, b"{")]:
            path.write_bytes(data)
            before = snapshot(self.root)
            self.call("init", "--recover", code=1)
            self.assertEqual(snapshot(self.root), before)
            path.unlink()
        self.call("init")
        (self.logs / "unused.md").write_bytes(b"# unused\n")
        before = snapshot(self.root)
        self.assertIn("unused.md", self.call("verify", code=1))
        self.call("init", "--recover", code=1)
        self.assertEqual(snapshot(self.root), before)

    def test_recovery_never_deletes_temp_lookalikes(self):
        self.logs.mkdir(parents=True)
        for path in (self.root / ".handoff-write-notes.tmp",
                     self.logs / ".handoff-write-other.tmp"):
            path.write_bytes(b"unrelated")
            before = snapshot(self.root)
            self.call("init", "--recover", code=1)
            self.assertEqual(snapshot(self.root), before)
            path.unlink()

    def test_root_case_collisions_are_not_overwritten(self):
        self.call("init", *SEED)
        self.board.rename(self.root / h.BOARD.lower())
        before = snapshot(self.root)
        self.call("verify", code=1)
        self.call("rebuild-index", code=1)
        self.assertEqual(snapshot(self.root), before)

    def test_exclusive_publication_and_cleanup(self):
        before = self.entry.read_bytes()
        with self.assertRaises(FileExistsError):
            h.atomic_write(self.entry, b"new", exclusive=True)
        with patch.object(h.os, "fsync", side_effect=OSError("flush failed")):
            with self.assertRaises(OSError):
                h.atomic_write(self.entry, b"new")
        self.assertEqual(self.entry.read_bytes(), before)
        self.assertEqual(list(self.base.iterdir()), [self.entry])

    def test_create_crash_and_committed(self):
        self.call("init")
        real = h.atomic_write
        fail = self.reg
        def interrupted(path, *args, **kwargs):
            if path == fail:
                raise PermissionError("blocked")
            real(path, *args, **kwargs)
        create = ("create", "--scope", "scope", *self.add[1:])
        with patch.object(h, "atomic_write", side_effect=interrupted):
            self.call(*create, code=1)
            self.assertIn("Demo.md", self.call("verify", code=1))
            self.assertTrue(self.book.exists())
            self.book.unlink()
            fail = self.board
            self.assertIn("Committed", self.call(*create, code=3))
            self.call("verify", code=1)
            self.call(*self.add, code=1)
        self.call("rebuild-index")
        self.call("verify")
        self.assertEqual(self.book.read_bytes().count(b"- Summary:"), 1)

    def test_rebuild_index_skips_bad_view_only(self):
        self.call("init", *SEED)
        expected = self.board.read_bytes()
        for bad in (None, b"\xff", b"stale"):
            self.board.unlink()
            if bad is not None:
                self.board.write_bytes(bad)
            self.call("verify", code=1)
            self.call("rebuild-index")
            self.assertEqual(self.board.read_bytes(), expected)
        self.book.write_bytes(b"damaged")
        self.call("rebuild-index", code=1)

    def test_symlink_target_and_ancestor(self):
        self.call("init", *SEED)
        link = self.base / "alias"
        try:
            link.symlink_to(self.root, target_is_directory=True)
        except OSError as exc:
            if isinstance(exc, PermissionError) or getattr(exc, "winerror", None) in (5, 1314):
                self.skipTest(f"Symlink creation denied: {exc.strerror}")
            raise
        self.call("init", "--root", link / "new", root=False, code=1)
        self.assertFalse((self.root / "new").exists())
        self.board.unlink()
        self.board.symlink_to(self.entry)
        self.call("rebuild-index", code=1)
        self.assertEqual(self.entry.read_bytes(), TITLE.encode())
        self.board.unlink()
        self.book.unlink()
        self.book.symlink_to(self.entry)
        self.call(*self.add, code=1)
        self.mark.unlink()
        self.mark.symlink_to(self.entry)
        self.call("verify", code=1)

    @unittest.skipUnless(os.name == "nt", "Windows junction")
    def test_real_junction(self):
        import _winapi
        self.call("init")
        link = self.base / "junction"
        try:
            _winapi.CreateJunction(str(self.root), str(link))
        except OSError as exc:
            if exc.winerror in (5, 1314):
                self.skipTest(f"Junction creation denied: {exc.strerror}")
            raise
        self.addCleanup(link.rmdir)
        msg = self.call("init", "--root", link / "new", root=False, code=1)
        self.assertIn("Link or reparse", msg)
        self.assertFalse((self.root / "new").exists())

    @unittest.skipUnless(os.name == "nt", "Windows GetFileAttributesW")
    def test_windows_attributes_before_lstat(self):
        with patch.object(h.kernel, "GetFileAttributesW", return_value=0x410), \
                patch.object(Path, "lstat", side_effect=AssertionError("followed reparse point")):
            with self.assertRaises(h.Invalid):
                h.kind(self.base)
        with patch.object(h.kernel, "GetFileAttributesW", return_value=0xFFFFFFFF):
            for error in (2, 3, 5, 32, 123):
                with patch.object(h.ctypes, "get_last_error", return_value=error):
                    if error in (2, 3):
                        self.assertIsNone(h.kind(self.base))
                    else:
                        with self.assertRaises(OSError) as raised:
                            h.kind(self.base)
                        self.assertEqual(raised.exception.winerror, error)

    def test_link_metadata_on_each_protected_file(self):
        self.call("init", *SEED)
        original = Path.lstat
        fake = type("Info", (), {"st_mode": h.stat.S_IFLNK})
        for target in (self.mark, self.book, self.reg, self.board, self.lock, self.entry):
            def metadata(path):
                return fake if path == target else original(path)
            with patch.object(Path, "lstat", metadata):
                if target == self.entry:
                    self.call(*self.add, code=1)
                else:
                    self.call("verify", code=1)

    def test_reparse_attribute(self):
        fake = type("Info", (), {"st_mode": h.stat.S_IFDIR, "st_file_attributes": 1024})
        with patch.object(Path, "lstat", return_value=fake):
            with self.assertRaises(h.Invalid):
                h.checked(self.base)

    def test_marker_changed_after_lock(self):
        self.call("init", *SEED)
        original = h.marker(self.root)
        real = h.try_lock
        for field, value in [("instance_id", str(uuid.uuid4())), ("language", "zh")]:
            dump(self.mark, original)
            def switch(fd):
                acquired = real(fd)
                dump(self.mark, {**original, field: value})
                return acquired
            with patch.object(h, "try_lock", side_effect=switch):
                self.assertIn("identity", self.call(*self.add, code=1))
        self.assertNotIn(b"Summary", self.book.read_bytes())

    def test_discovery_and_precedence(self):
        self.call("init")
        nested = self.root / "sub"
        cwd = nested / "work"
        cwd.mkdir(parents=True)
        git = self.root / ".git"
        git.write_bytes(b"")
        with patch.object(Path, "cwd", return_value=cwd), patch.dict(os.environ):
            os.environ.pop("RELAY_HANDOFF_ROOT", None)
            self.assertEqual(h.locate(None), self.root)
            (nested / h.MARKER).write_bytes(b"bad")
            self.call("verify", root=False, code=1)
            self.assertEqual(h.locate(None), nested)
            os.environ["RELAY_HANDOFF_ROOT"] = str(self.root)
            self.call("verify", root=False)
            self.call("verify", "--root", cwd, root=False, code=1)
            os.environ["RELAY_HANDOFF_ROOT"] = "  "
            self.call("verify", root=False, code=1)
            self.call("verify")
            del os.environ["RELAY_HANDOFF_ROOT"]
            (nested / h.MARKER).unlink()
            (nested / ".git").mkdir()
            self.call("verify", root=False, code=1)
            # Simulate a filesystem with no repository above the synthetic CWD.
            with patch.object(h, "kind", return_value=None):
                with self.assertRaises(h.Invalid):
                    h.locate(None)

    def test_cli_errors(self):
        for value in ("nan", "inf", "-1", "0", "oops"):
            self.call("init", "--lock-timeout", value, code=1)
        for command in [("init", "--scope", "x"), ("init", "--project", "Demo"),
                        ("init", "--lang", "xx"), ("unknown",), ("create",)]:
            self.call(*command, code=1)
        with patch.dict(os.environ, RELAY_HANDOFF_ROOT=str(self.root)):
            self.call("init", root=False, code=1)
        self.assertFalse(self.root.exists())
        self.call("--root", self.root, "--lock-timeout", "1", "init", root=False)
        self.call("verify")

    def test_json_strictness(self):
        self.call("init", *SEED)
        for path in (self.mark, self.reg):
            initial = path.read_bytes()
            obj = json.loads(initial)
            for raw in (b"\xef\xbb\xbf" + initial, b'{"schema_version":2,' + initial[1:],
                        h.encoded({**obj, "extra": 0}), h.encoded({**obj, "schema_version": True}),
                        h.encoded({**obj, "schema_version": 2.0})):
                path.write_bytes(raw)
                self.call("verify", code=1)
            path.write_bytes(initial)
        marker = h.marker(self.root)
        for k, v in [("format_version", True), ("language", []), ("instance_id", "bad"),
                     ("created_at", "2020-01-01"), ("format", "unknown")]:
            dump(self.mark, {**marker, k: v})
            self.call("verify", code=1)
        dump(self.mark, marker)
        reg = h.registry(self.logs)
        for k, v in [("baseline", None), ("extra", ""), ("status", "unknown"),
                     ("status_updated_at", None), ("scope", "\ud800"), ("scope", "a\u2028b")]:
            obj = {**reg, "projects": [{**reg["projects"][0], k: v}]}
            self.reg.write_bytes(json.dumps(obj).encode())
            self.call("verify", code=1)

    def test_names_and_case_collisions(self):
        for pid in ["A", "A" * 49, "aux", "LPT9", "CoM3", "prn", "NUL", "con", "X.", "ab:c"]:
            self.call("init", "--project", pid, "--scope", "x", code=1)
        for leaf in ["tail.", "tail ", "file:stream", "CON.txt"]:
            with self.assertRaises(ValueError):
                h.checked(self.base / leaf)
        self.call("init", *SEED)
        reg = h.registry(self.logs)
        for names in [["../x.md"], ["NUL.md"], ["DEMO.MD"], ["x.md", "X.md"], ["A:1.md"]]:
            dump(self.reg, {**reg, "archive_files": names})
            self.call("verify", code=1)
        dump(self.reg, {**reg, "projects": reg["projects"] * 2})
        self.call("verify", code=1)

    def test_bilingual_history_crlf_bom_and_fences(self):
        self.call("init", *SEED, "--lang", "zh")
        self.assertIn("暂无记录", self.board.read_text(encoding="utf-8"))
        header = "# Demo\r\n适用范围：旧版\r\n\r\n"
        history = ("## 2025-12-01 [Demo] Old (test)\r\n- Summary: history\r\n"
                   "## 2025-01-01\r\nold text\r\n")
        self.book.write_bytes((header + history).encode())
        body = ("\ufeff" + TITLE + "\r\n1. outer\r\n   - ~~~~python\r\n"
                "     ## wrong\r\n     ~~~\r\n     ~~~~\r\n"
                "    \x60\x60\x60\r## also wrong\r\x60\x60\x60\r\n\r\n")
        self.entry.write_bytes(body.encode())
        self.assertEqual(self.call(*self.add), "added")
        raw = self.book.read_bytes()
        self.assertTrue(raw.startswith(header.encode()) and raw.endswith(history.encode()))
        self.assertIn((TITLE + "\n- 摘要：note\n").encode(), raw)
        self.entry.write_bytes(h.normalized(body[1:]).rstrip().encode())
        self.board.unlink()
        self.assertEqual(self.call(*self.add), "already_present")
        self.assertEqual(self.book.read_bytes(), raw)
        self.call("verify")

    def test_invalid_headings_and_summaries(self):
        self.call("init", *SEED)
        for text in ["## 2026-02-30 [Demo] invalid", "## 20261212 [Demo] compact",
                     "## 2026-1-01 [Demo] short", "## 2026-01-01 [Other] mismatch",
                     "## 2026-01-01 [Demo]", "## 2026-01-01 old", TITLE + "\n~~~",
                     TITLE + "\n" + TITLE, TITLE + "\n- Summary: duplicate",
                     TITLE + "\n- 摘要：重复"]:
            self.entry.write_bytes(text.encode())
            self.call(*self.add, code=1)
        self.entry.write_bytes(TITLE.encode())
        for note in [" ", "x" * 161, "a\nb", "x\x00y", "a\u0085b"]:
            self.call(*self.add[:-1], note, code=1)
        self.call(*self.add[:-1], "🔎" * 160)
        for text in [TITLE, TITLE + "\n\n- Summary:   ", "## 2020-01-01\n- 摘要：旧"]:
            self.book.write_bytes(("# Demo\n" + text).encode())
            self.call("rebuild-index", code=1)

    def test_nested_list_fence_literal_delimiter(self):
        self.call("init", *SEED)
        body = ("\n1. outer\n   - inner\n     ~~~text\n         ~~~\n"
                "     ## not a heading\n     ~~~~\nend")
        self.entry.write_bytes((TITLE + body).encode())
        self.call(*self.add)
        self.call("verify")
        self.entry.write_bytes((TITLE + body.replace("     ~~~~\n", "")).encode())
        self.call(*self.add, code=1)

    def test_board_order_escaping_and_status(self):
        self.call("init", *SEED)
        for pid in ("Zed", "Alpha"):
            self.entry.write_bytes(TITLE.replace("Demo", pid).encode())
            self.call("create", "--scope", "a|b", "--baseline", "first", "--project", pid,
                      "--entry-file", self.entry, "--summary", "a*b_[c]<d>~&")
        board = self.board.read_text(encoding="utf-8")
        self.assertIn(r"a\|b", board)
        self.assertIn(r"a\*b\_\[c\]\<d\>\~\&", board)
        self.assertIn("| None | No entries yet |", board)
        self.assertLess(board.index("Zed"), board.index("Alpha"))
        self.call("archive", "--project", "Zed")
        board = self.board.read_text(encoding="utf-8")
        self.assertLess(board.index("## Archived"), board.index("Zed"))
        self.call("reopen", "--project", "Zed")
        self.call("verify")

    def test_archived_add_and_idempotent_status(self):
        self.call("init", *SEED)
        project = ("--project", "Demo")
        self.assertEqual(self.call("archive", *project), "archived")
        before = snapshot(self.root)
        self.assertEqual(self.call("archive", *project), "already_archived")
        self.assertIn("reopen", self.call(*self.add, code=1))
        self.assertEqual(snapshot(self.root), before)
        self.assertEqual(self.call("reopen", *project), "active")
        before = snapshot(self.root)
        self.assertEqual(self.call("reopen", *project), "already_active")
        self.assertEqual(snapshot(self.root), before)
        self.assertEqual(self.call(*self.add), "added")
        self.call("verify")

    def test_empty_create_and_pair_validation(self):
        self.call("init", "--lang", "zh")
        before = snapshot(self.root)
        for option in [("--entry-file", self.entry), ("--summary", "note")]:
            self.call("create", *SEED, *option, code=1)
            self.assertEqual(snapshot(self.root), before)
        self.assertEqual(self.call("create", *SEED, "--baseline", "初始"), "created")
        self.assertEqual(self.book.read_text(encoding="utf-8"),
                         "# Demo\n\n适用范围：Example\n基线入口：初始\n\n")
        self.assertIn("| 暂无记录 | 暂无记录 (基线入口：初始) |",
                      self.board.read_text(encoding="utf-8"))
        self.call("verify")
        self.call(*self.add)
        self.call("verify")

    def test_list_json_records(self):
        self.call("init")
        self.assertEqual(json.loads(self.call("list", "--json")), [])
        self.call("create", "--project", "Empty", "--scope", "无记录", "--baseline", "start")
        self.call("create", "--scope", "project", *self.add[1:])
        self.entry.write_bytes(b"## 2026-12-13 [Demo] Writer second\n")
        self.call(*self.add[:-1], "new | 最新")
        self.call("archive", "--project", "Demo")
        self.assertEqual(json.loads(self.call("list", "--json")), [
            dict(id="Empty", status="active", scope="无记录", baseline="start",
                 path="logs/Empty.md", latest_date=None, summary=None),
            dict(id="Demo", status="archived", scope="project", path="logs/Demo.md",
                 latest_date="2026-12-13", summary="new | 最新"),
        ])
        self.assertIn("Demo\tarchived\tproject", self.call("list"))

    def test_console_devices_and_output_encoding(self):
        for name in ("CONIN$", "conout$.md", "CoNiN$.txt", "CONOUT$"):
            with self.assertRaises(h.Invalid):
                h.safe_name(name)
        self.call("init", "--lang", "zh")
        self.call("create", "--project", "Demo", "--scope", "测试")
        result = subprocess.run([sys.executable, "-B", SCRIPT, "list", "--json",
                                 "--root", self.root], cwd=self.base, capture_output=True,
                                env={**os.environ, "PYTHONIOENCODING": "ascii:strict"}, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)[0]["scope"], "测试")

    def legacy(self):
        old = self.base / "legacy"
        logs = old / "logs"
        logs.mkdir(parents=True)
        projects = [h.new_project("Zulu", "test", "first"), h.new_project("Demo", "范围")]
        archive = "SNAPSHOT.MD"
        obj = dict(projects=projects, archive_files=[archive])
        dump(logs / h.REGISTRY, obj)
        (logs / archive).write_bytes(b"\xef\xbb\xbfArchive\r\n")
        (logs / "Demo.md").write_bytes(b"# Demo\r\n## 2021-03-03 Old\r\ntext\r\n")
        (logs / "Zulu.md").write_bytes(b"# Zulu\nScope: test\n")
        return old

    def test_migration_preserves_bytes_order_and_source(self):
        old = self.legacy()
        before = snapshot(old)
        self.root.mkdir()
        self.call("migrate-v1", "--source", old, "--target", self.root, root=False)
        self.assertEqual(snapshot(old), before)
        for path in (old / "logs").glob("*"):
            if path.name != h.REGISTRY:
                self.assertEqual((self.logs / path.name).read_bytes(), path.read_bytes())
        expected = h.registry(old / "logs", legacy=True)
        self.assertEqual(h.registry(self.logs), {**expected, "schema_version": 2})
        self.assertIn("No entries yet (Baseline: first)", self.board.read_text(encoding="utf-8"))
        self.call("verify")
        archive = self.logs / "SNAPSHOT.MD"
        frozen = archive.read_bytes()
        self.call(*self.add)
        self.call("init")
        self.assertEqual(archive.read_bytes(), frozen)
        archive.write_bytes(b"\xff")
        self.call("verify", code=1)

    def test_migration_rejects_overlap_dirty_target_and_invalid_source(self):
        old = self.legacy()
        self.root.mkdir()
        (self.root / "unknown").write_bytes(b"x")
        before = snapshot(self.base)
        for target in (old, old / "child", old.parent, self.root):
            self.call("migrate-v1", "--source", old, "--target", target, root=False, code=1)
            self.assertEqual(snapshot(self.base), before)
            self.assertFalse((old / "child").exists())
        (old / "logs" / "Demo.md").write_bytes(b"# Other")
        target = self.base / "new"
        self.call("migrate-v1", "--source", old, "--target", target, root=False, code=1)
        self.assertFalse(target.exists())

    def test_incomplete_migration_cannot_recover_as_empty_books(self):
        old = self.legacy()
        before = snapshot(old)
        real = h.atomic_write
        def fail_copy(path, *args, **kwargs):
            if path.name == "Demo.md":
                raise OSError("copy failed")
            real(path, *args, **kwargs)
        with patch.object(h, "atomic_write", side_effect=fail_copy):
            self.call("migrate-v1", "--source", old, "--target", self.root,
                      root=False, code=1)
        self.assertFalse(self.mark.exists())
        unfinished = snapshot(self.root)
        self.assertIn("migrate-v1", self.call("init", "--recover", code=1))
        self.assertEqual(snapshot(self.root), unfinished)
        self.assertEqual(snapshot(old), before)

    def test_migration_publishes_only_validated_archive_bytes(self):
        old = self.legacy()
        archive = old / "logs" / "SNAPSHOT.MD"
        initial = archive.read_bytes()
        original = Path.read_bytes
        reads = 0
        def changing_read(path):
            nonlocal reads
            if path == archive:
                reads += 1
                return initial if reads == 1 else b"\xff"
            return original(path)
        with patch.object(Path, "read_bytes", changing_read):
            self.call("migrate-v1", "--source", old, "--target", self.root, root=False)
        self.assertEqual((self.logs / archive.name).read_bytes(), initial)
        self.call("verify")

    def test_migration_interrupted_before_registry_is_protected(self):
        old = self.legacy()
        real = h.atomic_write
        def interrupted(path, *args, **kwargs):
            if path.name == h.LOCK:
                raise PermissionError("interrupted")
            real(path, *args, **kwargs)
        with patch.object(h, "atomic_write", side_effect=interrupted):
            self.call("migrate-v1", "--source", old, "--target", self.root, root=False, code=1)
        before = snapshot(self.root)
        self.call("init", "--recover", code=1)
        self.assertEqual(snapshot(self.root), before)

    def test_losing_migration_leaves_completed_init_unchanged(self):
        old = self.legacy()
        real = h.atomic_write
        winner = {}
        def concurrent_init(path, *args, **kwargs):
            if path.name == h.MIGRATING:
                self.call("init", *SEED)
                winner.update(snapshot(self.root))
            real(path, *args, **kwargs)
        with patch.object(h, "atomic_write", side_effect=concurrent_init):
            self.call("migrate-v1", "--source", old, "--target", self.root, root=False, code=1)
        self.assertEqual(snapshot(self.root), winner)
        self.assertEqual(self.call("init", *SEED), "already_initialized")
        self.call("verify")

    def test_migration_claim_blocks_interleaved_init(self):
        old = self.legacy()
        real = h.atomic_write
        def concurrent_init(path, *args, **kwargs):
            real(path, *args, **kwargs)
            if path.name == h.MIGRATING:
                self.call("init", "--recover", code=1)
        with patch.object(h, "atomic_write", side_effect=concurrent_init):
            self.call("migrate-v1", "--source", old, "--target", self.root, root=False)
        self.call("verify")

    def test_crash_after_marker_before_pending_unlink(self):
        old = self.legacy()
        pending = self.root / h.MIGRATING
        original = Path.unlink
        def crash(path, *args, **kwargs):
            if path == pending:
                self.assertTrue(self.mark.exists())
                raise InterruptedAfterCommit
            return original(path, *args, **kwargs)
        class InterruptedAfterCommit(Exception):
            pass
        with patch.object(Path, "unlink", crash), self.assertRaises(InterruptedAfterCommit):
            self.call("migrate-v1", "--source", old, "--target", self.root, root=False)
        self.assertTrue(pending.exists())
        self.call("verify")
        before = snapshot(self.root)
        self.board.write_bytes(b"stale")
        self.call("init", "--recover", code=1)
        self.assertTrue(pending.exists())
        self.call("rebuild-index")
        self.assertEqual(self.call("init"), "already_initialized")
        self.assertFalse(pending.exists())
        self.assertEqual(self.mark.read_bytes(), before[Path(h.MARKER)][0])
        self.call("verify")

    def test_history_fallback_and_duplicate_summary(self):
        self.call("init", *SEED)
        self.book.write_bytes(b"# Demo\r## 2024-02-29\rbody\r")
        self.call("rebuild-index")
        self.assertIn(b"Historical entry", self.board.read_bytes())
        self.call(*self.add)
        self.book.write_bytes(self.book.read_bytes().replace(
            b"- Summary: note", b"- Summary: note\n- Summary: second"))
        self.call("verify", code=1)

    def test_nearest_git_link_prevents_discovery(self):
        self.call("init")
        nested = self.root / "nested"
        nested.mkdir()
        (nested / ".git").touch()
        original = Path.lstat
        fake = type("Info", (), {"st_mode": h.stat.S_IFLNK})
        def metadata(path):
            return fake if path == nested / ".git" else original(path)
        with patch.object(Path, "lstat", metadata), patch.object(Path, "cwd", return_value=nested):
            with patch.dict(os.environ):
                os.environ.pop("RELAY_HANDOFF_ROOT", None)
                self.assertIn("Link or reparse", self.call("verify", root=False, code=1))

    def test_portable_script(self):
        skill = SCRIPT.parents[1]
        isolated = self.base / uuid.uuid4().hex / skill.name
        script = isolated / SCRIPT.relative_to(skill)
        copied = set()
        def check_tree(directory, names):
            ignored = set()
            for name in names:
                path = Path(directory) / name
                kind = h.kind(path)
                if kind == "dir" and name == "__pycache__":
                    ignored.add(name)
                    continue
                if (kind == "file" and path != SCRIPT and not os.environ.get("GITHUB_ACTIONS")
                        and os.environ.get("RELAY_TEST_M1_ONLY") == "1"):
                    self.skipTest("Skill contains a file outside the local read whitelist")
                copied.add(path.relative_to(skill))
            return ignored
        shutil.copytree(skill, isolated, ignore=check_tree)
        self.assertEqual(copied, {p.relative_to(isolated) for p in isolated.rglob("*")})
        cwd = self.base / "unrelated"
        cwd.mkdir()
        env = os.environ.copy()
        env.pop("RELAY_HANDOFF_ROOT", None)
        for args in [("init", *SEED), self.add, ("verify",)]:
            result = subprocess.run([sys.executable, "-I", "-B", script, *args,
                                     "--root", self.root], cwd=cwd,
                                    capture_output=True, timeout=20, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_unlocked_init_never_reads_authoritative_files_when_lock_appears(self):
        self.call("init", *SEED)
        real_kind = h.kind
        first_lock_probe = True
        def raced_kind(path):
            nonlocal first_lock_probe
            if path == self.root / "logs" / h.LOCK and first_lock_probe:
                first_lock_probe = False
                return None
            return real_kind(path)
        read_while_unlocked = []
        real_registry = h.registry
        def tracked_registry(*args, **kwargs):
            read_while_unlocked.append(in_lock[0])
            return real_registry(*args, **kwargs)
        in_lock = [False]
        real_lock = h.exclusive_lock
        @h.contextmanager
        def tracked_lock(*args, **kwargs):
            with real_lock(*args, **kwargs):
                in_lock[0] = True
                try:
                    yield
                finally:
                    in_lock[0] = False
        with patch.object(h, "kind", side_effect=raced_kind), \
                patch.object(h, "registry", side_effect=tracked_registry), \
                patch.object(h, "exclusive_lock", side_effect=tracked_lock):
            self.assertEqual(self.call("init", *SEED), "already_initialized")
        self.assertTrue(read_while_unlocked)
        self.assertTrue(all(read_while_unlocked))

    def test_arbitrary_migrating_file_is_rejected_and_preserved(self):
        self.call("init", *SEED)
        decoy = self.root / h.MIGRATING
        decoy.write_bytes(b"user-owned-file\n")
        self.call("init", *SEED, code=1)
        self.assertTrue(decoy.exists())
        self.assertEqual(decoy.read_bytes(), b"user-owned-file\n")
        h.remove_migrating(decoy)
        self.assertTrue(decoy.exists())

    def test_unlocked_init_rechecks_lock_after_inventory(self):
        self.call("init", *SEED)
        real_inventory = h.inventory
        def raced_inventory(directory, *, logs=False):
            names = real_inventory(directory, logs=logs)
            if logs:
                return names - {h.LOCK}
            return names
        with patch.object(h, "inventory", side_effect=raced_inventory), \
                patch.object(h, "registry", side_effect=AssertionError("unlocked registry read")), \
                patch.object(h, "parse_book", side_effect=AssertionError("unlocked book read")):
            self.assertEqual(h.inspect_init(self.root, locked=False), (None, []))

    def test_indented_non_list_backticks_do_not_open_fence(self):
        self.call("init", *SEED)
        self.book.write_text(
            "# Demo\n\nScope: Example\n\n"
            "    ```not-a-fence\n\n"
            "## 2026-12-12  [Demo]  Writer  Real Heading\n"
            "- Summary: visible\n\nbody\n",
            encoding="utf-8",
        )
        self.call("rebuild-index")
        self.assertIn("visible", self.board.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
