---
name: implement
description: Work one Ready Notion ticket to an open pull request, in its own worktree, and set the ticket to In review or Held.
argument-hint: "TKT-n"
disable-model-invocation: true
---

# Implement one ticket

Ticket: `$ARGUMENTS`

Below, `<run>` stands for `--data "${CLAUDE_PLUGIN_DATA}" --session "${CLAUDE_SESSION_ID}"`, and `implement.py` for `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/implement.py"`.

Read `${CLAUDE_PLUGIN_ROOT}/references/implement-procedure.md` and follow it. You are not a subagent: skip its section 7.
