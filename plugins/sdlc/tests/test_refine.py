"""Tests for /sdlc:refine's script. Notion's replies go through the real hook; the user's typed
approvals go through the real UserPromptSubmit hook; git is real.

Run: python3 -m unittest discover -s plugins/sdlc/tests
"""

import json
import os
import re
import subprocess
import sys
import unittest

from test_sync_plan import TIMEOUT, CONFIG, EPIC, FETCH, SESSION, TODAY, UPDATE, Harness, epic_row, page, \
    page_reply, ticket

PLUGIN = __import__("pathlib").Path(__file__).resolve().parent.parent
REFINE = PLUGIN / "scripts" / "refine.py"
APPROVAL = PLUGIN / "scripts" / "approval.py"
CREATE = "mcp__any_notion__notion-create-pages"
DONE_WHEN = "Imports never hammer the API."
TKT = 12
TICKET = page(TKT)
NEW_EPIC = page(1001)
TRAILER = "Refined by /sdlc:refine on %s." % TODAY

EPIC_SECTIONS = {
    "Problem": {"text": "Imports retry at once and hit the rate limit.",
                "inferred": "nothing; from the epic page"},
    "Wanted outcome": {"text": "Imports finish without a 429.", "inferred": "nothing"},
    "Constraints": {"text": "- No new dependencies.\n- Python 3.9.",
                    "inferred": "Python 3.9, from CLAUDE.md"},
    "What already exists": {"text": "- `src/importer.py` has a retry loop with no backoff.",
                            "inferred": "nothing; read in the code"},
    "Open questions": {"text": "None"},
}

TICKET_SECTIONS = {
    "Goal": {"text": "Back off between retries.", "inferred": "nothing"},
    "Accepted when": {"text": "`python3 -m unittest tests.test_retry` passes.",
                      "inferred": "the test name"},
    "Out of scope": {"text": "The parser.", "inferred": "nothing"},
    "Start from": {"text": "`src/importer.py`", "inferred": "nothing"},
    "Merging": {"text": "Changes nothing in production until deployed.", "inferred": "nothing"},
    "Read first": {"text": "- `epics/EPIC-3/spec.md`\n- `epics/EPIC-3/plan.md`",
                   "inferred": "nothing"},
}

FILED = ["## Context", "Retries never back off.", "", "## Noticed in", "- Repo: `owner/app`", "",
         "Filed by /sdlc:ticket on 2026-12-01."]


def git(*args, cwd):
    done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          cwd=str(cwd), capture_output=True, encoding="utf-8", timeout=TIMEOUT)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def block(sections, names, trailer=TRAILER):
    """A refined block as Notion's fetch would show it back."""
    lines = []
    for name in names:
        lines += ["## " + name, sections[name]["text"]]
        if sections[name].get("inferred"):
            lines += ["", "Inferred: " + sections[name]["inferred"]]
        lines.append("")
    return lines + [trailer]


def epic_block(sections=EPIC_SECTIONS):
    return block(sections, list(EPIC_SECTIONS))


