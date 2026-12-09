"""Tests for /sdlc:plan's script. Notion's replies go through the real hook; git is real, with a local
bare repository standing in for GitHub; `gh` is a fake.

Run: python3 -m unittest discover -s plugins/sdlc/tests
"""

import json
import subprocess
import sys
import unittest
from copy import deepcopy
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from test_implement import ImplementHarness, git
from test_sync_plan import TIMEOUT, CONFIG, EPIC, FETCH, SESSION, TODAY, UPDATE, epic_row, page, \
    page_reply, ticket

PLUGIN = Path(__file__).resolve().parent.parent
PLAN = PLUGIN / "scripts" / "plan.py"
CREATE = "mcp__any_notion__notion-create-pages"
PR_URL = "https://github.com/owner/app/pull/77"
DONE_WHEN = "Imports never hammer the API."
WORKTREE = Path(".worktrees") / "epic-3-plan"

CONTRACT = """## Problem
Imports hammer the API.
## Wanted outcome
Imports back off.
## Constraints
No new services.
## What already exists
`fetch.py` retries without waiting. (inferred)
## Open questions
None
Refined by /sdlc:refine on 2026-12-08."""

SPEC = """# EPIC-3 spec
## What is built
A backoff.
## Out of scope
The parser.
## How each part is checked
Unit tests.
## Risks
Slower imports.
"""

PLAN_MD = """# EPIC-3 plan
## Files
`fetch.py`
## Order
backoff, then limits, then docs.
## Risks
None big.
## Proof
Tests.
## Coverage
| Spec item | Tickets |
|---|---|
| Backoff | `backoff` |
| Limits | `limits`, `docs` |
| Turn it on | `flag` |
## Why each ticket merges alone
- `backoff`: off until the flag is set.
- `limits`: only constants.
- `docs`: text only.
## Runbook
- `flag`: set IMPORT_BACKOFF=1 on the server.
## Holds
- `docs` waits for `flag`: its pull request opens as a draft titled HOLD until, and /sdlc:sync
  warns if it merges first.
"""


def task(key, title, **extra):
    found = {"key": key, "title": title, "type": "Task", "goal": "Do %s." % key,
             "accepted_when": "`python3 -m unittest tests.test_%s` passes." % key,
             "out_of_scope": "Everything else.", "start_from": ["fetch.py"],
             "merging": "Changes nothing until deployed."}
    found.update(extra)
    return found


PROPOSAL = {"tickets": [
    task("backoff", "Retry backoff"),
    task("limits", "Rate limits", depends_on=["backoff"]),
    task("docs", "Document backoff", depends_on=["limits"], hold_until="flag"),
    {"key": "flag", "title": "Turn on backoff in production", "type": "Runbook step",
     "goal": "Turn it on.", "steps": ["Set IMPORT_BACKOFF=1", "Restart the importer"],
     "check": "The importer log says backoff on."},
]}
KEYS = ["backoff", "limits", "docs", "flag"]
NUMBERS = {"backoff": 41, "limits": 42, "docs": 43, "flag": 44}


