# macOS / Linux (POSIX) CLI Templates & Notes

> **Verification status**:
> - `scripts/handoff_write.py` (including POSIX `fcntl.flock` locking, `os.link`
>   exclusive publication, and crash-recovery tests) is targeted by the
>   automated CI matrix on `ubuntu-latest` and `macos-latest` (Python 3.10 and
>   3.13); live remote CI execution is completed before tagging a public release.
> - The Bash/Zsh CLI invocation templates below are derived from official
>   `codex` / `agy` CLI flags and marked **Experimental** until live POSIX
>   interop runs are verified by contributors.

## 1. Antigravity → Codex Templates (Bash / Zsh)

### A. Single-Round Read-Only Review (`--ephemeral` + stdin)

```bash
codex exec -s read-only \
  -c 'approval_policy="never"' \
  -c 'model_reasoning_effort="medium"' \
  --ephemeral --skip-git-repo-check --json \
  -C "<TARGET_DIR>" -o "<REPORT_FILE>" \
  "[Headless Subagent] Task ID: <TASK_ID>. max_depth=1. Caps: 1 turn, timeout 180s. Pure text read-only review; do not run commands, read/write any files or handoff logs, call agy, or delegate further." \
  < "<REVIEW_BUNDLE_FILE>"
```

- Omit `-o` (and never pass `--trust`) when zero disk writes are required.
- Omit `-m` by default to inherit `~/.codex/config.toml`; pass `-m <MODEL_ID>`
  only when pinning a specific model for reproducibility.

### B. Multi-Turn Implementation / Debugging (Persistent `SESSION_ID`)

```bash
# Round 1: capture thread_id (SESSION_ID) from --json stdout
# Add --skip-git-repo-check whenever <ISOLATED_WORKTREE_OR_DRAFT_DIR> is outside a Git repo (e.g. drafts/).
codex exec -s workspace-write \
  -c 'approval_policy="never"' \
  -c 'model_reasoning_effort="medium"' \
  --skip-git-repo-check --json -C "<ISOLATED_WORKTREE_OR_DRAFT_DIR>" -o "<ROUND1_REPORT>" \
  "[Headless Subagent] Task ID: <TASK_ID>. max_depth=1. Caps: 1 run, timeout 300s. Whitelist: <FILES>. Forbidden: outside target dir, all handoff logs/scripts (no read or write), calling agy, or delegating further." \
  < /dev/null

# Round 2+: explicit SESSION_ID, deliver follow-up prompt via stdin "-"
codex exec -s workspace-write -C "<ISOLATED_WORKTREE_OR_DRAFT_DIR>" \
  resume -c 'approval_policy="never"' -c 'model_reasoning_effort="medium"' \
  --skip-git-repo-check --json -o "<ROUND2_REPORT>" "<SESSION_ID>" - \
  < "<FOLLOWUP_PROMPT_FILE>"
```

## 2. Codex → Antigravity (`agy`) Template (Bash / Zsh)

```bash
(
  cd "<READONLY_REVIEW_SNAPSHOT_DIR>" &&
  agy --sandbox --mode plan --settings "<READONLY_POLICY_JSON>" \
    --output-format stream-json --print-timeout 5m -p "<REVIEW_PROMPT>" \
    1> "<STDOUT_FILE>" 2> "<STDERR_FILE>"
)
```

Verify `init`, `step_update`, and `result` JSON events rather than relying on
process exit code `0` alone. Never pass `--dangerously-skip-permissions`.

## 3. POSIX Filesystem Notes for `handoff_write.py`

- Uses `fcntl.flock(LOCK_EX | LOCK_NB)` on a persistent 1-byte
  `logs/.handoff.lock` file and `os.link()` + `unlink()` for atomic
  non-overwriting creation (`exclusive=True`).
- Supported on trusted local filesystems (APFS, ext4, xfs). Do **not** place
  `HANDOFF_ROOT` on NFS/SMB shares or cloud-synced directories.
- On macOS, `/var` and `/tmp` are system symlinks to `/private/var` and
  `/private/tmp`. Because `handoff_write.py` rejects symlinks in ancestor
  paths, use a real canonical path (such as `$HOME/.local/share/agy-codex-relay`
  or `/private/tmp/...`) for `--root`.
