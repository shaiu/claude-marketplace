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
  They are switched on with `"risk": true` in `.claude/sdlc.json`. When it is off, `plan.py` proposes no
  Risk and writes none, and `run.py` treats every ticket as `Normal` and says once: "Add Risk and Risk
  reason to the tickets database, and set \"risk\": true in .claude/sdlc.json, to use High."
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

The problem: `replies.begin()` deletes and recreates `runs/<session>`. The probe confirmed that a
subagent's hook payload carries the **parent's** `session_id`, so two implementers would wipe each
other's saved Notion replies.

The fix keeps every existing folder name and adds sibling folders:

```
runs/<session>/                 a main-session run, exactly as today (sync, plan, /sdlc:implement, run.py)
runs/<session>--TKT-n/          one subagent ticket's run: its run.json and saved replies
claims/<session>.json           {agent_id: {"folder": "<session>--TKT-n", "ceiling": N}}; written by the claim hook
                                (an older file holds the folder name alone as the value)
implement/TKT-n.json            the ticket's state, as today
implement/TKT-n.review.md       the reviewer's findings
implement/TKT-n.report.json     the implementer's last report (section 6)
```

- The conductor puts `<session>--TKT-n` in the dispatch prompt. The implementer passes it as
  `--session`. `run_folder()` already accepts the name, because it allows letters, digits and `-`.
  `${CLAUDE_SESSION_ID}` is **not** substituted in an agent body (probe), so the agent never uses it.
- **Claiming:** a new PreToolUse hook on `Bash` (`scripts/claim.py`). When the payload has an
  `agent_id` and the command runs `implement.py` with `--session <payload session_id>--TKT-n`, it
  records `agent_id → <session>--TKT-n` in `claims/<session>.json`. The write goes to a temp file and
  is renamed into place. The probe confirmed that `agent_id` is in PreToolUse and PostToolUse payloads,
  and that it stays the same after `SendMessage`.
- **Saving:** `replies.capture()` looks up the payload's `agent_id` in the claims. If there is a claim,
  it saves to that folder. With no `agent_id` (the main session), it behaves as today. An `agent_id`
  with no claim saves nothing. A missing reply makes the script ask for the read again, which is safe.
  A mis-routed reply would be unsafe.
- `replies.begin()` for `<session>` deletes only `<session>`, the same as today. Sibling folders older
  than 24 hours are cleaned up as today, and so are claims files older than 24 hours.