class PlanHarness(ImplementHarness):
    def setUp(self):
        super().setUp()
        config = dict(deepcopy(CONFIG), runbookOwner="Person")
        (self.repo / ".claude" / "sdlc.json").write_text(json.dumps(config))
        self.config = config
        self.seed("no plan yet", remove="epics")

    def seed(self, message, remove=None, add=None):
        """Change what GitHub's main branch holds."""
        seed = self.root / "seed"
        if remove:
            git("rm", "-q", "-r", remove, cwd=seed)
        for path, text in (add or {}).items():
            (seed / path).parent.mkdir(parents=True, exist_ok=True)
            (seed / path).write_text(text)
            git("add", path, cwd=seed)
        git("commit", "-q", "-m", message, cwd=seed)
        git("push", "-q", str(self.origin), "main", cwd=seed)
        git("fetch", "-q", "origin", cwd=self.repo)

    def plan(self, command, *args, stdin="", session=True):
        extra = ["--session", SESSION] if session else []
        return subprocess.run(
            [sys.executable, str(PLAN), command, *args, "--data", str(self.data), *extra],
            input=stdin, capture_output=True, encoding="utf-8", cwd=str(self.repo), env=self.env, timeout=TIMEOUT)

    # --- Notion, as the hook sees it ---

    def epic_page(self, content=CONTRACT, done_when=DONE_WHEN, status="In progress", tickets=()):
        properties = {"Epic": "Gentle imports", "Epic ID": "EPIC-3", "Status": status,
                      "Done when": done_when}
        if tickets:
            properties["Tickets"] = json.dumps(list(tickets))
        self.hook(FETCH, {"id": EPIC}, page_reply(EPIC, CONFIG["notion"]["epics"], properties,
                                                  content.splitlines()))

    def views(self, rows=(), status="In progress"):
        self.query("epics", [epic_row([r["url"] for r in rows], status=status)])
        self.query("tickets", list(rows))

    def gated(self, rows=(), **epic):
        self.ok(self.plan("begin", "EPIC-3", "--phase", "read"))
        self.views(rows)
        self.epic_page(tickets=[r["url"] for r in rows], **epic)
        return self.plan("gate")

    def write_files(self, spec=SPEC, plan=PLAN_MD):
        folder = self.repo / WORKTREE / "epics" / "EPIC-3"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "spec.md").write_text(spec)
        (folder / "plan.md").write_text(plan)

    def propose(self, proposal=PROPOSAL):
        return self.plan("propose", "EPIC-3", stdin=json.dumps(proposal), session=False)

    def approved(self, proposal=PROPOSAL):
        self.ok(self.gated())
        self.write_files()
        proposed = self.ok(self.propose(proposal))
        self.ok(self.plan("approve", "EPIC-3", proposed["digest"], session=False))
        return proposed

    def opened(self):
        self.approved()
        return self.ok(self.plan("pr", "EPIC-3", session=False))

    # --- the tickets as Notion would hold them ---

    def row(self, key, status=None, number=None, **extra):
        planned = {"backoff": "Ready", "limits": "Refined", "docs": "Refined", "flag": "Ready"}
        spec = next(t for t in PROPOSAL["tickets"] if t["key"] == key)
        number = number or NUMBERS[key]
        found = ticket(number, status=status or planned[key], Key=key, Ticket=spec["title"],
                       Type=spec.get("type", "Task"), Epic=json.dumps([EPIC]),
                       Owner="Agent" if spec.get("type", "Task") == "Task" else "Person",
                       Branch="epic-3/%s" % key if spec.get("type", "Task") == "Task" else "")
        found.update(extra)
        return found

    def linked(self, key, **extra):
        links = {"limits": json.dumps([page(41)]), "docs": json.dumps([page(42)])}
        holds = {"docs": "TKT-44 done: Turn on backoff in production"}
        return self.row(key, **{"Depends on": links.get(key, ""),
                                "Hold until": holds.get(key, ""), **extra})

    def create_reply(self, pages, keys=None):
        urls = [page(NUMBERS[k]) for k in (keys if keys is not None else KEYS)]
        self.hook(CREATE, {"parent": {"type": "data_source_id", "data_source_id": "tickets-id"},
                           "pages": pages}, {"pages": [{"url": u} for u in urls]})

    def fetch_ticket_page(self, row, content):
        properties = dict(row)
        properties.pop("url")
        self.hook(FETCH, {"id": row["url"]},
                  page_reply(row["url"], CONFIG["notion"]["tickets"], properties,
                             content.splitlines()))

    def opened_with(self, proposal):
        self.approved(proposal)
        return self.ok(self.plan("pr", "EPIC-3", session=False))

    def created(self):
        """Through the create: returns the pages the script printed."""
        self.opened()
        return self.created_now()

    def created_now(self):
        self.ok(self.plan("begin", "EPIC-3", "--phase", "create"))
        self.query("tickets", [])
        made = self.ok(self.plan("create"))
        self.create_reply(made["create"]["pages"])
        return {p["properties"]["Key"]: p for p in made["create"]["pages"]}


