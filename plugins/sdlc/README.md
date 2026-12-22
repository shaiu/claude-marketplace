# sdlc

Take work from a Notion epic to merged code, with Notion as the ticket system and Claude Code as the worker.

This version has seven skills:

- `/sdlc:sync` brings ticket statuses and the epic page up to date from GitHub.
- `/sdlc:ticket` files something noticed mid-session as one Backlog ticket, then gets back to work.
- `/sdlc:implement` works one Ready ticket to an open pull request, in its own worktree.
- `/sdlc:implement --factory` (for a routine, with nobody at the keyboard) picks the lowest-Order eligible Ready ticket in the repository, claims it with a run token in a `Run` text property on the Tickets database, and works it to a pull request. The token starts with the UTC date, and once today's tokens across every repository reach `dailyRunCap`, it picks nothing. On any stop it sets the ticket to Refined and adds one comment, and keeps the token so the stopped run still counts; it never sets Ready.
- `/sdlc:refine` refines an epic page, or completes a Backlog ticket's brief and moves it to Refined.
- `/sdlc:plan` plans one refined epic: the spec and plan as one pull request, then the tickets in Notion.
- `/sdlc:run` runs an epic's Ready tickets in parallel, each in a background subagent, to open pull requests.
- `/sdlc:review [PR]` reviews a pull request on an `epic-<n>/<key>` branch against its ticket's brief and keeps one comment on it with ranked findings. It never approves, requests changes or merges. With no PR named (a routine a pull request event started), it takes the open pull request whose head is the checked-out commit.

To run implement, review and sync unattended as Claude Code routines, see [docs/routines.md](docs/routines.md).

## What it reads and writes

