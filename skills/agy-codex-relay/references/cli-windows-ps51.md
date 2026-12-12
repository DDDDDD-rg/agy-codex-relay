# Windows PowerShell 5.1 CLI Templates & Troubleshooting

> **Verification status**: Field-tested on Windows with PowerShell 5.1, `codex-cli 0.174–0.177`, and `agy 1.5.x`.

## 1. Model & Reasoning Effort Strategy

- **Default model**: Omit `-m` in regular calls so `codex exec` inherits the
  user's `~/.codex/config.toml` default model automatically. Pin `-m <MODEL_ID>`
  only when requested by the user or required for strict reproducibility.
- **Reasoning effort tiers** (`-c 'model_reasoning_effort="..."'`):
  - `low`: file lookup, field verification, mechanical diff check
  - `medium` (**default**): plan review, standard code review, well-scoped implementation
  - `high`: cross-module changes, concurrency/security audits, complex debugging, scientific verification
  - `xhigh`: only when concrete evidence-backed doubts remain after `high`
  - If the active default model rejects a tier, surface the error and choose a
    supported tier explicitly—never silently switch models.

## 2. Antigravity → Codex Templates (PowerShell 5.1)

Locate `codex.exe` via `Get-Command codex` or `%LOCALAPPDATA%\Programs\OpenAI\Codex\bin\codex.exe`.
Always add `--skip-git-repo-check` when `-C` points outside a Git repository.

### A. Single-Round Read-Only Review (`--ephemeral` + UTF-8 stdin)

Passing review materials via UTF-8 stdin avoids nested-sandbox subprocess
issues on Windows:

```powershell
$codexExe = Join-Path $env:LOCALAPPDATA 'Programs\OpenAI\Codex\bin\codex.exe'
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)

Get-Content -Raw -Encoding UTF8 -LiteralPath '<REVIEW_BUNDLE_PATH>' |
    & $codexExe exec -s read-only `
        -c 'approval_policy="never"' -c 'model_reasoning_effort="medium"' `
        --ephemeral --skip-git-repo-check --json `
        -C '<TARGET_DIR>' -o '<REPORT_FILE>' `
        '[Headless Subagent] Task ID: <TASK_ID>. max_depth=1. Caps: 1 turn, timeout 180s. Pure text read-only review; do not run commands, read/write any files or handoff logs, call agy, or delegate further. Review the stdin bundle and report blockers and fixes.'
```

- When strictly zero disk writes are allowed, omit `-o` and capture stdout in
  memory, and never pass `--trust`.
- When passing no stdin, close stdin explicitly with `@() | & $codexExe ...`.

### B. Multi-Turn Implementation / Debugging (Persistent `SESSION_ID`)

Run in a dedicated `git worktree` or `drafts/` directory with verified write ACL:

```powershell
$codexExe = Join-Path $env:LOCALAPPDATA 'Programs\OpenAI\Codex\bin\codex.exe'

# Round 1: omit --ephemeral, use --json to capture thread_id (SESSION_ID)
# Add --skip-git-repo-check whenever <ISOLATED_WORKTREE_OR_DRAFT_DIR> is not a Git repository (e.g. drafts/).
@() | & $codexExe exec -s workspace-write `
    -c 'approval_policy="never"' -c 'model_reasoning_effort="medium"' `
    --skip-git-repo-check --json -C '<ISOLATED_WORKTREE_OR_DRAFT_DIR>' -o '<ROUND1_REPORT>' `
    '[Headless Subagent] Task ID: <TASK_ID>. max_depth=1. Caps: 1 run, timeout 300s. Whitelist: <FILES>. Forbidden: outside target dir, all handoff logs/scripts (no read or write), calling agy, or delegating further.'