class Gate(PlanHarness):
    def test_reads_the_views_then_the_epic_page(self):
        begun = self.ok(self.plan("begin", "EPIC-3", "--phase", "read"))
        self.assertEqual(len(begun["read"]), 3)
        self.assertIn("Owner", begun["read"][1])
        self.assertIn("Then fetch the page of EPIC-3", begun["read"][2])
        self.assertEqual(len(self.needs(self.plan("gate"))), 1)
        self.views()
        self.assertEqual(self.needs(self.plan("gate")), ["Fetch the epic page: %s" % EPIC])

    def test_a_refined_epic_gets_the_plan_worktree(self):
        gate = self.ok(self.gated())
        self.assertEqual(gate["branch"], "epic-3/plan")
        self.assertEqual(gate["done_when"], DONE_WHEN)
        self.assertEqual(gate["spec"], "epics/EPIC-3/spec.md")
        worktree = Path(gate["worktree"])
        self.assertEqual(worktree.resolve(), (self.repo / WORKTREE).resolve())
        self.assertEqual(git("branch", "--show-current", cwd=worktree), "epic-3/plan")
        self.assertFalse(gate["resumed"])
        self.assertTrue(self.ok(self.gated())["resumed"])

    def test_done_when_as_notion_renders_it_becomes_markdown(self):
        gate = self.ok(self.gated(done_when="Running <code>greet.py</code> greets &amp; exits."))
        self.assertEqual(gate["done_when"], "Running `greet.py` greets & exits.")

    def test_names_missing_headings(self):
        content = CONTRACT.replace("## Constraints\nNo new services.\n", "")
        self.stops(self.gated(content=content), "missing heading: Constraints")
        self.assertFalse((self.repo / WORKTREE).exists())

    def test_refuses_open_questions(self):
        content = CONTRACT.replace("## Open questions\nNone", "## Open questions\n- Which API?")
        self.stops(self.gated(content=content), "Open questions is not empty: - Which API?")

    def test_lines_the_commands_wrote_are_not_open_questions(self):
        content = CONTRACT + "\n- 2026-12-09: TKT-4 merged (/sdlc:sync)\nChanged by /sdlc:plan on 2026-12-09, agreed by the user: x"
        self.ok(self.gated(content=content))

    def test_an_empty_open_questions_section_is_fine(self):
        content = CONTRACT.replace("## Open questions\nNone\n", "## Open questions\n")
        self.ok(self.gated(content=content))

    def test_refuses_headings_out_of_order(self):
        content = CONTRACT.replace("## Problem\nImports hammer the API.\n", "")
        content = content.replace("## Open questions", "## Problem\nImports hammer.\n## Open questions")
        self.stops(self.gated(content=content), "not in this order")

    def test_refuses_an_empty_section(self):
        content = CONTRACT.replace("Imports back off.\n", "")
        self.stops(self.gated(content=content), "nothing under Wanted outcome")

    def test_refuses_without_done_when(self):
        self.stops(self.gated(done_when=""), "has no Done when")

    def test_refuses_a_closed_epic(self):
        self.stops(self.gated(status="Done"), "EPIC-3 is Done")

    def test_refuses_when_the_plan_branch_is_on_github(self):
        git("push", "-q", "origin", "main:epic-3/plan", cwd=self.repo)
        self.stops(self.gated(), "already exists on GitHub")

    def test_refuses_when_the_spec_is_already_merged(self):
        self.seed("merged plan", add={"epics/EPIC-3/spec.md": SPEC})
        self.stops(self.gated(), "epics/EPIC-3/spec.md already exists on main")


