# Ultimate Brain — Workflow Recipes

Deeper recipes for the four core workflows. Each recipe assumes you've already done runtime database discovery (see SKILL.md) and cached the database IDs for the session.

All Notion MCP tool names in this file use the `mcp__plugin_Notion_notion__` prefix — e.g. `notion-create-pages` is the real tool name `mcp__plugin_Notion_notion__notion-create-pages`. For readability the prefix is dropped in the examples below.

## Table of contents

1. [Quick capture — tasks and notes](#1-quick-capture--tasks-and-notes)
2. [Daily planning / My Day](#2-daily-planning--my-day)
3. [Weekly review](#3-weekly-review)
4. [Research project setup](#4-research-project-setup)

---

## 1. Quick capture — tasks and notes

### Decision tree: task or note?

Ask yourself: does this describe **an action the user will take** or **information the user wants to remember**?

- "remind me to…", "I need to…", "add a task", verb-first phrasing → **Task**
- "save this…", "I had an idea…", "meeting notes about…", noun-first phrasing → **Note**
- "write down that…" — could be either; look for a verb/deliverable (task) vs a fact (note)
- If genuinely ambiguous, ask one targeted clarifying question: "Should this be a task (something to do) or a note (info to remember)?"

### Capture a task

**Inputs you need:**
- A `Name` (always)
- Optionally: a `Due` date, a project or area hint, a priority/label

**Resolve references first.** If the user said "for the Widget project," don't invent an ID — search:

```
notion-search(query="Widget", filter={"data_source_url": "<projects-db-url>"})
```

If it returns multiple hits, present the candidates and ask. If it returns nothing, fall back to asking.

If the user said "for my Health area," search Tags and filter by `Type = Area`:

```
notion-fetch(id="<tags-db-id>", query="Health")
```

Then locate the row where `Type = Area`.

**Create the task:**

```
notion-create-pages(
  parent={"data_source_id": "<tasks-db-id>"},
  pages=[{
    "properties": {
      "Name": "Review Q2 budget",
      "Due": "2026-04-17",
      "Project": ["<widget-project-id>"],
      "Tag": ["<finance-area-id>"],
      "Label": ["admin"]
    }
  }]
)
```

**Fields to omit on create unless the user explicitly asked:**
- `Status` — defaults to `To Do`
- `My Day` — only set `true` if the user said "today" / "now" / "right away"
- `Priority` — only set if the user said "urgent" / "high priority" / etc.
- `Next Due`, `Due Timestamp`, `Smart List (Formula)`, any `(Formula)` or `(Rollup)` field — never

### Recurring task capture

For "remind me to review invoices every Friday":

```
notion-create-pages(
  parent={"data_source_id": "<tasks-db-id>"},
  pages=[{
    "properties": {
      "Name": "Review invoices",
      "Recur Unit": ["Week(s)"],
      "Recur Interval": 1,
      "Days": ["Fri"],
      "Due": "2026-04-17"
    }
  }]
)
```

The `Next Due` formula handles subsequent occurrences. Do not set `Next Due` yourself.

### Capture a note

**Pick the `Type` from the user's phrasing:**

| User phrasing | `Type` |
|---|---|
| "meeting with X", "standup", "1:1" | `Meeting` |
| "idea", "brainstorm", "random thought" | `Idea` |
| "read this article", a URL pasted | `Web Clip` |
| "journal", "reflection", dated entry | `Journal` or `Daily` |
| "planning doc for X" | `Plan` |
| "lecture", "talk", "course notes" | `Lecture` |
| "voice memo", "transcript" | `Voice Note` |
| Anything else | `Reference` |

**Resolve any mentioned area / project / people** the same way as for tasks.

**Create the note:**

```
notion-create-pages(
  parent={"data_source_id": "<notes-db-id>"},
  pages=[{
    "properties": {
      "Name": "Widget launch sync — Alice",
      "Type": "Meeting",
      "Note Date": "2026-04-11",
      "Tag": ["<product-area-id>"],
      "Project": ["<widget-project-id>"],
      "People": ["<alice-person-id>"]
    },
    "content": "<the actual note body as markdown>"
  }]
)
```

The note body (what the user said, bullet points, action items, etc.) goes in the page content, not in a property. If there are follow-up action items, create them as separate tasks linked to the same project — don't bury them in the note body.

### Ambiguous area resolution

If the user says "file this under X" and X matches both an Area and a Resource (common for broad topics like "Product" or "Engineering"):

1. Prefer `Type = Area` — that's the PARA "active responsibility" bucket
2. If multiple Areas match, show the top 3 by `Latest Activity` and ask
3. Don't silently pick one

---

## 2. Daily planning / My Day

The "My Day" workflow is Ultimate Brain's core daily execution loop. It's built around the `My Day` checkbox on Tasks.

### Query: what's on my plate today?

```
notion-fetch(
  id="<tasks-db-id>",
  query="<filter expression>",
  filter={
    "and": [
      {"property": "Status", "status": {"does_not_equal": "Done"}},
      {"or": [
        {"property": "My Day", "checkbox": {"equals": true}},
        {"property": "Due", "date": {"on_or_before": "<today>"}}
      ]}
    ]
  }
)
```

Two buckets:
1. **Committed for today:** `My Day = true AND Status != Done`
2. **Due or overdue:** `Due <= today AND Status != Done`

Present them separately. The first is what the user already committed to; the second is what's knocking at the door.

### Morning ritual: set `My Day`

When the user says "plan my day" or "what should I work on today":

1. Run the query above
2. Show the two buckets
3. Ask which items from bucket 2 (due/overdue) they want to commit to today
4. For each chosen item, `notion-update-page` to set `My Day = true`

```
notion-update-page(
  id="<task-id>",
  properties={"My Day": true}
)
```

### Time-blocking with Work Sessions

The user can pre-create Work Sessions linked to tasks as a lightweight time-block:

```
notion-create-pages(
  parent={"data_source_id": "<work-sessions-db-id>"},
  pages=[{
    "properties": {
      "Name": "Morning deep work",
      "Start": "2026-04-11T09:00:00",
      "End": "2026-04-11T11:00:00",
      "Task": ["<task-id>"]
    }
  }]
)
```

Do not set `Duration` / `Duration (Mins)` — both are formulas. If the session is a planned block (not a live timer), set both `Start` and `End`. For a live timer, set only `Start` and leave `End` null; the formula counts up in real time.

### End-of-day ritual: clear `My Day`

This is optional and should never happen automatically. If the user says "wrap up my day" or similar:

1. Query tasks where `My Day = true AND Status != Done`
2. Ask what should carry over to tomorrow vs. get un-committed
3. For un-committed items, `notion-update-page` to set `My Day = false`

The point of the flag is that it's a promise for *today*. Clearing it honestly tomorrow morning is healthier than letting it drift.

### What not to do

- Don't set `Status = Done` on incomplete tasks to "clean up" the My Day view
- Don't invent a `Status = Inbox` or `Status = Tomorrow` — those don't exist
- Don't touch `Smart List (Formula)` — the Smart List bucket is computed from other fields
- Don't auto-reschedule overdue tasks without asking — the user may still want to do them today

---

## 3. Weekly review

The goal of a weekly review is to surface what's drifting and give the user a structured chance to triage. The skill runs the queries, presents the results, and suggests actions — but **never writes during a review without explicit approval**.

### The four queries

Run these in sequence and present results grouped.

#### Query 1 — Overdue tasks

Tasks where `Due < today AND Status != Done`.

```
notion-fetch(
  id="<tasks-db-id>",
  filter={
    "and": [
      {"property": "Due", "date": {"before": "<today>"}},
      {"property": "Status", "status": {"does_not_equal": "Done"}}
    ]
  }
)
```

Sort by `Due` ascending (most overdue first). Group by project if there are many.

**Suggested actions per item:**
- Reschedule (new `Due`)
- Mark Done (if actually finished)
- Move to next week (set `Due` to Monday of next week)
- Archive (set `Archived = true` on parent project if the whole project is stale)

#### Query 2 — Stale projects

Projects where `Status = Doing` and `Latest Activity` is more than 14 days ago.

```
notion-fetch(
  id="<projects-db-id>",
  filter={
    "and": [
      {"property": "Status", "status": {"equals": "Doing"}},
      {"property": "Archived", "checkbox": {"equals": false}}
    ]
  }
)
```

You can't filter on `Latest Activity` directly (it's a formula) in all Notion API filters — fetch the full list of active projects and filter client-side by comparing `Latest Activity` to `today - 14d`.

**Suggested actions per stale project:**
- Set `Status = On Hold` (with a reason in `Review Notes`)
- Set `Status = Done` (if it actually finished and nobody updated it)
- Set `Archived = true`
- Add a next task to un-stall it

#### Query 3 — Goals with no active project

Goals where `Status = Active` but no related project has `Status = Doing`.

```
notion-fetch(
  id="<goals-db-id>",
  filter={
    "and": [
      {"property": "Status", "status": {"equals": "Active"}},
      {"property": "Archived", "checkbox": {"equals": false}}
    ]
  }
)
```

For each active goal, fetch its `Projects` relation and check the statuses. A goal with no `Doing` project is drifting — ask the user if they want to create a project to advance it, or downgrade the goal to `Dream`.

#### Query 4 — Areas with no active project

Tags where `Type = Area` but the rolled-up `Tag Projects` count of active projects is 0.

```
notion-fetch(
  id="<tags-db-id>",
  filter={
    "and": [
      {"property": "Type", "status": {"equals": "Area"}},
      {"property": "Archived", "checkbox": {"equals": false}}
    ]
  }
)
```

For each area, check its `Projects` relation for any with `Status = Doing` or `Ongoing`. An area with nothing ongoing is either coasting (maintenance mode — fine) or being neglected (needs attention). Ask the user which.

### Presenting the review

Don't dump four raw lists. Structure it:

```
## Weekly Review — <date>

**Overdue tasks (N)**
- [list]

**Stale projects (N)** — no activity in 14+ days
- [list with days-stale]

**Goals with no active project (N)**
- [list with suggested next step]

**Areas with no active project (N)** — either coasting or neglected
- [list]

---
What would you like to do?
```

### Writes during review

Any writes require a "yes, do X" from the user. Preferred pattern: batch them. After the user says what they want changed, present a summary of the write operations you'll perform, then execute them only after a second confirmation.

Example:

> I'll make these changes:
> 1. Reschedule "Draft Q2 report" to 2026-04-18
> 2. Set "Old Sidebar Rewrite" project to On Hold
> 3. Archive "Tax prep 2024" project
>
> Confirm to proceed?

---

## 4. Research project setup

Ultimate Brain's "Research Project" template uses a clever pattern: instead of manually linking notes to a project, you link a **Tag** via `Pulled Tags`, and every note under that tag automatically surfaces on the project page.

This is perfect for:
- Literature reviews ("everything I've read about behavioral economics")
- Research threads ("everything related to my kitchen remodel")
- Ongoing investigations ("everything about $COMPANY")

### The setup

**Step 1 — identify the research topic as a Tag.**

Research projects typically pull from `Resource` tags (topics of interest), not `Area` tags. If the topic doesn't exist as a tag yet, create it:

```
notion-create-pages(
  parent={"data_source_id": "<tags-db-id>"},
  pages=[{
    "properties": {
      "Name": "Behavioral economics",
      "Type": "Resource"
    }
  }]
)
```

**Step 2 — create the project.**

```
notion-create-pages(
  parent={"data_source_id": "<projects-db-id>"},
  pages=[{
    "properties": {
      "Name": "Behavioral economics lit review",
      "Status": "Doing",
      "Tag": ["<some-area-id>"],          // the project's home area, e.g. "Learning"
      "Pulled Tags": ["<behav-econ-tag-id>"]  // the research topic(s)
    }
  }]
)
```

Note the distinction:
- `Tag` = where the project *lives* in PARA (usually an Area)
- `Pulled Tags` = what the project *aggregates* (usually one or more Resources)

You can set multiple `Pulled Tags` for a multi-topic research project.

**Step 3 — let the system do the work.**

All existing notes tagged with "Behavioral economics" now surface on the project page via the `Pulled Notes` rollup/relation. Every *future* note tagged with "Behavioral economics" will also appear automatically — no manual linking required.

### What NOT to do

- **Don't manually copy notes into the project's `Notes` relation.** That's the direct-link relation and it bypasses the pulled-tag mechanism. If you do both, you'll have duplicates.
- **Don't set `Pulled Notes` directly.** It's driven by `Pulled Tags`. Setting it manually defeats the pattern.
- **Don't use an Area tag as `Pulled Tags`.** Areas are broad and will flood the project with unrelated notes. Research pulls from Resources.

### When a "regular" project template is better

If the project's notes are specific to the project (meeting notes with a specific client, planning docs for a specific launch) rather than a broader topic, use the regular `Project` template and the direct `Notes` relation. Pulled Tags shines when the *topic* is broader than the *project*.
