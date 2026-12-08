# The two Notion databases

The plugin does not create them. Field names, status names and option values must match exactly. Each database also needs a view with no filter, whose link goes in the config.

## Epics

| Field | Type | Used for |
|---|---|---|
| Epic | title | The epic's name |
| Epic ID | unique ID | `EPIC-n`; the number is what the plugin uses |
| Status | status | At least `Done` and `Dropped` among its values |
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

A fuller workflow also uses `Owner`, `Order` and `Acceptance`. `/sdlc:sync` does not read them, and `/sdlc:ticket` leaves them empty.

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