# Round 2+: exec options (-s, -C) go BEFORE resume; subcommand options go BEFORE <SESSION_ID>
# Use "-" as PROMPT to pass long/multiline feedback cleanly via UTF-8 stdin.
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Get-Content -Raw -Encoding UTF8 -LiteralPath '<FOLLOWUP_PROMPT_FILE>' |
    & $codexExe exec -s workspace-write -C '<ISOLATED_WORKTREE_OR_DRAFT_DIR>' `
        resume -c 'approval_policy="never"' -c 'model_reasoning_effort="medium"' `
        --skip-git-repo-check --json -o '<ROUND2_REPORT>' '<SESSION_ID>' -
```

- **Never use `resume --last`**; always pass the explicit `<SESSION_ID>`.
- **Never `resume` or `fork` a coding session to perform its own code review**—always
  launch a fresh `--ephemeral` read-only session for independent review.

## 3. Codex → Antigravity (`agy`) Templates (PowerShell 5.1)

Locate `agy.exe` via `Get-Command agy` or `%LOCALAPPDATA%\agy\bin\agy.exe`.
Never pass `--dangerously-skip-permissions`. Always capture stdout and stderr
separately and verify `init`, `step_update`, and `result` events—exit code `0`
alone does not prove every required tool action succeeded.

```powershell
$agyExe = Join-Path $env:LOCALAPPDATA 'agy\bin\agy.exe'
Push-Location -LiteralPath '<READONLY_REVIEW_SNAPSHOT_DIR>' -ErrorAction Stop
try {
    & $agyExe --sandbox --mode plan --settings '<READONLY_POLICY_JSON>' `
        --output-format stream-json --print-timeout 5m -p '<REVIEW_PROMPT>' `
        1> '<STDOUT_FILE>' 2> '<STDERR_FILE>'
} finally {
    Pop-Location
}
```

For continuation, reuse the full flags (`--sandbox`, `--mode`, `--settings`,
`--output-format stream-json`, `--print-timeout`) plus `--conversation "<ID>"`.

## 4. Field-Tested Windows Pitfalls

1. **PowerShell 5.1 double-quote argument splitting**: Single-quoted strings
   containing literal `"` are split when passed to native `.exe` binaries in
   PowerShell 5.1. Avoid literal `"` inside prompt arguments, or pass the full
   prompt via UTF-8 stdin with `-` (setting `$OutputEncoding = [System.Text.UTF8Encoding]::new($false)`).
2. **`codex exec resume` stdin behavior**: When both a positional `[PROMPT]`
   argument and piped stdin are given to `codex exec resume`, stdin may not be
   appended. Pass `-` as `[PROMPT]` when delivering the follow-up prompt over stdin.
3. **`CodexSandboxUsers` NTFS ACL**: Codex's Windows `workspace-write` sandbox
   requires `CodexSandboxUsers` modify permission on the target directory. Check
   with `icacls "<DIR>"` before delegating writes.
4. **Windows AppContainer subprocess compatibility**: Inside Codex's Windows
   sandbox, `powershell.exe` and `git.exe` can fail with `-1073741502`
   (`STATUS_DLL_INIT_FAILED`), while `cmd.exe` and `python` run reliably.
   Keep `git status`, `git diff`, and `git worktree` in the parent session.
5. **Double-nested sandbox limit (`HRESULT = 0x800706D9`)**: Running `codex exec`
   inside another sandbox (such as Antigravity's outer sandbox) allows pure-text
   stdin reasoning over HTTPS, but Codex's internal terminal launcher can fail
   with `CreateProcessSecurityEnvironment failed (HRESULT = 0x800706D9)`.
   Use UTF-8 stdin for read-only reviews; run file-writing/test-running `codex`
   invocations in a non-nested host environment (keeping Codex's own
   `-s workspace-write` sandbox intact) with user approval.
6. **`--worktree` vs `--ephemeral`**: Codex's built-in `--worktree` conflicts
   with `--ephemeral`. Prefer managing `git worktree` explicitly in the parent.
7. **`--ignore-rules`**: Only skips execpolicy `.rules` files (not `AGENTS.md`).
   Omit in regular calls so default execpolicy guardrails remain active.
