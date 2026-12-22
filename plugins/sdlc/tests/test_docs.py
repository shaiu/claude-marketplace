"""The routines doc stays true to the plugin: every prompt it gives is one sdlc command for a skill
that exists, review is kept to ticket branches, and the README points to it.

Run: python3 -m unittest discover -s plugins/sdlc/tests
"""

import re
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
ROUTINES = PLUGIN / "docs" / "routines.md"
README = PLUGIN / "README.md"


def prompts(text):
    """The value of every table row whose setting is Prompt, without its backticks."""
    return [found.group(1).strip() for found in
            re.finditer(r"^\|\s*Prompt\s*\|\s*`([^`]*)`\s*\|\s*$", text, re.MULTILINE)]


class RoutinesDoc(unittest.TestCase):
    def setUp(self):
        self.assertTrue(ROUTINES.is_file(), "plugins/sdlc/docs/routines.md is missing")
        self.text = ROUTINES.read_text(encoding="utf-8")

    def test_one_prompt_for_each_routine_kind(self):
        found = prompts(self.text)
        self.assertEqual(sorted(found), ["/sdlc:implement --factory", "/sdlc:review", "/sdlc:sync"])

    def test_every_prompt_is_one_sdlc_command_for_a_skill_that_exists(self):
        skills = {path.parent.name for path in (PLUGIN / "skills").glob("*/SKILL.md")}
        for prompt in prompts(self.text):
            self.assertNotIn("\n", prompt)
            found = re.fullmatch(r"/sdlc:([a-z-]+)(?: .*)?", prompt)
            self.assertIsNotNone(found, prompt)
            self.assertIn(found.group(1), skills, prompt)

    def test_review_is_kept_to_ticket_branches(self):
        self.assertIn("pull_request.opened", self.text)
        self.assertRegex(self.text, r"head branch starts with `epic-`")

    def test_it_has_the_sections_the_factory_needs(self):
        for heading in ("## Implement", "## Review", "## Sync", "## Before the first run",
                        "## Limits", "## VPS fallback"):
            self.assertIn(heading + "\n", self.text)

    def test_the_readme_links_to_it(self):
        self.assertIn("(docs/routines.md)", README.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
