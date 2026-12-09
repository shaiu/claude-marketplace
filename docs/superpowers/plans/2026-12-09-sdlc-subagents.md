# sdlc `/sdlc:run`: Ready tickets as subagents. Implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `/sdlc:run EPIC-n` works an epic's Ready tickets, each in a fresh background subagent that
Risk picks. The user's session stays a small conductor that `run.py` drives.

**Architecture:** There are three hooks. `replies.py` (existing) routes a subagent's Notion replies to
that ticket's own folder. `claim.py` (new) records which agent owns which ticket. `ceiling.py` (new)
stops an implementer at a context ceiling. The `implement` procedure moves to one reference file that
the skill and two agent variants share. `run.py` (new) is a state machine over local files that prints
the next actions.

**Tech Stack:** Python 3 standard library, `unittest`, Claude Code plugin skills, agents and hooks.

**Spec:** `docs/superpowers/specs/2026-12-09-sdlc-subagents-design.md`. Read it before any task.

## Global Constraints

- Everything is in `plugins/sdlc/`. Paths below are relative to it unless they start with `docs/`.
- Run the tests with `python3 -m unittest discover -s plugins/sdlc/tests` from the repo root. All
  tests pass at the end of every task.
- Script exit codes: 0 ok, 2 stop (message on stderr), 3 `{"need": [...]}`. Output is JSON on stdout.
- A hook never fails the tool call: it catches every exception, writes to stderr and exits 0.
- Files under the plugin data folder are written with mode `0o600` through `replies._save`. Folders
  are made with `0o700`.
- Folder and file names: `runs/<session>--TKT-n/`, `claims/<session>.json`,
  `implement/TKT-n.report.json`, `implement/TKT-n.review.md`, `run/EPIC-n.json`.
- Agent names: `sdlc-implementer` (model `sonnet`, effort `medium`), `sdlc-implementer-high` (`opus`,
  `high`), `sdlc-reviewer` (`opus`, `medium`). Hook payloads show them as `sdlc:<name>`.
- Config keys (all optional): `"risk"` (bool, default false), `"maxParallel"` (int 1–10, default 3),
  `"contextCeiling"` (int ≥ 50000, default 150000).
- Report results: `DONE`, `REVIEW`, `STOP`, `RESUME`, `REFUSED`. Drift outcomes: `amend`, `split`,
  `send-back`. A ticket can be resumed at most twice. The reviewer gets one fix round.
- Never merge, deploy, or let Claude type ticket data for a script (spec, "Anti-goals").
- Prose in skills, agents, references and README follows the style of the existing skills.

## Review Focus

1. **Two implementers reading Notion at the same moment.** Each one's replies must land only in its own
   `runs/<session>--TKT-n/`. Test: `test_two_agents_replies_do_not_mix` (Task 1).
2. **The user runs `/sdlc:sync` in the conductor session while subagents work.** That `begin` must not
   delete any `<session>--TKT-n` folder or the claims file. Test: `test_session_begin_keeps_ticket_folders`
   (Task 1).
3. **A subagent's Bash command names another session's id.** Nothing may be claimed. Test:
   `test_claim_ignores_foreign_session` (Task 1).
4. **A transcript that is missing, empty or ends mid-line.** The ceiling hook stays silent and never
   crashes. Test: `test_ceiling_tolerates_bad_transcript` (Task 2).
5. **A report written twice for one ticket (a RESUME, then DONE).** `run.py next` acts only on the newest
   report, once. Test: `test_next_acts_on_each_report_once` (Task 6).

---

### Task 1: Route subagent Notion replies by claim

Model: **opus**. Reason: concurrency. Parallel hook processes write one claims file, and a wrong route
silently corrupts another ticket's reads.

**Files:**
- Create: `scripts/claim.py`
- Modify: `scripts/replies.py` (`run_folder`, `begin`, `capture`; new `claimed_folder`, `save_claim`)
- Modify: `hooks/hooks.json` (add PreToolUse, matcher `^Bash$`, running `claim.py`)
- Modify: `tests/test_sync_plan.py` (`Harness.hook` gains `agent_id=None`; when given, the payload has
  `agent_id` and `agent_type: "sdlc:sdlc-implementer"`)
