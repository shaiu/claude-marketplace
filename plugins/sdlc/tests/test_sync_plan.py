"""Tests for the sync scripts. Each test saves Notion replies through the real hook, then runs the
real script with a fake `gh` on PATH.

Run: python3 -m unittest discover -s plugins/sdlc/tests
"""

import ast
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
SCRIPT = PLUGIN / "scripts" / "sync_plan.py"
HOOK = PLUGIN / "scripts" / "replies.py"
SESSION = "11111111-2222-3333-4444-555555555555"
QUERY = "mcp__any_notion__notion-query-data-sources"
FETCH = "mcp__any_notion__notion-fetch"
UPDATE = "mcp__any_notion__notion-update-page"
TODAY = date.today().isoformat()
TIMEOUT = 120  # seconds; no test subprocess may wait longer
APP = "owner/app"
TOOLS = "owner/tools"

CONFIG = {
    "version": 1,
    "notion": {
        "epics": "collection://epics-id",
        "tickets": "collection://tickets-id",
        "epicsView": "https://app.notion.com/p/epics?v=1",
        "ticketsView": "https://app.notion.com/p/tickets?v=2",
    },
    "repos": [
        {"name": APP, "defaultBranch": "main"},
        {"name": TOOLS, "defaultBranch": "develop"},
    ],
}

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, re, sys
args = sys.argv[1:]
world = json.loads(open(os.environ["FAKE_GH_WORLD"]).read())
with open(os.environ["FAKE_GH_CALLS"], "a") as log:
    log.write(" ".join(args) + "\n")

def fail(message):
    sys.stderr.write(message + "\n")
    sys.exit(1)

if world.get("fail"):
    fail("HTTP 502: bad gateway")

def option(name):
    return args[args.index(name) + 1]

def repo_prs(repo):
    if repo not in world["prs"]:
        fail("Could not resolve to a Repository: " + repo)
    return [dict(pr, url="https://github.com/%s/pull/%d" % (repo, pr["number"]))
            for pr in world["prs"][repo]]

def rest(pr, repo):
    """The pull request as GitHub's REST API returns it."""
    source = "someone/fork" if pr["isCrossRepository"] else repo
    return {"number": pr["number"], "html_url": pr["url"],
            "state": "open" if pr["state"] == "OPEN" else "closed", "draft": pr["isDraft"],
            "base": {"ref": pr["baseRefName"]},
            "head": {"ref": pr["headRefName"], "repo": {"full_name": source}},
            "merged_at": pr["mergedAt"]}

if args[0] == "pr" or "graphql" in args:
    fail("HTTP 403: GitHub GraphQL is not available from Claude Code sessions; use the REST API")
found = re.fullmatch(r"repos/([^/]+/[^/]+)/pulls/(\d+)", args[1]) if args[0] == "api" else None
if found:
    for pr in repo_prs(found.group(1)):
        if pr["number"] == int(found.group(2)):
            print(json.dumps(rest(pr, found.group(1)))); sys.exit(0)
    fail("HTTP 404: Not Found")
found = re.fullmatch(r"repos/([^/]+/[^/]+)/pulls\?head=([^:&]+):([^&]+)&state=(all|open)&per_page=100",
                     args[1]) if args[0] == "api" else None
if found:
    repo, owner, branch, state = found.groups()
    if owner != repo.split("/")[0]:
        fail("head owner is not the repository's owner")
    print(json.dumps([rest(p, repo) for p in repo_prs(repo) if p["headRefName"] == branch
                      and (state == "all" or p["state"] == "OPEN")]))
    sys.exit(0)
if args[0] == "api":
    parts = args[1].split("/")
    repo, prefix = parts[1] + "/" + parts[2], "/".join(parts[6:])
    refs = [b for b in world.get("branches", {}).get(repo, []) if b.startswith(prefix)]
    print(json.dumps([{"ref": "refs/heads/" + b} for b in refs])); sys.exit(0)