class RefineHarness(Harness):
    def setUp(self):
        super().setUp()
        git("init", "-q", "-b", "main", cwd=self.repo)
        git("remote", "add", "origin", "git@github.com:owner/app.git", cwd=self.repo)
        for path in ("CLAUDE.md", "docs/adr/0001-queues.md", "src/importer.py",
                     "epics/EPIC-3/spec.md", "epics/EPIC-3/plan.md"):
            (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / path).write_text("x\n")
        git("add", "-A", cwd=self.repo)
        git("commit", "-q", "-m", "seed", cwd=self.repo)

    def refine(self, command, *args, stdin="", session=SESSION):
        return subprocess.run(
            [sys.executable, str(REFINE), command, *args, "--data", str(self.data),
             "--session", session],
            input=stdin, capture_output=True, encoding="utf-8", cwd=str(self.repo), env=self.env, timeout=TIMEOUT)

    def ok(self, result):
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return json.loads(result.stdout)

    def stops(self, result, words):
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn(words, result.stderr)

    def needs(self, result):
        self.assertEqual(result.returncode, 3, result.stderr + result.stdout)
        return " | ".join(json.loads(result.stdout)["need"])

    def typed(self, prompt, session=SESSION):
        payload = {"session_id": session, "prompt": prompt, "hook_event_name": "UserPromptSubmit",
                   "transcript_path": str(self.root / "t.jsonl"), "cwd": str(self.repo)}
        done = subprocess.run([sys.executable, str(APPROVAL)], input=json.dumps(payload),
                              capture_output=True, encoding="utf-8",
                              env=dict(self.env, CLAUDE_PLUGIN_DATA=str(self.data)), timeout=TIMEOUT)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout, "")

    # --- Notion, as the hook sees it ---

    def epic_props(self, status="In progress", done_when=DONE_WHEN, tickets=()):
        properties = {"Epic": "Retry imports", "Epic ID": "EPIC-3", "Status": status,
                      "Done when": done_when}
        if tickets:
            properties["Tickets"] = json.dumps(list(tickets))
        return properties

    def fetch_epic_page(self, lines=(), url=EPIC, **props):
        self.hook(FETCH, {"id": url},
                  page_reply(url, CONFIG["notion"]["epics"], self.epic_props(**props), lines))

    def epics_view(self, status="In progress"):
        self.query("epics", [dict(epic_row([TICKET], status=status), Epic="Retry imports")])

    def write(self, url=EPIC, command="insert_content"):
        self.hook(UPDATE, {"page_id": url, "command": command}, {"page_id": url})

    def ticket_row(self, **changes):
        row = ticket(TKT, status="Backlog", Key="", Epic=json.dumps([EPIC]),
                     Ticket="Retry backoff")
        row.update({name.replace("_", " "): value for name, value in changes.items()})
        return row

    def fetch_ticket_page(self, lines=FILED, **changes):
        properties = dict(self.ticket_row(**changes), Owner="", Acceptance="")
        properties.pop("url")
        self.hook(FETCH, {"id": TICKET},
                  page_reply(TICKET, CONFIG["notion"]["tickets"], properties, lines))

    # --- whole steps ---

    def gathered(self, lines=(), **props):
        self.ok(self.refine("begin", "EPIC-3", "--phase", "read"))
        self.epics_view()
        self.fetch_epic_page(lines, **props)
        result = self.ok(self.refine("gather"))
        self.ok(self.refine("end"))
        return result

    def drafted(self, lines=(), sections=EPIC_SECTIONS, read_lines=None, **props):
        self.gathered(lines if read_lines is None else read_lines, **props)
        self.ok(self.refine("begin", "EPIC-3", "--phase", "write"))
        self.fetch_epic_page(lines, **props)
        return self.refine("draft", stdin=md(sections))

    def ticket_gathered(self, **changes):
        self.ok(self.refine("begin", "TKT-%d" % TKT, "--phase", "read"))
        self.query("tickets", [self.ticket_row(**changes)])
        self.epics_view()
        self.fetch_ticket_page(**changes)
        self.fetch_epic_page()
        result = self.refine("gather")
        return result

    def ticket_drafted(self, draft=None, others=(), lines=FILED, **changes):
        self.ok(self.ticket_gathered(**changes))
        self.ok(self.refine("end"))
        self.ok(self.refine("begin", "TKT-%d" % TKT, "--phase", "write"))
        self.query("tickets", [self.ticket_row(**changes), *others])
        self.fetch_ticket_page(lines, **changes)
        self.fetch_epic_page()
        draft = draft or {"sections": TICKET_SECTIONS, "key": "backoff"}
        key = ["--key", draft["key"]] if draft.get("key") else []
        return self.refine("draft", *key, stdin=md(draft["sections"]))


def md(sections):
    """A draft as the model passes it: markdown sections, each ending with its Inferred line."""
    lines = []
    for name, item in sections.items():
        lines += ["## " + name, item.get("text", "")]
        if item.get("inferred"):
            lines.append("Inferred: " + item["inferred"])
        lines.append("")
    return "\n".join(lines)


def fields(proposal):
    return "\n".join("%s: %s" % (k.capitalize(), v) for k, v in proposal.items() if k != "kind")


def update_calls(writes, command=None):
    return [w["args"] for w in writes
            if w["tool"] == "update-page" and (command is None or w["args"]["command"] == command)]


# --- epics: reading ---------------------------------------------------------

class EpicRead(RefineHarness):
    def test_begin_asks_for_the_epics_view_then_the_page(self):
        begun = self.ok(self.refine("begin", "EPIC-3", "--phase", "read"))
        self.assertIn(CONFIG["notion"]["epicsView"], " ".join(begun["read"]))
        self.assertIn("Then fetch the page of EPIC-3", begun["read"][-1])
        self.epics_view()
        self.assertIn(EPIC, self.needs(self.refine("gather")))

    def test_a_closed_epic_is_refused(self):
        self.ok(self.refine("begin", "EPIC-3", "--phase", "read"))
        self.epics_view(status="Done")
        self.fetch_epic_page(status="Done")
        self.stops(self.refine("gather"), "EPIC-3 is Done")

    def test_an_epic_not_in_the_view_is_refused(self):
        self.ok(self.refine("begin", "EPIC-9", "--phase", "read"))
        self.epics_view()
        self.stops(self.refine("gather"), "EPIC-9 is not in the epics view")

    def test_a_repo_not_in_the_config_is_refused(self):
        git("remote", "set-url", "origin", "git@github.com:someone/else.git", cwd=self.repo)
        self.ok(self.refine("begin", "EPIC-3", "--phase", "read"))
        self.epics_view()
        self.fetch_epic_page()
        self.stops(self.refine("gather"), "not in .claude/sdlc.json")

    def test_gather_reports_the_page_and_where_to_read(self):
        result = self.gathered(["Some notes.", "## Sync log", "- old line"])
        self.assertEqual(result["done_when"], DONE_WHEN)
        self.assertEqual(result["sections_present"], [])
        self.assertTrue(result["has_sync_log"])
        self.assertIn("CLAUDE.md", result["read"]["instructions"])
        self.assertIn("docs/adr/0001-queues.md", result["read"]["decisions"])
        self.assertIn("epics/EPIC-3/spec.md", result["read"]["epic_files"])

    def test_the_write_phase_needs_a_read_phase_first(self):
        self.stops(self.refine("begin", "EPIC-3", "--phase", "write"), "Read it first")