- Large replies: the probe showed that a subagent's `transcript_path` is the parent's transcript.
  A subagent's large results are saved under `<project>/<session>/tool-results/`. The existing
  containment rule (the transcript's parent folder) already accepts them, so **no change is needed**.

### 5. Context ceiling

- `scripts/ceiling.py`: a second PostToolUse hook, matcher `.*`. It exits at once unless `agent_type`
  starts with `sdlc:sdlc-implementer`. Agent types are namespaced by the plugin (probe:
  `probe:probe-agent`).
- The subagent's own transcript is
  `<dirname(transcript_path)>/<session_id>/subagents/agent-<agent_id>.jsonl` (probe). The hook reads the
  last `assistant` line's `usage` and sums `input_tokens + cache_read_input_tokens +
  cache_creation_input_tokens`. It reads from the end of the file, not the whole file.
- At or above the ceiling, it prints a PostToolUse
  `hookSpecificOutput.additionalContext`: "sdlc: context ceiling reached (N tokens). Commit your work,
  run `implement.py end`, write your report with RESULT: RESUME, and stop."
- The ceiling is `contextCeiling` of the repository's config (default 150000). The claim hook records
  it in the claim, read from the main checkout's `.claude/sdlc.json` through the payload's `cwd`:
  `implement.py end` deletes the run folder before the coding starts, but the claim stays.
- The conductor then starts a fresh subagent on the same ticket. `implement.py start` already resumes
  from the worktree (`resumed: true`).
- For scale: the probe's minimal plugin agent started at about 44K tokens.

### 6. The conductor (`/sdlc:run`, `run.py`)

`skills/run/SKILL.md`, with `disable-model-invocation: true`, so only a typed command starts it.
`run.py` decides every step. Claude runs its commands, dispatches what it says, and shows the user what
it says to show.

1. **Plan.** `run.py begin EPIC-n` → the Notion reads it lists (both views, all properties) →
   `run.py plan EPIC-n`. It selects tickets of this epic that are `Ready`, `Task`, owned by `Agent` and
   in this repository. It also selects `In progress` tickets that have a local state file (an
   interrupted run), marked `resume`. It gives each one a Risk and an agent, saves the run state in
   `run/EPIC-n.json`, and ends the Notion run. Later steps read only local files.
2. **Loop.** `run.py next EPIC-n` prints a list of actions. Claude does them, and calls `next` again
   whenever a subagent finishes (background completion notification) or the user answers:
   - `dispatch`: the agent name, model and exact prompt (ticket id, `--session` name, phase). Claude
     launches it in the **background**. Then `run.py dispatched EPIC-n TKT-n`.
   - `send`: the ticket's agent and the exact message for `SendMessage`. `run.py` finds the agent id
     in the claims file, so Claude never types it.
   - `review`: dispatch `sdlc-reviewer` for a High ticket (prompt given).
   - `ask`: show a STOP proposal to the user, word for word. The user's answer is recorded with
     `run.py answer EPIC-n TKT-n amend|split|send-back|stop`.
   - `wait`: subagents are still running; do nothing until a notification.
   - `done`: run `run.py summary EPIC-n` and report it.
   At most `maxParallel` (config, default 3) implementers run at once. Foreground dispatch is not used:
   it returns only when every agent is done, so no slot could refill and no STOP could reach the user
   while other tickets run.
3. **Reports go to a file, not through the conductor.** The implementer's last step is
   `implement.py report <run>`, with `RESULT` and, when relevant, `STOP` and `TO FILE` lines on stdin.
   The script adds the status, PR, check results and notes from the ticket's state, and saves
   `implement/TKT-n.report.json`. The subagent's final reply is one line. `run.py next` reads the
   report files. Results: `DONE`, `REVIEW`, `STOP`, `RESUME`, `REFUSED`.
4. **Review for High.** The high implementer reports `REVIEW` after `verify` passes and before
   `finish`. `next` → `review`: `sdlc-reviewer` writes `implement/TKT-n.review.md` (findings ranked
   `must-fix`, `should-fix`, `note`) and replies with counts only. `next` → `send`: the implementer
   reads `review.md` and gets one fix round. It fixes every `must-fix`, verifies again, finishes, and
   lists every finding it did not fix in the PR summary. If `SendMessage` fails, `next` dispatches a
   fresh high implementer with phase `review-fix`, and it resumes from the worktree.
5. **Drift (STOP).** `next` → `ask`. Other tickets keep running. On `amend`: `send` the user's yes to
   the same agent, which amends and carries on. On `split` or `send-back`: the ticket ends as stopped.
   If `SendMessage` fails: a fresh implementer with phase `amend-approved`.
6. **RESUME.** A fresh implementer on the same ticket, at most twice per ticket. After that, the
   ticket ends as stopped. If the worktree is missing, or has uncommitted changes the state does not
   explain, `implement.py start` refuses, and the ticket is reported as stopped. Nothing is repaired
   automatically.
7. **End.** `run.py summary EPIC-n`: a table of each ticket with its result, PR, agent and model, plus
   every `TO FILE` line, for the user to file with `/sdlc:ticket`.

### 7. What does not change

`implement.py` and its gates, `verify` (a check must fail at the start commit), `finish`, and the Notion
writes. Every Notion write is still printed by a script and checked with `implement.py check`.

## Live tests (run 2026-12-09 with a throwaway probe plugin, headless, Sonnet)

| Question | Answer |
|---|---|
| `session_id` in a subagent's hook payload | The parent's. |
| `agent_id` / `agent_type` | Present in PreToolUse and PostToolUse. Type is namespaced: `probe:probe-agent`. Same `agent_id` after `SendMessage`. |
| `${CLAUDE_SESSION_ID}` in an agent body | **Not** substituted. `${CLAUDE_PLUGIN_DATA}` and `${CLAUDE_PLUGIN_ROOT}` are. |
| Env in hooks | `CLAUDE_PLUGIN_DATA` is set. `CLAUDE_SESSION_ID` is not. |
| `transcript_path` in a subagent's payload | The parent's transcript. The subagent's own is `<dir>/<session>/subagents/agent-<agent_id>.jsonl`, with `usage` on each assistant line. |
| `SendMessage` to a finished subagent | Works. It continued with its context. |
| ToolSearch inside a subagent | Works. The Notion tool prefix depends on the connection (`mcp__claude_ai_Notion__*` here), so tools are found by name suffix, as the skills already do. |
| Large results from a subagent | Saved under `<project>/<session>/tool-results/`, inside the existing containment rule. |

Still to confirm in the first real run: a real Notion view reply from a subagent is saved by the hook
into the claimed folder.

## Left to the builder

- Output shapes of the `run.py` subcommands, following the `implement.py` pattern (exit codes 0, 2
  and 3; JSON output).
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
- Risk is switched on with `"risk": true` in `.claude/sdlc.json`, which says the database has the two
  fields. It is off by default. This avoids guessing from Notion's reply whether a field exists.
- The reviewer writes findings to a file. The implementer fixes only `must-fix` findings and lists the
  rest in the PR.
- A broken or dirty worktree on resume stops the ticket, with no automatic repair.
- Interrupted `In progress` tickets are picked up again by the next `/sdlc:run`.
