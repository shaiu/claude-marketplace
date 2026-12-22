"""Tests for /sdlc:review's script. Notion's replies go through the real hook; `gh` is a fake that
keeps the pull request's comments in a JSON file, so a second post can be seen to edit the first.

Run: python3 -m unittest discover -s plugins/sdlc/tests
"""

import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

from test_sync_plan import APP, CONFIG, EPIC, FETCH, SESSION, TIMEOUT, Harness, epic_row, page, \
    page_reply, ticket

PLUGIN = Path(__file__).resolve().parent.parent
REVIEW = PLUGIN / "scripts" / "review.py"
SKILL = PLUGIN / "skills" / "review" / "SKILL.md"
PR = 12
BASE = "b" * 40
LOGIN = "shai"

BRIEF = ["## Goal", "Back off between retries.",
         "## Accepted when", "`python3 -m unittest tests.test_retry` passes and covers three retries.",
         "Inferred: nothing",
         "## Out of scope", "The importer's parser."]

DIFF = """diff --git a/fetch.py b/fetch.py
--- a/fetch.py
+++ b/fetch.py
@@ -1 +1,2 @@
 import time
+time.sleep(1)
diff --git a/tests/test_retry.py b/tests/test_retry.py
new file mode 100644
"""

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, re, sys
args = sys.argv[1:]
path = os.environ["FAKE_GH_WORLD"]
world = json.loads(open(path).read())
with open(os.environ["FAKE_GH_CALLS"], "a") as log:
    log.write(json.dumps(args) + "\n")

def fail(message):
    sys.stderr.write(message + "\n"); sys.exit(1)

def answer(value):
    print(json.dumps(value)); sys.exit(0)

def save():
    open(path, "w").write(json.dumps(world))

if args[0] != "api":
    fail("unexpected gh call")
url = args[1]
method = args[args.index("-X") + 1] if "-X" in args else "GET"
body = next((a[5:] for a in args if a.startswith("body=")), None)
if url == "user":
    answer({"login": world["login"]})
found = re.fullmatch(r"repos/([^/]+/[^/]+)/pulls/(\d+)", url)
if found and method == "GET":
    pr = world["pulls"].get(found.group(2))
    if pr is None:
        fail("HTTP 404: Not Found")
    if "-H" in args:
        sys.stdout.write(world["diff"]); sys.exit(0)
    answer(pr)
found = re.fullmatch(r"repos/[^/]+/[^/]+/commits/(\w+)/pulls", url)
if found:
    answer([world["pulls"][str(n)] for n in world.get("at", {}).get(found.group(1), [])])
found = re.fullmatch(r"repos/[^/]+/[^/]+/issues/(\d+)/comments\?per_page=100&page=(\d+)", url)
if found and method == "GET":
    page = int(found.group(2))
    answer(world["comments"].get(found.group(1), [])[(page - 1) * 100:page * 100])
found = re.fullmatch(r"repos/([^/]+/[^/]+)/issues/(\d+)/comments", url)
if found and method == "POST":
    made = world["comments"].setdefault(found.group(2), [])
    comment = {"id": 1000 + len(made), "body": body, "user": {"login": world["login"]},
               "html_url": "https://github.com/%s/pull/%s#issuecomment-%d"
                           % (found.group(1), found.group(2), 1000 + len(made))}
    made.append(comment); save(); answer(comment)
found = re.fullmatch(r"repos/[^/]+/[^/]+/issues/comments/(\d+)", url)
if found and method == "PATCH":
    for made in world["comments"].values():
        for comment in made:
            if comment["id"] == int(found.group(1)):
                if comment["user"]["login"] != world["login"]:
                    fail("HTTP 403: not yours")
                comment["body"] = body; save(); answer(comment)
    fail("HTTP 404: Not Found")