# --- epics: drafting --------------------------------------------------------

class EpicDraft(RefineHarness):
    def test_first_refine_inserts_before_the_sync_log(self):
        result = self.ok(self.drafted(["Intro.", "## Sync log", "- 2026-12-01: TKT-1 done"]))
        writes = result["writes"]
        self.assertEqual(len(writes), 1)
        args = writes[0]["args"]
        self.assertEqual(args["command"], "insert_content")
        self.assertEqual(args["position"], {"type": "before_content", "anchor": "## Sync log"})
        headings = re.findall(r"^## (.*)$", args["content"], re.MULTILINE)
        self.assertEqual(headings, list(EPIC_SECTIONS))
        self.assertIn("Inferred: Python 3.9, from `CLAUDE.md`", args["content"])
        self.assertTrue(args["content"].rstrip().endswith(TRAILER))
        self.assertNotIn("Inferred", args["content"].split("## Open questions")[1])

    def test_without_a_sync_log_it_goes_at_the_end(self):
        result = self.ok(self.drafted(["Intro."]))
        self.assertEqual(result["writes"][0]["args"]["position"], {"type": "end"})

    def test_never_replace_content(self):
        for lines in ([], ["## Sync log"], epic_block() + ["## Sync log"]):
            with self.subTest(lines=lines):
                result = self.ok(self.drafted(lines))
                self.assertNotIn("replace_content", json.dumps(result))

    def test_a_missing_or_empty_section_stops(self):
        sections = dict(EPIC_SECTIONS, Constraints={"text": " ", "inferred": "x"})
        self.stops(self.drafted(sections=sections), "Constraints")
        sections = {k: v for k, v in EPIC_SECTIONS.items() if k != "Problem"}
        self.stops(self.drafted(sections=sections), "Problem")

    def test_each_section_says_what_was_inferred(self):
        sections = dict(EPIC_SECTIONS, Problem={"text": "x"})
        self.stops(self.drafted(sections=sections), "inferred")

    def test_a_multi_line_scope_and_json_free_input(self):
        self.gathered([])
        result = self.ok(self.refine("propose", "EPIC-3", "--kind", "split",
                                     stdin="Title: Retry exports\nScope:\n- exports\n- their tests"))
        self.assertIn("- exports\n- their tests", result["show"])

    def test_text_before_the_first_heading_stops(self):
        self.gathered([])
        self.ok(self.refine("begin", "EPIC-3", "--phase", "write"))
        self.fetch_epic_page([])
        self.stops(self.refine("draft", stdin="stray\n" + md(EPIC_SECTIONS)), "must start")

    def test_a_heading_inside_a_section_stops(self):
        sections = dict(EPIC_SECTIONS, Problem={"text": "x\n## Sneaky", "inferred": "n"})
        self.stops(self.drafted(sections=sections), "heading")

    def test_a_path_that_does_not_exist_stops(self):
        sections = dict(EPIC_SECTIONS, **{"What already exists": {
            "text": "- `src/missing.py` and `src/importer.py:12`", "inferred": "n"}})
        result = self.drafted(sections=sections)
        self.stops(result, "src/missing.py")
        self.assertNotIn("importer", result.stderr)

    def test_a_line_saying_a_path_is_absent_passes(self):
        # EPIC-8: "No `tests/` folder on main" was refused as a made-up path
        sections = dict(EPIC_SECTIONS, **{"What already exists": {
            "text": "- No `tests/` folder on main yet.\n- `src/importer.py` has a retry loop.\n"
                    "- `docs/gone.md` describes it.", "inferred": "n"}})
        result = self.drafted(sections=sections)
        self.stops(result, "docs/gone.md")
        self.assertNotIn("tests/", result.stderr)

    def test_a_secret_stops(self):
        sections = dict(EPIC_SECTIONS, Problem={"text": "token ghp_" + "a" * 30, "inferred": "n"})
        self.stops(self.drafted(sections=sections), "secret")

    def test_refining_again_updates_the_block_in_place(self):
        old = dict(EPIC_SECTIONS, Problem={"text": "Old problem.", "inferred": "old"})
        lines = ["Intro."] + block(old, list(EPIC_SECTIONS), "Refined by /sdlc:refine on 2026-01-01.") \
            + ["Text after the block.", "## Sync log", "- a line"]
        result = self.ok(self.drafted(lines))
        (args,) = update_calls(result["writes"])
        self.assertEqual(args["command"], "update_content")
        (change,) = args["content_updates"]
        self.assertTrue(change["old_str"].startswith("## Problem\nOld problem."))
        self.assertTrue(change["old_str"].endswith("Refined by /sdlc:refine on 2026-01-01."))
        self.assertNotIn("Text after", change["old_str"])
        self.assertIn("Imports retry at once", change["new_str"])

    def test_headings_out_of_order_stop(self):
        lines = ["## Constraints", "a", "## Problem", "b"]
        self.stops(self.drafted(lines), "order")

    def test_another_heading_inside_the_block_stops(self):
        lines = ["## Problem", "a", "## My notes", "b", "## Constraints", "c"]
        self.stops(self.drafted(lines), "My notes")

    def test_done_when_changed_since_the_read_stops(self):
        self.gathered([])
        self.ok(self.refine("begin", "EPIC-3", "--phase", "write"))
        self.fetch_epic_page([], done_when="Changed by someone.")
        self.stops(self.refine("draft", stdin=md(EPIC_SECTIONS)),
                   "Done when changed")


