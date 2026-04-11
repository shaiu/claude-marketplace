# Ultimate Brain — Database Reference

Compiled from the official Ultimate Brain documentation at `thomasjfrank.com/docs/ultimate-brain/databases/`. Where a property type or option set couldn't be confirmed from the public docs, it's flagged. **When accuracy matters, always `notion-fetch` the database for the live schema** — the user's workspace may have customizations or newer template versions.

Conventions in this file:
- **(Writable)** means you can set it in `notion-create-pages` / `notion-update-page`.
- **(Formula)** / **(Rollup)** means don't touch — it's computed.
- **(Relation → X)** means the property links to rows in database X.

## Table of contents

1. [Tasks](#tasks)
2. [Notes](#notes)
3. [Projects](#projects)
4. [Goals](#goals)
5. [Tags — the PARA database](#tags--the-para-database)
6. [Work Sessions](#work-sessions)
7. [Milestones](#milestones)
8. [Rename history](#rename-history)
9. [Optional add-on databases](#optional-add-on-databases)

---

## Tasks

**Database name:** `Tasks`

### Status and lifecycle

- **`Status`** (Select — *note: docs call this Select, but some users report it as the newer Status type; verify with `notion-fetch`*): `To Do`, `Doing`, `Done`. **(Writable)**
  - There's no `Inbox`/`Next`/`Waiting` status. Those are view buckets driven by the `Smart List` formula (see below).
- **`Completed`** (Date): set automatically when Status flips to Done.

### Core writable properties

- **`Name`** (Title) **(Writable)** — required
- **`Due`** (Date) **(Writable)**
- **`Priority`** — type/options not explicitly documented; verify at runtime **(Writable)**
- **`My Day`** (Checkbox) **(Writable)** — the "I'll do this today" flag; drives the My Day dashboard view
- **`Enforce Schedule`** (Checkbox) **(Writable)**
- **`Label`** (Multi-select, no preset options) **(Writable)** — freeform tagging
- **`Snooze`** (type unclear — possibly Date) **(Writable)**
- **`Wait Date`** (Date) **(Writable)** — defers a task until a later date

### Relations

- **`Project`** (Relation → Projects) **(Writable)**
- **`Parent Task`** / **`Sub-Tasks`** (Self-relation) **(Writable)**
- **`Sessions`** (Relation → Work Sessions) — typically populated by the Start/End buttons, but writable
- **`Assignee`** / **`People`** (Relation → People) **(Writable)**
- **`Contexts`**, **`Shopping List`**, **`Occurrences`** — referenced in docs, role unclear

### Recurrence engine (inputs are writable; outputs are formulas)

Set these to create a recurring task:
- **`Recur Unit`** (Multi-select) **(Writable)** — options: `Day(s)`, `Week(s)`, `Month(s)`, `Year(s)`, `Month(s) on the Last Day`, `Month(s) on the First Weekday`, `Month(s) on the Last Weekday`, `Nth Weekday of Month`
- **`Recur Interval`** (Number) **(Writable)** — e.g., `1` for every week, `2` for every other
- **`Days`** (Multi-select Mon–Sun) **(Writable)** — for weekly recurrence on specific days

Do not write:
- **`Next Due`** (Formula) — computes the next occurrence
- **`Wait (Parent)`** (Formula/Rollup) — propagates parent wait dates

### Smart List (triage view engine)

- **`Smart List`** (Select or Status — exact option set not confirmed) — may be writable in some template versions, but generally let the formula drive it
- **`Smart List (Formula)`** (Formula) — **do not write**
- **`Parent Smart List`** (Rollup) — **do not write**

The "Inbox" / "Next" / "Waiting" / "Snoozed" buckets in the dashboard are filter-based views over these three fields. If you need to put a task in the inbox, create it with no `Project` and no `Wait Date` and let the formula classify it as Inbox.

### Time tracking (all formula-driven except the buttons)

- **`Start`** (Button) — starts a work session
- **`End`** (Button) — ends the active session
- **`Current Session`** (Formula) — **do not write**
- **`Time Tracked`** (Rollup/Formula) — **do not write**
- **`Time Tracked (Mins)`** (Formula) — **do not write**
- **`Time Tracking Status`** (Formula) — **do not write**

### Sort helpers (all formulas)

- **`Due Timestamp`** (Formula) — **do not write**. Defaults to +100 years when Due is empty, so "no due date" sorts last.
- **`Due Stamp (Parent)`** (Formula/Rollup) — **do not write**
- **`Edited Stamp (Parent)`** (Formula/Rollup) — **do not write**
- **`Sub-Task Sorter`** (Formula) — **do not write**
- **`Meta Labels`** (Formula) — **do not write**. Renders badges like 🔁 for recurring, ⏱️ for active time tracking.

### Rollups from Project

- **`Project Active`** (Rollup) — **do not write**
- **`Project Area`** (Rollup) — **do not write**; surfaces the task's project's linked area

### Default automations

- "Recurring Tasks (Simple)" — creates the next occurrence when a recurring task is marked Done
- "Task Done → End Active Work Session" — closes any active session when the task is completed

---

## Notes

**Database name:** `Notes` (was `All Notes` before November 2024)

### Type — the primary classifier

Notes has no Status. `Type` takes its place.

- **`Type`** (Select) **(Writable)** — options: `Journal`, `Meeting`, `Web Clip`, `Lecture`, `Reference`, `Book`, `Idea`, `Plan`, `Recipe`, `Voice Note`, `Daily`

### Core writable properties

- **`Name`** (Title) **(Writable)** — required
- **`Note Date`** (Date) **(Writable)** — manual override for chronological sort
- **`Review Date`** (Date) **(Writable)** — for spaced-repetition / follow-up
- **`Archived`** (Checkbox) **(Writable)** — the PARA "Archive" for notes
- **`Favorite`** (Checkbox) **(Writable)**
- **`URL`** (URL) **(Writable)** — typically set for Web Clip type
- **`Image`** (Files) **(Writable)**
- **`Duration (Seconds)`** (Number) **(Writable)** — for voice notes
- **`AI Cost`** (Number) **(Writable)** — voice-note transcription cost

### Relations

- **`Tag`** (Relation → Tags) **(Writable)**
- **`Project`** (Relation → Projects) **(Writable)**
- **`People`** (Relation → People) **(Writable)**
- **`Pulls`** (Relation → Projects) — set from the Project side when a Research Project pulls notes via a tag; generally don't set this directly

### Formula / rollup fields — don't write

- **`URL Base`** (Formula) — extracts domain
- **`URL Icon`** (Formula) — favicon for the URL
- **`Duration`** (Formula) — HH:MM:SS from Duration (Seconds)
- **`Project Archived`** (Rollup)
- **`Project People`** (Rollup)
- **`Project Tag`** (Rollup)
- **`Root Tag`** (Rollup) — the parent tag in the Tags hierarchy
- **`Tag Pulls`** (Rollup)
- **`Updated (Short)`** (Formula)

### Built-in templates

- `Journal: [Date]`
- `Week Journal: [Date]`
- `Meeting: [Date]`
- `Note with Tasks`

These are Notion page templates with pre-set `Type` and some structure in the body — create a normal page via `notion-create-pages` and set `Type` manually if you don't want to use the template.

---

## Projects

**Database name:** `Projects`

### Status (uses the newer Status property type, with groups)

- **`Status`** (Status) **(Writable)** — values: `Planned`, `On Hold`, `Doing`, `Ongoing`, `Done`
  - `Ongoing` is sometimes used for projects that never really end; it's distinct from `Done`.

### Core writable properties

- **`Name`** (Title) **(Writable)** — required
- **`Archived`** (Checkbox) **(Writable)** — removes from main views
- **`Target Deadline`** (Date) **(Writable)**
- **`Completed`** (Date) **(Writable)** — typically set automatically when Status flips to Done
- **`Review Notes`** (Rich text) **(Writable)**

### Relations

- **`Tag`** (Relation → Tags) **(Writable)** — the project's home area (typically `Type = Area`)
- **`Goal`** (Relation → Goals) **(Writable)**
- **`Tasks`** (Relation → Tasks) — typically set from the Task side
- **`Notes`** (Relation → Notes) — direct-linked notes
- **`Pulled Notes`** (Relation → Notes) **(Writable)** — for research projects; usually populated indirectly by `Pulled Tags`
- **`Pulled Tags`** (Relation → Tags) **(Writable)** — link a tag and every note under it surfaces on the project
- **`People`** (Relation → People) **(Writable)**

### Formulas / rollups — don't write

- **`Progress`** (Formula) — % of child tasks completed
- **`Meta`** (Formula) — active/overdue task counts
- **`Latest Activity`** (Formula/Rollup) — most recent update across related items
- **`Quarter`** (Formula)
- **`This Quarter`** (Formula)
- **`This Year`** (Formula)
- **`Time Tracked`** (Rollup)
- **`Time Tracked (Mins)`** (Formula)
- **`Goal Tag`** (Rollup)

### Built-in templates

- `Project` — standard project layout
- `Research Project` — uses `Pulled Notes` / `Pulled Tags` to aggregate notes by tag

---

## Goals

**Database name:** `Goals`

### Status (Status-type property with three groups)

- **`Status`** (Status) **(Writable)** — values: `Dream` (to-do group), `Active` (in-progress), `Achieved` (complete)

### Core writable properties

- **`Name`** (Title) **(Writable)** — required
- **`Goal Set`** (Date) **(Writable)**
- **`Target Deadline`** (Date) **(Writable)**
- **`Achieved`** (Date) **(Writable)**
- **`Archived`** (Checkbox) **(Writable)**

### Relations

- **`Milestones`** (Relation → Milestones) **(Writable)**
- **`Projects`** (Relation → Projects) — usually set from the Project side
- **`Tag`** (Relation → Tags) **(Writable)** — typically an Area

### Formulas — don't write

- **`Progress`** (Formula) — % milestones complete
- **`Latest Activity`** (Formula)
- **`This Quarter`** (Formula)
- **`This Year`** (Formula)

---

## Tags — the PARA database

**Database name:** `Tags` (was `Areas/Resources` before November 2024)

**This is where PARA lives.** Areas and Resources are not separate databases — they're rows in Tags differentiated by the `Type` property.

### The PARA controller

- **`Type`** (Status) **(Writable)** — values: `Area`, `Resource`, `Entity`
  - `Area` = ongoing sphere of responsibility (PARA Area)
  - `Resource` = topic of interest for future use (PARA Resource)
  - `Entity` = meta-collection (e.g. "Apps", "Essays", "Quotes")
- **`Archived`** (Checkbox) **(Writable)** — the PARA "Archive" for tags

The docs don't list an explicit `Archive` value on `Type`. Archive is the checkbox. Some users add an `Archive` value to `Type` in their own workspaces — check the live schema if it matters.

### Core writable properties

- **`Name`** (Title) **(Writable)** — required
- **`Favorite`** (Checkbox) **(Writable)**

### Relations

- **`Parent Tag`** / **`Sub-Tags`** (Self-relation) **(Writable)** — enables tag hierarchy (e.g. `Software` > `Programming Languages` > `Python`)
- **`Notes`** (Relation → Notes) — populated from the Note side
- **`Projects`** (Relation → Projects) — populated from the Project side
- **`Goals`** (Relation → Goals) — populated from the Goal side
- **`People`** (Relation → People) **(Writable)**
- **`Pulls`** (Relation → Projects) — projects that pull all notes under this tag

### Formulas / rollups — don't write

- **`Latest Activity`** (Formula)
- **`Latest Note`** (Formula)
- **`Note Count`** (Rollup)
- **`Tag Projects`** (Rollup)

---

## Work Sessions

**Database name:** `Work Sessions`

### Writable properties

- **`Name`** (Title) **(Writable)** — required
- **`Start`** (Date) **(Writable)**
- **`End`** (Date) **(Writable)** — leave empty for an active session
- **`Task`** (Relation → Tasks, single) **(Writable)** — each session links to one Task
- **`Team Member`** (People, single) **(Writable)**

### Formulas — don't write

- **`Duration (Mins)`** (Formula) — `dateBetween(End, Start, "minutes")`, or `dateBetween(now(), Start, "minutes")` when End is empty (live timer); returns 0 if negative
- **`Duration`** (Formula) — HH:MM:SS string
- **`Start/End`** (Formula) — `dateRange(Start, End)` for the calendar view
- **`Project`** (Rollup from Task)
- **`End Session`** (Button) — sets End to `now()`

### Creating a session manually

Set `Name`, `Start`, and `Task`. Leave `End` unset for an active session (the `Duration` formula will count up live), or set `End` to log a completed session.

---

## Milestones

**Database name:** `Milestones`

### Writable properties

- **`Name`** (Title) **(Writable)** — required
- **`Target Deadline`** (Date) **(Writable)**
- **`Date Completed`** (Date) **(Writable)** — done-ness is inferred from this being set
- **`Goal`** (Relation → Goals, bidirectional with `Goals.Milestones`) **(Writable)**

### Formulas / rollups — don't write

- **`Goal Area`** (Rollup) — surfaces the parent Goal's Tag

Milestones has no explicit Status property in the docs. A milestone is "done" when `Date Completed` is set, which rolls up into `Goals.Progress`.

---

## Rename history

Templates purchased before November 2024 use the old names. The schema is otherwise identical.

| Old name | New name (Nov 2024+) |
|---|---|
| `All Notes` | `Notes` |
| `Areas/Resources` | `Tags` |

The runtime discovery pattern in SKILL.md falls back to the old names if the new ones aren't found.

---

## Optional add-on databases

These are part of the full Ultimate Brain or separate add-ons. They're out of scope for this skill's core operations, but useful to know exist so you don't confuse them with the core databases.

- **People** — contact/relationship management; related from Tasks, Notes, Projects, Tags
- **Books** — book-tracking with Reading Log, Genres
- **Reading Log** — individual reading sessions linked to Books
- **Genres** — book genre tags
- **Recipes** — recipe database with Recipe Tags
- **Recipe Tags** — tag taxonomy for recipes
- **Meal Planner** — daily meal planning linked to Recipes

### Creator's Companion add-on (extra Note properties)

If the user has the Creator's Companion add-on installed, Notes has extras:

- **`Channel`** (Relation) — content channel
- **`Content`** (Relation) — linked pieces of content
- **`Keywords`** (Relation)
- **`Sponsor`** (Relation)
- **`Content Keywords`** (Rollup)

If you see these fields on a Notes row and the user isn't actively using them, leave them alone.