class Propose(PlanHarness):
    def test_a_good_proposal_prints_the_table_and_a_digest(self):
        self.ok(self.gated())
        self.write_files()
        proposed = self.ok(self.propose())
        self.assertEqual(proposed["tasks"], 3)
        self.assertEqual(proposed["runbook_steps"], 1)
        self.assertRegex(proposed["digest"], r"^[0-9a-f]{12}$")
        lines = proposed["table"].splitlines()
        self.assertIn("| `backoff` | Retry backoff | Task | Agent | owner/app | Ready | - | - |",
                      lines)
        self.assertIn("| `flag` | Turn on backoff in production | Runbook step | Person |", lines[5])
        self.assertIn("`limits` | `flag` |", lines[4])

    def refused(self, words, proposal=None, spec=SPEC, plan=PLAN_MD, rows=()):
        self.ok(self.gated(rows))
        self.write_files(spec, plan)
        self.stops(self.propose(proposal or PROPOSAL), words)

    def changed(self, index, **changes):
        proposal = deepcopy(PROPOSAL)
        proposal["tickets"][index].update(changes)
        return proposal

    def test_the_proposal_can_come_from_the_file_the_gate_names(self):
        gate = self.ok(self.gated())
        self.assertEqual(Path(gate["proposal_file"]).resolve(),
                         (self.repo / ".worktrees" / "epic-3-tickets.json").resolve())
        self.write_files()
        self.stops(self.plan("propose", "EPIC-3", session=False), "Write the tickets as JSON to")
        Path(gate["proposal_file"]).write_text(json.dumps(PROPOSAL))
        self.assertEqual(self.ok(self.plan("propose", "EPIC-3", session=False))["tasks"], 3)
        # the file is ignored by git, so it never reaches the pull request
        self.assertEqual(git("status", "--porcelain", cwd=self.repo / WORKTREE), "?? epics/")

    def test_more_than_eight_tasks_means_split(self):
        proposal = deepcopy(PROPOSAL)
        proposal["tickets"] += [task("t%d" % i, "Task %d" % i) for i in range(6)]
        self.refused("9 agent tasks; an epic gets at most 8. Split the epic", proposal)

    def test_fewer_than_three_tasks(self):
        proposal = {"tickets": PROPOSAL["tickets"][:2]}
        self.refused("2 agent tasks; a plan has at least 3", proposal)

    # --- risk: optional, switched on by "risk" in the config ---

    def risky(self, **given):
        """The proposal with every task given a Risk; `given` changes one ticket by key."""
        proposal = deepcopy(PROPOSAL)
        for t in proposal["tickets"]:
            if t["type"] == "Task":
                t["risk"] = "Normal"
            t.update(given.get(t["key"], {}))
        return proposal

    def risk_on(self):
        config = dict(self.config, risk=True)
        (self.repo / ".claude" / "sdlc.json").write_text(json.dumps(config))
        self.config = config

    def test_risk_required_when_on(self):
        self.risk_on()
        self.refused("backoff: risk must be Normal or High")
        self.refused("limits: risk must be Normal or High",
                     self.changed(1, risk="Medium"))
        self.refused("flag: a runbook step has no risk",
                     self.risky(flag={"risk": "Normal"}))
        self.refused("backoff: risk_reason goes only with High",
                     self.risky(backoff={"risk_reason": "A reason."}))

    def test_high_needs_one_line_reason(self):
        self.risk_on()
        high = {"risk": "High"}
        self.refused("backoff: High needs a risk_reason", self.risky(backoff=high))
        self.refused("backoff: High needs a risk_reason",
                     self.risky(backoff=dict(high, risk_reason="  ")))
        self.refused("backoff: risk_reason must be one line",
                     self.risky(backoff=dict(high, risk_reason="One.\nTwo.")))
        self.refused("backoff: risk_reason is 201 characters",
                     self.risky(backoff=dict(high, risk_reason="x" * 201)))
        self.ok(self.propose(self.risky(backoff=dict(high, risk_reason="x" * 200))))

    def test_risk_reason_is_checked_for_escapes_and_secrets(self):
        self.risk_on()
        high = {"risk": "High"}
        self.refused("backoff: risk_reason: Escape sequences", self.risky(
            backoff=dict(high, risk_reason="Changes the limit.\\u00a0Careful.")))
        self.refused("secret", self.risky(
            backoff=dict(high, risk_reason="Calls the API with token=abcdefghijklmnop.")))

    def test_table_shows_risk_when_on(self):
        self.risk_on()
        self.ok(self.gated())
        self.write_files()
        proposed = self.ok(self.propose(self.risky(
            limits={"risk": "High", "risk_reason": "Changes the rate limit."})))
        lines = proposed["table"].splitlines()
        self.assertTrue(lines[0].endswith("| Hold until | Risk |"), lines[0])
        self.assertEqual(lines[1], "|---|---|---|---|---|---|---|---|---|")
        self.assertTrue(lines[2].endswith("| - | - | Normal |"), lines[2])
        self.assertTrue(lines[3].endswith("| `backoff` | - | High |"), lines[3])
        self.assertTrue(lines[5].endswith("| - | - | - |"), lines[5])

    def test_risk_refused_when_off(self):
        self.refused("risk is off in .claude/sdlc.json", self.changed(0, risk="Normal"))
        self.refused("risk is off in .claude/sdlc.json",
                     self.changed(0, risk_reason="A reason."))
        self.ok(self.gated())
        self.write_files()
        self.assertNotIn("Risk", self.ok(self.propose())["table"])

    def test_the_gate_says_whether_risk_is_on(self):
        self.assertIs(self.ok(self.gated())["risk"], False)

    def test_the_gate_says_risk_is_on(self):
        self.risk_on()
        self.assertIs(self.ok(self.gated())["risk"], True)

    def test_risk_written_to_ticket_properties(self):
        self.risk_on()
        high = {"risk": "High", "risk_reason": "Changes the rate limit."}
        self.opened_with(self.risky(limits=high))
        self.ok(self.plan("begin", "EPIC-3", "--phase", "create"))
        self.query("tickets", [])
        made = self.ok(self.plan("create"))
        pages = {p["properties"]["Key"]: p["properties"] for p in made["create"]["pages"]}
        self.assertEqual(pages["backoff"]["Risk"], "Normal")
        self.assertNotIn("Risk reason", pages["backoff"])
        self.assertEqual((pages["limits"]["Risk"], pages["limits"]["Risk reason"]),
                         ("High", "Changes the rate limit."))
        self.assertNotIn("Risk", pages["flag"])

    def test_a_risk_switched_off_after_approval_is_not_written(self):
        self.risk_on()
        self.opened_with(self.risky())
        (self.repo / ".claude" / "sdlc.json").write_text(json.dumps(self.config | {"risk": False}))
        self.ok(self.plan("begin", "EPIC-3", "--phase", "create"))
        self.query("tickets", [])
        made = self.ok(self.plan("create"))
        for page in made["create"]["pages"]:
            self.assertNotIn("Risk", page["properties"])

    def test_nothing_about_risk_is_written_when_off(self):
        made = self.created()
        for page in made.values():
            self.assertNotIn("Risk", page["properties"])
            self.assertNotIn("Risk reason", page["properties"])

    def test_a_file_name_in_a_title(self):
        self.refused("the title names a file", self.changed(0, title="Add greet.py"))

    def test_an_escape_sequence_in_a_brief(self):
        # EPIC-8: a \u00a0 in Accepted when reached Notion as a real non-breaking space
        self.refused("accepted_when has an escape sequence",
                     self.changed(0, accepted_when="'a\\u00a0b' gives 'a-b'"))
        self.refused("Escape sequences", self.changed(0, title="Fold \\u00e9"))

    def test_a_long_task_title(self):
        self.refused("the title is 31 characters", self.changed(0, title="x" * 31))

    def test_a_key_used_twice(self):
        self.refused("the key is used twice", self.changed(1, key="backoff", depends_on=[]))

    def test_a_key_the_epic_already_has(self):
        rows = [ticket(9, Key="backoff", Epic=json.dumps([EPIC]))]
        self.refused("a ticket of this epic already has this key", rows=rows)

    def test_the_plan_key_is_reserved(self):
        self.refused("kept for the plan's own branch", self.changed(0, key="plan"))

    def test_a_key_that_is_not_branch_safe(self):
        self.refused("branch-safe", self.changed(0, key="no spaces"))

    def test_an_unknown_dependency(self):
        self.refused("depends on ghost", self.changed(1, depends_on=["ghost"]))

    def test_a_circle(self):
        self.refused("go round in a circle", self.changed(0, depends_on=["docs"]))

    def test_a_hold_must_be_a_runbook_step(self):
        self.refused("hold_until must be the key of a proposed runbook step",
                     self.changed(2, hold_until="backoff"))

    def test_an_empty_brief_field(self):
        self.refused("backoff: empty accepted_when", self.changed(0, accepted_when=" "))

    def test_a_repo_outside_the_config(self):
        self.refused("repo else/where is not in", self.changed(0, repo="else/where"))

    def test_runbook_steps_need_a_runbook_owner(self):
        config = dict(self.config)
        config.pop("runbookOwner")
        (self.repo / ".claude" / "sdlc.json").write_text(json.dumps(config))
        self.refused('need "runbookOwner"')

    def test_secrets_are_refused(self):
        self.refused("secret", self.changed(0, goal="Use token=abcdefghijklmnop to call it."))

    def test_the_coverage_table_must_name_every_task(self):
        self.refused("Coverage table does not name the task limits",
                     plan=PLAN_MD.replace("`limits`, `docs`", "`docs`"))

    def test_each_task_needs_a_reason_it_merges_alone(self):
        self.refused("does not say why docs can merge alone",
                     plan=PLAN_MD.replace("- `docs`: text only.\n", ""))

    def test_holds_need_a_holds_section(self):
        plan = PLAN_MD.split("## Holds")[0]
        self.refused("no Holds heading", plan=plan)

    def test_runbook_steps_need_a_runbook_section(self):
        plan = PLAN_MD.replace("## Runbook\n- `flag`: set IMPORT_BACKOFF=1 on the server.\n", "")
        self.refused("no Runbook heading", plan=plan)

    def test_spec_headings(self):
        self.refused("spec.md has no heading: Risks", spec=SPEC.replace("## Risks", "## Dangers"))

    def test_files_must_name_the_epic(self):
        self.refused("plan.md does not name EPIC-3", plan=PLAN_MD.replace("EPIC-3", "the epic"))

    def test_approve_needs_the_digest_shown(self):
        self.ok(self.gated())
        self.write_files()
        self.ok(self.propose())
        self.stops(self.plan("approve", "EPIC-3", "000000000000", session=False),
                   "not the digest")

    def test_approve_refuses_files_changed_after_the_proposal(self):
        self.ok(self.gated())
        self.write_files()
        proposed = self.ok(self.propose())
        self.write_files(plan=PLAN_MD + "\nOne more line.\n")
        self.stops(self.plan("approve", "EPIC-3", proposed["digest"], session=False),
                   "changed after the proposal")