# --- epics: checking --------------------------------------------------------

class EpicCheck(RefineHarness):
    def written(self, before, after, **props):
        self.ok(self.drafted(before))
        self.write()
        self.fetch_epic_page(after, **props)
        return self.ok(self.refine("check"))

    def test_a_good_write_is_verified(self):
        before = ["Intro.", "## Sync log", "- a line"]
        after = ["Intro."] + epic_block() + ["## Sync log", "- a line"]
        self.assertEqual(self.written(before, after), {"verified": True, "problems": []})

    def test_notion_escapes_and_code_tags_still_match(self):
        after = [line.replace("`src/importer.py`", "<code>src/importer.py</code>")
                 .replace("Python 3.9", "Python 3\\.9") for line in epic_block()]
        self.assertTrue(self.written([], after)["verified"])

    def test_lines_notion_joins_with_a_line_break_still_match(self):
        sections = dict(EPIC_SECTIONS, Problem={"text": "First line.\nSecond line.",
                                                "inferred": "nothing"})
        self.ok(self.drafted([], sections=sections))
        self.write()
        after = [l.replace("First line.\nSecond line.", "First line.<br />Second line.")
                 for l in block(sections, list(EPIC_SECTIONS))]
        self.assertIn("First line.<br />Second line.", after)
        self.fetch_epic_page(after)
        self.assertEqual(self.ok(self.refine("check")), {"verified": True, "problems": []})

    def test_a_lost_line_outside_the_block_is_caught(self):
        before = ["Intro.", "## Sync log", "- a line"]
        after = ["Intro."] + epic_block() + ["## Sync log"]
        result = self.written(before, after)
        self.assertFalse(result["verified"])
        self.assertIn("a line", " ".join(result["problems"]))

    def test_a_section_that_differs_is_caught(self):
        after = [l.replace("Imports finish without a 429.", "Something else.") for l in epic_block()]
        result = self.written([], after)
        self.assertFalse(result["verified"])
        self.assertIn("Wanted outcome", " ".join(result["problems"]))

    def test_a_missing_trailer_is_caught(self):
        result = self.written([], epic_block()[:-1])
        self.assertFalse(result["verified"])

    def test_a_quiet_done_when_change_is_caught(self):
        result = self.written([], epic_block(), done_when="Imports are fast.")
        self.assertFalse(result["verified"])
        self.assertIn("Done when", " ".join(result["problems"]))

    def test_check_needs_a_fetch_after_the_write(self):
        self.ok(self.drafted([]))
        self.write()
        self.assertIn(EPIC, self.needs(self.refine("check")))


# --- epics: changes that need the user's typed yes ---------------------------

