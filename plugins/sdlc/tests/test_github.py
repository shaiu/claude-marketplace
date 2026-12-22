"""The scripts reach GitHub only through REST: Claude Code cloud sessions, where the factory's routines
run, refuse GraphQL and with it every `gh pr` command.

Run: python3 -m unittest discover -s plugins/sdlc/tests
"""

import ast
import sys
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN / "scripts"))

import sync_plan  # noqa: E402

REPO = "owner/app"


def raw(state="open", merged_at=None, draft=False, source=REPO, number=7):
    return {"number": number, "html_url": "https://github.com/%s/pull/%d" % (REPO, number),
            "state": state, "draft": draft, "merged_at": merged_at, "base": {"ref": "main"},
            "head": {"ref": "epic-3/k1", "repo": None if source is None else {"full_name": source}}}


class RestShape(unittest.TestCase):
    def test_an_open_pull_request(self):
        self.assertEqual(sync_plan.rest_pr(raw(), REPO), {
            "number": 7, "url": "https://github.com/owner/app/pull/7", "state": "OPEN",
            "isDraft": False, "baseRefName": "main", "headRefName": "epic-3/k1",
            "isCrossRepository": False, "mergedAt": None})

    def test_merged_and_closed(self):
        merged = sync_plan.rest_pr(raw("closed", "2026-12-22T15:19:36Z"), REPO)
        self.assertEqual((merged["state"], merged["mergedAt"]), ("MERGED", "2026-12-22T15:19:36Z"))
        self.assertEqual(sync_plan.rest_pr(raw("closed"), REPO)["state"], "CLOSED")

    def test_a_draft(self):
        self.assertTrue(sync_plan.rest_pr(raw(draft=True), REPO)["isDraft"])

    def test_a_fork_or_a_deleted_fork_is_cross_repository(self):
        self.assertTrue(sync_plan.rest_pr(raw(source="someone/app"), REPO)["isCrossRepository"])
        self.assertTrue(sync_plan.rest_pr(raw(source=None), REPO)["isCrossRepository"])
        self.assertFalse(sync_plan.rest_pr(raw(source="Owner/App"), REPO)["isCrossRepository"])


def gh_calls(tree):
    """(line, first argument) of each call that runs gh: gh(...), or a list that starts with "gh"."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = ast.unparse(node.func)
            if (name == "gh" or name.endswith(".gh")) and node.args:
                first = node.args[0]
                found.append((node.lineno, first.value if isinstance(first, ast.Constant) else None))
        if isinstance(node, ast.List) and len(node.elts) >= 2:
            head, after = node.elts[0], node.elts[1]
            if isinstance(head, ast.Constant) and head.value == "gh":
                found.append((node.lineno, after.value if isinstance(after, ast.Constant) else None))
    return found


class OnlyRest(unittest.TestCase):
    def test_no_script_calls_gh_pr_or_graphql(self):
        refused = []
        for path in sorted((PLUGIN / "scripts").glob("*.py")):
            text = path.read_text(encoding="utf-8")
            tree = ast.parse(text)
            for line, first in gh_calls(tree):
                if first == "pr":
                    refused.append("%s:%d gh pr" % (path.name, line))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                        and "graphql" in node.value.lower() and "graphql" not in path.name:
                    refused.append("%s:%d graphql" % (path.name, node.lineno))
        self.assertEqual(refused, [])

    def test_the_check_finds_a_gh_pr_call(self):
        tree = ast.parse('gh("pr", "list")\nrun(["gh", "pr", "view"])\ngh("api", "x")\n')
        self.assertEqual(sorted(first for _, first in gh_calls(tree)), ["api", "pr", "pr"])


if __name__ == "__main__":
    unittest.main()