fail("unexpected gh call: " + " ".join(args))
'''


def page(n):
    return "https://app.notion.com/p/%032x" % n


def ticket(n, status="Ready", **extra):
    row = {
        "url": page(n),
        "Ticket ID": str(n),
        "Ticket": "Ticket %d" % n,
        "Status": status,
        "Type": "Task",
        "Key": "k%d" % n,
        "Repo": APP,
        "Branch": "",
        "PR": "",
        "Hold until": "",
        "Depends on": "",
    }
    for name, value in extra.items():
        row[name.replace("_", " ")] = value
    return row


def depends(*numbers):
    return json.dumps([page(n) for n in numbers])


def pr(number, head, state="OPEN", draft=False, base="main", fork=False):
    return {
        "number": number,
        "headRefName": head,
        "state": state,
        "isDraft": draft,
        "baseRefName": base,
        "isCrossRepository": fork,
        "mergedAt": "2026-03-05T12:00:00Z" if state == "MERGED" else None,
    }


EPIC = page(999)


def epic_row(tickets, number=3, status="In progress", url=EPIC):
    row = {"url": url, "Epic": "An epic", "Epic ID": str(number), "Status": status}
    if tickets:
        row["Tickets"] = json.dumps(tickets)
    return row


def page_reply(url, source, properties, lines=(), **extra):
    content = ("<content>\n%s\n</content>" % "\n".join(lines) if lines
               else "<blank-page>This page is blank and has no content.</blank-page>")
    text = ('<page url="%s">\n<ancestor-path>\n<parent-data-source url="%s" name="x"/>\n'
            "</ancestor-path>\n<properties>\n%s\n</properties>\n%s\n</page>"
            % (url, source, json.dumps(properties, ensure_ascii=False), content))
    return dict({"metadata": {"type": "page"}, "url": url + "?pvs=204", "text": text}, **extra)


def link(number, repo=APP):
    return "https://github.com/%s/pull/%d" % (repo, number)


class Harness(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "repo"
        (self.repo / ".claude").mkdir(parents=True)
        self.write_config(CONFIG)
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        (bin_dir / "gh").write_text(FAKE_GH)
        (bin_dir / "gh").chmod(0o755)
        self.calls_file = self.root / "calls"
        self.calls_file.write_text("")
        self.world_file = self.root / "world.json"
        self.data = self.root / "plugin-data"
        self.env = dict(
            os.environ,
            PATH="%s%s%s" % (bin_dir, os.pathsep, os.environ["PATH"]),
            FAKE_GH_WORLD=str(self.world_file),
            FAKE_GH_CALLS=str(self.calls_file),
            GIT_CEILING_DIRECTORIES=str(self.root),
            GIT_TERMINAL_PROMPT="0",
            GIT_SSH_COMMAND="ssh -o BatchMode=yes",
            TZ="UTC",
        )

    def write_config(self, config):
        (self.repo / ".claude" / "sdlc.json").write_text(json.dumps(config))

    def run_script(self, *args, cwd=None):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True,
            encoding="utf-8",
            cwd=str(cwd or self.repo),
            env=self.env,
            timeout=TIMEOUT,
        )

    def sync(self, *args):
        return self.run_script(*args, "--data", str(self.data), "--session", SESSION)

    def begin(self):
        result = self.sync("begin")
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    # --- what Claude Code hands the hook after each Notion call ---

    def hook(self, tool, tool_input, reply, session=SESSION, agent_id=None):
        payload = {
            "session_id": session,
            "transcript_path": str(self.root / "project" / (session + ".jsonl")),
            "tool_name": tool,
            "tool_input": tool_input,
            "tool_response": reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False),
        }
        if agent_id:
            payload.update(agent_id=agent_id, agent_type="sdlc:sdlc-implementer")
        done = subprocess.run([sys.executable, str(HOOK)],
                              input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                              capture_output=True, env=dict(self.env, CLAUDE_PLUGIN_DATA=str(self.data)), timeout=TIMEOUT)
        self.assertEqual(done.returncode, 0, done.stderr)

    def query(self, view, rows, cursor=None, next_cursor=None, properties=None):
        data = {"mode": "view", "view_url": CONFIG["notion"][view + "View"], "page_size": 100}
        if cursor:
            data["start_cursor"] = cursor
        if properties is not None:
            data["filter_properties"] = properties
        reply = {"results": rows, "has_more": bool(next_cursor)}
        if next_cursor:
            reply["next_cursor"] = next_cursor
        self.hook(QUERY, {"data": data}, reply)

    def fetch_epic(self, tickets, log=(), **extra):
        properties = {"Epic": "An epic", "Epic ID": "EPIC-3", "Status": "In progress"}
        if tickets:
            properties["Tickets"] = tickets
        self.hook(FETCH, {"id": EPIC},
                  page_reply(EPIC, CONFIG["notion"]["epics"], properties, log, **extra))

    def fetch_ticket(self, row):
        self.hook(FETCH, {"id": row["url"]},
                  page_reply(row["url"], CONFIG["notion"]["tickets"], row))

    def write(self, url):
        self.hook(UPDATE, {"page_id": url, "command": "update_properties"}, {"page_id": url})

    def read_all(self, tickets, log=(), epic_tickets=None, hidden=()):
        """The three reads of a normal run. `hidden` rows are in the epic but not in the view."""
        rows = [dict({"Epic": json.dumps([EPIC])}, **row) for row in tickets]
        urls = [row["url"] for row in tickets] if epic_tickets is None else epic_tickets
        self.query("epics", [epic_row(urls)])
        self.query("tickets", [row for row in rows if row["url"] not in hidden])
        self.fetch_epic(urls, log)

    def world(self, prs=(), tools_prs=(), branches=None, fail=False):
        self.world_file.write_text(json.dumps({
            "prs": {APP: list(prs), TOOLS: list(tools_prs)},
            "branches": branches or {},
            "fail": fail,
        }))

    def attempt(self, tickets, log=(), epic_tickets=None, hidden=(), **world):
        self.world(**world)
        self.begin()
        self.read_all(tickets, log, epic_tickets, hidden)
        return self.sync("plan", "3")

    def planned(self):
        result = self.sync("plan", "3")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return json.loads(result.stdout)

    def plan(self, tickets, log=(), **kwargs):
        result = self.attempt(tickets, log, **kwargs)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return json.loads(result.stdout)

    def need(self, result):
        self.assertEqual(result.returncode, 3, result.stderr + result.stdout)
        return " | ".join(json.loads(result.stdout)["need"])

    def changes(self, plan):
        return {c["ticket"]: c["set"] for c in plan["changes"]}

    def assert_warns(self, plan, *fragments):
        for warning in plan["warnings"]:
            if all(f in warning for f in fragments):
                return
        self.fail("no warning containing %r in %r" % (fragments, plan["warnings"]))

    def gh_calls(self):
        return self.calls_file.read_text()


class PullRequestStates(Harness):
    def test_merged_into_default_branch_is_done_with_link_and_line(self):
        plan = self.plan([ticket(1, "In review")],
                         prs=[pr(7, "epic-3/k1", "MERGED")])
        self.assertEqual(self.changes(plan), {"TKT-1": {"Status": "Done", "PR": link(7)}})
        self.assertEqual(plan["changes"][0]["was"], {"Status": "In review", "PR": ""})
        self.assertEqual(plan["changes"][0]["url"], page(1))
        self.assertIn('2026-03-05 · TKT-1 merged: "Ticket 1" → main · /sdlc:sync %s' % TODAY,
                      plan["lines"])

    def test_each_repo_uses_its_own_default_branch(self):
        plan = self.plan([ticket(1, "In review", Repo=TOOLS)],
                         tools_prs=[pr(2, "epic-3/k1", "MERGED", base="develop")])
        self.assertEqual(self.changes(plan)["TKT-1"]["Status"], "Done")

    def test_merged_into_another_branch_changes_nothing(self):
        plan = self.plan([ticket(1, "In review")],
                         prs=[pr(7, "epic-3/k1", "MERGED", base="epic-3/k0")])
        self.assertEqual(plan["changes"], [])
        self.assertEqual(plan["lines"], [])
        self.assert_warns(plan, "TKT-1", "epic-3/k0")

    def test_closed_unmerged_changes_nothing(self):
        plan = self.plan([ticket(1, "In review")], prs=[pr(7, "epic-3/k1", "CLOSED")])
        self.assertEqual(plan["changes"], [])
        self.assert_warns(plan, "TKT-1", "closed")

    def test_open_ready_is_in_review(self):
        plan = self.plan([ticket(1, "In progress")], prs=[pr(7, "epic-3/k1")])
        self.assertEqual(self.changes(plan), {"TKT-1": {"Status": "In review", "PR": link(7)}})
        self.assertEqual(plan["warnings"], [])

    def test_open_ready_with_a_hold_still_set_warns(self):
        plan = self.plan([ticket(1, "Held", Hold_until="step P2")], prs=[pr(7, "epic-3/k1")])
        self.assertEqual(self.changes(plan)["TKT-1"]["Status"], "In review")
        self.assert_warns(plan, "TKT-1", "step P2")

    def test_merging_while_a_hold_is_still_filled_warns_once(self):
        row = ticket(1, "Held", Hold_until="step P2")
        world = {"prs": [pr(7, "epic-3/k1", "MERGED")]}
        first = self.plan([row, ticket(2)], **world)
        self.assertEqual(self.changes(first)["TKT-1"]["Status"], "Done")
        self.assert_warns(first, "TKT-1", "step P2", "merged")
        row.update(first["changes"][0]["set"])
        self.assertEqual(self.plan([row, ticket(2)], log=first["lines"], **world)["warnings"], [])

    def test_draft_with_hold_is_held(self):
        plan = self.plan([ticket(1, "In progress", Hold_until="step P2")],
                         prs=[pr(7, "epic-3/k1", draft=True)])
        self.assertEqual(self.changes(plan)["TKT-1"]["Status"], "Held")

    def test_draft_without_hold_is_in_progress(self):
        plan = self.plan([ticket(1, "In review")], prs=[pr(7, "epic-3/k1", draft=True)])
        self.assertEqual(self.changes(plan)["TKT-1"]["Status"], "In progress")

    def test_branch_without_pr_is_in_progress(self):
        plan = self.plan([ticket(1, "Ready")], branches={APP: ["epic-3/k1"]})
        self.assertEqual(self.changes(plan), {"TKT-1": {"Status": "In progress"}})

    def test_a_longer_branch_name_is_not_the_ticket_branch(self):
        plan = self.plan([ticket(1, "Ready")], branches={APP: ["epic-3/k10"]})
        self.assertEqual(plan["changes"], [])

    def test_branch_without_pr_never_demotes_in_review(self):
        plan = self.plan([ticket(1, "In review")], branches={APP: ["epic-3/k1"]})
        self.assertEqual(plan["changes"], [])
        self.assert_warns(plan, "TKT-1", "no pull request")

    def test_the_pr_link_wins_over_the_branch_name(self):
        plan = self.plan([ticket(1, "In progress", PR=link(9))],
                         prs=[pr(9, "some/other-name", "MERGED")])
        self.assertEqual(self.changes(plan), {"TKT-1": {"Status": "Done"}})

    def test_an_open_pr_wins_over_an_older_closed_one(self):
        plan = self.plan([ticket(1, "In progress")],
                         prs=[pr(4, "epic-3/k1", "CLOSED"), pr(8, "epic-3/k1")])
        self.assertEqual(self.changes(plan)["TKT-1"], {"Status": "In review", "PR": link(8)})

    def test_a_fork_pr_with_the_branch_name_is_ignored(self):
        plan = self.plan([ticket(1, "Ready")],
                         prs=[pr(7, "epic-3/k1", "MERGED", fork=True)])
        self.assertEqual(plan["changes"], [])


class WhatIsNotEvaluated(Harness):
    def test_a_branch_field_that_is_not_the_ticket_branch_is_ignored(self):
        # a captured idea carries the branch the session happened to be on
        plan = self.plan([ticket(1, "Backlog", Key="", Branch="epic-3/k2")],
                         prs=[pr(7, "epic-3/k2", "MERGED")])
        self.assertEqual(plan["changes"], [])
        self.assertEqual(self.gh_calls(), "")

    def test_done_and_dropped_never_change_status(self):
        plan = self.plan(
            [ticket(1, "Done", PR=link(7)), ticket(2, "Dropped")],
            log=['2026-03-05 · TKT-1 merged: "Ticket 1" → main · /sdlc:sync 2026-03-05',
                 "2026-03-05 · EPIC-3: all tickets are done; ready to close · /sdlc:sync"],
            prs=[pr(7, "epic-3/k1"), pr(8, "epic-3/k2")])
        self.assertEqual(plan["changes"], [])
        self.assertEqual(plan["lines"], [])

    def test_runbook_steps_are_not_moved_by_pull_requests(self):
        plan = self.plan([ticket(1, "Ready", Type="Runbook step")],
                         prs=[pr(7, "epic-3/k1", "MERGED")])
        self.assertEqual((plan["changes"], plan["warnings"]), ([], []))
        self.assertEqual(self.gh_calls(), "")

    def test_a_ticket_without_a_type_is_skipped_with_a_warning(self):
        plan = self.plan([ticket(1, "Ready", Type="")], prs=[pr(7, "epic-3/k1", "MERGED")])
        self.assertEqual(plan["changes"], [])
        self.assert_warns(plan, "TKT-1", "Type")

    def test_duplicate_keys_are_reported_and_not_looked_up(self):
        plan = self.plan([ticket(1, "Ready", Key="same"), ticket(2, "Ready", Key="same")],
                         prs=[pr(7, "epic-3/same", "MERGED")])
        self.assertEqual(plan["changes"], [])
        self.assert_warns(plan, "TKT-1", "TKT-2", "same")

    def test_an_unlisted_repo_is_reported_and_never_queried(self):
        plan = self.plan([ticket(1, "Ready", Repo="stranger/thing"),
                          ticket(2, "Ready", PR=link(3, "stranger/thing"))])
        self.assertEqual(plan["changes"], [])
        self.assert_warns(plan, "TKT-1", "stranger/thing")
        self.assert_warns(plan, "TKT-2", "stranger/thing")
        self.assertEqual(self.gh_calls(), "")

    def test_a_key_that_is_not_branch_safe_is_reported(self):
        plan = self.plan([ticket(1, "Ready", Key="a b/..")])
        self.assert_warns(plan, "TKT-1", "Key")
        self.assertEqual(self.gh_calls(), "")


class Dependencies(Harness):
    def test_refined_without_dependencies_becomes_ready_even_a_runbook_step(self):
        plan = self.plan([ticket(1, "Refined", Type="Runbook step", Key="", Repo="")])
        self.assertEqual(self.changes(plan), {"TKT-1": {"Status": "Ready"}})

    def test_a_merge_found_in_this_run_unblocks_the_next_ticket(self):
        plan = self.plan([ticket(2, "Refined", Depends_on=depends(1)), ticket(1, "In review")],
                         prs=[pr(7, "epic-3/k1", "MERGED")])
        self.assertEqual(self.changes(plan)["TKT-2"], {"Status": "Ready"})

    def test_an_unfinished_dependency_keeps_the_ticket_refined(self):
        plan = self.plan([ticket(1, "In progress"), ticket(2, "Refined", Depends_on=depends(1))])
        self.assertNotIn("TKT-2", self.changes(plan))

    def test_a_dropped_dependency_is_reported(self):
        plan = self.plan([ticket(1, "Dropped"), ticket(2, "Refined", Depends_on=depends(1))])
        self.assertNotIn("TKT-2", self.changes(plan))
        self.assert_warns(plan, "TKT-2", "TKT-1", "Dropped")

    def test_a_relation_given_as_a_list_works_like_the_json_string(self):
        plan = self.plan([ticket(1, "In progress"),
                          ticket(2, "Refined", Depends_on=[page(1)])])
        self.assertNotIn("TKT-2", self.changes(plan))

    def test_the_encoded_string_wrapped_in_a_list_still_works(self):
        tickets = [ticket(1, "In progress"), ticket(2, "Refined", Depends_on=[depends(1)])]
        plan = self.plan(tickets, epic_tickets=[json.dumps([t["url"] for t in tickets])])
        self.assertEqual(plan["changes"], [])

    def test_a_dependency_in_another_epic_is_taken_from_the_view(self):
        mine = ticket(2, "Refined", Depends_on=depends(50))
        theirs = ticket(50, "Done", Epic=json.dumps([page(888)]))
        self.world()
        self.begin()
        self.query("epics", [epic_row([mine["url"]])])
        self.query("tickets", [dict(mine, Epic=json.dumps([EPIC])), theirs])
        self.fetch_epic([mine["url"]])
        self.assertEqual(self.changes(self.planned()), {"TKT-2": {"Status": "Ready"}})

    def test_a_dependency_the_view_hides_must_be_fetched(self):
        result = self.attempt([ticket(2, "Refined", Depends_on=depends(50))])
        self.assertIn(page(50), self.need(result))
        self.fetch_ticket(ticket(50, "Done", Epic=[page(888)]))
        self.assertEqual(self.changes(self.planned()), {"TKT-2": {"Status": "Ready"}})


class EpicPageLog(Harness):
    def test_a_ticket_marked_done_by_hand_gets_its_missing_line(self):
        plan = self.plan([ticket(1, "Done", Type="Runbook step"), ticket(2, "Ready")])
        self.assertEqual(plan["lines"],
                         ['%s · TKT-1 done: "Ticket 1" · /sdlc:sync %s' % (TODAY, TODAY)])

    def test_a_done_ticket_with_a_merged_pr_gets_a_merged_line(self):
        plan = self.plan([ticket(1, "Done", PR=link(7)), ticket(2, "Ready")],
                         prs=[pr(7, "epic-3/k1", "MERGED")])
        self.assertTrue(plan["lines"][0].startswith('2026-03-05 · TKT-1 merged: "Ticket 1" → main'))

    def test_an_existing_line_is_not_repeated_even_when_notion_escapes_it(self):
        plan = self.plan([ticket(1, "Done"), ticket(2, "Ready")],
                         log=['2026-03-05 · TKT\\-1 done: \\"Ticket 1\\" · /sdlc:sync 2026-03-05'])
        self.assertEqual(plan["lines"], [])

    def test_a_line_for_ticket_11_does_not_cover_ticket_1(self):
        plan = self.plan([ticket(1, "Done"), ticket(2, "Ready")],
                         log=['2026-03-05 · TKT-11 done: "x" · /sdlc:sync 2026-03-05'])
        self.assertEqual(len(plan["lines"]), 1)

    def test_all_done_adds_the_close_line_once_ignoring_dropped(self):
        tickets = [ticket(1, "Done"), ticket(2, "Dropped")]
        first = self.plan(tickets)
        self.assertEqual(first["lines"][-1],
                         "%s · EPIC-3: all tickets are done; ready to close · /sdlc:sync" % TODAY)
        second = self.plan(tickets, log=first["lines"])
        self.assertEqual(second["lines"], [])

    def test_work_added_after_the_close_line_closes_again(self):
        old = ['2026-03-05 · TKT-1 done: "Ticket 1" · /sdlc:sync 2026-03-05',
               "2026-03-05 · EPIC-3: all tickets are done; ready to close · /sdlc:sync"]
        plan = self.plan([ticket(1, "Done"), ticket(2, "Done")], log=old)
        self.assertEqual(len(plan["lines"]), 2)
        self.assertIn("ready to close", plan["lines"][1])

    def test_a_merge_someone_else_wrote_down_is_not_recorded_again(self):
        theirs = ('- <date start="2026-03-05" /> · merged: "Ticket 1" → main '
                  '([PR 7](%s)). 1 of 8 tasks done.' % link(7))
        plan = self.plan([ticket(1, "In review", PR=link(7)), ticket(2)],
                         prs=[pr(7, "epic-3/k1", "MERGED")], log=[theirs])
        self.assertEqual(self.changes(plan), {"TKT-1": {"Status": "Done"}})
        self.assertEqual(plan["lines"], [])

    def test_a_line_that_links_the_pr_without_saying_merged_does_not_count(self):
        for theirs in ("- draft, held until P4 ([PR 7](%s))",
                       "- closed unmerged once: %s",
                       "- %s is not merged yet",
                       "- %s isn't merged yet"):
            with self.subTest(theirs):
                plan = self.plan([ticket(1, "Done", PR=link(7)), ticket(2)],
                                 prs=[pr(7, "epic-3/k1", "MERGED")], log=[theirs % link(7)])
                self.assertEqual(len(plan["lines"]), 1)

    def test_a_merged_line_for_pr_70_does_not_cover_pr_7(self):
        plan = self.plan([ticket(1, "Done", PR=link(7)), ticket(2)],
                         prs=[pr(7, "epic-3/k1", "MERGED")],
                         log=["- Merged: %s" % link(70), "- Merged: %s" % link(7, TOOLS)])
        self.assertEqual(len(plan["lines"]), 1)

    def test_lines_by_others_do_not_make_the_close_line_repeat(self):
        tickets = [ticket(1, "Done", PR=link(7))]
        world = {"prs": [pr(7, "epic-3/k1", "MERGED")]}
        theirs = "- Merged: %s" % link(7)
        first = self.plan(tickets, log=[theirs], **world)
        self.assertEqual(len(first["lines"]), 1)
        self.assertIn("ready to close", first["lines"][0])
        # their later note sits below our close line on the page
        second = self.plan(tickets, log=first["lines"] + [theirs], **world)
        self.assertEqual(second["lines"], [])

    def test_a_hold_ending_in_a_full_stop_does_not_double_the_punctuation(self):
        held = self.plan([ticket(1, "Ready", Hold_until="step P2.")],
                         prs=[pr(7, "epic-3/k1", draft=True)])
        self.assertIn("held until step P2; found", held["changes"][0]["why"])
        merged = self.plan([ticket(1, "Held", Hold_until="step P2."), ticket(2)],
                           prs=[pr(7, "epic-3/k1", "MERGED")])
        self.assertIn("step P2. Check", merged["warnings"][0])
        self.assertNotIn("..", merged["warnings"][0])

    def test_an_epic_with_no_tickets_says_nothing(self):
        plan = self.plan([])
        self.assertEqual((plan["changes"], plan["lines"]), ([], []))

    def test_running_again_after_applying_the_plan_changes_nothing(self):
        tickets = [ticket(1, "In review"), ticket(2, "Refined", Depends_on=depends(1)),
                   ticket(3, "Ready")]
        world = {"prs": [pr(7, "epic-3/k1", "MERGED"), pr(8, "epic-3/k3")]}
        first = self.plan(tickets, **world)
        by_url = {t["url"]: t for t in tickets}
        for change in first["changes"]:
            by_url[change["url"]].update(change["set"])
        second = self.plan(tickets, log=first["lines"], **world)
        self.assertEqual((second["changes"], second["lines"]), ([], []))


class FailingSafe(Harness):
    def test_a_github_failure_produces_no_plan(self):
        result = self.attempt([ticket(1, "Ready")], fail=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("502", result.stderr)
        self.assertIn("TKT-1", result.stderr)

    def test_a_failure_while_writing_a_line_names_the_ticket(self):
        result = self.attempt([ticket(4, "Done", PR=link(7))], fail=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("TKT-4", result.stderr)

    def test_non_english_titles_survive_a_non_utf8_terminal(self):
        self.env["PYTHONIOENCODING"] = "ascii"
        self.env["LC_ALL"] = "C"
        plan = self.plan([ticket(1, "Done", Ticket="\u05d1\u05d3\u05d9\u05e7\u05d4")])
        self.assertIn("\u05d1\u05d3\u05d9\u05e7\u05d4", plan["lines"][0])

    def test_a_ticket_the_view_hides_is_asked_for(self):
        result = self.attempt([ticket(1), ticket(2)], hidden=[page(2)])
        self.assertIn(page(2), self.need(result))
        self.fetch_ticket(ticket(2, "In review", Epic=[EPIC]))
        self.world(prs=[pr(7, "epic-3/k2", "MERGED")])
        self.assertEqual(self.changes(self.planned())["TKT-2"]["Status"], "Done")

    def test_another_epics_tickets_are_left_alone(self):
        mine = ticket(1, Epic=json.dumps([EPIC]))
        theirs = ticket(2, "In review", Epic=json.dumps([page(888)]))
        self.world(prs=[pr(7, "epic-3/k2", "MERGED")])
        self.begin()
        self.query("epics", [epic_row([mine["url"]])])
        self.query("tickets", [mine, theirs])
        self.fetch_epic([mine["url"]])
        self.assertEqual(self.planned()["changes"], [])

    def test_a_row_without_a_status_is_refused(self):
        row = ticket(1)
        del row["Status"]
        result = self.attempt([row])
        self.assertEqual(result.returncode, 2)
        self.assertIn("Status", result.stderr)

    def test_an_unknown_status_is_reported_and_left_alone(self):
        plan = self.plan([ticket(1, "Parked")], prs=[pr(7, "epic-3/k1", "MERGED")])
        self.assertEqual(plan["changes"], [])
        self.assert_warns(plan, "TKT-1", "Parked")


class SavedReplies(Harness):
    """The script reads what Notion returned, saved by the hook, and nothing typed by the model."""

    def saved(self):
        return [p for p in self.data.rglob("*") if p.is_file()]

    def test_nothing_is_saved_when_no_sync_is_running(self):
        self.read_all([ticket(1)])
        self.assertEqual(self.saved(), [])

    def test_another_session_is_not_saved(self):
        self.begin()
        before = len(self.saved())
        self.hook(UPDATE, {"page_id": page(1)}, {}, session="99999999-0000-0000-0000-000000000000")
        self.assertEqual(len(self.saved()), before)

    def test_other_databases_and_views_are_not_saved(self):
        self.begin()
        before = len(self.saved())
        self.hook(QUERY, {"data": {"mode": "view", "view_url": "https://app.notion.com/p/x?v=77"}},
                  {"results": [], "has_more": False})
        self.hook(QUERY, {"data": {"mode": "sql", "query": "SELECT 1"}}, {"results": []})
        self.hook(FETCH, {"id": page(5)}, page_reply(page(5), "collection://diary", {"a": "b"}))
        self.hook(FETCH, {"id": "x"}, "not a page")
        self.assertEqual(len(self.saved()), before)

    def test_the_hook_never_fails_the_tool_call(self):
        done = subprocess.run([sys.executable, str(HOOK)], input=b"not json", capture_output=True,
                              env=dict(self.env, CLAUDE_PLUGIN_DATA=str(self.data)), timeout=TIMEOUT)
        self.assertEqual((done.returncode, done.stdout), (0, b""))

    def test_a_plan_without_begin_is_refused(self):
        result = self.sync("plan", "3")
        self.assertEqual(result.returncode, 2)
        self.assertIn("begin", result.stderr)

    def test_a_plan_before_any_read_says_what_to_read(self):
        self.begin()
        self.assertIn(CONFIG["notion"]["epicsView"], self.need(self.sync("plan", "3")))
        self.query("epics", [epic_row([page(1)])])
        wanted = self.need(self.sync("plan", "3"))
        self.assertIn(CONFIG["notion"]["ticketsView"], wanted)
        self.assertIn(EPIC, wanted)

    def test_a_new_run_forgets_the_previous_runs_reads(self):
        self.plan([ticket(1)])
        self.begin()
        self.assertIn(CONFIG["notion"]["ticketsView"], self.need(self.sync("plan", "3")))

    def test_after_a_write_older_reads_are_refused(self):
        before = [ticket(1, "Ready")]
        world = {"prs": [pr(7, "epic-3/k1")]}
        first = self.plan(before, **world)
        self.assertIsNone(first["verified"])
        self.write(page(1))
        wanted = self.need(self.sync("plan", "3"))
        self.assertIn(CONFIG["notion"]["ticketsView"], wanted)
        self.assertIn(EPIC, wanted)

    def test_verified_comes_from_what_notion_returns_after_the_write(self):
        world = {"prs": [pr(7, "epic-3/k1")]}
        self.plan([ticket(1, "Ready")], **world)
        self.write(page(1))
        self.read_all([ticket(1, "Ready")])          # the write did not land
        self.assertIs(self.planned()["verified"], False)
        self.read_all([ticket(1, "In review", PR=link(7))])
        self.assertIs(self.planned()["verified"], True)

    def test_a_write_to_another_epic_verifies_nothing_here(self):
        self.plan([ticket(1)])
        self.write(page(4242))
        self.read_all([ticket(1)])
        self.assertIsNone(self.planned()["verified"])

    def test_an_old_read_is_not_used(self):
        self.plan([ticket(1)])
        for path in self.saved():
            record = json.loads(path.read_text(encoding="utf-8"))
            if "at" in record:
                record["at"] -= 3600 * 10 ** 9
                path.write_text(json.dumps(record), encoding="utf-8")
        self.assertIn(CONFIG["notion"]["ticketsView"], self.need(self.sync("plan", "3")))

    def test_every_page_of_the_view_is_needed(self):
        one, two = ticket(1, "In review"), ticket(2, "In review")
        urls = [one["url"], two["url"]]
        self.world(prs=[pr(7, "epic-3/k1", "MERGED"), pr(8, "epic-3/k2", "MERGED")])
        self.begin()
        self.query("epics", [epic_row(urls)])
        self.query("tickets", [dict(one, Epic=json.dumps([EPIC]))], next_cursor="abc")
        self.fetch_epic(urls)
        self.assertIn("abc", self.need(self.sync("plan", "3")))
        self.query("tickets", [dict(two, Epic=json.dumps([EPIC]))], cursor="abc")
        self.assertEqual(sorted(self.changes(self.planned())), ["TKT-1", "TKT-2"])

    def test_a_read_that_left_out_a_needed_property_is_refused(self):
        self.plan([ticket(1)])
        self.query("tickets", [], properties=["Ticket", "Ticket ID", "Status"])
        self.begin()
        self.query("epics", [epic_row([page(1)])])
        self.query("tickets", [ticket(1)], properties=["Ticket", "Ticket ID", "Status", "Type",
                   "Key", "Repo", "Branch", "PR", "Depends on", "Epic"])
        self.fetch_epic([page(1)])
        self.assertIn("Hold until", self.need(self.sync("plan", "3")))

    def test_a_reply_too_big_for_claude_is_read_from_the_file_it_was_saved_to(self):
        self.begin()
        folder = self.root / "project" / SESSION / "tool-results"
        folder.mkdir(parents=True)
        saved = folder / "mcp-notion-query-1.txt"
        saved.write_text(json.dumps({"results": [epic_row([])], "has_more": False}), encoding="utf-8")
        data = {"mode": "view", "view_url": CONFIG["notion"]["epicsView"]}
        self.hook(QUERY, {"data": data},
                  "Error: result (99,999 characters) exceeds maximum allowed tokens. Output has "
                  "been saved to %s.\nFormat: JSON" % saved)
        result = self.sync("epics")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_a_named_file_outside_the_session_folder_is_not_read(self):
        self.begin()
        outside = self.root / "elsewhere" / "tool-results"
        outside.mkdir(parents=True)
        (outside / "x.txt").write_text(json.dumps({"results": [], "has_more": False}))
        data = {"mode": "view", "view_url": CONFIG["notion"]["epicsView"]}
        self.hook(QUERY, {"data": data}, "Output has been saved to %s." % (outside / "x.txt"))
        self.assertIn(CONFIG["notion"]["epicsView"], self.need(self.sync("epics")))

    def test_a_truncated_epic_page_stops(self):
        self.world()
        self.begin()
        self.query("epics", [epic_row([page(1)])])
        self.query("tickets", [ticket(1, Epic=json.dumps([EPIC]))])
        self.fetch_epic([page(1)], ["- a line"], unknown_block_ids=["abc"])
        result = self.sync("plan", "3")
        self.assertEqual(result.returncode, 2)
        self.assertIn("truncated", result.stderr)

    def test_an_epic_the_view_does_not_show_stops(self):
        self.begin()
        self.query("epics", [epic_row([], number=8)])
        result = self.sync("plan", "3")
        self.assertEqual(result.returncode, 2)
        self.assertIn("EPIC-3", result.stderr)

    def test_epics_lists_the_open_ones_that_have_tickets(self):
        self.begin()
        self.query("epics", [
            epic_row([page(1)], number=1, url=page(101)),
            epic_row([page(2)], number=2, status="Done", url=page(102)),
            epic_row([], number=4, url=page(104)),
            epic_row([page(3)], number=5, status="Dropped", url=page(105)),
        ])
        result = self.sync("epics")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [{"epic": 1, "url": page(101)}])

    def test_when_views_cannot_be_queried_the_pages_are_enough(self):
        self.world(prs=[pr(7, "epic-3/k1", "MERGED")])
        self.begin()
        self.assertIn("EPIC-3", self.need(self.sync("plan", "3", "--without-views")))
        self.fetch_epic([page(1)])
        self.assertIn(page(1), self.need(self.sync("plan", "3", "--without-views")))
        self.fetch_ticket(ticket(1, "In review", Epic=[EPIC]))
        result = self.sync("plan", "3", "--without-views")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(self.changes(json.loads(result.stdout))["TKT-1"]["Status"], "Done")

    def test_a_run_too_old_to_save_anything_says_to_begin_again(self):
        self.plan([ticket(1)])
        run = self.data / "runs" / SESSION / "run.json"
        record = json.loads(run.read_text(encoding="utf-8"))
        record["started"] -= 3600 * 10 ** 9
        run.write_text(json.dumps(record), encoding="utf-8")
        result = self.sync("plan", "3")
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("begin", result.stderr)

    def test_end_removes_what_was_saved(self):
        self.plan([ticket(1)])
        self.assertEqual(self.sync("end").returncode, 0)
        self.assertEqual(self.saved(), [])
        self.assertEqual(self.sync("plan", "3").returncode, 2)

    def test_the_plugin_declares_the_hook_for_the_three_notion_tools(self):
        hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]["PostToolUse"]
        matcher, command = hooks[0]["matcher"], hooks[0]["hooks"][0]["command"]
        self.assertIn("replies.py", command)
        for tool in (QUERY, FETCH, UPDATE, "mcp__plugin_x__notion-fetch"):
            self.assertRegex(tool, matcher)
        for tool in ("Bash", "Read", "mcp__any_notion__notion-search"):
            self.assertNotRegex(tool, matcher)


class Config(Harness):
    def test_config_is_printed_when_valid(self):
        result = self.run_script("config")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), CONFIG)

    def test_config_is_found_from_a_subdirectory_of_the_repo(self):
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True, timeout=TIMEOUT)
        nested = self.repo / "a" / "b"
        nested.mkdir(parents=True)
        result = self.run_script("config", cwd=nested)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_missing_config_stops_and_names_the_file(self):
        (self.repo / ".claude" / "sdlc.json").unlink()
        result = self.run_script("config")
        self.assertEqual(result.returncode, 2)
        self.assertIn(".claude/sdlc.json", result.stderr)

    def test_placeholders_and_bad_values_are_refused(self):
        bad = [
            dict(CONFIG, version=2),
            dict(CONFIG, notion=dict(CONFIG["notion"], epics="collection://<id>")),
            dict(CONFIG, notion=dict(CONFIG["notion"], ticketsView="")),
            dict(CONFIG, notion=dict(CONFIG["notion"], epicsView="https://app.notion.com/p/epics")),
            dict(CONFIG, repos=[]),
            dict(CONFIG, repos=[{"name": "no-owner", "defaultBranch": "main"}]),
            dict(CONFIG, repos=[{"name": APP}]),
        ]
        for config in bad:
            self.write_config(config)
            result = self.run_script("config")
            self.assertEqual(result.returncode, 2, json.dumps(config))
            self.assertIn("sdlc.json", result.stderr)


class HarnessSafetyTest(unittest.TestCase):
    """A test must never hang with no name: every subprocess it starts has a timeout, and git and
    ssh cannot ask a question nobody is there to answer."""

    def test_every_test_subprocess_has_a_timeout(self):
        loose = []
        for path in sorted(Path(__file__).parent.glob("test_*.py")):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if not isinstance(node, ast.Call):
                    continue
                name = ast.unparse(node.func)
                waits = name in ("subprocess.run", "subprocess.check_output", "subprocess.check_call") \
                    or name.endswith((".communicate", ".wait"))
                if waits and not any(k.arg == "timeout" for k in node.keywords):
                    loose.append("%s:%d %s" % (path.name, node.lineno, name))
        self.assertEqual(loose, [])

    def test_harness_env_never_prompts(self):
        class Probe(Harness):
            def runTest(self):
                pass
        probe = Probe()
        probe.setUp()
        probe.doCleanups()
        self.assertEqual(probe.env["GIT_TERMINAL_PROMPT"], "0")
        self.assertEqual(probe.env["GIT_SSH_COMMAND"], "ssh -o BatchMode=yes")


if __name__ == "__main__":
    unittest.main()