- Test: `tests/test_claims.py`

**Interfaces:**
- Produces: `replies.claims_path(data, session) -> Path` (`<data>/claims/<session>.json`).
- Produces: `replies.save_claim(data, session, agent_id, folder_name) -> None`. It reads, updates, then
  writes a temp file in the same folder and runs `os.replace`.
- Produces: `replies.claimed_folder(data, session, agent_id) -> Path | None`.
- Produces: `claim.claim(payload, data) -> str | None` returns the folder name it claimed.
- `capture(payload, data)`: if `payload.get("agent_id")` is set, the folder is
  `claimed_folder(...)`, and with no claim it returns without saving. Otherwise the folder is
  `run_folder(data, session)`, as today.
- `begin()` cleanup: it still deletes the exact `<session>` folder. Siblings `<session>--*` and
  `claims/*.json` are deleted only when older than 24 hours (claims by mtime).

- [ ] **Step 1: Write the failing tests** in `tests/test_claims.py`, using `Harness`:
  - `test_claim_records_agent_for_ticket_session`: a PreToolUse payload with `agent_id: "a1"`,
    `session_id: SESSION`, and command `python3 /x/implement.py begin TKT-12 --phase start --data D --session SESSION--TKT-12`
    → `claims/SESSION.json == {"a1": "SESSION--TKT-12"}`.
  - `test_claim_ignores_foreign_session`: the command's `--session OTHER--TKT-12` → no claims file.
  - `test_claim_ignores_main_session`: no `agent_id` → no claims file.
  - `test_two_agents_replies_do_not_mix`: begin two ticket runs (`SESSION--TKT-12`, `SESSION--TKT-13`),
    claim `a1` and `a2`, send a tickets-view reply through the hook with `agent_id="a1"` and another
    with `"a2"` → each folder holds exactly its own record.
  - `test_unclaimed_agent_saves_nothing`: hook with `agent_id="zz"` → no new record anywhere.
  - `test_session_begin_keeps_ticket_folders`: after ticket runs exist, `replies.begin(data, SESSION, ...)`
    → `runs/SESSION--TKT-12` and `claims/SESSION.json` still exist, and `runs/SESSION` is fresh.
  - `test_main_session_capture_unchanged`: the existing flow with no `agent_id` saves into `runs/SESSION`.
- [ ] **Step 2: Run** `python3 -m unittest plugins/sdlc/tests/test_claims.py -v` → FAIL (no `claim.py`).
- [ ] **Step 3: Implement** the interfaces above. `claim.py` reads stdin JSON. It matches the command
  with `implement\.py\S*\s+.*--session\s+["']?(<re.escape(session_id)>--TKT-\d+)\b`, calls
  `save_claim`, and has a `main()` that never raises (same shape as `replies.main`). Add the hook entry:
  `{"matcher": "^Bash$", "hooks": [{"type": "command", "command": "python3 \"${CLAUDE_PLUGIN_ROOT}/scripts/claim.py\"", "timeout": 10}]}`
  under `"PreToolUse"`. Update `hooks.json`'s `description` to mention it.
- [ ] **Step 4: Run** the whole suite → PASS.
- [ ] **Step 5: Commit** `sdlc: route a subagent's Notion replies to its ticket's folder`.

### Task 2: Context ceiling hook

**Files:**
- Create: `scripts/ceiling.py`
- Modify: `hooks/hooks.json` (second PostToolUse entry, matcher `.*`, timeout 10)
- Modify: `scripts/sync_plan.py` `config_problems` (validate `maxParallel`, `contextCeiling`, `risk`
  when present; ranges in Global Constraints)
- Test: `tests/test_ceiling.py`

**Interfaces:**
- Consumes: `replies.claimed_folder` (Task 1). The ceiling comes from that folder's
  `run.json["config"].get("contextCeiling", 150000)`.
- Produces: `ceiling.context_size(transcript: Path) -> int | None`. It reads at most the last 256 KiB,
  and uses the last complete line with `type == "assistant"`.
- Produces: `ceiling.check(payload, data) -> dict | None`. It returns
  `{"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": <text>}}` or None.