class PullRequest(PlanHarness):
    def test_not_approved_is_refused(self):
        self.ok(self.gated())
        self.write_files()
        self.ok(self.propose())
        self.stops(self.plan("pr", "EPIC-3", session=False), "is not approved")

    def test_opens_one_pull_request_with_only_the_two_files(self):
        opened = self.opened()
        self.assertEqual(opened["pr"], PR_URL)
        files = git("diff", "--name-only", "origin/main..origin/epic-3/plan", cwd=self.repo)
        self.assertEqual(sorted(files.splitlines()), ["epics/EPIC-3/plan.md",
                                                       "epics/EPIC-3/spec.md"])
        create = [c for c in self.gh_calls() if c[:2] == ["pr", "create"]]
        self.assertEqual(len(create), 1)
        self.assertIn("EPIC-3: spec and plan", create[0])
        self.assertNotIn("--draft", create[0])
        body = Path(str(self.calls_file) + ".body").read_text()
        self.assertTrue(body.rstrip().endswith("Epic: EPIC-3\nTask: plan"))
        self.assertIn("| `docs` | Document backoff |", body)
        message = git("log", "-1", "--format=%B", "origin/epic-3/plan", cwd=self.repo)
        self.assertIn("Epic: EPIC-3", message)
        # a second run opens nothing new
        self.assertEqual(self.ok(self.plan("pr", "EPIC-3", session=False))["pr"], PR_URL)
        self.assertEqual(len([c for c in self.gh_calls() if c[:2] == ["pr", "create"]]), 1)

    def test_an_open_pull_request_is_kept(self):
        self.world = {"open": [{"url": "https://github.com/owner/app/pull/5"}]}
        self.save_world()
        self.assertEqual(self.opened()["pr"], "https://github.com/owner/app/pull/5")

    def test_other_files_in_the_worktree_are_refused(self):
        self.approved()
        (self.repo / WORKTREE / "stray.txt").write_text("x")
        self.stops(self.plan("pr", "EPIC-3", session=False), "undo or remove: stray.txt")

    def test_files_changed_after_approval_are_refused(self):
        self.approved()
        self.write_files(spec=SPEC + "\nlater\n")
        self.stops(self.plan("pr", "EPIC-3", session=False), "changed after the user approved")


