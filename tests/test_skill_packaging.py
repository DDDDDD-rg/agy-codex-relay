"""Verify self-contained skill packaging and plugin manifest consistency."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = ROOT / "skills" / "agy-codex-relay"
REQUIRED_RELATIVE = (
    "SKILL.md",
    "scripts/handoff_write.py",
    "references/protocol-and-review.md",
    "references/security-and-authorization.md",
    "references/cli-windows-ps51.md",
    "references/cli-posix.md",
    "templates/AGENTS.antigravity.snippet.md",
    "templates/AGENTS.codex.snippet.md",
    "templates/handoff-entry.template.md",
)


class SkillPackagingTests(unittest.TestCase):
    def test_plugin_manifest_and_no_default_global_rules(self):
        manifest = json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["name"], "agy-codex-relay")
        self.assertTrue(manifest["displayName"].strip())
        self.assertTrue(manifest["description"].strip())
        self.assertRegex(manifest["version"], r"^\d+\.\d+\.\d+$")
        prompts = manifest.get("suggestedPrompts", [])
        self.assertIsInstance(prompts, list)
        self.assertTrue(1 <= len(prompts) <= 3)
        self.assertFalse((ROOT / "rules").exists(),
                         "Root rules/ must not ship by default")
        self.assertFalse((ROOT / "AGENTS.md").exists(),
                         "Root AGENTS.md must not ship by default")

    def test_documented_cli_subcommands_match_script(self):
        script = SKILL_DIR / "scripts" / "handoff_write.py"
        expected = ("init", "create", "add", "list", "archive",
                    "reopen", "verify", "rebuild-index", "migrate-v1")
        for subcmd in expected:
            proc = subprocess.run(
                [sys.executable, "-I", "-B", str(script), subcmd, "--help"],
                capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(proc.returncode, 0, f"{subcmd} --help failed: {proc.stderr}")

    def test_skill_frontmatter_length_and_references(self):
        text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        lines = text.splitlines()
        self.assertLessEqual(len(lines), 200, "SKILL.md should stay concise (<=200 lines)")
        self.assertTrue(text.startswith("---\n"))
        frontmatter = text.split("---\n", 2)[1]
        self.assertRegex(frontmatter, r"(?m)^name:\s*agy-codex-relay\s*$")
        self.assertRegex(frontmatter, r"(?m)^description:\s*\S+")
        for rel in REQUIRED_RELATIVE:
            self.assertTrue((SKILL_DIR / rel).is_file(), f"Missing skill asset: {rel}")
        for ref in re.findall(r"`((?:scripts|references|templates)/[A-Za-z0-9._-]+)`", text):
            self.assertTrue((SKILL_DIR / ref).is_file(), f"Broken reference in SKILL.md: {ref}")

    def test_standalone_skill_copy_runs_without_repo(self):
        with tempfile.TemporaryDirectory(prefix="relay-pkg-") as tmp:
            # Resolve OS temp dir (e.g. macOS /var -> /private/var) so the
            # handoff root has a canonical, symlink-free ancestor path.
            base = Path(tmp).resolve()
            copied_skill = base / "installed" / "agy-codex-relay"
            shutil.copytree(SKILL_DIR, copied_skill,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"))
            for rel in REQUIRED_RELATIVE:
                self.assertTrue((copied_skill / rel).is_file(), f"Missing after copy: {rel}")
            script = copied_skill / "scripts" / "handoff_write.py"
            handoff_root = base / "handoff_store"
            unrelated_cwd = base / "other_project"
            unrelated_cwd.mkdir()
            entry = base / "entry.md"
            entry.write_text(
                "## 2026-12-12  [SampleApp]  Antigravity -> Codex  Initial setup\n\n- Ready.\n",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env.pop("RELAY_HANDOFF_ROOT", None)
            commands = [
                ["init", "--root", str(handoff_root), "--project", "SampleApp", "--scope", "Demo"],
                ["add", "--root", str(handoff_root), "--project", "SampleApp",
                 "--entry-file", str(entry), "--summary", "Initial smoke check"],
                ["list", "--root", str(handoff_root), "--json"],
                ["verify", "--root", str(handoff_root)],
            ]
            for args in commands:
                proc = subprocess.run(
                    [sys.executable, "-I", "-B", str(script), *args],
                    cwd=unrelated_cwd, env=env, capture_output=True, text=True, timeout=20,
                )
                self.assertEqual(proc.returncode, 0, f"{args} failed: {proc.stderr}")
                if args[0] == "list":
                    parsed = json.loads(proc.stdout)
                    self.assertEqual(len(parsed), 1)
                    self.assertEqual(parsed[0]["id"], "SampleApp")
                    self.assertEqual(parsed[0]["summary"], "Initial smoke check")


if __name__ == "__main__":
    unittest.main()
