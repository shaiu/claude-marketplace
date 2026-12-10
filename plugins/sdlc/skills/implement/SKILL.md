---
name: implement
description: Work one Ready Notion ticket to an open pull request, in its own worktree, and set the ticket to In review or Held. With --factory, pick and claim one eligible Ready ticket unattended.
argument-hint: "TKT-n | --factory"
disable-model-invocation: true
---

# Implement one ticket

Ticket: `$ARGUMENTS`

Below, `<run>` stands for `--data "${CLAUDE_PLUGIN_DATA}" --session "${CLAUDE_SESSION_ID}"`, and `implement.py` for `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/implement.py"`.

If the ticket above is `--factory` (no ticket id), this is a routine run with nobody at the keyboard. Read `${CLAUDE_PLUGIN_ROOT}/references/implement-procedure.md` and follow "## 8. Factory mode", which builds on section 7. Never ask the user.

Otherwise read the same file and follow it. You are not a subagent: skip its sections 7 and 8.
