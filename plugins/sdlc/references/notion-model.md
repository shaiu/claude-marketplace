# The two Notion databases

The plugin does not create them. Field names, status names and option values must match exactly. Each database also needs a view with no filter, whose link goes in the config.

## Epics

| Field | Type | Used for |
|---|---|---|
| Epic | title | The epic's name |
| Epic ID | unique ID | `EPIC-n`; the number is what the plugin uses |
| Status | status | At least `Done` and `Dropped` among its values |
| Done when | text | What makes the epic done. `/sdlc:refine` changes it only after the user's typed yes |
| Tickets | relation to Tickets | Checked against the query, so no ticket is missed |

## Tickets

| Field | Type | Used for |
|---|---|---|
| Ticket | title | Shown in the epic page's log |
| Ticket ID | unique ID | Written as `TKT-n` |
| Epic | relation to Epics | Two-way with `Tickets` |
| Status | status | `Backlog`, `Refined`, `Ready`, `In progress`, `In review`, `Held`, `Done`, `Dropped` |
| Type | select | `Task` or `Runbook step` |
| Key | text | Branch-safe, unique within the epic |
| Repo | select | `owner/repo`, one of the repos in the config |
| Branch | text | Informational; the ticket's branch is always `epic-<n>/<key>` |
| PR | URL | The pull request |
| Hold until | text | What must happen before this merges |
| Depends on | relation to Tickets | Two-way, shown as `Blocks` on the other side |
| Owner | select | `Agent`, or a person. `/sdlc:implement` works only tickets owned by `Agent` |
| Risk | select | `Normal` or `High`. Optional; switched on by `"risk": true` in the config. `/sdlc:plan` proposes it for each Task. A ticket with none counts as `Normal` |
| Risk reason | text | Optional, with `Risk`. One line saying why a ticket is `High` |

A fuller workflow also uses `Order` and `Acceptance`. No skill reads them yet. `/sdlc:ticket` leaves them and `Owner` empty; `/sdlc:refine` sets `Owner` to `Agent`, and fills `Acceptance` if the field exists.

## A ticket's brief

`/sdlc:implement` works from the ticket's page body, because a worker may see nothing else. It uses these headings, in this order: `Goal`, `Epic done when`, `Accepted when` (the full check, including which tests prove it), `Out of scope`, `Start from`, `Merging`, `Read first` (the spec and plan paths, in backticks). It checks that each `Read first` path exists, and compares `Accepted when` at the start and at the end. Changes agreed during the work are logged under `Changes`.

## A refined epic

`/sdlc:refine` writes these headings on the epic page, in this order: `Problem`, `Wanted outcome`, `Constraints`, `What already exists`, `Open questions`. Each of the first four ends with a line `Inferred: …`. `Open questions` holds the questions still open, or the single word `None`. After the five sections comes the line `Refined by /sdlc:refine on YYYY-MM-DD.`. An approved change to `Done when`, or a split, is logged as a dated line under `## Changes`.

`/sdlc:plan` writes these briefs. A runbook step it creates has `Goal`, `Steps`, `Check`, `Epic done when` and `Read first`, and its `Owner` is the config's `runbookOwner`. A task that waits for one gets `Hold until` set to `TKT-n done: <step>`.

## Statuses

| Status | Meaning |
|---|---|
| Backlog | Exists, not yet refined |
| Refined | Ready to work except that a dependency is not Done |
| Ready | Refined and every dependency is Done |
| In progress | Work has started |
| In review | The pull request is open and waiting for a person |
| Held | The pull request is a draft that must not merge yet |
| Done | Merged into the default branch, or a runbook step a person completed |
| Dropped | Will not be done |