class Approval(RefineHarness):
    def proposed(self, proposal, session=SESSION):
        self.gathered([])
        return self.ok(self.refine("propose", "EPIC-3", "--kind", proposal["kind"],
                                   stdin=fields(proposal), session=session))

    def draft_now(self, lines=()):
        self.ok(self.refine("begin", "EPIC-3", "--phase", "write"))
        self.fetch_epic_page(lines)
        return self.ok(self.refine("draft", stdin=md(EPIC_SECTIONS)))

    def test_propose_gives_a_code_and_the_words_to_show(self):
        result = self.proposed({"kind": "done_when", "new": "Imports back off.", "why": "scope"})
        self.assertRegex(result["code"], r"^DW-[A-Z2-9]{4}$")
        self.assertIn(DONE_WHEN, result["show"])
        self.assertIn("Imports back off.", result["show"])
        self.assertIn("yes %s" % result["code"], result["show"])

    def test_without_the_typed_yes_done_when_is_not_written(self):
        self.proposed({"kind": "done_when", "new": "Imports back off.", "why": "scope"})
        self.typed("yes, go ahead")  # no code
        writes = self.draft_now()["writes"]
        self.assertFalse(update_calls(writes, "update_properties"))

    def test_a_yes_in_another_session_does_not_count(self):
        code = self.proposed({"kind": "done_when", "new": "Imports back off.", "why": "s"})["code"]
        self.typed("yes " + code, session="99999999-2222-3333-4444-555555555555")
        self.assertFalse(update_calls(self.draft_now()["writes"], "update_properties"))

    def test_an_approved_done_when_is_written_logged_and_verified(self):
        code = self.proposed({"kind": "done_when", "new": "Imports back off.", "why": "scope"})["code"]
        self.typed("Yes %s" % code.lower())
        writes = self.draft_now()["writes"]
        (props,) = update_calls(writes, "update_properties")
        self.assertEqual(props["properties"], {"Done when": "Imports back off."})
        inserts = update_calls(writes, "insert_content")
        changes = [w for w in inserts if "## Changes" in w["content"]]
        self.assertEqual(len(changes), 1)
        line = changes[0]["content"].splitlines()[-1]
        self.assertIn(DONE_WHEN, line)
        self.assertIn("Approved by the user", line)
        self.write()
        self.fetch_epic_page(epic_block() + ["## Changes", line], done_when="Imports back off.")
        self.assertTrue(self.ok(self.refine("check"))["verified"])
        self.ok(self.refine("end"))
        # it is applied once: a later refine does not write it again
        self.gathered([], done_when="Imports back off.")
        self.ok(self.refine("begin", "EPIC-3", "--phase", "write"))
        self.fetch_epic_page([], done_when="Imports back off.")
        again = self.ok(self.refine("draft", stdin=md(EPIC_SECTIONS)))
        self.assertFalse(update_calls(again["writes"], "update_properties"))

    def test_an_existing_changes_heading_gets_the_line_after_it(self):
        code = self.proposed({"kind": "done_when", "new": "Imports back off.", "why": "s"})["code"]
        self.typed("yes " + code)
        writes = self.draft_now(["## Changes", "- 2026-01-01: older"])["writes"]
        change = [w for w in update_calls(writes, "insert_content") if "back off" in w["content"]]
        self.assertEqual(change[0]["position"], {"type": "after_content", "anchor": "## Changes"})
        self.assertNotIn("## Changes", change[0]["content"])

    def test_a_split_creates_a_new_epic_only_after_the_yes(self):
        proposal = {"kind": "split", "title": "Retry exports", "scope": "Exports move out."}
        code = self.proposed(proposal)["code"]
        self.assertTrue(code.startswith("SP-"))
        self.assertFalse([w for w in self.draft_now()["writes"] if w["tool"] == "create-pages"])
        self.ok(self.refine("end"))
        self.typed("yes " + code)
        writes = self.draft_now()["writes"]
        (create,) = [w["args"] for w in writes if w["tool"] == "create-pages"]
        self.assertEqual(create["parent"]["data_source_id"], "epics-id")
        self.assertEqual(create["pages"][0]["properties"], {"Epic": "Retry exports"})
        self.assertIn("EPIC-3", create["pages"][0]["content"])
        self.hook(CREATE, create, {"pages": [{"id": "x", "url": NEW_EPIC}]})
        self.write()
        line = [w for w in update_calls(writes, "insert_content") if "## Changes" in w["content"]][0]
        self.fetch_epic_page(epic_block() + line["content"].splitlines())
        self.assertIn(NEW_EPIC, self.needs(self.refine("check")))
        self.hook(FETCH, {"id": NEW_EPIC}, page_reply(
            NEW_EPIC, CONFIG["notion"]["epics"], {"Epic": "Retry exports", "Epic ID": "EPIC-4"},
            create["pages"][0]["content"].splitlines()))
        self.fetch_epic_page(epic_block() + line["content"].splitlines())
        result = self.ok(self.refine("check"))
        self.assertTrue(result["verified"], result)
        self.assertEqual(result["created"], ["EPIC-4"])

    def test_propose_refuses_bad_input(self):
        self.gathered([])
        for bad in ({"kind": "done_when", "new": ""}, {"kind": "rename"},
                    {"kind": "done_when", "new": DONE_WHEN, "why": "x"}):
            with self.subTest(bad=bad):
                self.assertEqual(self.refine("propose", "EPIC-3", "--kind", bad["kind"],
                                             stdin=fields(bad)).returncode, 2)


# --- tickets -----------------------------------------------------------------

