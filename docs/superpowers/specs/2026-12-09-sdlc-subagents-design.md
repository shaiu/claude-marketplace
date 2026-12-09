# sdlc: work Ready tickets as subagents (`/sdlc:run`)

Date: 2026-12-09. Status: design, awaiting approval. Plugin: `plugins/sdlc/`.

## Why

Shai's Claude Code spend for 2–9 Dec 2026 was $792. Main sessions cost about $2.77 each, and subagents
cost about $0.64 each. The cost comes from tall main sessions that re-read a large context on every
call, not from subagents. Today `/sdlc:implement` works one ticket inside the user's session, so an
epic with five tickets makes one tall session.

`/sdlc:run EPIC-n` makes the user's session a small **conductor**. Each Ready ticket goes to a fresh
subagent, and that subagent's context starts again for each ticket. The conductor receives about 1K
tokens back for each ticket.

## Goals

1. One command works every Ready ticket of an epic, each in a fresh implementer subagent.
2. Each ticket's **Risk** decides the model and effort. The default is Sonnet at medium effort. Opus at
   high effort is used only for `Risk: High`, which needs a one-line reason ("it is big" is not a reason).
3. Only `Risk: High` tickets get a review, and the review runs **before** the PR opens.
4. Ready tickets run in parallel, and parallel runs cannot damage each other's state.
5. A hook stops an implementer at a context ceiling. The subagent hands back "resume" and does not grow
   without limit.
6. The cost can be measured: `usage_scan.py` before and after the first real epic run.

## Non-goals

- Changing what `/sdlc:implement` does for a single ticket in the user's own session. It stays, and it
  shares the procedure with the new agent.
- Merging, deploying or running runbook steps. These stay forbidden, the same as today.
- Working tickets that become Ready during the run. A ticket becomes Ready only when its dependencies
  are merged, and a person merges. Run `/sdlc:run` again after merging.
- The idle-cache hook (separate task, dotfiles branch `idle-cache-guard`).

## Anti-goals (it fails even if it works)

- The conductor session grows tall: it reads diffs, briefs or Notion pages itself.
- The procedure exists in two copies that drift apart.
- Claude decides something the script should decide: which tickets, which model, a status write.
- A subagent loosens an acceptance check, or works around a refusal or drift without the user's yes.

## Constraints (verified in the Claude Code docs on 2026-12-09)

| Fact | Consequence |
|---|---|
| A subagent cannot invoke a skill with `disable-model-invocation: true`, and such a skill cannot be preloaded. All five sdlc skills have it. | The procedure moves into a shared reference file. A subagent cannot run `/sdlc:ticket`, so new work goes into its report for the user to file. |
| Plugin agents support `model`, `effort`, `tools`, `disallowedTools`, `skills`, `maxTurns`. They ignore `hooks`, `mcpServers`, `permissionMode`. | Model and effort go in the frontmatter. The plugin-level hooks in `hooks/hooks.json` still apply. |
| The Agent tool's `model` parameter overrides the frontmatter per call. No per-call `effort` exists. | Two implementer agent files, one per Risk level. |
| `${CLAUDE_PLUGIN_ROOT}` and `${CLAUDE_PLUGIN_DATA}` are substituted in an agent's body. They are **not** environment variables in Bash. The docs say nothing about `${CLAUDE_SESSION_ID}` in an agent body. | The conductor passes the run id in the dispatch prompt. The agent never depends on `${CLAUDE_SESSION_ID}`. |
| Plugin PostToolUse hooks fire for a subagent's tool calls. The payload has `agent_id` and `agent_type`. The docs say nothing about whether `session_id` is the parent's. | Assume it is the parent's. The reply store routes by `agent_id` (below). |
| Subagents inherit the parent's MCP tools, including Notion. | The implementer finds the Notion tools the same way the skill does today. |
| A subagent cannot ask the user (AskUserQuestion is removed). `SendMessage` continues a finished subagent with its full history, with no setting needed. | Drift returns to the conductor. The user's answer goes back with `SendMessage` (option A, chosen). |
| At least 20 subagents can run at once. | Parallelism is capped by config, not by the platform. |
| A model cannot see its own context size. | The context ceiling is measured by a hook, not by the agent. |

