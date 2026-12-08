# sdlc

Take work from a Notion epic to merged code, with Notion as the ticket system and Claude Code as the worker.

This version has two skills:

- `/sdlc:sync` brings ticket statuses and the epic page up to date from GitHub.
- `/sdlc:ticket` files something noticed mid-session as one Backlog ticket, then gets back to work.

## What it reads and writes

| | |
|---|---|
| Reads from Notion | Your epics and tickets databases, and the epic page |
| Reads from GitHub | Pull requests and branch names, only in the repos your config lists |
| Writes to Notion | Sync: a ticket's `Status` and `PR`, and dated lines under `## Sync log` on the epic page. Ticket: one new page in your tickets database |
| Writes to GitHub | Nothing |
| Keeps on your machine | While a skill runs, Notion's replies about your two databases, in the plugin's data folder. Deleted when the run ends |
| Never | Merges, deploys, runs a runbook step, deletes or archives, or changes an epic's properties |

The rules that decide each change are code (`scripts/sync_plan.py` and `scripts/ticket.py`, with tests). Claude makes the Notion calls, but the ticket data does not pass through it: a hook (`scripts/replies.py`) saves each reply as Notion returned it, and the script reads those. The script refuses reads from before the run, and after a write it checks only against reads made after it. The writes themselves are made by Claude; that check is what catches a wrong one.

The hook runs after Notion queries, page fetches, page updates and page creation (and any other tool whose name ends the same way). Unless a sync or ticket run is open in that session it does nothing. It saves only replies about the two databases in your config.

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

Without a valid config the skill stops.

## Use

```
/sdlc:sync EPIC-3     one epic
/sdlc:sync            every epic that is not Done or Dropped

/sdlc:ticket Retry loop never backs off            unlinked, for the weekly review
/sdlc:ticket Retry loop never backs off EPIC-3     linked to EPIC-3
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

## Limits

- Sync reads the whole tickets view, 100 rows at a time, so a run costs more as the database grows.
- If a run is interrupted, its saved replies stay in the plugin's data folder until a later sync clears them (at once in the same session, after a day otherwise).
- After installing or updating the plugin, restart Claude Code so the hook is loaded.
- It reads through saved views because Notion's other query modes share a small workspace-wide allowance on many plans.
- `Held` relies on draft pull requests, which GitHub does not offer on every plan for private repositories.

## Tests

```bash
python3 -m unittest discover -s plugins/sdlc/tests
```

## License

MIT.
