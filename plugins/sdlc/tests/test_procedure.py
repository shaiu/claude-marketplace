"""Tests that the implement procedure lives in one file, which the skill (and later the agents) point at.

Run: python3 -m unittest discover -s plugins/sdlc/tests
"""

import re
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
SKILL = PLUGIN / "skills" / "implement" / "SKILL.md"
PROCEDURE = PLUGIN / "references" / "implement-procedure.md"
RUN_SKILL = PLUGIN / "skills" / "run" / "SKILL.md"

HEADINGS = ["## 1. Start", "## 2. Read before coding", "## 3. Work", "## 4. Verify",
            "## 5. Finish", "## 6. Report", "## 7. When you run as a subagent"]
FACTORY = "## 8. Factory mode: no user, no ticket named"


class Procedure(unittest.TestCase):
    def test_skill_points_at_procedure(self):
        skill = SKILL.read_text(encoding="utf-8")
        self.assertIn("references/implement-procedure.md", skill)
        self.assertNotIn("## 4. Verify", skill)

    def test_procedure_has_every_section(self):
        text = PROCEDURE.read_text(encoding="utf-8")
        found = [line for line in text.splitlines() if re.match(r"## \d\. ", line)]
        self.assertEqual(found, HEADINGS + [FACTORY])

    def test_the_subagent_section_covers_every_path(self):
        text = PROCEDURE.read_text(encoding="utf-8").split(HEADINGS[-1])[1].split(FACTORY)[0]
        for word in ("start", "review-fix", "amend-approved", "resume", "RESULT: STOP", "STOP:",
                     "TO FILE:", "REVIEW", "RESUME", "implement.py report", "TKT-n.review.md",
                     "must-fix", "ceiling", "dispatch prompt"):
            self.assertIn(word, text)
        # both the message to a running agent and the prompt of a fresh one carry the content
        self.assertEqual(text.count("dispatch prompt"), 2)

    def test_the_procedure_has_a_factory_section_built_on_section_7(self):
        text = PROCEDURE.read_text(encoding="utf-8").split(FACTORY)[1]
        for word in ("implement.py begin --phase pick", "implement.py pick", "implement.py claim",
                     "--phase claim", "backed_off", "implement.py abandon", "--phase abandon",
                     "Refined", "Run", "never Ready", "section 7", "never ask"):
            self.assertIn(word, text)

    def test_the_skill_documents_factory(self):
        skill = SKILL.read_text(encoding="utf-8")
        self.assertIn("--factory", skill)
        self.assertIn("## 8.", skill)

    def test_run_skill_is_user_only(self):
        text = RUN_SKILL.read_text(encoding="utf-8")
        frontmatter = text.split("---")[1]
        self.assertIn("disable-model-invocation: true", frontmatter)
        for word in ("run_in_background", "SendMessage", "run.py dispatched", "send-failed",
                     "sdlc:sdlc-reviewer", "TO FILE", "/sdlc:ticket"):
            self.assertIn(word, text)
        self.assertNotIn("effort:", text)


if __name__ == "__main__":
    unittest.main()
