"""Tests for /sdlc:implement's script. Notion's replies go through the real hook; git is real, with a
local bare repository standing in for GitHub; `gh` is a fake.

Run: python3 -m unittest discover -s plugins/sdlc/tests
"""

import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from test_sync_plan import TIMEOUT, APP, CONFIG, EPIC, FETCH, SESSION, UPDATE, Harness, epic_row, page, \
    page_reply, ticket

PLUGIN = Path(__file__).resolve().parent.parent
IMPLEMENT = PLUGIN / "scripts" / "implement.py"
TKT = 12
URL = page(TKT)
BRANCH = "epic-3/k12"
PR_URL = "https://github.com/owner/app/pull/77"

BRIEF = """## Goal
Back off between retries.
## Epic done when
Imports never hammer the API.
## Accepted when
`python3 -m unittest tests.test_retry` passes and covers three retries.
## Out of scope
The importer's parser.
## Start from
`fetch.py`
## Merging
Changes nothing in production until deployed.
## Read first
- `epics/EPIC-3/spec.md`
- `epics/EPIC-3/plan.md`"""

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, re, sys
args = sys.argv[1:]
world = json.loads(open(os.environ["FAKE_GH_WORLD"]).read())
with open(os.environ["FAKE_GH_CALLS"], "a") as log:
    log.write(json.dumps(args) + "\n")

def option(name):
    return args[args.index(name) + 1] if name in args else None

def field(name):
    """A -f or -F field of a gh api call: its value, or None."""
    for flag, value in zip(args, args[1:]):
        if flag in ("-f", "-F") and value.startswith(name + "="):
            return value[len(name) + 1:]
    return None

if world.get("fail"):
    sys.stderr.write("HTTP 502\n"); sys.exit(1)
if args[0] == "pr" or "graphql" in args:
    sys.stderr.write("HTTP 403: GitHub GraphQL is not available from Claude Code sessions\n")
    sys.exit(1)
found = re.fullmatch(r"repos/([^/]+/[^/]+)/pulls(\?head=[^&]+&state=open&per_page=100)?", args[1]) \
    if args[0] == "api" else None
if found and found.group(2):
    repo = found.group(1)
    print(json.dumps([{"number": 5, "html_url": pr["url"], "state": "open",
                       "draft": bool(pr.get("isDraft")), "base": {"ref": "main"},
                       "head": {"ref": "x", "repo": {"full_name": repo}}, "merged_at": None}
                      for pr in world.get("open", [])]))
    sys.exit(0)
if found and "-X" in args and args[args.index("-X") + 1] == "POST":
    body = field("body")
    with open(os.environ["FAKE_GH_CALLS"] + ".body", "w") as out:
        out.write(open(body[1:]).read() if body.startswith("@") else body)
    url = world.get("url", "https://github.com/owner/app/pull/77")
    print(json.dumps({"number": int(url.rsplit("/", 1)[1]), "html_url": url, "state": "open",
                      "draft": field("draft") == "true", "base": {"ref": field("base")},
                      "head": {"ref": field("head"), "repo": {"full_name": found.group(1)}},
                      "merged_at": None}))
    sys.exit(0)
if args[0] == "api":
    # repos/<owner>/<repo>/contents/<path>?ref=<branch>
    found = args[1].split("/", 4)
    path, ref = found[4].split("?ref=")
    if "%s/%s:%s:%s" % (found[1], found[2], ref, path) in world.get("files", []):
        sys.exit(0)
    sys.stderr.write("HTTP 404: Not Found\n"); sys.exit(1)
sys.stderr.write("unexpected gh call\n"); sys.exit(1)
'''


def today():
    return datetime.now(timezone.utc).date().isoformat()


def yesterday():
    return (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()


def dated(day):
    """A run token as `claim` writes it: the UTC date, a dot, then 16 hex characters."""
    return "%s.0123456789abcdef" % day


def git(*args, cwd):
    done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          cwd=str(cwd), capture_output=True, encoding="utf-8", timeout=TIMEOUT)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


class ImplementHarness(Harness):
    def setUp(self):
        super().setUp()
        (self.root / "bin" / "gh").write_text(FAKE_GH)
        self.world = {}
        self.save_world()
        # "GitHub": a bare repository whose main branch has the config and ignores .worktrees/
        self.origin = self.root / "origin.git"
        seed = self.root / "seed"
        git("init", "-q", "--bare", "-b", "main", str(self.origin), cwd=self.root)
        git("init", "-q", "-b", "main", str(seed), cwd=self.root)
        (seed / ".claude").mkdir()
        (seed / ".claude" / "sdlc.json").write_text(json.dumps(CONFIG))
        (seed / ".gitignore").write_text(".worktrees/\n")
        (seed / "epics" / "EPIC-3").mkdir(parents=True)
        (seed / "epics" / "EPIC-3" / "spec.md").write_text("spec\n")
        (seed / "epics" / "EPIC-3" / "plan.md").write_text("plan\n")
        git("add", "-A", cwd=seed)
        git("commit", "-q", "-m", "seed", cwd=seed)
        git("push", "-q", str(self.origin), "main", cwd=seed)
        # the checkout the session runs in; its origin looks like GitHub but is the bare repository
        (self.repo / ".claude" / "sdlc.json").unlink()  # it comes from "GitHub" instead
        git("init", "-q", "-b", "main", cwd=self.repo)
        git("remote", "add", "origin", "git@github.com:owner/app.git", cwd=self.repo)
        git("config", "url.%s.insteadOf" % self.origin, "git@github.com:owner/app.git", cwd=self.repo)
        git("fetch", "-q", "origin", cwd=self.repo)
        git("reset", "-q", "--hard", "origin/main", cwd=self.repo)

    def save_world(self):
        self.world_file.write_text(json.dumps(self.world))

    def implement(self, command, *args, stdin="", cwd=None):
        return subprocess.run(
            [sys.executable, str(IMPLEMENT), command, *args, "--data", str(self.data),
             "--session", SESSION],
            input=stdin, capture_output=True, encoding="utf-8", cwd=str(cwd or self.repo),
            env=self.env, timeout=TIMEOUT)

    def ok(self, result):
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return json.loads(result.stdout)

    def stops(self, result, words):
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn(words, result.stderr)

    def needs(self, result):
        self.assertEqual(result.returncode, 3, result.stderr + result.stdout)
        return json.loads(result.stdout)["need"]

    # --- Notion, as the hook sees it ---

    def row(self, **changes):
        row = ticket(TKT, Key="k12", Epic=json.dumps([EPIC]), Ticket="Retry backoff")
        row.update({name.replace("_", " "): value for name, value in changes.items()})
        return row

    def views(self, row=None, others=(), epic_status="In progress"):
        self.query("tickets", [row or self.row(), *others])
        self.query("epics", [epic_row([URL], status=epic_status)])

    def fetch(self, row=None, brief=BRIEF, owner="Agent", **changes):
        properties = dict(row or self.row(), Owner=owner, **changes)
        properties.pop("url")
        self.hook(FETCH, {"id": URL},
                  page_reply(URL, CONFIG["notion"]["tickets"], properties, brief.splitlines()))

    def write(self, url=URL):
        self.hook(UPDATE, {"page_id": url, "command": "update_properties"}, {"page_id": url})

    # --- whole steps ---

    def started(self, row=None, **fetched):
        self.ok(self.implement("begin", "TKT-%d" % TKT, "--phase", "start"))
        self.views(row)
        self.fetch(row, **fetched)
        return self.ok(self.implement("start"))

    def committed(self, start):
        worktree = Path(start["worktree"])
        (worktree / "retry.py").write_text("print('ok')\n")
        git("add", "-A", cwd=worktree)
        git("commit", "-q", "-m", "retry", cwd=worktree)
        return worktree

    def verify(self, worktree, commands="python3 retry.py\n"):
        return subprocess.run(
            [sys.executable, str(IMPLEMENT), "verify", "TKT-%d" % TKT, "--data", str(self.data)],
            input=commands, capture_output=True, encoding="utf-8", cwd=str(worktree), env=self.env, timeout=TIMEOUT)

    def finishing(self, status="In progress", **fetched):
        self.ok(self.implement("begin", "TKT-%d" % TKT, "--phase", "finish"))
        self.fetch(self.row(Status=status, Branch=BRANCH), **fetched)
        return self.implement("finish", stdin="Added a backoff to the retry loop.")

    def gh_calls_made(self):
        return bool(self.calls_file.read_text().strip())

    def gh_calls(self):
        return [json.loads(line) for line in self.calls_file.read_text().splitlines()]

    def creates(self):
        """Each pull request the script opened, as the REST call's fields (title, head, base, ...)."""
        made = []
        for call in self.gh_calls():
            if call[:1] == ["api"] and call[1].endswith("/pulls") and "POST" in call:
                fields = {}
                for flag, value in zip(call, call[1:]):
                    if flag in ("-f", "-F"):
                        name, _, given = value.partition("=")
                        fields[name] = given
                made.append(fields)
        return made


GIT_PROBE = r'''#!/usr/bin/env python3
import fcntl, os, sys
args = sys.argv[1:]
if "fetch" in args or ("worktree" in args and "add" in args):
    try:
        fd = os.open(os.environ["PROBE_FOLDER"], os.O_RDONLY)
    except OSError:
        seen = "no folder"
    else:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            seen = "free"
        except BlockingIOError:
            seen = "locked"
    with open(os.environ["PROBE_LOG"], "a") as log:
        log.write("%s %s\n" % ("fetch" if "fetch" in args else "worktree add", seen))
