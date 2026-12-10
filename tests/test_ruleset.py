"""Tests for scripts/ruleset.sh, driven against a fake `gh` on PATH.

Run: python3 -m unittest discover -s tests
"""

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "ruleset.sh"
RULESET = ROOT / ".github" / "rulesets" / "main.json"
REPO = "octo/example"

# Answers `gh api` from a JSON state file, as the rulesets endpoints would,
# and logs every call so a test can see what the script asked for.
FAKE_GH = """\
import json, os, re, sys

args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")
with open(os.environ["FAKE_GH_STATE"]) as f:
    state = json.load(f)
if args[:1] != ["api"]:
    sys.exit("fake gh: only 'gh api' is faked")
method, path, i = "GET", None, 1
while i < len(args):
    if args[i] in ("-X", "--method"):
        method = args[i + 1]
        i += 2
    elif args[i] == "--input":
        i += 2
    else:
        path = args[i]
        i += 1
m = re.fullmatch(r"repos/[^/]+/[^/]+/rulesets(?:/(\\d+))?", path.split("?")[0])
if not m:
    sys.exit("fake gh: unknown path " + path)
rulesets = state["rulesets"]
if method == "GET" and state.get("fail") == ("get_one" if m.group(1) else "list"):
    # gh api prints the error body to stdout and exits 1, as on bad auth or a 5xx.
    print(json.dumps({"message": "Bad credentials", "status": "401"}))
    sys.exit(1)
if method == "GET" and m.group(1) is None:
    print(json.dumps([{"id": r["id"], "name": r["name"], "source_type": "Repository",
                       "enforcement": r.get("enforcement")} for r in rulesets]))
elif method == "GET":
    found = [r for r in rulesets if str(r["id"]) == m.group(1)]
    if not found:
        sys.exit("gh: Not Found (HTTP 404)")
    print(json.dumps(found[0]))
elif method in ("POST", "PUT"):
    print(json.dumps({"id": 99}))
else:
    sys.exit("fake gh: unexpected method " + method)
"""


def live_copy(**changes):
    """The ruleset as GitHub returns it when it matches the file: the file's
    content plus the fields and default parameters GitHub adds on its own."""
    live = json.loads(RULESET.read_text(encoding="utf-8"))
    live.update({"id": 42, "source_type": "Repository", "source": REPO,
                 "node_id": "RRS_x", "current_user_can_bypass": "never",
                 "created_at": "2026-12-10T00:00:00Z", "updated_at": "2026-12-10T00:00:00Z",
                 "_links": {"self": {"href": "https://api.github.com/..."}}})
    for rule in live["rules"]:
        if rule["type"] == "pull_request":
            rule["parameters"]["required_reviewers"] = []
    live.update(changes)
    return live