class TicketRefine(RefineHarness):
    def test_gather_reports_the_epic_done_when_and_spec_paths(self):
        result = self.ok(self.ticket_gathered())
        self.assertEqual(result["epic"], "EPIC-3")
        self.assertEqual(result["epic_done_when"], DONE_WHEN)
        self.assertEqual(result["read_first"], ["epics/EPIC-3/spec.md", "epics/EPIC-3/plan.md"])

    def test_only_a_backlog_task_under_an_open_epic(self):
        self.stops(self.ticket_gathered(Status="Ready"), "not Backlog")
        self.ok(self.refine("end"))
        self.stops(self.ticket_gathered(Type="Runbook step"), "not a Task")
        self.ok(self.refine("end"))
        self.stops(self.ticket_gathered(Epic=""), "not linked to an epic")

    def test_draft_puts_the_brief_first_and_keeps_the_filed_text(self):
        writes = self.ok(self.ticket_drafted())["writes"]
        insert, props = update_calls(writes)
        self.assertEqual(insert["command"], "insert_content")
        self.assertEqual(insert["position"], {"type": "start"})
        headings = re.findall(r"^## (.*)$", insert["content"], re.MULTILINE)
        self.assertEqual(headings, ["Goal", "Epic done when", "Accepted when", "Out of scope",
                                    "Start from", "Merging", "Read first"])
        self.assertIn("## Epic done when\n%s" % DONE_WHEN, insert["content"])
        self.assertTrue(insert["content"].rstrip().endswith(TRAILER))
        self.assertEqual(props["command"], "update_properties")
        self.assertEqual(props["properties"], {"Status": "Refined", "Key": "backoff",
                                               "Owner": "Agent", "Acceptance":
                                               "`python3 -m unittest tests.test_retry` passes."})

    def test_an_empty_repo_is_filled_from_this_checkout(self):
        writes = self.ok(self.ticket_drafted(Repo=""))["writes"]
        self.assertEqual(update_calls(writes, "update_properties")[0]["properties"]["Repo"],
                         "owner/app")

    def test_an_autolinked_done_when_is_copied_as_words(self):
        self.ok(self.ticket_gathered())
        self.ok(self.refine("end"))
        self.ok(self.refine("begin", "TKT-%d" % TKT, "--phase", "write"))
        self.query("tickets", [self.ticket_row()])
        self.fetch_ticket_page()
        self.fetch_epic_page(done_when="Running [greet.py](http://greet.py) greets; see "
                                       "[docs](https://example.com/x).")
        writes = self.ok(self.refine("draft", "--key", "b", stdin=md(TICKET_SECTIONS)))["writes"]
        content = update_calls(writes, "insert_content")[0]["content"]
        self.assertIn("Running `greet.py` greets; see [docs](https://example.com/x).", content)

    def test_the_model_cannot_write_epic_done_when(self):
        sections = dict(TICKET_SECTIONS, **{"Epic done when": {"text": "x", "inferred": "n"}})
        self.stops(self.ticket_drafted({"sections": sections, "key": "b"}), "Epic done when")

    def test_read_first_must_exist(self):
        sections = dict(TICKET_SECTIONS, **{"Read first": {"text": "`epics/EPIC-3/nope.md`",
                                                           "inferred": "n"}})
        self.stops(self.ticket_drafted({"sections": sections, "key": "b"}), "nope.md")

    def test_the_key_must_be_valid_and_unique_in_the_epic(self):
        self.stops(self.ticket_drafted({"sections": TICKET_SECTIONS, "key": "has space"}), "Key")
        self.ok(self.refine("end"))
        twin = ticket(13, Key="backoff", Epic=json.dumps([EPIC]))
        self.stops(self.ticket_drafted(others=[twin]), "TKT-13")

    def test_an_existing_key_is_kept(self):
        writes = self.ok(self.ticket_drafted({"sections": TICKET_SECTIONS}, Key="old-key"))["writes"]
        self.assertEqual(update_calls(writes, "update_properties")[0]["properties"]["Key"],
                         "old-key")

    def brief_after(self):
        lines = []
        names = ["Goal", "Epic done when", "Accepted when", "Out of scope", "Start from",
                 "Merging", "Read first"]
        sections = dict(TICKET_SECTIONS, **{"Epic done when": {
            "text": DONE_WHEN, "inferred": "nothing; copied from EPIC-3"}})
        return block(sections, names) + FILED

    def test_check_verifies_brief_properties_and_the_filed_text(self):
        self.ok(self.ticket_drafted())
        self.write(TICKET)
        self.write(TICKET, "update_properties")
        self.fetch_ticket_page(self.brief_after(), Status="Refined", Key="backoff")
        properties = dict(self.ticket_row(Status="Refined", Key="backoff"), Owner="Agent",
                          Acceptance="<code>python3 -m unittest tests.test_retry</code> passes.")
        properties.pop("url")
        self.hook(FETCH, {"id": TICKET}, page_reply(TICKET, CONFIG["notion"]["tickets"],
                                                   properties, self.brief_after()))
        self.assertEqual(self.ok(self.refine("check")), {"verified": True, "problems": []})

    LIVE_ACCEPTED = {"text": "- grep -Eq '^Last checked: [0-9]{4}$' README.md exits 0.\n"
                             "- `git diff --name-only main` lists only README.md.",
                     "inferred": "the check"}

    def test_acceptance_keeps_code_and_file_names_as_code(self):
        # live, TKT-34: a bare README.md became a link to http://README.md in the property
        sections = dict(TICKET_SECTIONS, **{"Accepted when": self.LIVE_ACCEPTED})
        writes = self.ok(self.ticket_drafted({"sections": sections, "key": "b"}))["writes"]
        self.assertEqual(update_calls(writes, "update_properties")[0]["properties"]["Acceptance"],
                         "- grep -Eq '^Last checked: [0-9]{4}$' `README.md` exits 0. "
                         "- `git diff --name-only main` lists only `README.md`.")

    def test_check_reads_acceptance_as_notion_returns_it(self):
        # live, TKT-34: Notion escapes ^ [ ] { } $ and returns inline code as <code> tags
        sections = dict(TICKET_SECTIONS, **{"Accepted when": self.LIVE_ACCEPTED})
        self.ok(self.ticket_drafted({"sections": sections, "key": "b"}))
        self.write(TICKET)
        self.write(TICKET, "update_properties")
        brief = block(dict(sections, **{"Epic done when": {
            "text": DONE_WHEN, "inferred": "nothing; copied from EPIC-3"}}),
            ["Goal", "Epic done when", "Accepted when", "Out of scope", "Start from", "Merging",
             "Read first"]) + FILED
        properties = dict(self.ticket_row(Status="Refined", Key="b"), Owner="Agent", Acceptance=(
            "- grep -Eq '\\^Last checked: \\[0-9\\]\\{4\\}\\$' <code>README.md</code> "
            "exits 0. - <code>git diff --name-only main</code> lists only <code>README.md</code>."))
        properties.pop("url")
        self.hook(FETCH, {"id": TICKET}, page_reply(TICKET, CONFIG["notion"]["tickets"],
                                                   properties, brief))
        self.assertEqual(self.ok(self.refine("check")), {"verified": True, "problems": []})

    def test_check_catches_a_status_left_behind_and_lost_text(self):
        self.ok(self.ticket_drafted())
        self.write(TICKET)
        lines = [l for l in self.brief_after() if l != "Retries never back off."]
        self.fetch_ticket_page(lines)
        problems = " ".join(self.ok(self.refine("check"))["problems"])
        self.assertIn("Status", problems)
        self.assertIn("Retries never back off.", problems)