| | |
|---|---|
| Reads from Notion | Your epics and tickets databases, and the epic page |
| Reads from GitHub | Pull requests and branch names, only in the repos your config lists |
| Writes to Notion | Sync: a ticket's `Status` and `PR`, and dated lines under `## Sync log` on the epic page. Ticket: one new page in your tickets database. Implement: the ticket's `Status`, `Branch` and `PR`, and, only with your yes, an amended brief with a dated line under `## Changes`. Refine: the epic page's refined sections, and, only after your typed yes, its `Done when` or a new epic split from it; or a ticket's brief, `Status`, `Key`, `Owner`, `Repo` and `Acceptance`. Plan: the epic's tickets, created as new pages with their `Depends on` and `Hold until`, a dated line at the end of the epic page, and, only after your yes, a change to the epic's text with a dated line |
| Writes to GitHub | Implement: pushes the ticket's branch `epic-<n>/<key>` and opens one pull request. Plan: pushes `epic-<n>/plan` and opens one pull request with `epics/EPIC-n/spec.md` and `plan.md`. Review: one comment on the pull request it reviews, edited on a later review. Sync, ticket and refine write nothing |
| Writes in the repo | Implement: a worktree under `.worktrees/` (or the config's `worktrees`) on the ticket's branch. Plan: a worktree `epic-<n>-plan` there on `epic-<n>/plan`, and the proposed tickets in `epic-<n>-tickets.json` beside it |
| Runs on your machine | Implement only: the check commands the ticket's `Accepted when` names, in the worktree |
| Keeps on your machine | While a skill runs, Notion's replies about your two databases, in the plugin's data folder; deleted when the run ends. For implement, each started ticket's brief, commit and check results in `implement/TKT-n.json` there, for plan, each planned epic's progress in `plan/EPIC-n.json`, and for run, each epic's run state in `run/EPIC-n.json` and each subagent's report in `implement/TKT-n.report.json`, and for review, each reviewed pull request's diff in `review/<owner>-<repo>-<n>.diff`, until you delete them |
| Never | Merges, deploys, runs a runbook step, or deletes or archives. Only refine changes an epic property (`Done when`), and only after your typed yes |

The rules that decide each change are code (`scripts/sync_plan.py`, `scripts/ticket.py`, `scripts/implement.py`, `scripts/refine.py`, `scripts/plan.py` and `scripts/review.py`, with tests). Claude makes the Notion calls, but the ticket data does not pass through it: a hook (`scripts/replies.py`) saves each reply as Notion returned it, and the script reads those. The script refuses reads from before the run, and after a write it checks only against reads made after it. The writes themselves are made by Claude; that check is what catches a wrong one.

The hook runs after Notion queries, page fetches, page updates and page creation (and any other tool whose name ends the same way). Unless a run of one of the skills is open in that session it does nothing. It saves only replies about the two databases in your config.

It runs only when you type it.

## You need

- Your own Notion connection in Claude Code, able to query a database view. Any way of connecting works; the plugin ships none.
- The two databases described in [references/notion-model.md](references/notion-model.md).
- The GitHub CLI (`gh`), signed in with access to every repo in your config.
- Hooks allowed to run. With hooks turned off, sync stops without writing.
- Python 3.9 or newer.

## Install, per project

Run this inside the repository that should use the plugin:

```bash
claude plugin marketplace add shaiu/claude-marketplace
claude plugin install sdlc@shaiu-plugins --scope project
```

Keep `--scope project`. The default scope is `user`, which turns the plugin on in every repository you open.

Committing the project's settings is not enough for another machine: each machine must also trust the folder and run the install.

## Configure

Copy [config.example.json](config.example.json) to `.claude/sdlc.json` in the repository, fill it in and commit it.

- `notion.epics`, `notion.tickets`: the `collection://` URL of each database. Ask Claude to fetch the database in Notion and give you that URL.
- `notion.epicsView`, `notion.ticketsView`: the link to one view of each database (in Notion, open the view's menu and copy its link). Use a view with **no filter**. A ticket a view hides is still found through the epic's `Tickets` relation, at the cost of one extra read each; an epic a view hides is not found.
- `repos`: every repository an epic may touch, each with its default branch.
- `worktrees` (optional): the folder `/sdlc:implement` makes worktrees in, inside the repository. Default `.worktrees`. It must be ignored by git.
- `runbookOwner` (optional): the `Owner` value `/sdlc:plan` gives runbook steps, the steps only a person runs. Needed only when a plan has one.
- `risk` (optional, default `false`): turn on Risk for `/sdlc:run`. Add the `Risk` and `Risk reason` properties to the tickets database first.
- `maxParallel` (optional, default `3`, from 1 to 10): how many implementers `/sdlc:run` runs at once.
- `contextCeiling` (optional, default `150000`, at least `50000`): the context size, in tokens, at which an implementer stops, reports `RESUME` and hands over to a fresh one.
- `dailyRunCap` (optional, default `3`, at least `1`): how many tickets `/sdlc:implement --factory` claims in one UTC day, counted from the dated tokens in `Run` across every repository, since factory runs share one usage pool. A run that stopped after its claim counts too. Set the same value in every repository's config.
- `explainer` (optional, default `false`): after a verified refine, `/sdlc:refine` publishes a read-only explainer page of the epic or ticket, as a claude.ai artifact, and gives its link. It costs about 10–15K output tokens a page.

Without a valid config the skill stops.

## Use

```
/sdlc:sync EPIC-3     one epic
/sdlc:sync            every epic that is not Done or Dropped

/sdlc:ticket Retry loop never backs off            unlinked, for the weekly review
/sdlc:ticket Retry loop never backs off EPIC-3     linked to EPIC-3

/sdlc:implement TKT-12                             run it in the ticket's repository

/sdlc:refine EPIC-3                                refine the epic page
/sdlc:refine TKT-12                                complete a Backlog ticket's brief

/sdlc:plan EPIC-3                                  run it where the spec and plan belong

/sdlc:run EPIC-3                                   run the epic's Ready tickets in this repository
```

## What sync decides

The pull request is the one in the ticket's `PR` field. If that is empty, it is looked up by the branch `epic-<n>/<key>` in the ticket's `Repo`; pull requests from forks are ignored in that lookup.

| GitHub shows | Ticket becomes |
|---|---|
| Merged into the default branch | Done (reported if a hold was still filled) |
| Merged into another branch, or closed unmerged | Unchanged, reported |
| Open draft, `Hold until` filled | Held |
| Open draft, no hold | In progress |
| Open and ready | In review (reported if a hold is still filled) |
| Branch, no pull request | In progress, if it had not started |

- A `Refined` ticket whose dependencies are all `Done` becomes `Ready`.
- `Done` and `Dropped` tickets keep their status. Runbook steps are never moved by GitHub.
- Each `Done` ticket gets one line on the epic page. When every ticket that is not `Dropped` is `Done`, a line says the epic is ready to close.
- A merge already written down is not written again: any line on the epic page that links the ticket's `PR` and says "merged" counts, whoever wrote it. The match is on those words, so a line such as "to be merged later" with the link counts too.
- Running it twice changes nothing the second time.
- If GitHub cannot be read, nothing is written.

## What ticket files

One page in the tickets database: the line as `Ticket`, `Status` Backlog, `Type` Task, `Repo` if the session's repository is in the config, and a body with two or three sentences of context, the repo, branch and commit it was noticed on, and the date it was filed.

- It links an epic only if you name one (`EPIC-n` at the start or end of the line) or the session is on a branch named `epic-<n>/…`. An epic that is `Done` or `Dropped` is refused when named and skipped when taken from the branch.
- It leaves `Key`, `Branch`, `PR`, `Owner`, `Hold until`, `Acceptance` and `Depends on` empty. Without a `Key`, sync never looks for a branch or pull request for the ticket, so a branch someone else is working on cannot move it.
- Text that looks like a token, key or password is refused before anything is sent.
- After creating the page it reads it back and reports anything that did not land. It never creates a second page in the same run.

## What implement does

It starts only when the ticket is `Ready`, its `Type` is `Task`, its `Owner` is `Agent`, every ticket it `Depends on` is `Done`, it has an epic that is not closed and a valid `Key` no other ticket in the epic has, and its `Repo` is the repository the session is in. The branch `epic-<n>/<key>` must not exist yet, here or on GitHub.

1. **Start.** Makes the worktree from the default branch on GitHub, keeps the brief as read and the time, and sets the ticket to `In progress` with its `Branch`.
2. **Work.** Claude reads the brief, the spec and plan it names, and works in the worktree. New work found along the way is filed with `/sdlc:ticket`. If the ticket itself is wrong, Claude stops and proposes to amend it, split it or send it back to refine; it amends only on your yes, and logs the change on the ticket.
3. **Verify.** The script runs the checks that `Accepted when` names, at a clean commit, and records each exit code.
4. **Finish.** Only if those checks passed at the current commit: pushes the branch and opens the pull request. Its description starts with the brief as read, and when it was read; then any changes to the ticket, the acceptance as first read if it changed, what was done, each check with its output, the plugin version, and the lines `Epic: EPIC-n`, `Ticket: TKT-n`, `Task: <key>`. With `Hold until` filled, the pull request is a draft titled `HOLD until <step>: <title>` and the ticket becomes `Held`; otherwise `In review`, with the `PR` link.

Each Notion write is read back. If the session ends midway, running `/sdlc:implement TKT-n` again on the same machine picks up the worktree. It never opens a second pull request for the same branch, and it never merges.

## What refine does

It reads first: the epic or ticket in Notion, then the repository's `CLAUDE.md`, decision records and the code involved. Then it reports what already exists, with paths, and asks its open questions in one batch, each with a recommendation. Nothing is written until you have answered.

- **An epic** (not `Done` or `Dropped`) gets five sections on its page: `Problem`, `Wanted outcome`, `Constraints`, `What already exists`, `Open questions`. Each one says what in it was inferred. They end with `Refined by /sdlc:refine on <date>.` The first time, they are inserted before `## Sync log`, or at the end of the page. After that, they are updated in place. Other text on the page is never touched, and the check confirms that.
- **`Done when`** and **a split into a new epic** change only after you type `yes <code>`, using the code that refine shows you. A hook records that reply (only whether it names the code, not its text), so Claude cannot approve the change for you. The change is logged as a dated line under `## Changes` on the epic. A `Done when` that changes any other way fails the check.
- **A ticket** must be a Backlog `Task` under one open epic, and in this repository. It gets the brief: `Goal`, `Epic done when` (copied from the epic by the script), `Accepted when`, `Out of scope`, `Start from`, `Merging`, `Read first`. The brief goes above the text the ticket was filed with. The ticket's `Status` becomes `Refined`, `Owner` becomes `Agent`, and it gets a `Key` unique in its epic. It also gets `Repo` if that is empty, and `Acceptance` if the database has that field.
- Paths named under `What already exists`, `Start from` and `Read first` must exist in the repository.
- **With `explainer` on**, a verified refine also publishes an explainer page. `refine.py check` prints the only facts the page may use, read from the page it just verified. Refining the same epic or ticket again republishes the same page, so the link stays the same. In a session with no artifact tool, this step is skipped without a word.

## What plan does

It plans only a refined epic: one whose page has the headings `Problem`, `Wanted outcome`, `Constraints`, `What already exists` and `Open questions`, in that order, with nothing under `Open questions` but `None`, and a `Done when`. Otherwise it names what is missing and suggests `/sdlc:refine`.

1. **Read and challenge.** Claude reads the epic, `CLAUDE.md`, the decision records and the code, and changes none of it. If two constraints cannot both hold, it asks you; a change you agree to is written to the epic with a dated line, and `Done when` is checked to be unchanged.
2. **Write.** The spec and plan go in `epics/EPIC-n/` in a worktree on `epic-<n>/plan`. The script checks their headings, that the plan's coverage table names every agent task, that it says why each can merge alone, and that every runbook step and hold is described.
3. **Propose.** Three to eight agent tasks, plus runbook steps, as a table with a digest. Nothing is written until you approve that digest; a later change to the files or tickets needs a new yes.
4. **Pull request.** Commits only the two files, pushes and opens one pull request ending `Epic: EPIC-n` and `Task: plan`.
5. **Tickets.** Creates the missing ones in one call: `Ready` without dependencies, `Refined` with them, briefs in the format implement reads. Then sets `Depends on` and `Hold until` (`TKT-n done: <step>`), reads everything back, and adds a dated line to the epic. A ticket is known by its epic and `Key`, so a run after a failure creates only what is missing, and a key created twice is named so you can drop the copy.

Tickets cannot start until the plan's pull request is merged: implement refuses while a `Read first` file is missing from the default branch.

## What run does

`/sdlc:run EPIC-n` runs the epic's tickets that are `Ready`, `Task`, owned by `Agent` and in this repository, plus `In progress` ones this machine has a state file for (an interrupted run). `scripts/run.py` decides every step; Claude only runs its commands, launches what it says and shows you what it says to show.

1. **Plan.** Claude reads the two views and the epic page (the only Notion reads of the run). The script chooses the tickets and gives each a Risk, an agent and a model, and saves `run/EPIC-n.json` in the plugin's data folder.
2. **Loop.** Each ticket gets a background subagent, at most `maxParallel` at a time, so a finished one frees a slot and a question for you can arrive while the others work. The three agents:
   - `sdlc-implementer` (Sonnet) works a Normal ticket with the implement procedure and finishes it.
   - `sdlc-implementer-high` (Opus) works a High ticket, and asks for a review before it finishes.
   - `sdlc-reviewer` (Opus) reviews a High ticket's diff against its brief and writes ranked findings to a file. The implementer then gets one round to fix every `must-fix`.
3. **Reports are files.** Each subagent ends with `implement.py report`, which saves its result (`DONE`, `REVIEW`, `STOP`, `RESUME` or `REFUSED`) to a file the script reads. The conductor never reads a diff, a brief, a report or a review, so its context stays small.
4. **Questions.** If a ticket is wrong, its subagent stops and the conductor shows you its proposal word for word. You answer `amend`, `split`, `send-back` or `stop`. Nothing is amended without your answer.
5. **Report.** A table of each ticket's result, pull request, agent and model, and a `/sdlc:ticket` command for each thing the subagents noticed but did not do. The subagents cannot file tickets, so those are for you to run.

**Risk.** It is `Normal` or `High`; a ticket without one counts as `Normal`. It decides the agent and model, and whether a review runs. It is read only when `risk` is `true` in `.claude/sdlc.json`; otherwise every ticket is `Normal`.

**Cost.** Each running subagent has its own context and its own model calls, so a run of several tickets costs several times one `/sdlc:implement`, and a High ticket costs more (Opus, plus a review and a fix round). Lower `maxParallel` to spread the cost over time, not to reduce it.

A ticket that is resumed (its subagent hit the context ceiling) is resumed at most twice. After that it is reported as stopped. Nothing is repaired automatically.

## What review does

`/sdlc:review [PR]` reviews one pull request against the ticket it was built for. `scripts/review.py` decides which pull request, which ticket and the one GitHub write; Claude reads the diff and judges it.

1. **Pull request.** The one named (a number, `#n` or its URL in this repository), or, with none, the one open pull request whose head is the checked-out commit. A closed pull request, or one from a fork, stops the review.
2. **Ticket.** The branch must be `epic-<n>/<key>`: the ticket is the one with that `Key` in EPIC-n. A pull request on any other branch, or a key that matches no ticket or more than one, stops the review with nothing posted. So does a ticket with no `Accepted when`.
3. **Review.** Claude reads the diff (saved to a file in the plugin's data folder) against the brief, `Accepted when` first, and ranks each finding `must-fix`, `should-fix` or `note`. It does not re-run the checks: implement already did, and the pull request's body shows them.
4. **One comment.** The first review posts one comment, marked so it can be found again; a later review edits that comment. A finding that looks like it holds a secret is refused, and so is a post after new commits landed since the review began.

It never approves, requests changes, merges or writes to Notion. In a routine, a pull request trigger filtered to head branches starting with `epic-` keeps it to ticket branches.

## Limits

- Sync reads the whole tickets view, 100 rows at a time, so a run costs more as the database grows.
- If a run is interrupted, its saved replies stay in the plugin's data folder until a later sync clears them (at once in the same session, after a day otherwise).
- After installing or updating the plugin, restart Claude Code so the hook is loaded.
- It reads through saved views because Notion's other query modes share a small workspace-wide allowance on many plans.
- Implement works in one repository per session; a ticket in another repository is refused with its name.
- Implement resumes only on the machine that started the ticket, and so does run.
- The check commands run with your permissions, as written in the ticket. Read `Accepted when` before running implement on a ticket someone else wrote.
- `Held` relies on draft pull requests, which GitHub does not offer on every plan for private repositories.

## Tests

```bash
python3 -m unittest discover -s plugins/sdlc/tests
```

## License

MIT.