os.execv(os.environ["REAL_GIT"], [os.environ["REAL_GIT"]] + args)
'''


class Start(ImplementHarness):
    def test_the_fetch_and_the_worktree_are_made_under_a_lock(self):
        # parallel starts share one checkout; two fetches at once can fail on the ref lock
        probe_dir = self.root / "probe"
        probe_dir.mkdir()
        (probe_dir / "git").write_text(GIT_PROBE)
        (probe_dir / "git").chmod(0o755)
        log = self.root / "probe.log"
        real = subprocess.run(["which", "git"], capture_output=True, encoding="utf-8",
                              timeout=TIMEOUT).stdout.strip()
        self.env = dict(self.env, PATH="%s%s%s" % (probe_dir, os.pathsep, self.env["PATH"]),
                        REAL_GIT=real, PROBE_LOG=str(log), PROBE_FOLDER=str(self.data / "implement"))
        self.started()
        self.assertEqual(log.read_text().splitlines(), ["fetch locked", "worktree add locked"])

    def test_reads_views_then_the_ticket_page(self):
        begun = self.ok(self.implement("begin", "TKT-12", "--phase", "start"))
        self.assertEqual(len(begun["read"]), 3)
        self.assertIn("Then fetch the page of TKT-12", begun["read"][2])
        self.assertEqual(len(self.needs(self.implement("start"))), 2)
        self.views()
        need = self.needs(self.implement("start"))
        self.assertEqual(need, ["Fetch the ticket page: %s" % URL])

    def test_a_ready_ticket_gets_a_worktree_and_the_status_write(self):
        start = self.started()
        worktree = Path(start["worktree"])
        self.assertEqual(worktree.resolve(), (self.repo / ".worktrees" / "epic-3-k12").resolve())
        self.assertEqual(git("branch", "--show-current", cwd=worktree), BRANCH)
        self.assertEqual(start["branch"], BRANCH)
        self.assertEqual(start["ticket"], "TKT-12")
        self.assertEqual(start["epic"], "EPIC-3")
        self.assertEqual(start["update"], {"url": URL, "set": {"Status": "In progress",
                                                               "Branch": BRANCH}})
        self.assertIn("Back off between retries.", start["brief"])
        self.assertEqual(start["read_first"], [
            {"path": "epics/EPIC-3/spec.md", "exists": True},
            {"path": "epics/EPIC-3/plan.md", "exists": True}])
        self.assertIsNone(start["hold"])
        self.assertFalse(start["resumed"])

    def refused(self, words, row=None, others=(), epic_status="In progress", **fetched):
        self.ok(self.implement("begin", "TKT-12", "--phase", "start"))
        self.views(row, others, epic_status)
        self.fetch(row, **fetched)
        self.stops(self.implement("start"), words)
        self.assertFalse((self.repo / ".worktrees").exists())

    def test_read_first_as_notion_renders_it(self):
        brief = BRIEF.replace("- `epics/EPIC-3/spec.md`", "- <code>epics/EPIC-3/spec.md</code>")
        brief = brief.replace("- `epics/EPIC-3/plan.md`", "- epics/EPIC-3/plan.md")
        start = self.started(brief=brief)
        self.assertEqual(start["read_first"], [
            {"path": "epics/EPIC-3/spec.md", "exists": True},
            {"path": "epics/EPIC-3/plan.md", "exists": True}])

    def test_read_first_ends_where_the_brief_ends(self):
        # live, TKT-35: refine's footer and the text the ticket was filed with come after
        # Read first; their inline code was taken for paths not on main
        refined = (BRIEF + "\n\nInferred: the plan in <code>epics/EPIC-3/notes.md</code>\n\n"
                   "Refined by /sdlc:refine on 2026-12-08.\n\n"
                   "Filed for <code>/sdlc:refine</code> setting <code>Acceptance</code>.")
        planned = (BRIEF + "\n\nPlanned by /sdlc:plan on 2026-12-08, approved by the user.\n\n"
                   "Old note about <code>later.md</code>.")
        for brief in (refined, planned):
            with self.subTest(brief=brief[-40:]):
                start = self.started(brief=brief)
                self.assertEqual(start["read_first"], [
                    {"path": "epics/EPIC-3/spec.md", "exists": True},
                    {"path": "epics/EPIC-3/plan.md", "exists": True}])
                self.ok(self.implement("end"))
                for f in (self.data / "implement").glob("TKT-*.json"):
                    f.unlink()
                git("worktree", "remove", "--force", start["worktree"], cwd=self.repo)
                git("branch", "-D", BRANCH, cwd=self.repo)

    def test_refuses_while_the_plan_is_not_merged(self):
        brief = BRIEF.replace("epics/EPIC-3/plan.md", "epics/EPIC-3/later.md")
        self.refused("Read first is not merged yet: epics/EPIC-3/later.md on main", brief=brief)
        self.assertFalse(self.gh_calls_made())

    def test_a_plan_only_in_the_worktree_is_not_enough(self):
        # merged means on origin's default branch, not just somewhere in this checkout
        (self.repo / "epics" / "EPIC-3" / "later.md").write_text("local only\n")
        brief = BRIEF.replace("epics/EPIC-3/plan.md", "epics/EPIC-3/later.md")
        self.refused("later.md on main", brief=brief)

    def test_read_first_in_another_repository_is_checked_on_github(self):
        brief = BRIEF.replace("- `epics/EPIC-3/plan.md`", "- `epics/EPIC-3/plan.md` in `owner/tools`")
        self.world = {"files": ["owner/tools:develop:epics/EPIC-3/plan.md"]}
        self.save_world()
        start = self.started(brief=brief)
        self.assertEqual(start["read_first"][1],
                         {"path": "epics/EPIC-3/plan.md", "repo": "owner/tools", "exists": True})
        self.assertIn(["api", "repos/owner/tools/contents/epics/EPIC-3/plan.md?ref=develop",
                       "--silent"], self.gh_calls())

    def test_read_first_missing_in_another_repository_refuses(self):
        brief = BRIEF.replace("- `epics/EPIC-3/plan.md`", "- `epics/EPIC-3/plan.md` in `owner/tools`")
        self.refused("epics/EPIC-3/plan.md on develop of owner/tools", brief=brief)

    def test_read_first_in_an_unlisted_repository_refuses(self):
        brief = BRIEF.replace("- `epics/EPIC-3/plan.md`", "- `epics/EPIC-3/plan.md` in `else/where`")
        self.refused("else/where, which is not in .claude/sdlc.json", brief=brief)

    def test_hold_and_title_as_notion_escapes_them(self):
        row = self.row(**{"Hold until": "TKT-27 done: Set GREETING\\_LANG", "Ticket": "Retry \\_backoff"})
        start = self.started(row)
        self.assertEqual(start["hold"], "TKT-27 done: Set GREETING_LANG")
        self.assertEqual(start["title"], "Retry _backoff")

    def test_hold_as_notion_escapes_any_punctuation(self):
        # live, TKT-34: Notion escaped ^ and $, which plain() left in
        row = self.row(**{"Hold until": "TKT-27 done: Match \\^v\\$ in <code>a.py</code>"})
        self.assertEqual(self.started(row)["hold"], "TKT-27 done: Match ^v$ in `a.py`")

    def test_refuses_a_ticket_that_is_not_ready(self):
        self.refused("is Refined, not Ready", self.row(Status="Refined"))

    def test_refuses_a_ticket_owned_by_a_person(self):
        self.refused("owned by", owner="Someone")

    def test_refuses_a_runbook_step(self):
        self.refused("Runbook step", self.row(Type="Runbook step"))

    def test_refuses_while_a_dependency_is_not_done(self):
        dep = ticket(13, status="In review")
        self.refused("TKT-13 is In review", self.row(Depends_on=json.dumps([page(13)])), [dep])

    def test_refuses_a_dropped_dependency(self):
        dep = ticket(13, status="Dropped")
        self.refused("TKT-13 is Dropped", self.row(Depends_on=json.dumps([page(13)])), [dep])

    def test_a_done_dependency_lets_it_start(self):
        self.ok(self.implement("begin", "TKT-12", "--phase", "start"))
        row = self.row(Depends_on=json.dumps([page(13)]))
        self.views(row, [ticket(13, status="Done")])
        self.fetch(row)
        self.ok(self.implement("start"))

    def test_a_dependency_the_view_hides_is_fetched(self):
        self.ok(self.implement("begin", "TKT-12", "--phase", "start"))
        row = self.row(Depends_on=json.dumps([page(13)]))
        self.views(row)
        self.fetch(row)
        self.assertEqual(self.needs(self.implement("start")), ["Fetch the ticket page: %s" % page(13)])
        dep = ticket(13, status="Done")
        self.hook(FETCH, {"id": page(13)}, page_reply(page(13), CONFIG["notion"]["tickets"], dep))
        self.ok(self.implement("start"))

    def test_refuses_a_key_another_ticket_in_the_epic_has(self):
        twin = ticket(14, Key="k12", Epic=json.dumps([EPIC]))
        self.refused("also has the key", others=[twin])

    def test_refuses_a_ticket_with_no_key(self):
        self.refused("no valid Key", self.row(Key=""))

    def test_refuses_a_ticket_with_no_epic(self):
        self.refused("not linked to an epic", self.row(Epic=""))

    def test_refuses_a_closed_epic(self):
        self.refused("EPIC-3 is Done", epic_status="Done")

    def test_refuses_another_repo(self):
        self.refused("owner/tools", self.row(Repo="owner/tools"))

    def test_refuses_a_branch_already_on_github(self):
        git("push", "-q", "origin", "main:refs/heads/" + BRANCH, cwd=self.repo)
        self.refused("already exists on GitHub")

    def test_refuses_when_the_worktree_folder_is_not_ignored(self):
        git("rm", "-q", ".gitignore", cwd=self.repo)
        git("commit", "-q", "-m", "x", cwd=self.repo)
        self.refused("not ignored by git")

    def test_hold_is_reported(self):
        start = self.started(self.row(Hold_until="Runbook TKT-20 done"))
        self.assertEqual(start["hold"], "Runbook TKT-20 done")

    def test_check_after_the_write(self):
        self.started()
        self.write()
        self.assertEqual(self.needs(self.implement("check")), ["Fetch the ticket page: %s" % URL])
        self.fetch(self.row(Status="In progress", Branch=BRANCH))
        self.assertEqual(self.ok(self.implement("check")), {"verified": True, "problems": []})

    def test_check_reports_a_write_that_did_not_land(self):
        self.started()
        self.write()
        self.fetch(self.row(Status="Ready"))
        result = self.ok(self.implement("check"))
        self.assertFalse(result["verified"])
        self.assertEqual(len(result["problems"]), 2)

    def test_resume_after_a_lost_session(self):
        self.started()
        start = self.started(self.row(Status="In progress", Branch=BRANCH))
        self.assertTrue(start["resumed"])
        self.assertIsNone(start["update"])

    def test_resume_rewrites_a_status_that_did_not_land(self):
        self.started()
        start = self.started()
        self.assertTrue(start["resumed"])
        self.assertEqual(start["update"]["set"]["Status"], "In progress")

    def test_in_progress_without_a_local_start_is_refused(self):
        self.refused("is In progress, not Ready", self.row(Status="In progress"))


class Verify(ImplementHarness):
    def test_runs_the_commands_at_a_clean_commit(self):
        worktree = self.committed(self.started())
        result = self.ok(self.verify(worktree, "python3 retry.py\n\n# a comment\necho done\n"))
        self.assertTrue(result["passed"])
        self.assertEqual([r["command"] for r in result["results"]], ["python3 retry.py", "echo done"])
        self.assertEqual(result["commit"], git("rev-parse", "HEAD", cwd=worktree))

    def test_a_failing_command_fails(self):
        worktree = self.committed(self.started())
        result = self.ok(self.verify(worktree, "python3 -c 'raise SystemExit(4)'\n"))
        self.assertFalse(result["passed"])
        self.assertEqual(result["results"][0]["exit"], 4)

    def test_refuses_uncommitted_changes(self):
        worktree = self.committed(self.started())
        (worktree / "retry.py").write_text("changed\n")
        self.stops(self.verify(worktree), "exactly the commit")

    def test_what_the_checks_leave_is_removed_so_verify_can_run_again(self):
        worktree = self.committed(self.started())
        result = self.ok(self.verify(worktree, "python3 retry.py\nmkdir -p out && echo x > out/report.txt\n"))
        self.assertTrue(result["passed"])
        self.assertFalse((worktree / "out").exists())
        self.assertTrue(any("out/" in note for note in result["notes"]))
        self.assertTrue(self.ok(self.verify(worktree))["passed"])

    def test_refuses_an_untracked_file_before_the_checks(self):
        worktree = self.committed(self.started())
        (worktree / "helper.py").write_text("x = 1\n")  # a test could pass only because of it
        self.stops(self.verify(worktree), "helper.py")

    def test_checks_that_also_pass_at_the_start_commit_prove_nothing(self):
        worktree = self.committed(self.started())
        result = self.ok(self.verify(worktree, "git diff --name-only main\necho done\n"))
        self.assertFalse(result["passed"])
        self.assertEqual([r["exit"] for r in result["results"]], [0, 0])
        self.assertEqual([r["at_start"] for r in result["results"]], [0, 0])
        self.assertTrue(any("fails without the work" in note for note in result["notes"]))

    def test_a_check_that_fails_at_the_start_commit_shows_the_work(self):
        worktree = self.committed(self.started())
        result = self.ok(self.verify(worktree, "python3 retry.py\necho done\n"))
        self.assertTrue(result["passed"])
        self.assertNotEqual(result["results"][0]["at_start"], 0)
        self.assertEqual(result["results"][1]["at_start"], 0)

    def test_the_worktree_is_back_on_the_branch_after_the_start_run(self):
        worktree = self.committed(self.started())
        commit = git("rev-parse", "HEAD", cwd=worktree)
        self.ok(self.verify(worktree, "python3 retry.py\ntouch made-at-start.txt\n"))
        self.assertEqual(git("branch", "--show-current", cwd=worktree), BRANCH)
        self.assertEqual(git("rev-parse", "HEAD", cwd=worktree), commit)
        self.assertEqual(git("status", "--porcelain", cwd=worktree), "")

    def test_the_start_commit_runs_each_command_once(self):
        worktree = self.committed(self.started())
        runs = self.root / "runs.txt"
        command = "echo x >> %s; python3 retry.py\n" % runs
        self.ok(self.verify(worktree, command))
        self.ok(self.verify(worktree, command))
        self.assertEqual(len(runs.read_text().splitlines()), 3)  # HEAD twice, the start once

    def test_refuses_no_commands(self):
        worktree = self.committed(self.started())
        self.stops(self.verify(worktree, "\n"), "commands")


class Finish(ImplementHarness):
    def ready_to_finish(self, row=None):
        worktree = self.committed(self.started(row))
        self.ok(self.verify(worktree))
        return worktree

    def test_opens_the_pull_request_and_prints_the_write(self):
        self.ready_to_finish()
        result = self.ok(self.finishing())
        self.assertEqual(result["pr"], PR_URL)
        self.assertFalse(result["draft"])
        self.assertEqual(result["update"], {"url": URL, "set": {"Status": "In review", "PR": PR_URL}})
        self.assertEqual(git("ls-remote", "--heads", "origin", BRANCH, cwd=self.repo)[:40],
                         git("rev-parse", BRANCH, cwd=self.repo))
        create = self.creates()[0]
        self.assertNotIn("draft", create)
        self.assertEqual((create["title"], create["base"], create["head"]),
                         ("Retry backoff", "main", BRANCH))

    def test_the_body_starts_with_the_brief_and_ends_with_the_trailers(self):
        self.ready_to_finish()
        self.ok(self.finishing())
        body = Path(str(self.calls_file) + ".body").read_text()
        self.assertTrue(body.startswith("## Brief, as read from Notion"))
        self.assertIn("Back off between retries.", body)
        self.assertIn("UTC", body.splitlines()[1])
        self.assertIn("Added a backoff to the retry loop.", body)
        self.assertIn("`python3 retry.py`: exit 0 (at the start commit: exit 2)", body)
        self.assertIn("sdlc 0.", body)
        self.assertEqual(body.rstrip().splitlines()[-3:],
                         ["Epic: EPIC-3", "Ticket: TKT-12", "Task: k12"])

    def test_a_hold_makes_a_draft_and_held(self):
        self.ready_to_finish()
        result = self.ok(self.finishing(**{"Hold until": "Runbook TKT-20 done"}))
        self.assertTrue(result["draft"])
        self.assertEqual(result["update"]["set"]["Status"], "Held")
        create = self.creates()[0]
        self.assertEqual(create["draft"], "true")
        self.assertEqual(create["title"], "HOLD until Runbook TKT-20 done: Retry backoff")

    def test_refuses_without_a_passing_verify(self):
        worktree = self.committed(self.started())
        self.ok(self.verify(worktree, "false\n"))
        self.stops(self.finishing(), "did not pass")
        self.assertEqual(self.creates(), [])

    def test_refuses_a_commit_after_the_verify(self):
        worktree = self.ready_to_finish()
        (worktree / "more.py").write_text("x\n")
        git("add", "-A", cwd=worktree)
        git("commit", "-q", "-m", "more", cwd=worktree)
        self.stops(self.finishing(), "verify")

    def test_files_the_checks_leave_behind_do_not_block(self):
        worktree = self.ready_to_finish()
        (worktree / "__pycache__").mkdir()
        (worktree / "__pycache__" / "retry.pyc").write_text("x")
        result = self.ok(self.finishing())
        self.assertTrue(any("__pycache__/" in note for note in result["notes"]))

    def test_refuses_a_tracked_change_at_finish(self):
        worktree = self.ready_to_finish()
        (worktree / "retry.py").write_text("changed\n")
        self.stops(self.finishing(), "Commit")

    def test_refuses_no_commits(self):
        start = self.started()
        self.ok(self.verify(Path(start["worktree"])))
        self.stops(self.finishing(), "no commits")

    def test_refuses_a_ticket_someone_moved(self):
        self.ready_to_finish()
        self.stops(self.finishing(status="Dropped"), "is Dropped")

    def test_refuses_a_summary_with_a_secret(self):
        self.ready_to_finish()
        self.ok(self.implement("begin", "TKT-12", "--phase", "finish"))
        self.fetch(self.row(Status="In progress"))
        self.stops(self.implement("finish", stdin="token = abcdefghijklmnop"), "secret")

    def test_an_open_pr_is_reused_not_opened_twice(self):
        self.ready_to_finish()
        self.world["open"] = [{"url": PR_URL, "isDraft": False}]
        self.save_world()
        result = self.ok(self.finishing())
        self.assertEqual(result["pr"], PR_URL)
        self.assertEqual(self.creates(), [])

    def test_finishing_again_does_not_open_a_second_pr(self):
        self.ready_to_finish()
        self.ok(self.finishing())
        result = self.ok(self.finishing(status="In review"))
        self.assertEqual(result["pr"], PR_URL)
        self.assertEqual(len(self.creates()), 1)

    def test_a_brief_changed_since_it_was_read_is_noted(self):
        self.ready_to_finish()
        result = self.ok(self.finishing(brief=BRIEF + "\nA new line."))
        self.assertTrue(any("changed" in note for note in result["notes"]))
        body = Path(str(self.calls_file) + ".body").read_text()
        self.assertIn("changed in Notion after it was read", body)

    def test_a_gh_failure_stops(self):
        self.ready_to_finish()
        self.world["fail"] = True
        self.save_world()
        self.stops(self.finishing(), "gh failed")

    def test_check_after_the_write(self):
        self.ready_to_finish()
        self.ok(self.finishing())
        self.write()
        self.fetch(self.row(Status="In review", Branch=BRANCH, PR=PR_URL))
        self.assertEqual(self.ok(self.implement("check"))["verified"], True)


class Amend(ImplementHarness):
    def test_an_amendment_is_logged_and_reaches_the_pr(self):
        worktree = self.committed(self.started())
        self.ok(self.implement("begin", "TKT-12", "--phase", "amend"))
        self.fetch(self.row(Status="In progress"))
        amend = self.ok(self.implement("amend", stdin=(
            "What: Accepted when now needs two retries,\n  not three.\n"
            "Why: The API allows two.\n")))
        self.assertEqual(amend["url"], URL)
        self.assertEqual(amend["heading"], "## Changes")
        self.assertFalse(amend["has_heading"])
        self.assertIn("The API allows two.", amend["line"])
        self.write()
        new_brief = (BRIEF.replace("three retries", "two retries")
                     + "\n## Changes\n" + amend["line"])
        self.fetch(self.row(Status="In progress"), brief=new_brief)
        self.assertTrue(self.ok(self.implement("check"))["verified"])

        self.ok(self.verify(worktree))
        self.ok(self.finishing(brief=new_brief))
        body = Path(str(self.calls_file) + ".body").read_text()
        self.assertIn("The API allows two.", body)
        self.assertIn("covers three retries", body)  # the acceptance as first read
        self.assertIn("covers two retries", body)
        self.assertNotIn("changed in Notion after it was read", body)

    def test_a_file_name_in_an_amendment_stays_text(self):
        # Notion turned a bare spec.md into [spec.md](http://spec.md); the line now marks it as
        # code, and the brief copied into the pull request is read back without such links.
        worktree = self.committed(self.started())
        self.ok(self.implement("begin", "TKT-12", "--phase", "amend"))
        self.fetch(self.row(Status="In progress"))
        amend = self.ok(self.implement("amend", stdin=(
            "What: words split on hyphens, and epics/EPIC-3/spec.md is updated to match.\n"
            "Why: the user decided so.\n")))
        self.assertIn("`epics/EPIC-3/spec.md`", amend["line"])
        self.write()
        as_notion_kept_it = amend["line"].replace(
            "`epics/EPIC-3/spec.md`", "epics/EPIC-3/[spec.md](http://spec.md)")
        new_brief = BRIEF + "\n## Changes\n" + as_notion_kept_it
        self.fetch(self.row(Status="In progress"), brief=new_brief)
        self.assertTrue(self.ok(self.implement("check"))["verified"])

        self.ok(self.verify(worktree))
        self.ok(self.finishing(brief=new_brief))
        body = Path(str(self.calls_file) + ".body").read_text()
        self.assertNotIn("http://spec.md", body)
        self.assertEqual(body.count("the user decided so."), 1)  # once, under the brief's Changes

    def test_check_refuses_an_amendment_that_did_not_land(self):
        self.started()
        self.ok(self.implement("begin", "TKT-12", "--phase", "amend"))
        self.fetch(self.row(Status="In progress"))
        self.ok(self.implement("amend", stdin="What: x y z\nWhy: because\n"))
        self.write()
        self.fetch(self.row(Status="In progress"))
        self.assertFalse(self.ok(self.implement("check"))["verified"])

    def test_amend_needs_a_reason(self):
        self.started()
        self.ok(self.implement("begin", "TKT-12", "--phase", "amend"))
        self.fetch(self.row(Status="In progress"))
        self.stops(self.implement("amend", stdin="What: x\n"), "two lines")

    def test_amend_does_not_take_json(self):
        # A shell command holding a JSON heredoc is refused by Claude Code's checks,
        # so the skill passes plain lines; JSON is no longer read.
        self.started()
        self.ok(self.implement("begin", "TKT-12", "--phase", "amend"))
        self.fetch(self.row(Status="In progress"))
        self.stops(self.implement("amend", stdin=json.dumps({"what": "x", "why": "y"})),
                   "two lines")


class Report(ImplementHarness):
    """implement.py report: the subagent's last step; it saves implement/TKT-n.report.json."""

    def report(self, stdin, session=SESSION + "--TKT-%d" % TKT):
        return subprocess.run(
            [sys.executable, str(IMPLEMENT), "report", "--data", str(self.data), "--session", session],
            input=stdin, capture_output=True, encoding="utf-8", cwd=str(self.repo), env=self.env, timeout=TIMEOUT)

    def saved(self):
        path = self.data / "implement" / ("TKT-%d.report.json" % TKT)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        return json.loads(path.read_text(encoding="utf-8"))

    def finished(self):
        worktree = self.committed(self.started())
        self.ok(self.verify(worktree))
        self.ok(self.finishing())
        return worktree

    def test_report_done_carries_pr_and_checks(self):
        self.finished()
        self.assertEqual(self.ok(self.report("RESULT: DONE\n")), {"reported": "TKT-12", "result": "DONE"})
        report = self.saved()
        self.assertEqual(report["ticket"], "TKT-12")
        self.assertEqual(report["result"], "DONE")
        self.assertEqual(report["status"], "In review")
        self.assertEqual(report["pr"], PR_URL)
        self.assertEqual(report["checks"], [{"command": "python3 retry.py", "exit": 0}])
        self.assertEqual(report["notes"], [])
        self.assertIsNone(report["stop"])
        self.assertEqual(report["to_file"], [])
        self.assertIsInstance(report["at"], int)

    def test_the_notes_of_finish_reach_the_report(self):
        worktree = self.committed(self.started())
        self.ok(self.verify(worktree))
        (worktree / "scratch.txt").write_text("x\n")  # untracked: finish notes it
        self.ok(self.finishing())
        self.ok(self.report("RESULT: DONE\n"))
        self.assertTrue(any("scratch.txt" in note for note in self.saved()["notes"]))

    def test_report_stop_needs_reason(self):
        self.started()
        self.stops(self.report("RESULT: STOP\n"), "STOP:")
        self.assertFalse((self.data / "implement" / "TKT-12.report.json").exists())
        self.ok(self.report("RESULT: STOP\nSTOP: the brief names a file that is gone; amend\n"))
        report = self.saved()
        self.assertEqual(report["result"], "STOP")
        self.assertEqual(report["stop"], "the brief names a file that is gone; amend")
        self.assertIsNone(report["pr"])
        self.assertEqual(report["checks"], [])

    def test_report_keeps_a_stop_wrapped_over_several_lines(self):
        self.started()
        self.ok(self.report("RESULT: STOP\nSTOP: the brief names a file that is gone;\n"
                            "amend the ticket to name `fetch.py`;\n  my recommendation: amend\n"))
        self.assertEqual(self.saved()["stop"], "the brief names a file that is gone;\n"
                         "amend the ticket to name `fetch.py`;\nmy recommendation: amend")

    def test_report_keeps_a_to_file_wrapped_over_several_lines(self):
        self.started()
        self.ok(self.report("RESULT: RESUME\nTO FILE: retry loop has no jitter,\nso it hammers the API\n"
                            "TO FILE: importer logs the token\n\nstray words after a blank line\n"))
        self.assertEqual(self.saved()["to_file"], [
            "retry loop has no jitter,\nso it hammers the API", "importer logs the token"])
        self.assertEqual(self.saved()["result"], "RESUME")

    def test_report_ignores_lines_after_result(self):
        self.started()
        self.ok(self.report("RESULT: RESUME\nthe agent chats here\n"))
        self.assertEqual(self.saved()["result"], "RESUME")

    def test_report_review_needs_passing_verify(self):
        worktree = self.committed(self.started())
        self.stops(self.report("RESULT: REVIEW\n"), "verify")
        self.ok(self.verify(worktree))
        self.ok(self.report("RESULT: REVIEW\n"))
        self.assertEqual(self.saved()["result"], "REVIEW")
        (worktree / "more.py").write_text("x\n")
        git("add", "-A", cwd=worktree)
        git("commit", "-q", "-m", "more", cwd=worktree)
        self.stops(self.report("RESULT: REVIEW\n"), "verify")

    def test_report_review_needs_a_passing_verify_not_a_failed_one(self):
        worktree = self.committed(self.started())
        self.ok(self.verify(worktree, "false\n"))
        self.stops(self.report("RESULT: REVIEW\n"), "verify")

    def test_report_done_needs_a_pr(self):
        self.started()
        self.stops(self.report("RESULT: DONE\n"), "pull request")

    def test_report_refuses_an_unknown_result(self):
        self.started()
        self.stops(self.report("RESULT: WIN\n"), "RESULT")
        self.stops(self.report("STOP: why\n"), "RESULT")

    def test_report_to_file_lines_kept(self):
        self.started()
        self.ok(self.report("RESULT: RESUME\nTO FILE: retry loop has no jitter\n"
                            "TO FILE: importer logs the token\n"))
        report = self.saved()
        self.assertEqual(report["result"], "RESUME")
        self.assertEqual(report["to_file"], ["retry loop has no jitter", "importer logs the token"])

    def test_report_needs_a_started_ticket(self):
        for result in ("DONE", "RESUME", "REVIEW"):
            self.stops(self.report("RESULT: %s\n" % result), "not been started")
        self.stops(self.report("RESULT: STOP\nSTOP: why\n"), "not been started")
        self.assertFalse((self.data / "implement" / "TKT-12.report.json").exists())

    def test_report_refused_needs_no_state_but_needs_the_message(self):
        # a first-time refusal by `start` leaves no ticket state behind
        self.stops(self.report("RESULT: REFUSED\n"), "STOP:")
        self.assertFalse((self.data / "implement" / "TKT-12.report.json").exists())
        self.ok(self.report("RESULT: REFUSED\nSTOP: TKT-12 is Backlog, not Ready.\n"))
        report = self.saved()
        self.assertEqual(report["result"], "REFUSED")
        self.assertEqual(report["stop"], "TKT-12 is Backlog, not Ready.")
        for name in ("status", "pr"):
            self.assertIsNone(report[name])
        self.assertEqual((report["checks"], report["notes"]), ([], []))

    def test_report_refused_with_state_still_needs_the_message(self):
        self.started()
        self.stops(self.report("RESULT: REFUSED\n"), "STOP:")
        self.ok(self.report("RESULT: REFUSED\nSTOP: Notion cannot be read.\n"))
        self.assertEqual(self.saved()["stop"], "Notion cannot be read.")

    def test_report_refused_without_state_or_ticket_refuses(self):
        self.stops(self.report("RESULT: REFUSED\nSTOP: x\n", session=SESSION), "ticket")

    def test_report_finds_the_ticket_in_the_open_run(self):
        self.started()  # the run is open: begin saved the ticket in its details
        self.ok(self.report("RESULT: RESUME\n", session=SESSION))
        self.assertEqual(self.saved()["ticket"], "TKT-12")

    def test_report_without_a_ticket_refuses(self):
        self.stops(self.report("RESULT: RESUME\n", session=SESSION), "ticket")


class Factory(ImplementHarness):
    """/sdlc:implement --factory: pick one Ready ticket, claim it, and on any stop hand it back."""

    def agent_row(self, n, **extra):
        return ticket(n, Owner="Agent", Epic=json.dumps([EPIC]), **extra)

    def pick(self, *rows):
        self.ok(self.implement("begin", "--phase", "pick"))
        self.query("tickets", list(rows))
        return self.ok(self.implement("pick"))

    def claimed(self, row=None):
        """Pick TKT-12, claim it and let the write land; returns the claim's token."""
        row = row or self.agent_row(TKT, Order=1)
        self.assertEqual(self.pick(row)["picked"], "TKT-%d" % TKT)
        self.ok(self.implement("begin", "TKT-%d" % TKT, "--phase", "claim"))
        self.fetch(self.row(Order=1), Run="")
        claim = self.ok(self.implement("claim"))
        token = claim["update"]["set"]["Run"]
        self.write()
        self.fetch(self.row(Status="In progress", Run=token), Run=token)
        return token

    def test_picks_the_lowest_order(self):
        found = self.pick(self.agent_row(21, Order=3), self.agent_row(22, Order=1),
                          self.agent_row(23, Order=2))
        self.assertEqual(found["picked"], "TKT-22")
        self.assertEqual(found["url"], page(22))

    def test_a_tie_goes_to_the_lowest_ticket_id(self):
        self.assertEqual(self.pick(self.agent_row(31, Order=2), self.agent_row(30, Order=2))["picked"],
                         "TKT-30")

    def test_a_ticket_with_no_order_comes_after_every_ticket_with_one(self):
        found = self.pick(self.agent_row(1), self.agent_row(2), self.agent_row(40, Order=9))
        self.assertEqual(found["picked"], "TKT-40")
        self.setUp()  # a fresh data folder
        self.assertEqual(self.pick(self.agent_row(5), self.agent_row(4))["picked"], "TKT-4")

    def test_only_a_ready_task_of_the_agent_in_this_repo_with_its_dependencies_done(self):
        rows = [
            self.agent_row(50, Order=1, Status="Refined"),
            self.agent_row(51, Order=1, Type="Runbook step"),
            ticket(52, Owner="Shai", Order=1),
            self.agent_row(53, Order=1, Repo="owner/other"),
            self.agent_row(54, Order=1, Depends_on=json.dumps([page(60)])),
            self.agent_row(55, Order=9),
            ticket(60, status="In review", Owner="Agent", Order=0),
        ]
        self.assertEqual(self.pick(*rows)["picked"], "TKT-55")

    def test_a_done_dependency_does_not_block(self):
        found = self.pick(self.agent_row(54, Order=1, Depends_on=json.dumps([page(60)])),
                          ticket(60, status="Done", Owner="Agent"))
        self.assertEqual(found["picked"], "TKT-54")

    def test_a_held_ticket_is_eligible(self):
        found = self.pick(self.agent_row(70, Order=1, Hold_until="Merge at P2."))
        self.assertEqual(found["picked"], "TKT-70")

    def test_a_ticket_from_another_epic_is_eligible(self):
        other = ticket(71, Owner="Agent", Order=1, Epic=json.dumps([page(999)]))
        self.assertEqual(self.pick(other)["picked"], "TKT-71")

    def test_no_eligible_ticket_exits_0_and_changes_nothing(self):
        found = self.pick(ticket(80, Owner="Shai"), self.agent_row(81, Status="Backlog"))
        self.assertIsNone(found["picked"])
        self.assertFalse(self.gh_calls_made())
        self.assertEqual(list((self.data / "implement").glob("*")) if (self.data / "implement").exists()
                         else [], [])
        self.assertFalse((self.repo / ".worktrees").exists())

    def test_the_claim_token_starts_with_todays_utc_date(self):
        token = self.claimed()
        date, dot, rest = token.partition(".")
        self.assertEqual((date, dot), (today(), "."))
        self.assertRegex(rest, r"^[0-9a-f]{16}$")

    def test_the_daily_run_cap_stops_the_pick_and_changes_nothing(self):
        # three of today's runs (the default cap), in any repository and any status
        found = self.pick(self.agent_row(21, Order=1),
                          ticket(30, status="In review", Owner="Agent", Run=dated(today())),
                          ticket(31, status="Refined", Owner="Agent", Run=dated(today())),
                          ticket(32, status="Done", Owner="Agent", Repo="owner/other",
                                 Run=dated(today())))
        self.assertIsNone(found["picked"])
        self.assertIn("daily run cap", found["reason"])
        self.assertIn("3 of 3", found["reason"])
        self.assertFalse(self.gh_calls_made())
        self.assertEqual(list((self.data / "implement").glob("*")) if (self.data / "implement").exists()
                         else [], [])

    def test_below_the_cap_it_picks_as_before(self):
        found = self.pick(self.agent_row(21, Order=2), self.agent_row(22, Order=1),
                          ticket(30, status="In review", Owner="Agent", Run=dated(today())),
                          ticket(31, status="Done", Owner="Agent", Run=dated(today())),
                          ticket(32, status="Done", Owner="Agent", Run=dated(yesterday())),
                          ticket(33, status="Done", Owner="Agent", Run=dated(yesterday())),
                          ticket(34, status="Done", Owner="Agent", Run="0123456789abcdef"))
        self.assertEqual(found["picked"], "TKT-22")

    def test_the_cap_comes_from_the_config(self):
        config = dict(CONFIG, dailyRunCap=1)
        (self.repo / ".claude" / "sdlc.json").write_text(json.dumps(config))
        found = self.pick(self.agent_row(21, Order=1),
                          ticket(30, status="Done", Owner="Agent", Run=dated(today())))
        self.assertIsNone(found["picked"])
        self.assertIn("1 of 1", found["reason"])

    def test_pick_needs_the_tickets_view_first(self):
        self.ok(self.implement("begin", "--phase", "pick"))
        self.assertEqual(len(self.needs(self.implement("pick"))), 1)

    def test_the_claim_writes_in_progress_and_a_token_then_the_re_read_confirms_it(self):
        self.pick(self.agent_row(TKT, Order=1))
        begun = self.ok(self.implement("begin", "TKT-%d" % TKT, "--phase", "claim"))
        self.assertIn(URL, begun["read"][0])
        self.fetch(self.row(Order=1), Run="")
        claim = self.ok(self.implement("claim"))
        self.assertEqual(claim["update"]["url"], URL)
        self.assertEqual(claim["update"]["set"]["Status"], "In progress")
        token = claim["update"]["set"]["Run"]
        self.assertGreaterEqual(len(token), 8)
        self.assertGreater(claim["wait_seconds"], 0)
        self.write()
        self.fetch(self.row(Status="In progress", Run=token), Run=token)
        self.assertEqual(self.ok(self.implement("check")), {"verified": True, "problems": []})

    def test_a_run_whose_token_is_not_on_the_ticket_backs_off(self):
        self.pick(self.agent_row(TKT, Order=1))
        self.ok(self.implement("begin", "TKT-%d" % TKT, "--phase", "claim"))
        self.fetch(self.row(Order=1), Run="")
        self.ok(self.implement("claim"))
        self.write()
        self.fetch(self.row(Status="In progress", Run="another-run"), Run="another-run")
        result = self.ok(self.implement("check"))
        self.assertFalse(result["verified"])
        self.assertTrue(result["backed_off"])
        self.assertNotIn("update", result)
        self.assertEqual(list((self.data / "implement").glob("TKT-*")), [])
        self.assertFalse(self.gh_calls_made())

    def test_the_claim_refuses_a_ticket_that_is_no_longer_ready(self):
        self.pick(self.agent_row(TKT, Order=1))
        self.ok(self.implement("begin", "TKT-%d" % TKT, "--phase", "claim"))
        self.fetch(self.row(Status="In progress"), Run="")
        self.stops(self.implement("claim"), "not Ready")

    def test_start_takes_the_ticket_it_claimed(self):
        token = self.claimed()
        self.ok(self.implement("end"))
        self.ok(self.implement("begin", "TKT-%d" % TKT, "--phase", "start"))
        row = self.row(Status="In progress", Run=token)
        self.views(row)
        self.fetch(row, Run=token)
        start = self.ok(self.implement("start"))
        self.assertEqual(start["update"], {"url": URL, "set": {"Status": "In progress",
                                                               "Branch": BRANCH}})
        self.assertEqual(git("branch", "--show-current", cwd=start["worktree"]), BRANCH)

    def test_start_refuses_an_in_progress_ticket_nobody_claimed_here(self):
        self.ok(self.implement("begin", "TKT-%d" % TKT, "--phase", "start"))
        row = self.row(Status="In progress", Run="someone")
        self.views(row)
        self.fetch(row, Run="someone")
        self.stops(self.implement("start"), "not Ready")

    def test_start_refuses_when_the_ticket_holds_another_token(self):
        self.claimed()
        self.ok(self.implement("end"))
        self.ok(self.implement("begin", "TKT-%d" % TKT, "--phase", "start"))
        row = self.row(Status="In progress", Run="someone-else")
        self.views(row)
        self.fetch(row, Run="someone-else")
        self.stops(self.implement("start"), "another run")

    def abandoned(self, stdin):
        self.ok(self.implement("end"))
        self.ok(self.implement("begin", "TKT-%d" % TKT, "--phase", "abandon"))
        self.fetch(self.row(Status="In progress"), Run="x")
        return self.ok(self.implement("abandon", stdin=stdin))

    def test_a_refused_gate_after_the_claim_prints_the_refined_write_and_the_comment(self):
        token = self.claimed()
        self.ok(self.implement("end"))
        self.ok(self.implement("begin", "TKT-%d" % TKT, "--phase", "start"))
        dep = ticket(13, status="In review")
        row = self.row(Status="In progress", Run=token, Depends_on=json.dumps([page(13)]))
        self.views(row, [dep])
        self.fetch(row, Run=token)
        self.stops(self.implement("start"), "waits on its dependencies")
        stop = self.abandoned("STOP: TKT-13 is In review. Send back to refine; I recommend that.\n"
                              "TO FILE: Fix the retry docs\n")
        # Run keeps the token, so the stopped run still counts against the daily run cap
        self.assertEqual(stop["update"], {"url": URL, "set": {"Status": "Refined"}})
        self.assertEqual(stop["comment"]["url"], URL)
        self.assertIn("TKT-13 is In review", stop["comment"]["text"])
        self.assertIn("Fix the retry docs", stop["comment"]["text"])
        self.assertNotEqual(stop["update"]["set"]["Status"], "Ready")
        # the write lands: the check confirms Refined, with the token still on the ticket
        self.write()
        self.fetch(self.row(Status="Refined", Run=token), Run=token)
        self.assertEqual(self.ok(self.implement("check")), {"verified": True, "problems": []})
        self.assertFalse((self.data / "implement" / "TKT-12.claim.json").exists())

    def test_the_stop_path_after_work_has_started(self):
        token = self.claimed()
        self.ok(self.implement("end"))
        self.ok(self.implement("begin", "TKT-%d" % TKT, "--phase", "start"))
        row = self.row(Status="In progress", Run=token)
        self.views(row)
        self.fetch(row, Run=token)
        self.ok(self.implement("start"))
        stop = self.abandoned("STOP: The code contradicts the spec.\nThis wraps.\n")
        self.assertEqual(stop["update"]["set"], {"Status": "Refined"})
        self.assertIn("The code contradicts the spec. This wraps.", stop["comment"]["text"])

    def test_abandon_needs_a_stop_text(self):
        self.claimed()
        self.ok(self.implement("end"))
        self.ok(self.implement("begin", "TKT-%d" % TKT, "--phase", "abandon"))
        self.fetch(self.row(Status="In progress"), Run="x")
        self.stops(self.implement("abandon", stdin="TO FILE: x\n"), "STOP")

    def test_to_file_lines_go_into_the_pull_request_body(self):
        token = self.claimed()
        self.ok(self.implement("end"))
        self.ok(self.implement("begin", "TKT-%d" % TKT, "--phase", "start"))
        row = self.row(Status="In progress", Run=token)
        self.views(row)
        self.fetch(row, Run=token)
        worktree = self.committed(self.ok(self.implement("start")))
        self.ok(self.verify(worktree))
        self.ok(self.implement("begin", "TKT-%d" % TKT, "--phase", "finish"))
        self.fetch(self.row(Status="In progress", Branch=BRANCH, Run=token), Run=token)
        self.ok(self.implement("finish", stdin="Added a backoff.\nTO FILE: Retry docs are stale\n"))
        body = Path(str(self.calls_file) + ".body").read_text()
        self.assertIn("## To file", body)
        self.assertIn("- Retry docs are stale", body)
        self.assertNotIn("TO FILE:", body.split("## What was done")[1].split("## To file")[0])


class Phases(ImplementHarness):
    def test_finish_before_start_is_refused(self):
        self.stops(self.implement("begin", "TKT-12", "--phase", "finish"), "not been started")

    def test_end_clears_the_run_but_keeps_the_ticket_state(self):
        start = self.started()
        self.ok(self.implement("end"))
        self.assertTrue((self.data / "implement" / "TKT-12.json").is_file())
        self.assertFalse((self.data / "runs" / SESSION).exists())
        self.assertTrue(Path(start["worktree"]).is_dir())


if __name__ == "__main__":
    unittest.main()
