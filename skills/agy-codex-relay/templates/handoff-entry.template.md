# Handoff Entry Template

> Save your entry to a temporary UTF-8 file (without a `- Summary:` / `- 摘要：`
> line—`handoff_write.py --summary` inserts it automatically), then submit via:
>
> ```bash
> python "<SKILL_DIR>/scripts/handoff_write.py" add \
>   --root "<HANDOFF_ROOT>" \
>   --project "<PROJECT_ID>" \
>   --entry-file "<TEMP_FILE>" \
>   --summary "<Single-line current status and next step (<=160 chars)>"
> ```

## English Example

```markdown
## 2026-12-12  [ProjectID]  Antigravity -> Codex  Short descriptive topic

- Task & files touched (with baseline/commit): Describe scope, branch/HEAD or file versions, and confirm what remained untouched.
- Verified changes & decisions: Summarize concrete edits, review findings resolved, and explicit user confirmations.
- Evidence & verification: Cite test commands, pass/fail counts, diff paths, and sample/denominator details when applicable.
- Next step & open questions: State the exact starting point for the next session and any decisions awaiting user input.
```

## Chinese Example (`--lang zh` store)

```markdown
## 2026-12-12　[ProjectID]　Antigravity → Codex　简短主题

- 本轮任务和写入文件（含原件与版本）：说明任务范围、分支/提交或文件版本，以及未改动范围。
- 完成的改动、核对结果与确认内容：简述实质改动、审查修订项与用户明确确认的决定。
- 证据位置与核对方式：列出测试命令、通过/失败计数、diff 或产物路径。
- 下次从哪里开始、还需确认什么：说明下一会话的接手起点与待用户拍板项。
```