fail("unexpected gh call: " + " ".join(args))
'''


def git(*args, cwd):
    done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          cwd=str(cwd), capture_output=True, encoding="utf-8", timeout=TIMEOUT)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def finding(rank, where, text="It does not wait.", fix="Wait one second."):
    return "- [%s] %s: %s Fix: %s" % (rank, where, text, fix)


class ReviewHarness(Harness):
    def setUp(self):
        super().setUp()
        (self.root / "bin" / "gh").write_text(FAKE_GH)
        git("init", "-q", "-b", "epic-3/k12", cwd=self.repo)
        git("remote", "add", "origin", "git@github.com:%s.git" % APP, cwd=self.repo)
        (self.repo / "fetch.py").write_text("import time\n")
        git("add", "-A", cwd=self.repo)
        git("commit", "-q", "-m", "work", cwd=self.repo)
        self.head = git("rev-parse", "HEAD", cwd=self.repo)
        self.world = {"login": LOGIN, "diff": DIFF, "comments": {},
                      "pulls": {str(PR): self.pull()}, "at": {self.head: [PR]}}
        self.save_world()

    def tearDown(self):
        # whatever a test did, the script never reviewed, approved, merged or undrafted
        for call in self.calls():
            joined = " ".join(call)
            for word in ("/reviews", "/merge", "ready_for_review", "requested_reviewers"):
                self.assertNotIn(word, joined)
            self.assertNotIn(call[:2], (["pr", "review"], ["pr", "merge"], ["pr", "ready"]))

    def pull(self, number=PR, branch="epic-3/k12", state="open", head=None, repo=APP):
        return {"number": number, "state": state,
                "html_url": "https://github.com/%s/pull/%d" % (APP, number),
                "head": {"ref": branch, "sha": head or self.head, "repo": {"full_name": repo}},
                "base": {"ref": "main", "sha": BASE}}

    def save_world(self):
        self.world_file.write_text(json.dumps(self.world))

    def load_world(self):
        return json.loads(self.world_file.read_text())

    def calls(self):
        return [json.loads(line) for line in self.calls_file.read_text().splitlines() if line]

    def writes(self):
        return [c for c in self.calls() if "-X" in c]

    def review(self, command, *args, stdin=""):
        return subprocess.run(
            [sys.executable, str(REVIEW), command, *args, "--data", str(self.data),
             "--session", SESSION],
            input=stdin, capture_output=True, encoding="utf-8", cwd=str(self.repo),
            env=self.env, timeout=TIMEOUT)

    def ok(self, result):
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return json.loads(result.stdout)

    def stops(self, result, words):
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn(words, result.stderr)

    def notion(self, rows=None, lines=BRIEF):
        rows = rows if rows is not None else [ticket(PR, status="In review",
                                                     Epic=json.dumps([EPIC]))]
        self.query("tickets", rows)
        self.query("epics", [epic_row([r["url"] for r in rows])])
        for row in rows:
            self.hook(FETCH, {"id": row["url"]},
                      page_reply(row["url"], CONFIG["notion"]["tickets"], row, lines))

    def gathered(self, *begin_args):
        self.ok(self.review("begin", *begin_args))
        self.notion()
        return self.ok(self.review("gather"))


class FindThePullRequest(ReviewHarness):
    def test_a_named_pr_maps_to_its_ticket_and_prints_the_brief(self):
        begun = self.ok(self.review("begin", str(PR)))
        self.assertEqual(begun["branch"], "epic-3/k12")
        self.assertEqual(len(begun["read"]), 2)
        self.assertEqual(len(json.loads(self.review("gather").stdout)["need"]), 2)
        self.notion()
        found = self.ok(self.review("gather"))
        self.assertEqual(found["ticket"], "TKT-12")
        self.assertIn("covers three retries", found["accepted_when"])
        self.assertNotIn("Inferred", found["accepted_when"])
        self.assertIn("## Goal", found["brief"])
        self.assertEqual((found["base"], found["head"]), (BASE, self.head))
        self.assertEqual(found["files"], ["fetch.py", "tests/test_retry.py"])
        self.assertEqual(Path(found["diff"]).read_text(), DIFF)

    def test_with_no_pr_it_takes_the_open_pr_at_the_checked_out_commit(self):
        self.assertEqual(self.ok(self.review("begin"))["pr"], "https://github.com/owner/app/pull/12")

    def test_with_no_pr_and_none_at_the_commit_it_stops(self):
        self.world["at"] = {}
        self.save_world()
        self.stops(self.review("begin"), "Name it")

    def test_a_pr_url_of_this_repo_works_and_of_another_stops(self):
        self.ok(self.review("begin", "https://github.com/owner/app/pull/12"))
        self.stops(self.review("begin", "https://github.com/owner/other/pull/12"), "owner/other")
        self.stops(self.review("begin", "twelve"), "number")

    def test_a_branch_that_is_not_an_epic_branch_has_no_ticket(self):
        self.world["pulls"][str(PR)] = self.pull(branch="claude/project-thread-x")
        self.save_world()
        self.stops(self.review("begin", str(PR)), "not epic-<n>/<key>")
        self.assertEqual(self.writes(), [])

    def test_a_closed_pr_or_a_fork_stops(self):
        self.world["pulls"][str(PR)] = self.pull(state="closed")
        self.save_world()
        self.stops(self.review("begin", str(PR)), "not open")
        self.world["pulls"][str(PR)] = self.pull(repo="someone/app")
        self.save_world()
        self.stops(self.review("begin", str(PR)), "another repository")

    def test_no_matching_ticket_or_two_stop(self):
        self.ok(self.review("begin", str(PR)))
        self.notion(rows=[ticket(13, Epic=json.dumps([EPIC]))])
        self.stops(self.review("gather"), "No tickets in EPIC-3 have the key k12")
        self.ok(self.review("begin", str(PR)))
        twins = [ticket(PR, Epic=json.dumps([EPIC])), ticket(14, Key="k12", Epic=json.dumps([EPIC]))]
        self.notion(rows=twins)
        self.stops(self.review("gather"), "2 tickets in EPIC-3")
        self.ok(self.review("begin", str(PR)))
        self.notion(rows=[ticket(PR, Epic=json.dumps([page(998)]))])
        self.stops(self.review("gather"), "No tickets")
        self.assertEqual(self.writes(), [])

    def test_a_ticket_without_accepted_when_stops(self):
        self.ok(self.review("begin", str(PR)))
        self.notion(lines=["## Goal", "Back off."])
        self.stops(self.review("gather"), "no Accepted when")


class PostOneComment(ReviewHarness):
    def test_the_first_post_makes_one_comment_with_ranked_findings(self):
        self.gathered(str(PR))
        stdin = "\n".join([finding("note", "fetch.py:2"), finding("must-fix", "fetch.py:1"),
                           finding("should-fix", "tests/test_retry.py:1-4")]) + "\n"
        posted = self.ok(self.review("post", stdin=stdin))
        self.assertFalse(posted["updated"])
        self.assertEqual(posted["counts"], {"must-fix": 1, "should-fix": 1, "note": 1})
        made = self.load_world()["comments"][str(PR)]
        self.assertEqual(len(made), 1)
        text = made[0]["body"]
        self.assertTrue(text.startswith("<!-- sdlc:review -->"))
        self.assertIn("TKT-12", text)
        self.assertIn("1 must-fix, 1 should-fix, 1 note", text)
        self.assertLess(text.index("[must-fix]"), text.index("[should-fix]"))
        self.assertLess(text.index("[should-fix]"), text.index("[note]"))
        self.assertIn("never approves", text)

    def test_a_second_post_edits_the_same_comment(self):
        self.gathered(str(PR))
        self.ok(self.review("post", stdin=finding("must-fix", "fetch.py:1") + "\n"))
        again = self.ok(self.review("post", stdin="No findings.\n"))
        self.assertTrue(again["updated"])
        made = self.load_world()["comments"][str(PR)]
        self.assertEqual(len(made), 1)
        self.assertIn("No findings.", made[0]["body"])
        self.assertEqual([c[c.index("-X") + 1] for c in self.writes()], ["POST", "PATCH"])

    def test_someone_elses_marked_comment_is_left_alone(self):
        self.world["comments"][str(PR)] = [{"id": 1, "body": "<!-- sdlc:review --> copied",
                                            "user": {"login": "someone"}, "html_url": "x"}]
        self.save_world()
        self.gathered(str(PR))
        self.assertFalse(self.ok(self.review("post", stdin="No findings.\n"))["updated"])
        self.assertEqual(len(self.load_world()["comments"][str(PR)]), 2)

    def test_findings_must_keep_the_form(self):
        self.gathered(str(PR))
        for stdin in ("", "Looks fine to me.\n", "- [blocker] fetch.py:1: x. Fix: y\n",
                      "- [note] fetch.py: no line. Fix: y\n", "- [note] fetch.py:1: no fix\n"):
            self.stops(self.review("post", stdin=stdin), "")
        self.assertEqual(self.writes(), [])

    def test_a_finding_that_looks_like_a_secret_is_not_posted(self):
        self.gathered(str(PR))
        leaked = finding("must-fix", "fetch.py:1", "Logs ghp_%s." % ("a" * 36))
        self.stops(self.review("post", stdin=leaked + "\n"), "secret")
        self.assertEqual(self.writes(), [])

    def test_new_commits_since_begin_stop_the_post(self):
        self.gathered(str(PR))
        self.world = self.load_world()
        self.world["pulls"][str(PR)] = self.pull(head="c" * 40)
        self.save_world()
        self.stops(self.review("post", stdin="No findings.\n"), "new commits")
        self.assertEqual(self.writes(), [])

    def test_post_needs_gather_first(self):
        self.ok(self.review("begin", str(PR)))
        self.stops(self.review("post", stdin="No findings.\n"), "gather")


class SkillFile(unittest.TestCase):
    def test_the_skill_is_user_started_and_uses_the_script(self):
        text = SKILL.read_text(encoding="utf-8")
        front = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL).group(1)
        self.assertIn("name: review", front)
        self.assertIn("disable-model-invocation: true", front)
        self.assertIn("scripts/review.py", text)
        for never in ("approve", "merge"):
            self.assertIn(never, text)

    def test_the_hook_saves_reads_for_a_review_run(self):
        sys.path.insert(0, str(PLUGIN / "scripts"))
        import replies
        self.assertEqual(replies.SCRIPTS["review"], "review.py")


if __name__ == "__main__":
    unittest.main()