- Subagent transcript: `Path(transcript_path).parent / session_id / "subagents" / f"agent-{agent_id}.jsonl"`.
- Text, exactly: `sdlc: context ceiling reached ({n} tokens). Commit your work, run implement.py end, write your report with RESULT: RESUME, and stop.`

- [ ] **Step 1: Write the failing tests**:
  - `test_silent_below_ceiling`: usage sums to 149999 → `check` returns None.
  - `test_fires_at_ceiling`: sums to 150000 (`input 10 + cache_read 149000 + cache_creation 990`) → text contains `150000 tokens`.
  - `test_uses_config_ceiling`: `contextCeiling: 60000` in the claimed run's config, usage 61000 → fires.
  - `test_ignores_other_agents`: `agent_type: "probe:x"` → None. Missing `agent_id` → None.
  - `test_ceiling_tolerates_bad_transcript`: a missing file, an empty file, and a last line cut in half
    (the earlier complete line is used) → no exception; None or the earlier line's size.
  - `test_config_rejects_bad_values`: `maxParallel: 0`, `contextCeiling: 1000`, `risk: "yes"` → each named in `config_problems`.
- [ ] **Step 2: Run** `python3 -m unittest plugins/sdlc/tests/test_ceiling.py -v` → FAIL.
- [ ] **Step 3: Implement.** `main()` prints `json.dumps(result)` when there is one, and always exits 0.
- [ ] **Step 4: Run** the whole suite → PASS.
- [ ] **Step 5: Commit** `sdlc: stop an implementer subagent at a context ceiling`.

### Task 3: One procedure, and `implement.py report`

**Files:**
- Create: `references/implement-procedure.md` (sections 1–6 of today's `skills/implement/SKILL.md`,
  moved, plus a new section 7 "When you run as a subagent")
- Modify: `skills/implement/SKILL.md` (keep frontmatter, title, the `$ARGUMENTS`, `<run>` and
  `implement.py` definitions; then: "Read `${CLAUDE_PLUGIN_ROOT}/references/implement-procedure.md` and
  follow it. You are not a subagent: skip its section 7.")
- Modify: `scripts/implement.py` (new subcommand `report`)
- Test: `tests/test_implement.py` (report tests), `tests/test_procedure.py`

**Interfaces:**
- Produces: `implement.py report --data D --session S` with stdin lines `RESULT: <r>`, optional
  `STOP: <text>`, and zero or more `TO FILE: <one line>`. It needs an existing ticket state (the
  ticket is found from the session's `--TKT-n` suffix, or from the open run's details). It writes
  `implement/TKT-n.report.json`:
  `{"ticket": "TKT-n", "result": r, "status": state.get("target"), "pr": state.get("pr"), "checks": [{"command", "exit"} from state["verify"]["results"]] or [], "notes": state.get("notes", []), "stop": text|None, "to_file": [...], "at": time_ns}`.
  `finish()` must also save its `notes` list into the state (`state.update(..., notes=notes)`), because today it only returns them.
  It prints `{"reported": "TKT-n", "result": r}`.
- Refuses with exit 2: an unknown RESULT; `STOP` without a `STOP:` line; `DONE` without a PR in state;
  `REVIEW` without a passing verify for the current commit.
- Section 7 of the reference says, for a subagent:
  - The conductor's prompt gives the ticket, the `--session` value to use in `<run>` (not
    `${CLAUDE_SESSION_ID}`), and the phase: `start`, `review-fix`, `amend-approved`, or `resume`.
  - Drift: never wait for the user. Run `implement.py end`, then `report` with `RESULT: STOP` and a
    `STOP:` line (problem; amend, split or send-back; recommendation), and stop.
  - If the conductor's message later says the user approved the amend, do section 3's Amend and carry on.
  - New work: do not file it. Add a `TO FILE:` line.
  - High risk (`sdlc-implementer-high`): after verify passes, report `REVIEW` and stop. When the message
    says to read `implement/TKT-n.review.md`: fix every `must-fix`, verify again, finish, and list every
    finding not fixed in the finish summary.
  - On the ceiling message: commit, `end`, report `RESUME`, and stop.
  - Every path ends with `implement.py report`. The final reply is one line: `TKT-n: <RESULT>`.