class Tickets(PlanHarness):
    def test_create_needs_the_pull_request_first(self):
        self.approved()
        self.ok(self.plan("begin", "EPIC-3", "--phase", "create"))
        self.query("tickets", [])
        self.stops(self.plan("create"), "approve` and `plan.py pr` first")

    def test_create_names_the_epic_page_link_will_need(self):
        self.opened()
        self.ok(self.plan("begin", "EPIC-3", "--phase", "create"))
        self.query("tickets", [])
        self.assertIn("fetch the epic page: %s" % EPIC, self.ok(self.plan("create"))["next"])

    def test_create_prints_every_ticket_with_its_brief(self):
        pages = self.created()
        self.assertEqual(sorted(pages), sorted(KEYS))
        backoff = pages["backoff"]["properties"]
        self.assertEqual(backoff, {"Ticket": "Retry backoff", "Type": "Task", "Owner": "Agent",
                                   "Key": "backoff", "Repo": "owner/app", "Epic": [EPIC],
                                   "Branch": "epic-3/backoff", "Status": "Ready"})
        self.assertEqual(pages["limits"]["properties"]["Status"], "Refined")
        flag = pages["flag"]["properties"]
        self.assertEqual((flag["Type"], flag["Owner"], flag["Status"]),
                         ("Runbook step", "Person", "Ready"))
        self.assertNotIn("Branch", flag)
        body = pages["backoff"]["content"]
        heads = [l for l in body.splitlines() if l.startswith("## ")]
        self.assertEqual(heads, ["## Goal", "## Epic done when", "## Accepted when",
                                 "## Out of scope", "## Start from", "## Merging", "## Read first"])
        self.assertIn("## Epic done when\n%s" % DONE_WHEN, body)
        self.assertIn("- `epics/EPIC-3/spec.md`\n- `epics/EPIC-3/plan.md`", body)
        self.assertIn("- `fetch.py`", body)
        self.assertNotIn("\n- fetch.py", body)
        self.assertIn("runbook step `flag`", pages["docs"]["content"])
        self.assertIn("## Steps\n- Set IMPORT_BACKOFF=1", pages["flag"]["content"])

    def test_a_brief_is_what_implement_reads(self):
        import implement
        pages = self.created()
        body = pages["backoff"]["content"]
        for name in ("Goal", "Epic done when", "Accepted when", "Out of scope", "Start from",
                     "Merging", "Read first"):
            self.assertTrue(implement.section(body.splitlines(), name), name)
        self.assertEqual(implement.read_first_paths(body),
                         [("epics/EPIC-3/spec.md", None), ("epics/EPIC-3/plan.md", None)])

    def test_a_second_create_needs_a_fresh_read(self):
        self.created()
        self.assertEqual(len(self.needs(self.plan("create"))), 1)

    def test_nothing_is_created_twice(self):
        self.created()
        self.query("tickets", [self.row(k) for k in KEYS])
        again = self.ok(self.plan("create"))
        self.assertIsNone(again["create"])
        self.assertEqual(again["already"], sorted(KEYS))

    def test_a_partial_create_makes_only_what_is_missing(self):
        self.opened()
        self.ok(self.plan("begin", "EPIC-3", "--phase", "create"))
        self.query("tickets", [self.row("backoff"), self.row("flag")])
        made = self.ok(self.plan("create"))
        self.assertEqual([p["properties"]["Key"] for p in made["create"]["pages"]],
                         ["limits", "docs"])

    def test_a_ticket_of_the_epic_from_before_is_not_mistaken_for_a_planned_one(self):
        self.opened()
        self.ok(self.plan("begin", "EPIC-3", "--phase", "create"))
        # a ticket made after the gate by hand, with a planned key, is planned (it was not there)
        self.query("tickets", [ticket(7, Key="other", Epic=json.dumps([EPIC]))])
        made = self.ok(self.plan("create"))
        self.assertEqual(len(made["create"]["pages"]), 4)

    def test_created_pages_the_view_does_not_show_yet_are_fetched(self):
        self.created()
        self.query("tickets", [self.row("backoff")])
        need = self.needs(self.plan("create"))
        self.assertEqual(len(need), 3)
        self.assertIn("Fetch the ticket page: https://app.notion.com/p/%032x" % 42, need)

    def test_a_create_that_returned_nothing_blocks_the_next_run(self):
        self.opened()
        self.ok(self.plan("begin", "EPIC-3", "--phase", "create"))
        self.query("tickets", [])
        made = self.ok(self.plan("create"))
        self.create_reply(made["create"]["pages"], keys=[])
        self.ok(self.plan("end"))
        self.ok(self.plan("begin", "EPIC-3", "--phase", "create"))
        self.query("tickets", [])
        self.stops(self.plan("create"), "returned no pages")
        made = self.ok(self.plan("create", "--unconfirmed-ok"))
        self.assertEqual(len(made["create"]["pages"]), 4)

    def test_link_sets_dependencies_and_holds_by_ticket_id(self):
        self.created()
        self.query("tickets", [self.row(k) for k in KEYS])
        self.assertEqual(self.needs(self.plan("link")), ["Fetch the epic page: %s" % EPIC])
        self.epic_page()
        linked = self.ok(self.plan("link"))
        # check needs every ticket page and the epic page: say so now, not after an exit 3
        for n in (41, 42, 43, 44):
            self.assertIn(page(n), linked["next"])
        self.assertIn(EPIC, linked["next"])
        updates = {u["ticket"]: u["set"] for u in linked["updates"]}
        self.assertEqual(updates, {
            "TKT-42": {"Depends on": [page(41)]},
            "TKT-43": {"Depends on": [page(42)],
                       "Hold until": "TKT-44 done: Turn on backoff in production"}})
        self.assertEqual(linked["log"], {"url": EPIC, "line": "%s: /sdlc:plan opened %s and "
                                         "created TKT-41, TKT-42, TKT-43, TKT-44." % (TODAY, PR_URL)})

    def test_link_sees_through_notions_escapes(self):
        # Notion returns text properties with markdown escaped; that is not a difference
        proposal = deepcopy(PROPOSAL)
        proposal["tickets"][3]["title"] = "Set IMPORT_BACKOFF in production"
        self.opened_with(proposal)
        self.created_now()
        rows = [self.linked(k) for k in KEYS]
        rows[2]["Hold until"] = "TKT-44 done: Set IMPORT\\_BACKOFF in production"
        self.query("tickets", rows)
        self.epic_page(content=CONTRACT + "\n%s: /sdlc:plan opened %s" % (TODAY, PR_URL))
        linked = self.ok(self.plan("link"))
        self.assertEqual(linked["updates"], [])
        self.assertIsNone(linked["log"])

    def finished(self, pages, rows=None, log=()):
        rows = rows or [self.linked(k) for k in KEYS]
        self.query("tickets", rows)
        for row in rows:
            if row.get("Status") != "Dropped":
                self.fetch_ticket_page(row, pages[row["Key"]]["content"])
        self.epic_page(content=CONTRACT + "".join("\n" + l for l in log))
        return self.ok(self.plan("check"))

    def test_check_passes_after_link_writes_everything(self):
        pages = self.created()
        self.query("tickets", [self.row(k) for k in KEYS])
        self.epic_page()
        linked = self.ok(self.plan("link"))
        for update in linked["updates"]:
            self.write(update["url"])
        self.write(EPIC)
        checked = self.finished(pages, log=[linked["log"]["line"]])
        self.assertTrue(checked["verified"], checked)
        self.assertEqual([t["ticket"] for t in checked["tickets"]],
                         ["TKT-41", "TKT-42", "TKT-43", "TKT-44"])

    def test_check_without_the_log_line_names_it(self):
        pages = self.created()
        checked = self.finished(pages)
        self.assertFalse(checked["verified"])
        self.assertEqual(checked["problems"], ["the epic page has no line saying what /sdlc:plan did"])
        self.assertIn("/sdlc:plan opened %s" % PR_URL, checked["log"]["line"])

    def test_check_reads_text_as_notion_escapes_it(self):
        proposal = deepcopy(PROPOSAL)
        proposal["tickets"][3]["title"] = "Set IMPORT_BACKOFF in production"
        self.opened_with(proposal)
        pages = self.created_now()
        rows = [self.linked(k) for k in KEYS]
        rows[3]["Ticket"] = "Set IMPORT\\_BACKOFF in production"
        rows[2]["Hold until"] = "TKT-44 done: Set IMPORT\\_BACKOFF in production"
        log = "%s: /sdlc:plan opened %s" % (TODAY, PR_URL)
        self.write(EPIC)
        checked = self.finished(pages, rows, log=[log])
        self.assertTrue(checked["verified"], checked)

    def test_check_reports_a_missing_hold_and_a_changed_body(self):
        pages = self.created()
        rows = [self.linked(k) for k in KEYS]
        rows[2]["Hold until"] = ""
        pages = deepcopy(pages)
        pages["backoff"]["content"] = pages["backoff"]["content"].replace("Do backoff.", "Other.")
        checked = self.finished(pages, rows)
        self.assertFalse(checked["verified"])
        self.assertIn('TKT-43 (docs): Hold until is "", not "TKT-44 done: Turn on backoff in '
                      'production"', checked["problems"])
        self.assertIn("TKT-41 (backoff): the page body is not the brief that was approved",
                      checked["problems"])

    def test_check_reports_a_risk_notion_does_not_hold(self):
        config = dict(self.config, risk=True)
        (self.repo / ".claude" / "sdlc.json").write_text(json.dumps(config))
        proposal = deepcopy(PROPOSAL)
        for t in proposal["tickets"]:
            if t["type"] == "Task":
                t["risk"] = "Normal"
        proposal["tickets"][1].update(risk="High", risk_reason="Changes the rate limit.")
        self.opened_with(proposal)
        pages = self.created_now()
        rows = [self.linked(k, Risk="Normal") for k in KEYS]
        rows[3].pop("Risk")
        checked = self.finished(pages, rows)
        self.assertEqual(
            [p for p in checked["problems"] if "Risk" in p],
            ['TKT-42 (limits): Risk is "Normal", not "High"',
             'TKT-42 (limits): Risk reason is "", not "Changes the rate limit."'])

    def test_check_names_a_ticket_created_twice(self):
        pages = self.created()
        rows = [self.linked(k) for k in KEYS] + [self.row("backoff", number=50)]
        self.query("tickets", rows)
        for row in rows:
            self.fetch_ticket_page(row, pages[row["Key"]]["content"])
        self.epic_page()
        checked = self.ok(self.plan("check"))
        self.assertFalse(checked["verified"])
        self.assertEqual(checked["drop"], [{"url": page(50), "ticket": "TKT-50", "key": "backoff",
                                            "keep": "TKT-41", "set": {"Status": "Dropped"}}])
        # once Dropped, it no longer counts
        self.write(page(50))
        rows[-1]["Status"] = "Dropped"
        log = "%s: /sdlc:plan opened %s and created TKT-41." % (TODAY, PR_URL)
        self.write(EPIC)
        self.assertTrue(self.finished(pages, rows, log=[log])["verified"])

    def test_a_status_moved_on_by_sync_is_fine(self):
        pages = self.created()
        rows = [self.linked(k) for k in KEYS]
        rows[1]["Status"] = "Ready"
        log = "%s: /sdlc:plan opened %s" % (TODAY, PR_URL)
        self.write(EPIC)
        self.assertTrue(self.finished(pages, rows, log=[log])["verified"])

    def test_nothing_to_create_after_a_verified_check(self):
        pages = self.created()
        log = "%s: /sdlc:plan opened %s" % (TODAY, PR_URL)
        self.write(EPIC)
        self.assertTrue(self.finished(pages, log=[log])["verified"])
        self.query("tickets", [self.linked(k) for k in KEYS])
        self.stops(self.plan("create"), "Nothing to create")


