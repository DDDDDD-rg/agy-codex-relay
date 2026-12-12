# Optional Always-On Snippet for Antigravity (`AGENTS.md`)

> Copy the section below into your Antigravity `AGENTS.md` (or a workspace
> `.agents/rules/` file) only if you want automatic handoff reading/writing in
> every session. Replace `<SKILL_DIR>` and `<HANDOFF_ROOT>` with your local paths.

```markdown
## Dual-Agent Relay (Antigravity + Codex)

- Skill location: `<SKILL_DIR>` (load `SKILL.md` for full templates and guardrails).
- Shared handoff root: `<HANDOFF_ROOT>` (kept outside business Git repositories).
- **Headless subagent exemption (highest priority)**: If the current task prompt
  explicitly marks this session as `[Headless Subagent]`, skip all handoff
  reads/writes (do not call `handoff_write.py`), do not invoke the peer CLI,
  and do not delegate further.
- **Before substantive work**: Read `<HANDOFF_ROOT>/HANDOFF_LOG.md`, inspect
  the top 1–3 entries of `<HANDOFF_ROOT>/logs/<PROJECT_ID>.md`, and verify
  actual project files.
- **Role & review defaults**: Antigravity leads planning, decomposition, and
  visuals; Codex leads implementation, testing, and independent reviews.
  Reviews must use a fresh blank `--ephemeral` read-only session (never
  `resume`/`fork` the coding session).
- **Authorization (safe by default)**:
  - Ask before sending any project code, docs, or data to another AI service (Tier 2, even for read-only reviews).
  - Ask before delegating writes to an isolated `git worktree` or `drafts/` directory (Tier 3).
  - Tier 2 (cross-service transfer) and Tier 3 (isolated writes) are verified separately—granting one never implies the other.
  - Always require explicit per-turn confirmation before merging, overwriting
    formal files, changing global config/rules, or pushing/publishing (Tier 4).
  <!-- Optional opt-in: uncomment and narrow to specific paths only if you want
       standing approval for specific tiers. Enable each tier separately:
  - Standing opt-in Tier 2 (paths: <APPROVED_PATHS_ONLY>): allow single-layer
    read-only cross-CLI reviews on approved non-sensitive excerpts.
  - Standing opt-in Tier 3 (paths: <APPROVED_PATHS_ONLY>): allow isolated
    worktree/drafts trial edits (user always decides whether to merge).
  -->
- **After substantive progress** (only when `<HANDOFF_ROOT>` maintenance is
  authorized and the current task is not strictly read-only): Record one
  concise entry via
  `python "<SKILL_DIR>/scripts/handoff_write.py" add --root "<HANDOFF_ROOT>" --project "<ID>" --entry-file "<TMP>" --summary "<ONE_LINE>"`
  and run `verify`. Never hand-edit `HANDOFF_LOG.md` or `logs/registry.json`.
```