## Approaches considered

- **A. A script-driven conductor in the user's session (chosen).** `run.py` decides which tickets run,
  their Risk, their agent, and their state. Claude only dispatches subagents and relays what they
  return. It keeps the plugin's rule that the script decides. It is the most work: the hook, the
  scripts, the skills and a new agent all change.
- **B. Headless `claude -p` processes, one per ticket.** Each ticket gets a real separate session, so the
  reply store collision disappears. Rejected: drift cannot return into the user's conversation,
  `SendMessage` continuation is lost, and the cost is harder to see.
- **Workflow script.** Rejected: it cannot pause for the user's yes on drift, and a plugin cannot ship
  one that runs without the user's opt-in each time.

## Design

### Overview

```
You ──/sdlc:run EPIC-n──▶ CONDUCTOR (your session; run.py decides, Claude relays)
                            run.py plan → [{ticket, risk, agent, model}], capped at maxParallel
      ┌────────────────────┬─────────────────────────┐
  sdlc-implementer     sdlc-implementer        sdlc-implementer-high
  Sonnet·medium        Sonnet·medium           Opus·high ──verify passes──▶ sdlc-reviewer
      │                    │                        ◀── findings, one fix round ──┘
      └── report (~1K): status, PR url, checks, notes, to-file, or STOP + proposal ──▶ conductor
  drift: conductor shows proposal → your yes → SendMessage to the same subagent → it amends, continues
```

### 1. Risk on every ticket

- New Tickets fields: `Risk` (select: `Normal`, `High`) and `Risk reason` (text).
  `references/notion-model.md` documents them. **They are optional**: they are not added to
  `NEEDED["tickets"]`, so `sync`, `ticket`, `refine` and `plan` keep working on a database without them.
  If the fields are missing, `plan.py` proposes no Risk and writes none, and `run.py` treats every ticket
  as `Normal` and says once: "Add Risk and Risk reason to the tickets database to use High."
- `/sdlc:plan` proposes a Risk for each Task in its proposal. `plan.py` refuses `High` without a
  reason. The user approves the Risk with the rest of the plan, the same as today.
- A ticket with no Risk (made before this change, or by `/sdlc:ticket`) counts as `Normal`. `run.py`
  lists such tickets in its report so the user can see the default was used.
- Risk → agent: `Normal` → `sdlc-implementer` (Sonnet, medium). `High` → `sdlc-implementer-high`
  (Opus, high). There is no Haiku level: Shai's rule is that implementers run on Sonnet.

### 2. One procedure, two readers

- The procedure body of `skills/implement/SKILL.md` moves to `references/implement-procedure.md`.
- `skills/implement/SKILL.md` keeps its frontmatter and the `<run>` definition, then says to read and
  follow the reference. Its behaviour is unchanged.
- The agents' bodies point at the same file through `${CLAUDE_PLUGIN_ROOT}`. A short "subagent" section
  in the reference lists what differs for a subagent:
  - **Drift:** do not wait for the user. Run `implement.py end`, then return `STOP` with the problem and a
    proposal (amend, split or send back) with a recommendation. On an amend yes, arriving by
    `SendMessage`, do the amend steps and continue.
  - **New work:** do not file it. List it under "to file" in the report.
  - **Report:** the fixed report format (section 6), and nothing else.
- A test checks that the skill and both agents reference the procedure file, so a second copy cannot
  grow back.

### 3. The agents

`agents/sdlc-implementer.md`, `agents/sdlc-implementer-high.md`, `agents/sdlc-reviewer.md`.

- Frontmatter: `model`, `effort`, and `disallowedTools: Agent, WebSearch, WebFetch, Skill`.
  Implementers and the reviewer may not spawn agents. Notion MCP tools stay available because their
  prefix is not known in advance, so a `tools` allowlist cannot name them.
