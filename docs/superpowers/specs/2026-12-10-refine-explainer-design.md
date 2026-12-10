# /sdlc:refine publishes an explainer page — design

Approved by Shai on 2026-12-10. A small change to the `sdlc` plugin.

## Intent

After a refine is verified, Shai reads what was refined as a page, not as Notion text. The page
shows the ticket or epic at a glance: its goal, where it sits in the epic, the decisions and the
checks. It costs about 10–15K output tokens a page, so it is opt-in.

## Goals

- `"explainer": true` in `.claude/sdlc.json` (default off, must be a boolean) turns it on.
- Only after `refine.py check` says `verified: true`. Never after a refusal, an exit 2 or an
  unverified check.
- The script prints the facts; the model only lays them out. `check` adds an `explainer` block
  with the page's refined sections as Notion returns them, the epic's facts, and the epic's
  tickets.
- One page per ticket or epic. Refining again republishes the same page, so the link stays.

## Non-goals and anti-goals

- No new claims on the page: every fact comes from the `explainer` block.
- The page writes nothing to Notion and has no inputs.
- No session with no artifact tool (routines, other users) fails or falls back to a local
  file. It skips the step without a word.

## Approaches

1. **The script prints the facts (chosen).** `check` builds the block from the verified fetch.
   It follows the plugin's rule "the script decides, Claude writes prose". The model cannot
   copy a stale fact or add one.
2. The model reads the facts from the Notion fetches in its context. This is cheaper to build,
   but nothing stops a stale or invented fact. Rejected.
3. A script renders the HTML from a template. This costs no tokens, but the diagram and the
   layout need judgement for each ticket, and a template would be weak. Rejected.

For the republish, the choice was a slug kept per target in plugin data (chosen) or a new page
each time (links go stale). Rejected: a new page each time.

## The design

- `sync_plan.config_problems`: `"explainer"` must be true or false.
- `refine.py begin --phase write` for an epic also asks for the tickets view when the explainer
  is on, so the block can list the epic's tickets. (A ticket's write phase reads it already.)
- `refine.py check`: when verified and opted in, adds `explainer`:
  `target`, `kind`, `title`, `url`, `sections` (each `{text, inferred}`, Notion's markup made
  plain), `done_when`, for a ticket `epic` (`id`, `title`, `url`, `sections`), `tickets` (the
  epic's tickets: `id`, `title`, `status`, `key`, in ID order; the refined ticket shows its
  verified status), and `slug` (the page made last time, or null).
- `refine.py published TKT-n|EPIC-n --slug S`: saves the slug in the target's state file.
  Re-reading the target (`gather`) keeps it.
- `skills/refine/SKILL.md`: a new step between Write and Report. It finds an artifact tool
  (whose name ends in `publish_version`); with none, it skips silently. It republishes to `slug`
  (with `get_artifact` for the version), or creates a new page if there is no slug or the
  republish fails. Then it runs `published`. The report gives the link.
- Page content: for a ticket, its goal, its place in the epic's flow, the mechanism (a
  diagram), the decisions with reasons, Accepted when as a checklist (tests vs manual proof),
  Shai's manual steps, out of scope, and the epic's ticket track. For an epic, its problem,
  wanted outcome, Done when, its tickets, and its open questions.
- sdlc goes to 0.2.0. TKT-18 also bumps to 0.2.0, so whichever merges second bumps again.

## Left to the builder

The exact field names inside the block, and the wording of the skill step.
