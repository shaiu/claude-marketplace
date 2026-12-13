# /sdlc:refine explainer page Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** After a verified refine, `/sdlc:refine` publishes (or republishes) a read-only explainer page built only from facts `refine.py check` prints.

**Architecture:** `check` adds an `explainer` block when verified and opted in; a new `published` command keeps the page's slug per target; SKILL.md gains a step between Write and Report.

**Tech Stack:** Python 3.9+, unittest, the plugin's hook-fed Notion replies.

**Spec:** `docs/superpowers/specs/2026-12-10-refine-explainer-design.md`

## Global Constraints

- Config key `"explainer"`: boolean, default off; any other type is a config problem naming `"explainer"`.
- No `explainer` key in `check` output unless `verified` is true and the config opts in.
- No artifact tool in the session → the step is skipped silently; never a local-file fallback.
- Plugin version `0.2.0`.

## Review Focus

- Re-reading a target (`gather`) after a publish must keep the saved slug (gather rebuilds state).
- The refined ticket's own row in the tickets track shows its verified status (Refined), not the Backlog the pre-write view returned.
- An epic's write phase with the explainer off asks for no extra read (no exit 3 change for existing users).
- `published` before any read of that target stops with exit 2, and a slug with spaces or slashes is refused.
- An unverified check prints no block even when opted in.

---

### Task 1: config key and the explainer block

**Files:** Modify `plugins/sdlc/scripts/sync_plan.py` (`config_problems`), `plugins/sdlc/scripts/refine.py` (`begin`, `gather_epic`, `gather_ticket`, `check`, `arguments`, `main`, new `published`, new `explainer`, new `sections_on`), `plugins/sdlc/config.example.json`. Test: `plugins/sdlc/tests/test_ceiling.py` (ConfigTest), `plugins/sdlc/tests/test_refine.py` (new class `Explainer`).

**Interfaces — Produces:**
- `sections_on(content: list[str], names: list[str]) -> dict[str, {"text": str, "inferred": str|None}]` — the region's sections, Notion markup made plain per line.
- `check` output key `explainer`: `{target, kind, title, url, done_when, sections, epic?, tickets, slug}`; `epic = {id, title, url, sections}`; `tickets = [{id, title, status, key}]` sorted by number.
- `refine.py published EPIC-n|TKT-n --slug S --data D --session X` → `{"target": ..., "slug": S}`; slug must match `[A-Za-z0-9_-]{6,64}`; state key `explainer_slug`.

- [ ] Tests (fail first):
  - ConfigTest: `explainer=True` passes; `("explainer", "yes")`, `("explainer", 1)` each give one problem naming `"explainer"`.
  - `test_off_by_default_no_block`: verified epic check → no `explainer` key.
  - `test_epic_block`: opted in; epic write phase `begin` read list mentions the tickets view; check → `explainer.kind == "epic"`, `sections["Wanted outcome"]["text"] == "Imports finish without a 429."`, `done_when == DONE_WHEN`, `tickets` lists TKT-12 title, `slug is None`.
  - `test_epic_write_phase_without_explainer_asks_no_tickets_view`.
  - `test_ticket_block`: opted in, verified ticket → `epic.id == "EPIC-3"`, `tickets[0]["status"] == "Refined"`, `sections["Goal"]["text"] == "Back off between retries."`.
  - `test_unverified_prints_no_block`.
  - `test_published_slug_is_kept_across_a_reread`: `published TKT-12 --slug abc123XYZ` → next read+write+check prints `slug == "abc123XYZ"`.
  - `test_published_refuses_bad_slug_and_unread_target`.
- [ ] Run `python3 -m unittest discover -s plugins/sdlc/tests -k Explainer -k ConfigTest` → FAIL.
- [ ] Implement.
- [ ] Run full suite → all pass.
- [ ] Commit.

### Task 2: SKILL.md step, README, version

**Files:** `plugins/sdlc/skills/refine/SKILL.md`, `plugins/sdlc/README.md`, `plugins/sdlc/.claude-plugin/plugin.json`. Test: `test_refine.py` `test_skill_has_the_explainer_step`: the text between `## 4. Write` and the Report heading contains `## 5. Explainer page`, `publish_version`, `refine.py published`, and "skip" + "silently"; Report heading is `## 6. Report`.

- [ ] Test fails → write the step → passes → full suite → commit.