- The two implementer files differ only in frontmatter. A test keeps their bodies identical.
- `sdlc-reviewer` is read-only (`disallowedTools` adds `Edit, Write`). It reads the diff against the
  start commit and the brief, and returns findings ranked by severity. It runs on Opus, because it only
  runs for `High` tickets.

### 4. Reply store: route by subagent

The run id **is** the conductor's `${CLAUDE_SESSION_ID}` (the skill body substitutes it). The layout is:

```
runs/<session>/run.json            the conductor's run (run.py's own Notion reads, as today)
runs/<session>/agents.json         agent_id → TKT-n claims; survives every ticket begin/end
runs/<session>/tickets/<TKT-n>/    one ticket's run.json and saved replies
runs/<session>/tickets/<TKT-n>/review.md   the reviewer's findings (section 6)
```

`replies.begin()` and `end()` for a ticket touch only that ticket's folder. Only the conductor's
`run.py begin` clears `runs/<session>`.

The problem: `replies.begin()` deletes and recreates `runs/<session>`. Two subagents that share the
parent's `session_id` would wipe each other's saved Notion replies.

The fix:
- Inside a conductor run, every ticket has its own folder: `runs/<run-id>/<TKT-n>/`. The scripts take
  `--session <run-id> --ticket TKT-n`. The folder of a single-ticket `/sdlc:implement` is unchanged.
- **Claiming:** a new PreToolUse hook on `Bash` sees `implement.py begin TKT-n` with an `agent_id` in the
  payload. It records `agent_id → TKT-n` in `runs/<run-id>/agents.json`.
- **Saving:** `replies.capture()` looks up the payload's `agent_id`. If it has a claim, the reply is
  saved to that ticket's folder. With no `agent_id` (the main session), it behaves as today.
- Large replies: `replies._reply()` accepts a saved `tool-results` file only under the transcript's own
  folder. A subagent's transcript may sit in a sub-folder of the session's folder. The rule becomes:
  under the **session's** folder (the parent of any `subagents/` part of `transcript_path`). Live test 6
  confirms where a subagent's large results land before this is coded.
- An `agent_id` with no claim is ignored. A missing reply makes the script ask for the read again,
  which is safe. A mis-routed reply would be unsafe.
- Concurrent writes to `agents.json` use write-temp-then-rename.

### 5. Context ceiling

- The PostToolUse hook gains a check for implementer subagents (`agent_type` starts with
  `sdlc-implementer`). It reads the latest assistant `usage` in the subagent's transcript and sums
  `input + cache_read + cache_creation`.
- Above `contextCeiling` (config, default 150000), the hook returns `additionalContext`: "Context
  ceiling reached. Commit your work, run `implement.py end`, and return RESUME with what is left."
- The conductor then starts a fresh subagent on the same ticket. `implement.py start` already resumes
  from the worktree (`resumed: true`).
- The model never measures anything itself.

### 6. The conductor (`/sdlc:run`, `run.py`)

`skills/run/SKILL.md`, with `disable-model-invocation: true`, so only a typed command starts it.

1. `run.py begin EPIC-n` → the Notion reads it lists → `run.py plan`. `run.py` selects tickets that are
   Ready, of Type Task, owned by Agent and in this repo. It returns, for each ticket:
   `{ticket, risk, risk_reason, agent, model}`. It also returns the run id and `maxParallel`
   (config, default 3).
2. Claude dispatches up to `maxParallel` subagents **in the background** (`run_in_background: true`).
   Each prompt holds only the ticket id and the run id. The skill is an event loop: each completion
   notification → `run.py record` → `run.py next` says what to do (dispatch a waiting ticket, relay a
   STOP, start a review, resume, or finish). Foreground dispatch is not used, because it returns only
   when every agent is done, so no slot could refill and no STOP could be handled while others run.
3. Each subagent returns one report, in this exact form:
   ```
   RESULT: DONE | REVIEW | STOP | RESUME | REFUSED
   TICKET: TKT-n   STATUS: <new status>   PR: <url or none>
   CHECKS: <command> → <exit>  (one per line, from verify)
   NOTES: <the script's notes, word for word>
   TO FILE: <one line per new piece of work, or none>
   STOP: <problem; proposal amend|split|send-back; recommendation>   (STOP only)
   ```
