---
name: ultimate-brain
description: Use whenever the user mentions Ultimate Brain, Thomas Frank's Ultimate Brain Notion template, PARA (Projects/Areas/Resources/Archives), or asks Claude to capture, file, query, triage, or review tasks, notes, projects, areas, or goals in their Notion-based life-management system. Also trigger when the user talks about "areas", "resources", or "tags" in a Notion context, references the Tasks/Notes/Projects/Goals databases, asks about quick capture / My Day / weekly review / research projects in Notion, or pastes a Notion URL from an Ultimate Brain workspace. Encodes the database schema, the counterintuitive PARA-via-Tags.Type implementation, and operational patterns so Claude can work with the template via the Notion MCP without re-deriving the structure each session.
---

# Ultimate Brain

[Ultimate Brain](https://thomasjfrank.com/docs/ultimate-brain/) is a Notion template by Thomas Frank that bundles tasks, notes, projects, goals, areas, and more into one interconnected system for life management. It supports PARA, GTD, and daily planning workflows. This skill gives you the schema, the operational patterns, and — most importantly — the one non-obvious thing about how PARA is actually implemented.

Work against the user's live Notion workspace using the Notion MCP tools (`mcp__plugin_Notion_notion__notion-search`, `notion-fetch`, `notion-create-pages`, `notion-update-page`, `notion-update-data-source`). Never hardcode database IDs — discover them at runtime.

## Read this first: the PARA gotcha

If you know PARA from Tiago Forte, you probably expect four databases. **Ultimate Brain doesn't work that way.** PARA lives on the `Tags` database via a `Type` Status property with values `Area`, `Resource`, and `Entity`. Projects remain a first-class separate database because they carry tasks, goals, and time tracking. Archive is an `Archived` checkbox that exists on several databases (Tags, Projects, Notes, Goals) — not a separate bucket.

| PARA bucket | Lives in | Identifying signal |
|---|---|---|
| **P**roject | `Projects` database (its own DB) | any row with `Status != Done` and `Archived = false` |
| **A**rea | `Tags` database | row with `Type = Area` |
| **R**esource | `Tags` database | row with `Type = Resource` |
| **A**rchive | any DB | `Archived = true` checkbox |

A fourth Tags `Type` value, `Entity`, is used for meta-collections (e.g. "Apps", "Essays") that don't fit Area or Resource. It's not a PARA bucket per se.

When the user says "file this idea under my Health area," they mean: find the row in `Tags` where `Type = Area` and `Name = Health`, then link it via the target's `Tag` relation. The user thinks of it as an Area. Notion sees it as a row in Tags. Both are right.

## Runtime database discovery

Never hardcode database IDs — different users have different workspace IDs, and even the same user may re-create the template. Discover once per session and cache the IDs in your working memory for the rest of the conversation.

The discovery sequence:

1. Call `notion-search` with each core database name. Start with: `Tasks`, `Notes`, `Projects`, `Tags`, `Goals`, `Work Sessions`, `Milestones`. Search returns database objects with their IDs.
2. If `Notes` returns nothing, fall back to `All Notes` (the pre-November-2024 name).
3. If `Tags` returns nothing, fall back to `Areas/Resources` (the pre-November-2024 name).
4. If a search returns multiple hits (the user may have multiple workspaces or a duplicated template), either pick the one whose parent page mentions "Ultimate Brain" or ask the user which workspace to use.
5. Once you have the IDs, call `notion-fetch` on each database once to load its property schema — this is important because the research behind this skill couldn't confirm some details from public docs (see "Verify at runtime" below).

Reuse cached IDs for the rest of the conversation. Don't re-search on every call.

## Database cheat sheet

Enough to plan a query without opening `references/databases.md`.

| Database | Purpose | Key properties (writable) | Key relations |
|---|---|---|---|
| **Tasks** | Actionable items | `Name`, `Due`, `Status` (`To Do`/`Doing`/`Done`), `My Day` (checkbox), `Project`, `Label`, `Recur Unit`, `Recur Interval`, `Wait Date` | → Projects, → Work Sessions, self (Parent Task), → People |
| **Notes** | Captured info | `Name`, `Type` (Journal/Meeting/Web Clip/Reference/Idea/Plan/Lecture/Book/Recipe/Voice Note/Daily), `Note Date`, `Review Date`, `Archived` | → Tags, → Projects, → People |
| **Projects** | Work containers | `Name`, `Status` (`Planned`/`On Hold`/`Doing`/`Ongoing`/`Done`), `Target Deadline`, `Archived` | → Tasks, → Notes, → Goals, → Tags, → People, → Pulled Notes, → Pulled Tags |
| **Goals** | Long-term outcomes | `Name`, Status (`Dream`/`Active`/`Achieved`), `Goal Set`, `Target Deadline`, `Archived` | → Milestones, → Projects, → Tags |
| **Tags** | PARA Areas & Resources | `Name`, `Type` (`Area`/`Resource`/`Entity`), `Archived`, `Favorite`, `Parent Tag` | self (hierarchy), → Notes, → Projects, → Goals, → People |
| **Work Sessions** | Time tracking | `Name`, `Start`, `End` | → Tasks (single), → People |
| **Milestones** | Goal checkpoints | `Name`, `Target Deadline`, `Date Completed` | → Goals |

For full property lists, formulas, relation directions, rollup sources, and select options, read `references/databases.md`.

## Operational principles

### Don't touch formula fields

Several properties look like regular fields but are computed. Writing to them silently fails or breaks the automation engine. Never include these in a `notion-update-page` or `notion-create-pages` call:

- **Tasks**: `Next Due`, `Due Timestamp`, `Smart List (Formula)`, `Meta Labels`, `Current Session`, `Time Tracked`, `Time Tracked (Mins)`, `Time Tracking Status`, `Sub-Task Sorter`, `Project Active`, `Project Area`, any field with "(Formula)" or "(Rollup)" in the name.
- **Projects**: `Progress`, `Meta`, `Latest Activity`, `Quarter`, `This Quarter`, `This Year`, `Time Tracked`, `Time Tracked (Mins)`, `Goal Tag`.
- **Goals**: `Progress`, `Latest Activity`, `This Quarter`, `This Year`.
- **Work Sessions**: `Duration`, `Duration (Mins)`, `Start/End`, `Project` (rollup from Task).
- **Notes**: `URL Base`, `URL Icon`, `Duration`, `Project Archived`, `Project People`, `Project Tag`, `Root Tag`, `Tag Pulls`, `Updated (Short)`.
- **Tags**: `Latest Activity`, `Latest Note`, `Note Count`, `Tag Projects`.
- **Milestones**: `Goal Area`.

If you need to know the exact writable set, `notion-fetch` the database — the schema tells you the type of each property.

### Recurring tasks: set the inputs, not the output

For a recurring task, set `Recur Unit` (e.g. `Week(s)`, `Day(s)`, `Month(s)`, `Nth Weekday of Month`) and `Recur Interval` (a number). The `Next Due` formula handles the rest. Never set `Next Due` yourself.

### Status on Tasks vs Smart List

`Status` on Tasks has only three values: `To Do`, `Doing`, `Done`. The user's "Inbox" / "Next" / "Waiting" / "Snoozed" buckets are driven by a `Smart List` formula over other fields (`Wait Date`, `Snooze`, sub-task state, etc.), not by `Status`. Do not invent a `Status = "Inbox"`; instead, to put something in the inbox you typically just create a Task with no Project and no future `Wait Date`, and let the formula classify it.

### Default status on new tasks

New tasks default to `To Do`. Only set `Status = Doing` if the user explicitly says they're starting it right now, and only set `Status = Done` if they're logging a completed task after the fact.

### Picking a Note `Type`

`Notes` uses a `Type` select instead of a status. Pick from:

- `Meeting` — any meeting or 1:1, especially if People are mentioned
- `Idea` — ad-hoc thought, brainstorm
- `Web Clip` — content from a URL (set the `URL` field too)
- `Journal` / `Daily` — dated reflections
- `Reference` — default when nothing else fits
- `Plan` — planning doc for a project
- `Book` — book notes (often linked to the Books DB, outside this skill's scope)
- `Lecture` — talk, video, course notes
- `Voice Note` — transcribed audio
- `Recipe` — cooking (outside this skill's scope)

When in doubt between two types, go with the more specific one.

## Common operations (quick patterns)

Deep recipes for these are in `references/workflows.md`. The short patterns:

### Capture a task

1. Discover the Tasks DB ID (if not cached).
2. If the user names an area or project, resolve it: search `Tags` (filter `Type = Area`) or `Projects` by name to get the relation target ID. Don't guess.
3. `notion-create-pages` in Tasks with: `Name`, `Due` (if given), `Project` (if resolved), `Tag` (if area resolved), `Label` (if user mentions a label), `My Day = true` (only if user says "today" or "now"). Leave `Status` unset (defaults to `To Do`).
4. For recurring: add `Recur Unit` + `Recur Interval`.

### Capture a note

1. Discover Notes DB ID.
2. Pick `Type` from the user's phrasing (see the list above).
3. Resolve any mentioned area (→ `Tag`), project (→ `Project`), or people (→ `People`).
4. `notion-create-pages` in Notes. The note body goes in the page content, not a property.

### File an existing item under a PARA area

1. Query `Tags` filtered to `Type = Area`. If the user named the area, filter by `Name` too.
2. If multiple matches, present them and let the user pick.
3. `notion-update-page` on the target, setting its `Tag` relation to include the area's ID.

### Query active projects in an area

1. Find the Tag by name + `Type = Area`.
2. Query `Projects` filtered to: `Tag` contains that Tag ID, `Status` in `Doing`/`Ongoing`/`Planned`, `Archived = false`.
3. Present sorted by `Latest Activity` (formula rollup) descending.

### Daily "My Day"

Query Tasks where `My Day = true` AND `Status != Done`. If the user asks for "today's tasks" more loosely, include tasks with `Due ≤ today AND Status != Done` as a second bucket. Setting `My Day = true` is the "commit to doing this today" flag.

### Weekly review

Four queries in sequence — details in `references/workflows.md`:
1. Overdue tasks (`Due < today AND Status != Done`)
2. Stale projects (`Status = Doing`, `Latest Activity` older than 14 days)
3. Goals with no active project
4. Areas with no active project

Present results grouped. Suggest actions but never auto-archive or auto-reschedule without explicit user approval.

## Ambiguity rules

- **Task vs note?** If the phrasing is action-oriented ("remind me to…", "I need to…", "add a task") → Tasks. If it's content-oriented ("save this", "I had an idea", "meeting notes") → Notes. If genuinely ambiguous, ask one targeted question — don't guess.
- **Which area?** If the user says "file this under X" and X matches multiple Tags (e.g. Area and Resource with the same name), prefer `Type = Area`. If still ambiguous, show the candidates and ask.
- **Which project?** If a project name is partial, do a `notion-search` within Projects and show the top 3 matches.
- **Writes during review/query?** Queries are free to run. Writes always require explicit user confirmation ("yes, do it" or equivalent). Never auto-mutate during a review.

## Verify at runtime

A few things couldn't be confirmed from the public Ultimate Brain docs at the time this skill was written. When it matters for the task, `notion-fetch` the relevant database and inspect the live schema:

- The exact `Smart List` option values on Tasks (Inbox / Next / Waiting / …) — the formula inputs are known, the option set may have grown.
- Whether Tasks.`Status` is a `Status`-type or `Select`-type Notion property (the docs call it Select, but other UB databases use the newer Status type).
- The full option set for `Priority` on Tasks.
- The exact names of dashboard views (Inbox / Today / Next) — most are filter-based, not stored as distinct entities.
- Whether Tags.`Type` has an explicit `Archive` value in the user's workspace (some users add it) or relies purely on the `Archived` checkbox.

When in doubt, inspect first, write second.

## References

- `references/databases.md` — full per-database property reference: types, options, relations, rollups, and formulas.
- `references/workflows.md` — deep recipes for quick capture, daily planning, weekly review, and research project setup, including exact Notion MCP tool-call templates.
