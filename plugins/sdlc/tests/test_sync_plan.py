"""Tests for sync_plan.py. Each test runs the real script with a fake `gh` on PATH.

Run: python3 -m unittest discover -s plugins/sdlc/tests
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "sync_plan.py"
TODAY = date.today().isoformat()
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
import json, os, sys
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

if args[:2] == ["pr", "view"]:
    for pr in repo_prs(option("-R")):
        if pr["number"] == int(args[2]):
            print(json.dumps(pr)); sys.exit(0)
    fail("no pull requests found")
if args[:2] == ["pr", "list"]:
    print(json.dumps([p for p in repo_prs(option("-R")) if p["headRefName"] == option("--head")]))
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
        self.env = dict(
            os.environ,
            PATH="%s%s%s" % (bin_dir, os.pathsep, os.environ["PATH"]),
            FAKE_GH_WORLD=str(self.world_file),
            FAKE_GH_CALLS=str(self.calls_file),
            GIT_CEILING_DIRECTORIES=str(self.root),
            TZ="UTC",
        )

    def write_config(self, config):
        (self.repo / ".claude" / "sdlc.json").write_text(json.dumps(config))

    def run_script(self, command, stdin="", cwd=None):
        return subprocess.run(
            [sys.executable, str(SCRIPT), command],
            input=stdin,
            capture_output=True,
            text=True,
            cwd=str(cwd or self.repo),
            env=self.env,
        )

    def snapshot(self, tickets, log=(), **extra):
        snap = {
            "epic": {"number": 3, "url": page(999), "tickets": [t["url"] for t in tickets]},
            "has_more": False,
            "tickets": tickets,
            "dependencies": [],
            "log": list(log),
        }
        snap.update(extra)
        return snap

    def run_plan(self, snap, prs=(), tools_prs=(), branches=None, fail=False):
        self.world_file.write_text(json.dumps({
            "prs": {APP: list(prs), TOOLS: list(tools_prs)},
            "branches": branches or {},
            "fail": fail,
        }))
        return self.run_script("plan", json.dumps(snap))

    def plan(self, tickets, log=(), **world):
        result = self.run_plan(self.snapshot(tickets, log), **world)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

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
        snap = self.snapshot(tickets)
        snap["epic"]["tickets"] = [json.dumps([t["url"] for t in tickets])]
        result = self.run_plan(snap)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["changes"], [])

    def test_a_dependency_outside_the_epic_must_be_supplied(self):
        tickets = [ticket(2, "Refined", Depends_on=depends(50))]
        result = self.run_plan(self.snapshot(tickets))
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"need": [page(50)]})

        result = self.run_plan(self.snapshot(tickets, dependencies=[ticket(50, "Done")]))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.changes(json.loads(result.stdout)), {"TKT-2": {"Status": "Ready"}})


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
        result = self.run_plan(self.snapshot([ticket(1, "Ready")]), fail=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("502", result.stderr)
        self.assertIn("TKT-1", result.stderr)

    def test_a_failure_while_writing_a_line_names_the_ticket(self):
        result = self.run_plan(self.snapshot([ticket(4, "Done", PR=link(7))]), fail=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("TKT-4", result.stderr)

    def test_non_english_titles_survive_a_non_utf8_terminal(self):
        self.env["PYTHONIOENCODING"] = "ascii"
        self.world_file.write_text(json.dumps({"prs": {}}))
        snap = json.dumps(self.snapshot([ticket(1, "Done", Ticket="\u05d1\u05d3\u05d9\u05e7\u05d4")]),
                          ensure_ascii=False)
        result = subprocess.run([sys.executable, str(SCRIPT), "plan"], input=snap.encode("utf-8"),
                                capture_output=True, cwd=str(self.repo), env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("\u05d1\u05d3\u05d9\u05e7\u05d4", result.stdout.decode("utf-8"))

    def test_a_partial_query_result_is_refused(self):
        result = self.run_plan(self.snapshot([ticket(1)], has_more=True))
        self.assertEqual(result.returncode, 2)
        self.assertIn("has_more", result.stderr)

    def test_a_ticket_dropped_while_copying_is_noticed(self):
        snap = self.snapshot([ticket(1), ticket(2)])
        snap["tickets"] = snap["tickets"][:1]
        result = self.run_plan(snap)
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"need": [page(2)]})

    def test_a_row_from_another_epic_is_refused(self):
        # a view returns every epic's tickets, so the wrong row can be copied
        mine = ticket(1, Epic=json.dumps([page(999)]))
        theirs = ticket(2, "In review", Epic=json.dumps([page(888)]))
        snap = self.snapshot([mine, theirs])
        snap["epic"]["tickets"] = [mine["url"]]
        result = self.run_plan(snap)
        self.assertEqual(result.returncode, 2)
        self.assertIn("TKT-2", result.stderr)

    def test_a_row_without_a_status_is_refused(self):
        row = ticket(1)
        del row["Status"]
        result = self.run_plan(self.snapshot([row]))
        self.assertEqual(result.returncode, 2)
        self.assertIn("Status", result.stderr)

    def test_an_unknown_status_is_reported_and_left_alone(self):
        plan = self.plan([ticket(1, "Parked")], prs=[pr(7, "epic-3/k1", "MERGED")])
        self.assertEqual(plan["changes"], [])
        self.assert_warns(plan, "TKT-1", "Parked")


class Config(Harness):
    def test_config_is_printed_when_valid(self):
        result = self.run_script("config")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), CONFIG)

    def test_config_is_found_from_a_subdirectory_of_the_repo(self):
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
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


if __name__ == "__main__":
    unittest.main()