- [ ] **Step 1: Write the failing tests**:
  - In `test_implement.py`: `test_report_done_carries_pr_and_checks` (after a finished ticket →
    report.json has the PR URL, the verify commands with exit codes, and `result == "DONE"`);
    `test_report_stop_needs_reason` (exit 2); `test_report_review_needs_passing_verify` (exit 2
    before verify, 0 after); `test_report_to_file_lines_kept`.
  - In `test_procedure.py`: `test_skill_points_at_procedure` (`SKILL.md` contains
    `references/implement-procedure.md` and does not contain `## 4. Verify`);
    `test_procedure_has_every_section` (headings `## 1. Start` … `## 7. When you run as a subagent`).
- [ ] **Step 2: Run** the two test files → FAIL.
- [ ] **Step 3: Implement** `report(args)` in `implement.py`, add it to `arguments()` (with `--session`
  required), and move the procedure text. Keep every existing sentence of sections 1–6 word for word,
  except that the "Report" section says that a subagent follows section 7.
- [ ] **Step 4: Run** the whole suite → PASS.
- [ ] **Step 5: Commit** `sdlc: share the implement procedure and add implement.py report`.

### Task 4: The three agents

**Files:**
- Create: `agents/sdlc-implementer.md`, `agents/sdlc-implementer-high.md`, `agents/sdlc-reviewer.md`
- Test: `tests/test_agents.py`

**Interfaces:**
- Consumes: `references/implement-procedure.md` section 7 (Task 3).
- Implementer frontmatter: `name`, a `description` that says it is dispatched by `/sdlc:run` only,
  `model`, `effort` (Global Constraints), `disallowedTools: Agent, WebSearch, WebFetch, Skill`.
- Implementer body (identical in both files): `<run>` is `--data "${CLAUDE_PLUGIN_DATA}" --session <the value the prompt gives>`.
  `implement.py` is `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/implement.py"`. Then: read
  `${CLAUDE_PLUGIN_ROOT}/references/implement-procedure.md` and follow it, section 7 included.
- The reviewer's prompt comes from `run.py` (Task 6) and names the ticket, its worktree and its state file.
- Reviewer: `disallowedTools: Agent, WebSearch, WebFetch, Skill, Edit`. It may Write only
  `${CLAUDE_PLUGIN_DATA}/implement/TKT-n.review.md`. The prompt gives the ticket, the worktree and the
  start commit (the state's `base`). It reads `git diff <base>..HEAD` and the brief (the state file's `brief`). It writes
  findings as `- [must-fix|should-fix|note] file:line: problem. Fix: ...`. Its final reply is only
  `TKT-n review: <a> must-fix, <b> should-fix, <c> note`.

- [ ] **Step 1: Write the failing tests** in `test_agents.py` (parse the frontmatter with a small
  `---` splitter, no YAML library):
  - `test_implementer_bodies_identical`.
  - `test_models_and_efforts` (the exact values from Global Constraints).
  - `test_agents_reference_procedure` (both implementers contain `references/implement-procedure.md`).
  - `test_no_session_variable_in_agents` (no `CLAUDE_SESSION_ID` in any agent file, because the probe
    showed it is not substituted).
  - `test_reviewer_cannot_edit` (`Edit` is in `disallowedTools`).
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Write** the three files.
- [ ] **Step 4: Run** the whole suite → PASS.
- [ ] **Step 5: Commit** `sdlc: ship the implementer and reviewer agents`.

### Task 5: Risk in `/sdlc:plan`

**Files:**
- Modify: `scripts/plan.py` (`validate`, `table`, `properties`)
- Modify: `skills/plan/SKILL.md` (proposal JSON gets `"risk"` and `"risk_reason"` for Tasks when the
  gate says `risk: true`; add one line on when High is right: a security boundary, concurrency, money,
  data loss, never size)
- Modify: `scripts/plan.py` `gate` output (adds `"risk": bool(config.get("risk"))`)
- Modify: `references/notion-model.md` (Risk and Risk reason rows; "optional, switched on by `risk` in the config")
- Modify: `config.example.json` (add `"risk": false, "maxParallel": 3, "contextCeiling": 150000`)
- Test: `tests/test_plan.py`

