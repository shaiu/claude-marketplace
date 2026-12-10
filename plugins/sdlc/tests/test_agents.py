"""Tests for the agent files: bodies, models, tool limits.

Run: python3 -m unittest discover -s plugins/sdlc/tests
"""

import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
AGENTS = PLUGIN / "agents"


def parse(name):
    """Split an agent file into (frontmatter dict, body)."""
    text = (AGENTS / f"{name}.md").read_text(encoding="utf-8")
    parts = text.split("---\n", 2)
    assert parts[0] == "" and len(parts) == 3, f"{name}: no frontmatter"
    meta = {}
    for line in parts[1].splitlines():
        key, _, value = line.partition(":")
        meta[key.strip()] = value.strip()
    return meta, parts[2]


class Agents(unittest.TestCase):
    def test_implementer_bodies_identical(self):
        self.assertEqual(parse("sdlc-implementer")[1], parse("sdlc-implementer-high")[1])

    def test_models_and_efforts(self):
        for name, model, effort in (("sdlc-implementer", "sonnet", "medium"),
                                    ("sdlc-implementer-high", "opus", "high"),
                                    ("sdlc-reviewer", "opus", "medium")):
            meta, _ = parse(name)
            self.assertEqual(meta["name"], name)
            self.assertEqual((meta["model"], meta["effort"]), (model, effort), name)

    def test_agents_reference_procedure(self):
        for name in ("sdlc-implementer", "sdlc-implementer-high"):
            self.assertIn("references/implement-procedure.md", parse(name)[1])

    def test_no_session_variable_in_agents(self):
        for path in AGENTS.glob("*.md"):
            self.assertNotIn("CLAUDE_SESSION_ID", path.read_text(encoding="utf-8"), path.name)

    def test_agents_cannot_spawn_or_browse(self):
        for name in ("sdlc-implementer", "sdlc-implementer-high", "sdlc-reviewer"):
            denied = [t.strip() for t in parse(name)[0]["disallowedTools"].split(",")]
            for tool in ("Agent", "WebSearch", "WebFetch", "Skill"):
                self.assertIn(tool, denied, name)

    def test_reviewer_cannot_edit(self):
        denied = [t.strip() for t in parse("sdlc-reviewer")[0]["disallowedTools"].split(",")]
        self.assertIn("Edit", denied)

    def test_only_run_dispatches_the_agents(self):
        for name in ("sdlc-implementer", "sdlc-implementer-high", "sdlc-reviewer"):
            self.assertIn("/sdlc:run", parse(name)[0]["description"])


if __name__ == "__main__":
    unittest.main()
