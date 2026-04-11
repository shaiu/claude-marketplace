# ultimate-brain

A Claude Code skill that teaches Claude how to work with [Thomas Frank's Ultimate Brain](https://thomasjfrank.com/docs/ultimate-brain/) Notion template. When you mention Ultimate Brain, PARA, or ask Claude to capture, file, query, or review tasks/notes/projects in your Notion-based life-management system, this skill loads the database schema, the PARA-via-Tags.Type implementation, and operational recipes so Claude can work against your Notion workspace via the Notion MCP without re-deriving the structure each session.

## Prerequisites

1. **Ultimate Brain** duplicated into your Notion workspace — [docs](https://thomasjfrank.com/docs/ultimate-brain/).
2. **Notion MCP** installed and connected in Claude Code. The skill references the tools exposed by the official Notion plugin (`mcp__plugin_Notion_notion__*`).
3. **Claude Code** with plugin support enabled.

## What the skill knows

- The seven core Ultimate Brain databases (Tasks, Notes, Projects, Goals, Tags, Work Sessions, Milestones) — their properties, relations, formulas, and status options.
- **The PARA gotcha:** Projects/Areas/Resources/Archives is NOT four databases. Areas and Resources live on the `Tags` database (distinguished by a `Type` Status property). Projects stay separate. Archive is an `Archived` checkbox.
- Runtime DB discovery via `notion-search` — no hardcoded database IDs, so the skill works across any Ultimate Brain workspace.
- Workflow recipes for quick capture, daily planning / My Day, weekly review, and research project setup.
- Which formulas are load-bearing and must never be hand-edited (e.g., Tasks.`Next Due`, Projects.`Progress`).

## Install via this marketplace

```bash
claude plugin marketplace add shaiungar/claude-marketplace
claude plugin install ultimate-brain
```

## How it triggers

The skill auto-activates when you mention "Ultimate Brain", "PARA", or ask Claude to do something concrete against your Notion life-management system (capture a task, file a note, weekly review, etc.). You don't need to invoke it manually.

## License

MIT.