4. The conductor records each report with `run.py record TKT-n` (the report goes in on stdin, and
   `run.py` parses it). The script owns the run's state, not Claude's memory.
5. **Review for High:** the high implementer returns `RESULT: REVIEW` after `verify` passes and before
   `finish`. The conductor dispatches `sdlc-reviewer`, which writes its findings to the ticket's
   `review.md` and returns only a count by severity. The findings text never passes through the
   conductor. The conductor tells the same implementer, with `SendMessage`, to read `review.md`. The
   implementer gets one fix round: it fixes every finding marked `must-fix`, verifies again, finishes,
   and lists any finding it did not fix in the PR summary. If `SendMessage` fails, a fresh high
   implementer starts with "phase: review-fix, findings in review.md" and resumes from the worktree.
6. **Drift (STOP):** the conductor shows the proposal to the user. Other tickets keep running. On the
   user's yes to an amend, `SendMessage` goes to the same subagent. Split and send back end the ticket.
   If `SendMessage` fails, the conductor falls back to a fresh subagent, which resumes from the
   worktree.
7. **RESUME:** a fresh subagent on the same ticket, at most twice per ticket. After that, STOP and
   report. `implement.py start` already resumes from the worktree. If the worktree is missing, or has
   uncommitted changes the state file does not explain, `start` refuses, and the ticket is reported as
   stopped. Nothing is repaired automatically.
   `run.py plan` also includes `In progress` tickets that have a local state file (left by an
   interrupted run), marked `resume`.
8. End: `run.py summary` prints a table of each ticket with its result, PR and model, plus every
   "to file" line for the user to file with `/sdlc:ticket`.

### 7. What does not change

`implement.py` and its gates, `verify` (a check must fail at the start commit), `finish`, and the Notion
writes. Every Notion write is still printed by a script and checked with `implement.py check`.

## Live tests before building on an assumption

Use a throwaway ticket in a scratch epic, the same way as earlier live runs.

1. Inside a plugin subagent, the hook payload: is `session_id` the parent's, and is `agent_id` present
   in both PreToolUse and PostToolUse?
2. Is `${CLAUDE_SESSION_ID}` substituted in an agent body? (The design does not need it. The answer
   only decides whether the conductor's run id can be simplified.)
3. Is `transcript_path` in a subagent's hook payload the subagent's own transcript, and is its `usage`
   current?
4. Does `SendMessage` continue a background subagent that returned `STOP`, with its context, and does
   its `agent_id` in hook payloads stay the same afterwards? (If it changes, the claim is made again on
   the amend phase's `implement.py begin`, which the design already does.)
5. Does a deferred Notion tool load through ToolSearch inside a subagent?
6. Where does a subagent's large Notion reply get saved (the `tool-results` path), relative to its
   `transcript_path`?

If test 1 or 3 fails, stop and redesign that part before building on it.

## Left to the builder

- Exact names and output shapes of the new `run.py` subcommands, following the `implement.py` pattern
  (exit codes 0, 2 and 3; JSON output).
- How `plan.py` gets Risk into its proposal file and validation.
- Test layout, following `tests/test_*.py`.
- README section for `/sdlc:run`.

## Calls made without Shai (check these)

- Risk has two levels, `Normal` and `High`. There is no Low/Haiku level.
- A ticket without Risk counts as `Normal`.
- `maxParallel` defaults to 3, and `contextCeiling` defaults to 150000.
- The reviewer runs on Opus. Implementers get one fix round after the review.
- A ticket can be resumed at most twice.
- `/sdlc:ticket` cannot run from a subagent, so new work is listed for the user to file.
- Risk and Risk reason are optional fields. Without them, everything runs as Normal.
- Subagents run in the background, and the conductor is an event loop driven by `run.py next`.
- The reviewer writes findings to a file. The implementer fixes only `must-fix` findings and lists the
  rest in the PR.
- A broken or dirty worktree on resume stops the ticket, with no automatic repair.
- Interrupted `In progress` tickets are picked up again by the next `/sdlc:run`.