# --- the explainer page: facts printed by check, a slug kept per target -------

REFINE_SKILL = PLUGIN / "skills" / "refine" / "SKILL.md"


class Explainer(RefineHarness):
    def opt_in(self):
        self.write_config(dict(CONFIG, explainer=True))

    def epic_checked(self, tickets_view=True):
        self.ok(self.drafted([]))
        self.write()
        self.fetch_epic_page(epic_block())
        if tickets_view:
            self.query("tickets", [self.ticket_row(), ticket(99, Epic=json.dumps([page(5)]))])
        return self.ok(self.refine("check"))

    def ticket_checked(self, verified=True):
        self.ok(self.ticket_drafted())
        self.write(TICKET)
        self.write(TICKET, "update_properties")
        sections = dict(TICKET_SECTIONS, **{"Epic done when": {
            "text": DONE_WHEN, "inferred": "nothing; copied from EPIC-3"}})
        lines = block(sections, ["Goal", "Epic done when", "Accepted when", "Out of scope",
                                 "Start from", "Merging", "Read first"]) + FILED
        properties = dict(self.ticket_row(Status="Refined" if verified else "Backlog", Key="backoff"),
                          Owner="Agent",
                          Acceptance="<code>python3 -m unittest tests.test_retry</code> passes.")
        properties.pop("url")
        self.hook(FETCH, {"id": TICKET}, page_reply(TICKET, CONFIG["notion"]["tickets"],
                                                   properties, lines))
        return self.ok(self.refine("check"))

    def test_off_by_default_no_block(self):
        result = self.epic_checked(tickets_view=False)
        self.assertEqual(result, {"verified": True, "problems": []})

    def test_epic_write_phase_without_explainer_asks_no_tickets_view(self):
        self.gathered()
        read = " ".join(self.ok(self.refine("begin", "EPIC-3", "--phase", "write"))["read"])
        self.assertNotIn(CONFIG["notion"]["ticketsView"], read)

    def test_epic_block(self):
        self.opt_in()
        self.gathered()
        read = " ".join(self.ok(self.refine("begin", "EPIC-3", "--phase", "write"))["read"])
        self.assertIn(CONFIG["notion"]["ticketsView"], read)
        self.fetch_epic_page([])
        self.ok(self.refine("draft", stdin=md(EPIC_SECTIONS)))
        self.write()
        self.fetch_epic_page(epic_block())
        self.assertIn("tickets view", self.needs(self.refine("check")))
        self.query("tickets", [self.ticket_row(), ticket(99, Epic=json.dumps([page(5)]))])
        result = self.ok(self.refine("check"))
        self.assertTrue(result["verified"])
        page_facts = result["explainer"]
        self.assertEqual(page_facts["target"], "EPIC-3")
        self.assertEqual(page_facts["kind"], "epic")
        self.assertEqual(page_facts["title"], "Retry imports")
        self.assertEqual(page_facts["done_when"], DONE_WHEN)
        self.assertEqual(page_facts["sections"]["Wanted outcome"],
                         {"text": "Imports finish without a 429.", "inferred": "nothing"})
        self.assertEqual(page_facts["sections"]["What already exists"]["text"],
                         "- `src/importer.py` has a retry loop with no backoff.")
        self.assertEqual(page_facts["tickets"], [
            {"id": "TKT-%d" % TKT, "title": "Retry backoff", "status": "Backlog", "key": ""}])
        self.assertIsNone(page_facts["slug"])
        self.assertNotIn("epic", page_facts)

    def test_ticket_block(self):
        self.opt_in()
        result = self.ticket_checked()
        self.assertTrue(result["verified"], result)
        page_facts = result["explainer"]
        self.assertEqual(page_facts["target"], "TKT-%d" % TKT)
        self.assertEqual(page_facts["kind"], "ticket")
        self.assertEqual(page_facts["sections"]["Goal"]["text"], "Back off between retries.")
        self.assertEqual(page_facts["done_when"], DONE_WHEN)
        self.assertEqual(page_facts["epic"]["id"], "EPIC-3")
        self.assertEqual(page_facts["epic"]["title"], "Retry imports")
        # the view was read before the write; the ticket's own row shows what check verified
        self.assertEqual(page_facts["tickets"], [
            {"id": "TKT-%d" % TKT, "title": "Retry backoff", "status": "Refined", "key": "backoff"}])

    def test_unverified_prints_no_block(self):
        self.opt_in()
        result = self.ticket_checked(verified=False)
        self.assertFalse(result["verified"])
        self.assertNotIn("explainer", result)

    def test_published_slug_is_kept_across_a_reread(self):
        self.opt_in()
        self.ticket_checked()
        self.ok(self.refine("end"))
        self.assertEqual(self.ok(self.refine("published", "TKT-%d" % TKT, "--slug", "abc123XYZ")),
                         {"target": "TKT-%d" % TKT, "slug": "abc123XYZ"})
        self.assertEqual(self.ticket_checked()["explainer"]["slug"], "abc123XYZ")

    def test_published_refuses_bad_slug_and_unread_target(self):
        self.stops(self.refine("published", "TKT-%d" % TKT, "--slug", "abc123XYZ"),
                   "has not been read")
        self.opt_in()
        self.ticket_checked()
        self.stops(self.refine("published", "TKT-%d" % TKT, "--slug", "../a b"), "slug")

    def test_skill_has_the_explainer_step(self):
        text = REFINE_SKILL.read_text(encoding="utf-8")
        steps = [l for l in text.splitlines() if re.match(r"## \d\. ", l)]
        self.assertEqual(steps[-3:], ["## 4. Write", "## 5. Explainer page", "## 6. Report"])
        step = text.split("## 5. Explainer page")[1].split("## 6. Report")[0]
        for word in ("`explainer`", "publish_version", "get_artifact", "refine.py published",
                     "silently", "verified"):
            self.assertIn(word, step)


# --- the hooks ---------------------------------------------------------------

class Hooks(RefineHarness):
    def test_the_approval_hook_does_nothing_without_a_proposal(self):
        self.typed("yes DW-ABCD")
        self.assertFalse((self.data / "refine").exists())

    def test_the_approval_hook_keeps_no_prompt_text(self):
        self.gathered([])
        code = self.ok(self.refine("propose", "EPIC-3", "--kind", "done_when",
                                   stdin="New: Imports back off.\nWhy: s"))["code"]
        self.typed("yes %s and here is a private remark" % code)
        saved = "".join(p.read_text() for p in (self.data / "refine").rglob("*.json"))
        self.assertNotIn("private remark", saved)

    def test_a_create_in_the_epics_database_is_saved(self):
        sys.path.insert(0, str(PLUGIN / "scripts"))
        import replies
        record = replies._record({"tool_name": CREATE, "tool_input": {
            "parent": {"data_source_id": "epics-id"}}, "tool_response": json.dumps(
            {"pages": [{"url": NEW_EPIC}]})}, CONFIG["notion"])
        self.assertEqual(record["which"], "epics")
        self.assertEqual(record["pages"], [NEW_EPIC])


if __name__ == "__main__":
    unittest.main()
