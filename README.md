# agy-codex-relay

[![Relay tests](https://github.com/DDDDDD-rg/agy-codex-relay/actions/workflows/ci.yml/badge.svg)](https://github.com/DDDDDD-rg/agy-codex-relay/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

[中文说明 (README.zh-CN.md)](README.zh-CN.md)

**A lightweight dual-agent collaboration protocol and zero-dependency cross-platform handoff journal for [Antigravity (`agy`)](https://antigravity.google) and OpenAI Codex (`codex`).**

Instead of adding a heavy multi-agent daemon or framework, `agy-codex-relay` coordinates Antigravity and Codex directly through native CLI calls, strict anti-self-review guardrails, headless anti-recursion rules, and a file-locked Python standard-library journal (`handoff_write.py`).

---

## Why `agy-codex-relay`?

```mermaid
flowchart LR
    U["User Goal"] --> G["Antigravity (Plan / Visuals / Synthesis)"]
    G -->|"Fresh --ephemeral read-only review"| CR["Codex Reviewer (Blank Session)"]
    CR -->|"Findings & fixes"| G
    G -->|"Approved brief in worktree / drafts"| CD["Codex Developer (Persistent SESSION_ID)"]
    CD -->|"Diff & test output"| CR2["Fresh Blank Read-Only Codex Audit"]
    CR2 --> G
    G -->|"Verified diff & tests"| U
    G -.->|"Atomic file-locked journal"| H["HANDOFF_LOG.md + logs/"]
```

- **Role division without bloat**: Antigravity leads planning, task decomposition, visualizations, and synthesis; Codex leads implementation, debugging, testing, and rigorous plan/code review.
- **Anti-self-review by protocol requirement**: Independent reviews require a brand-new blank read-only session (`--ephemeral`), never `resume` or `fork` of the coding session.
- **Session mode split**: One-shot reviews stay ephemeral (clean sidebar, zero rollout clutter); multi-turn coding retains an explicit `SESSION_ID` for iterative `resume`.
- **Zero-dependency handoff engine (`handoff_write.py`)**: Pure Python 3.10+ standard library with exclusive OS locking (Windows `ctypes` `LockFileEx` / POSIX `fcntl.flock`), atomic exclusive publication (`os.rename` / `os.link`), crash-recoverable `init --recover`, `rebuild-index`, `verify`, and read-only `migrate-v1`.
- **Safe-by-default authorization**: No silent cross-service code uploads or surprise global rules.

---

## Guarantee Boundaries (What Each Layer Enforces)

| Layer | Enforced Guarantees | Scope / Mechanism |
|---|---|---|
| **Script-enforced** | Exclusive local locking, atomic writes, symlink/reparse rejection, root marker binding, index consistency checks | `skills/agy-codex-relay/scripts/handoff_write.py` on trusted local filesystems (NTFS / APFS / ext4) |
| **Host-enforced** | Sandbox isolation, filesystem boundaries, network/MCP gating, command approval | Antigravity & Codex host sandboxes; stop dispatch if sandbox isolation cannot be verified |
| **Protocol convention** | Role split, review thresholds, 6 independent-review criteria, headless anti-recursion tags, 4-tier authorization | `SKILL.md`, `references/`, and optional user-enabled `AGENTS.md` snippets |

> **Filesystem scope (V1)**: `handoff_write.py` targets trusted local filesystems owned by the same OS user. Concurrent locking over SMB/NFS shares, cloud-synced folders (OneDrive, Dropbox, iCloud), or WSL cross-OS mounts is not guaranteed in V1.

---

## Quick Start (3 Minutes)

### 1. Choose an Installation Mode

All runtime resources (`SKILL.md`, `scripts/`, `references/`, `templates/`) are 100% self-contained inside `skills/agy-codex-relay/`.

| Scenario | Install Method | Status (2026-12-12) |
|---|---|---|
| **S1: Antigravity Plugin** | Clone/copy the repo root to `~/.gemini/config/plugins/agy-codex-relay/` | Manifest & layout verified; no global `rules/AGENTS.md` injected by default |
| **S2: Codex User Skill** | Copy `skills/agy-codex-relay/` to `~/.codex/skills/agy-codex-relay/` | Self-contained directory packaging verified via isolated `copytree` test |
| **S3: Antigravity User Skill** | Copy `skills/agy-codex-relay/` to `~/.gemini/config/skills/agy-codex-relay/` | Self-contained directory packaging verified via isolated `copytree` test |
| **S4: Project Skill** | Copy `skills/agy-codex-relay/` into `<repo>/.agents/skills/agy-codex-relay/` | Experimental (verify discovery precedence in your workspace before team rollout) |
| **S5: Dual Global + Project** | Installed in both user config and `.agents/skills/` | Experimental (avoid duplicate installs until precedence is verified for your host version) |

> **No surprise global rules**: This repo intentionally ships optional always-on snippets under `skills/agy-codex-relay/templates/` rather than a root `rules/AGENTS.md`, so installing the plugin does not alter unrelated conversations unless you opt in.

### 2. Initialize a Private Handoff Root (Outside Your Code Repo)

Keep handoff logs in a dedicated local directory outside business Git repositories:

```bash
python "<SKILL_DIR>/scripts/handoff_write.py" init \
  --root "<HANDOFF_ROOT>" \
  --project DemoApp \
  --scope "Backend API and CLI tests"
```

Optional: pass `--lang zh` for Chinese index headers and `- 摘要：` prefixes. Both English and Chinese historical entries parse cleanly regardless of display language.

### 3. Record and Verify a Handoff Entry

Write a UTF-8 entry file (following `skills/agy-codex-relay/templates/handoff-entry.template.md`, without embedding `- Summary:`), then commit:

```bash
python "<SKILL_DIR>/scripts/handoff_write.py" add \
  --root "<HANDOFF_ROOT>" \
  --project DemoApp \
  --entry-file "<TEMP_ENTRY_MD>" \
  --summary "Completed auth refactor; 42 tests green; next: API docs"

python "<SKILL_DIR>/scripts/handoff_write.py" verify --root "<HANDOFF_ROOT>"
python "<SKILL_DIR>/scripts/handoff_write.py" list --root "<HANDOFF_ROOT>" --json
```

---

## `handoff_write.py` Command Reference

| Command | Purpose |
|---|---|
| `init --root DIR [--lang en\|zh] [--project ID --scope TEXT] [--recover]` | Initialize a new store (idempotent on matching config; `--recover` repairs interrupted init) |
| `create --project ID --scope TEXT [--baseline TEXT] [--entry-file PATH --summary TEXT]` | Register a new project journal (with optional initial entry) |
| `add --project ID --entry-file PATH --summary TEXT` | Prepend a validated entry idempotently and refresh `HANDOFF_LOG.md` |
| `list [--json]` | List registered projects, status, latest date, and summary |
| `archive --project ID` / `reopen --project ID` | Archive or reactivate a project (`add` is blocked while archived) |
| `verify` | Lock and validate marker, registry, all journals, archives, and derived index |
| `rebuild-index` | Rebuild `HANDOFF_LOG.md` from authoritative `logs/` even if the board is missing or stale |
| `migrate-v1 --source OLD --target NEW [--lang en\|zh]` | Read-only copy migration from legacy v1 stores (zero writes to `--source`) |

**Exit codes**: `0` success · `1` validation/path/permission/corruption error · `3` authoritative data committed, derived `HANDOFF_LOG.md` refresh failed (run `rebuild-index`) · `4` exclusive lock busy timeout.

---

## Model & Authorization Defaults

- **Model inheritance**: Templates omit `-m` by default so Codex inherits `~/.codex/config.toml` automatically when you upgrade models, while passing `-c 'model_reasoning_effort="low|medium|high|xhigh"'` per task tier.
- **Four-tier conservative authorization**:
  1. Local read — follows current host permissions.
  2. Cross-service material transfer (including read-only reviews) — ask first, send minimal excerpts.
  3. Isolated trial writes (`git worktree` / `drafts/`) — ask first unless explicitly opted in locally.
  4. Merge, overwrite formal files, edit global rules/configs, `git push`, or public release — always confirm in the current turn.

---

## Running Tests Locally

```bash
python -B -m unittest discover -s tests -v
```

CI (`.github/workflows/ci.yml`) runs the full suite across `ubuntu-latest`, `macos-latest`, and `windows-latest` on Python `3.10` and `3.13` with minimal `contents: read` permissions.

---

## Roadmap (V0.2+)

- Optional read-only environment inspection helper (`check_interop.py`, static-only by default with explicit `--probe-cli`)
- Windows `icacls` ACL diagnostics helper
- Full dynamic i18n CLI diagnostics
- Community-verified POSIX live CLI interop refinements

## License

MIT License — see [LICENSE](LICENSE).