**Interfaces:**
- When `config["risk"]` is true: every Task must have `risk` in `{"Normal", "High"}`. `High` needs a
  one-line `risk_reason` (non-empty, no newline, at most 200 characters). A runbook step must not have
  `risk`. `properties()` adds `"Risk"` and, when set, `"Risk reason"`. `table()` adds a `Risk` column.
- When it is false: `risk` in a proposal is a problem ("risk is off in .claude/sdlc.json"). Nothing is
  written, and the table has no Risk column.

- [ ] **Step 1: Write the failing tests**: `test_risk_required_when_on`,
  `test_high_needs_one_line_reason`, `test_risk_written_to_ticket_properties`,
  `test_risk_refused_when_off`, `test_table_shows_risk_when_on`.
- [ ] **Step 2: Run** `python3 -m unittest plugins/sdlc/tests/test_plan.py -v` → the new tests FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the whole suite → PASS.
- [ ] **Step 5: Commit** `sdlc: plan proposes a Risk for each task`.

### Task 6: `run.py`, the conductor's state machine

**Files:**
- Create: `scripts/run.py`
- Test: `tests/test_run.py`

**Interfaces:**
- Consumes: `replies.begin/Replies/end` (command `"run"`; add `"run": "run.py"` to `replies.SCRIPTS`),
  `replies.claimed_folder`, `replies.claims_path` (Task 1), `implement.load_state` (state per ticket),
  and the report and review file names (Task 3, Task 4).
- Subcommands (all take `--data`; `begin`, `plan` and `end` also take `--session`):
  - `begin EPIC-n` → opens a replies run, and prints `read`: both views with no `filter_properties`
    (all properties), then the epic page.
  - `plan EPIC-n` → selects tickets (spec §6.1), writes `run/EPIC-n.json`, runs `replies.end`, and
    prints `{"epic", "tickets": [{"ticket","risk","agent","model","resume"}], "risk_off": bool, "max_parallel"}`.
  - `next EPIC-n` → `{"actions": [...]}`, where each action is one of
    `{"do":"dispatch","ticket","agent","model","prompt"}`, `{"do":"send","ticket","agent_id","message"}`,
    `{"do":"review","ticket","prompt"}`, `{"do":"ask","ticket","stop"}`, `{"do":"wait"}`, `{"do":"done"}`.
  - `dispatched EPIC-n TKT-n` and `answer EPIC-n TKT-n amend|split|send-back|stop` update the state.
  - `summary EPIC-n` → `{"tickets": [{"ticket","result","pr","agent","model"}], "to_file": [...], "risk_off": bool}`.
- Ticket states in `run/EPIC-n.json`: `waiting`, `running`, `reviewing`, `asked`, `done`, `stopped`.
  Per ticket it also keeps `resumes` (int), `reviewed` (bool), and `last_report_at` (the `at` of the
  last report acted on).