class EpicChange(PlanHarness):
    def changed(self):
        self.ok(self.gated())
        self.ok(self.plan("end"))
        self.ok(self.plan("begin", "EPIC-3", "--phase", "epic"))
        self.epic_page()
        return self.ok(self.plan("epic", stdin="What: No new services became one small worker.\n"
                                               "Why: Both cannot hold.\n"))

    def test_the_change_needs_what_and_why(self):
        self.ok(self.gated())
        self.ok(self.plan("end"))
        self.ok(self.plan("begin", "EPIC-3", "--phase", "epic"))
        self.epic_page()
        self.stops(self.plan("epic", stdin="What: only this\n"), "two lines")

    def test_prints_the_line_to_add(self):
        change = self.changed()
        self.assertEqual(change["url"], EPIC)
        self.assertTrue(change["line"].startswith("Changed by /sdlc:plan on %s" % TODAY))
        self.assertEqual(change["section"], "Constraints")

    def test_check_passes_when_the_contract_holds_and_the_line_is_there(self):
        change = self.changed()
        self.write(EPIC)
        content = CONTRACT.replace("No new services.", "One small worker.\n" + change["line"])
        self.epic_page(content=content)
        self.assertTrue(self.ok(self.plan("check"))["verified"])

    def test_check_catches_a_reworded_done_when(self):
        change = self.changed()
        self.write(EPIC)
        self.epic_page(content=CONTRACT + "\n" + change["line"], done_when="Something else.")
        checked = self.ok(self.plan("check"))
        self.assertFalse(checked["verified"])
        self.assertIn("Done when changed", checked["problems"][0])

    def test_check_catches_a_broken_contract(self):
        change = self.changed()
        self.write(EPIC)
        self.epic_page(content=CONTRACT.replace("None", "- a new question") + "\n" + change["line"])
        self.assertIn("no longer refined", self.ok(self.plan("check"))["problems"][0])

    def test_a_check_needs_a_fresh_fetch_after_the_write(self):
        self.changed()
        self.write(EPIC)
        self.needs(self.plan("check"))


if __name__ == "__main__":
    unittest.main()