class RulesetScript(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        gh = self.tmp / "bin" / "gh"
        gh.parent.mkdir()
        gh.write_text(f"#!{sys.executable}\n" + FAKE_GH, encoding="utf-8")
        gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
        self.state = self.tmp / "state.json"
        self.log = self.tmp / "log.jsonl"
        self.log.touch()

    def run_script(self, *args, rulesets=(), fail=None):
        self.state.write_text(json.dumps({"rulesets": list(rulesets), "fail": fail}), encoding="utf-8")
        env = dict(os.environ, FAKE_GH_STATE=str(self.state), FAKE_GH_LOG=str(self.log),
                   PATH=f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}")
        return subprocess.run(["bash", str(SCRIPT), *args], env=env, cwd=self.tmp,
                              capture_output=True, text=True, timeout=30)

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def check(self, *rulesets):
        return self.run_script("check", REPO, rulesets=rulesets)

    # check: the four cases the ticket names

    def test_no_ruleset_fails(self):
        r = self.check()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no ruleset", r.stdout + r.stderr)

    def test_bypass_actor_fails(self):
        actor = {"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"}
        r = self.check(live_copy(bypass_actors=[actor], current_user_can_bypass="always"))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("bypass_actors", r.stdout + r.stderr)

    def test_missing_rule_fails(self):
        live = live_copy()
        live["rules"] = [x for x in live["rules"] if x["type"] != "non_fast_forward"]
        r = self.check(live)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("missing rule: non_fast_forward", r.stdout + r.stderr)

    def test_matching_ruleset_passes(self):
        r = self.check(live_copy())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    # check: other ways the live ruleset can stop protecting main

    def test_not_active_fails(self):
        r = self.check(live_copy(enforcement="evaluate"))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("enforcement", r.stdout + r.stderr)

    def test_bypass_list_not_returned_fails(self):
        live = live_copy()
        del live["bypass_actors"]
        self.assertNotEqual(self.check(live).returncode, 0)

    def test_current_user_can_bypass_fails(self):
        r = self.check(live_copy(current_user_can_bypass="always"))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("current_user_can_bypass", r.stdout + r.stderr)

    def test_extra_rule_fails(self):
        live = live_copy()
        live["rules"].append({"type": "update", "parameters": {"update_allows_fetch_and_merge": False}})
        r = self.check(live)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("extra rule: update", r.stdout + r.stderr)

    def test_changed_parameter_fails(self):
        live = live_copy()
        for rule in live["rules"]:
            if rule["type"] == "pull_request":
                rule["parameters"]["required_approving_review_count"] = 1
        r = self.check(live)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("required_approving_review_count", r.stdout + r.stderr)

    def test_other_branch_fails(self):
        r = self.check(live_copy(conditions={"ref_name": {"include": ["refs/heads/dev"], "exclude": []}}))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("conditions.ref_name.include", r.stdout + r.stderr)

    def test_two_rulesets_with_the_name_fail(self):
        r = self.check(live_copy(), live_copy(id=43))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("several", r.stdout + r.stderr)

    def test_other_ruleset_names_are_ignored(self):
        other = live_copy(id=7, name="something-else", enforcement="disabled")
        self.assertEqual(self.check(other, live_copy()).returncode, 0)

    # apply

    def test_apply_creates_when_missing(self):
        r = self.run_script("apply", REPO)
        writes = [c for c in self.calls() if "--input" in c]
        self.assertEqual(writes, [["api", "-X", "POST", f"repos/{REPO}/rulesets", "--input", str(RULESET)]],
                         r.stdout + r.stderr)

    def test_apply_updates_when_present(self):
        self.run_script("apply", REPO, rulesets=[live_copy(enforcement="disabled")])
        writes = [c for c in self.calls() if "--input" in c]
        self.assertEqual(writes, [["api", "-X", "PUT", f"repos/{REPO}/rulesets/42", "--input", str(RULESET)]])

    def test_apply_exit_status_is_the_check(self):
        self.assertEqual(self.run_script("apply", REPO, rulesets=[live_copy()]).returncode, 0)
        self.assertNotEqual(
            self.run_script("apply", REPO, rulesets=[live_copy(enforcement="disabled")]).returncode, 0)

    # gh failing must never read as "no ruleset": apply would create a duplicate

    def test_apply_writes_nothing_when_listing_fails(self):
        r = self.run_script("apply", REPO, rulesets=[live_copy()], fail="list")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual([c for c in self.calls() if "--input" in c], [])
        self.assertIn("cannot list rulesets", r.stdout + r.stderr)

    def test_check_reports_listing_failure(self):
        r = self.run_script("check", REPO, rulesets=[live_copy()], fail="list")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("cannot list rulesets", r.stdout + r.stderr)
        self.assertNotIn("no ruleset", r.stdout + r.stderr)

    def test_check_reports_read_failure(self):
        r = self.run_script("check", REPO, rulesets=[live_copy()], fail="get_one")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("cannot read ruleset", r.stdout + r.stderr)

    def test_usage_errors(self):
        self.assertNotEqual(self.run_script("check").returncode, 0)
        self.assertNotEqual(self.run_script("drop", REPO).returncode, 0)
        self.assertNotEqual(self.run_script("check", "no-slash").returncode, 0)


class RulesetFile(unittest.TestCase):
    def test_file_protects_default_branch_without_bypass(self):
        ruleset = json.loads(RULESET.read_text(encoding="utf-8"))
        self.assertEqual(ruleset["target"], "branch")
        self.assertEqual(ruleset["enforcement"], "active")
        self.assertEqual(ruleset["bypass_actors"], [])
        self.assertEqual(ruleset["conditions"]["ref_name"]["include"], ["~DEFAULT_BRANCH"])
        types = sorted(r["type"] for r in ruleset["rules"])
        # No `update` rule: with an empty bypass list it would block PR merges too.
        self.assertEqual(types, ["deletion", "non_fast_forward", "pull_request"])
        pr = next(r for r in ruleset["rules"] if r["type"] == "pull_request")
        self.assertEqual(pr["parameters"]["required_approving_review_count"], 0)


if __name__ == "__main__":
    unittest.main()