- `next` rules, in order for each ticket:
  1. A new report (`at > last_report_at`) is consumed once:
     - DONE → `done`.
     - REVIEW → `review` action; state `reviewing` (only when the agent is high and not yet `reviewed`;
       otherwise `stopped`).
     - STOP → `ask`; state `asked`.
     - RESUME → `resumes += 1`; then `waiting` if at most 2, otherwise `stopped`.
     - REFUSED → `stopped`.
  2. A review file newer than the dispatch → `send` to the implementer ("Read <path>; fix every must-fix
     …"). If there is no claim for that ticket, it dispatches instead with phase `review-fix`.
  3. `answer amend` → `send` ("The user approved the amend you proposed. …"), or dispatch with phase
     `amend-approved` when there is no claim. `answer split|send-back|stop` → `stopped`.
  4. `waiting` tickets are dispatched while running implementers number fewer than `max_parallel`.
  5. If nothing is running, reviewing or asked, the result is `done`. Otherwise, if no other action, it
     is `wait`.
- Prompt the script writes (exact form): `Work ticket TKT-n. Use --session <session>--TKT-n. Phase: <phase>. Follow your instructions; end with implement.py report.`
- Risk: `High` maps to `sdlc-implementer-high` / `opus`. Anything else, or risk off, maps to
  `sdlc-implementer` / `sonnet`.

- [ ] **Step 1: Write the failing tests** (use `Harness` for `begin`/`plan`; write report, review and
  claims files directly for `next`):
  - `test_plan_selects_ready_agent_tasks_of_epic` (skips Runbook steps, other owners, other repos,
    other epics, Backlog).
  - `test_plan_resumes_in_progress_with_state`.
  - `test_risk_maps_to_agent_and_model` (High → high/opus; Normal or missing → sonnet; risk off →
    every ticket sonnet and `risk_off: true`).
  - `test_next_respects_max_parallel` (5 waiting, max 3 → exactly 3 dispatch actions).
  - `test_next_acts_on_each_report_once` (a RESUME then a DONE report → one re-dispatch, then `done`;
    calling `next` again gives no repeat).
  - `test_stop_asks_then_amend_sends_to_claimed_agent` (the `send` action has the agent id from the claims file).
  - `test_amend_without_claim_dispatches_amend_approved`.
  - `test_review_flow_high_only` (REVIEW from a Normal ticket → stopped; from a High ticket →
    review, then the review file → send, and a second REVIEW → stopped, because there is one round).
  - `test_resume_limit_two`.
  - `test_summary_lists_to_file_lines`.
- [ ] **Step 2: Run** `python3 -m unittest plugins/sdlc/tests/test_run.py -v` → FAIL.
- [ ] **Step 3: Implement.** Keep `next` a pure function `next_actions(state, reports, reviews, claims, session) -> (actions, new_state)`
  that the CLI wraps, so the tests can call it directly.
- [ ] **Step 4: Run** the whole suite → PASS.
- [ ] **Step 5: Commit** `sdlc: run.py decides each step of an epic run`.

### Task 7: The `/sdlc:run` skill and README

**Files:**
- Create: `skills/run/SKILL.md`
- Modify: `README.md` (a `/sdlc:run` section: what it does, Risk, the config keys, cost note), and
  `.claude-plugin/plugin.json` `description` if it lists commands
- Test: `tests/test_procedure.py` (add `test_run_skill_is_user_only`: frontmatter has
  `disable-model-invocation: true`)

**Interfaces:**
- Consumes: every `run.py` subcommand (Task 6). The skill body defines `<run>` as
  `--data "${CLAUDE_PLUGIN_DATA}" --session "${CLAUDE_SESSION_ID}"` and the same three exit-code rules
  and Notion-tool paragraph as the other skills.
- The skill says: dispatch every `dispatch` action with the Agent tool, using
  `subagent_type: "sdlc:<agent>"`, the given `model`, the given `prompt` verbatim, and
  `run_in_background: true`. Then run `run.py dispatched`. Do `send` with `SendMessage`. Show `ask` word
  for word and record the answer. After every completion notification, run `run.py next`. **Never** read
  a diff, a brief or a report file yourself. **Never** send `effort`.
- At `done`: show `summary` as a table, then the `TO FILE` lines with the `/sdlc:ticket` command for
  each.

- [ ] **Step 1: Write the failing test** `test_run_skill_is_user_only`.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Write** the skill and the README section.
- [ ] **Step 4: Run** the whole suite → PASS.
- [ ] **Step 5: Commit** `sdlc: add /sdlc:run`.

### Task 8: First live run and measurement (with Shai)

No code. This is done in the controller's session with Shai, after the final review.

- [ ] **Step 1:** `python3 -I .handoff/usage_scan.py 7`, and save the output as the baseline.
- [ ] **Step 2:** Shai restarts Claude Code with the branch's plugin loaded, so the hooks are active.
  He sets `"risk": true` and adds the two Notion fields on a scratch epic with at least two Ready
  tickets, one of them High.
- [ ] **Step 3:** Shai types `/sdlc:run EPIC-<scratch>`. Confirm:
  - Each ticket's replies are saved in `runs/<session>--TKT-n/`, which is the one open item from the
    spec's live tests.
  - Two tickets run in parallel.
  - The High ticket goes through the review.
  - Every PR opens.
- [ ] **Step 4:** `usage_scan.py` again. Report the conductor session's cost and each subagent's model
  and cost against the baseline.
