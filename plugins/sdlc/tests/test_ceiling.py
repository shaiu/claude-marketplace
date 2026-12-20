"""Tests for the context ceiling hook: ceiling.py tells an implementer subagent to wrap up once its
context reaches the ceiling, and sync_plan.config_problems checks the new config keys.

Run: python3 -m unittest discover -s plugins/sdlc/tests
"""

import json
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # also when run by file path
from test_sync_plan import TIMEOUT, CONFIG, PLUGIN, SESSION, Harness  # noqa: E402

sys.path.insert(0, str(PLUGIN / "scripts"))
import ceiling  # noqa: E402
import replies  # noqa: E402
import sync_plan  # noqa: E402

CEILING = PLUGIN / "scripts" / "ceiling.py"
AGENT = "a1"
FOLDER = SESSION + "--TKT-12"


def line(input_tokens=0, cache_read=0, cache_creation=0, kind="assistant"):
    usage = {"input_tokens": input_tokens, "cache_read_input_tokens": cache_read,
             "cache_creation_input_tokens": cache_creation, "output_tokens": 5}
    return json.dumps({"type": kind, "message": {"usage": usage}}) + "\n"


class CeilingTest(Harness):
    def transcript(self, *lines, tail=""):
        """Write the subagent's transcript where Claude Code keeps it; return the parent's path."""
        parent = self.root / "project" / (SESSION + ".jsonl")
        path = parent.parent / SESSION / "subagents" / ("agent-%s.jsonl" % AGENT)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(lines) + tail, encoding="utf-8")
        return parent

    def claim(self, config):
        replies.begin(str(self.data), FOLDER, config, "implement")
        replies.save_claim(str(self.data), SESSION, AGENT, FOLDER, config.get("contextCeiling"))

    def payload(self, parent, **changes):
        payload = {"session_id": SESSION, "transcript_path": str(parent), "tool_name": "Bash",
                   "agent_id": AGENT, "agent_type": "sdlc:sdlc-implementer"}
        payload.update(changes)
        return {key: value for key, value in payload.items() if value is not None}

    def check(self, parent, config=CONFIG, **changes):
        self.claim(config)
        return ceiling.check(self.payload(parent, **changes), str(self.data))

    def test_silent_below_ceiling(self):
        parent = self.transcript(line(10, 149000, 989))  # 149999
        self.assertIsNone(self.check(parent))

    def test_fires_at_ceiling(self):
        parent = self.transcript(line(10, 149000, 990))
        result = self.check(parent)
        self.assertEqual(result["hookSpecificOutput"]["hookEventName"], "PostToolUse")
        self.assertEqual(
            result["hookSpecificOutput"]["additionalContext"],
            "sdlc: context ceiling reached (150000 tokens). Commit your work, run implement.py end, "
            "write your report with RESULT: RESUME, and stop.")

    def test_uses_last_assistant_line(self):
        parent = self.transcript(line(0, 200000), line(1, kind="user"), line(5, 1000))
        self.assertIsNone(self.check(parent))

    def test_uses_config_ceiling(self):
        parent = self.transcript(line(1000, 60000))
        result = self.check(parent, dict(CONFIG, contextCeiling=60000))
        self.assertIn("61000 tokens", result["hookSpecificOutput"]["additionalContext"])

    def test_uses_config_ceiling_after_the_run_folder_is_gone(self):
        # `implement.py end` deletes runs/<session>--TKT-n before any coding; the claim stays
        parent = self.transcript(line(1000, 60000))
        self.claim(dict(CONFIG, contextCeiling=60000))
        replies.end(str(self.data), FOLDER)
        self.assertFalse((self.data / "runs" / FOLDER).exists())
        result = ceiling.check(self.payload(parent), str(self.data))
        self.assertIn("61000 tokens", result["hookSpecificOutput"]["additionalContext"])
        self.assertIsNone(ceiling.check(self.payload(self.transcript(line(1000, 58999))), str(self.data)))

    def test_ceiling_comes_from_the_claim_alone(self):
        parent = self.transcript(line(1000, 60000))
        replies.save_claim(str(self.data), SESSION, AGENT, FOLDER, 60000)  # no run folder at all
        self.assertIsNotNone(ceiling.check(self.payload(parent), str(self.data)))

    def test_an_older_claim_without_a_ceiling_uses_the_run_config_or_the_default(self):
        parent = self.transcript(line(1000, 60000))
        replies.begin(str(self.data), FOLDER, dict(CONFIG, contextCeiling=60000), "implement")
        path = self.data / "claims" / (SESSION + ".json")
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({AGENT: FOLDER}))  # the old shape: the folder name alone
        self.assertIsNotNone(ceiling.check(self.payload(parent), str(self.data)))
        replies.end(str(self.data), FOLDER)
        self.assertIsNone(ceiling.check(self.payload(parent), str(self.data)))  # default 150000

    def test_ignores_other_agents(self):
        parent = self.transcript(line(0, 900000))
        self.claim(CONFIG)
        self.assertIsNone(ceiling.check(self.payload(parent, agent_type="probe:x"), str(self.data)))
        self.assertIsNone(ceiling.check(self.payload(parent, agent_id=None), str(self.data)))
        self.assertIsNone(ceiling.check(self.payload(parent, agent_type=None), str(self.data)))

    def test_silent_without_a_claim(self):
        parent = self.transcript(line(0, 900000))
        self.assertIsNone(ceiling.check(self.payload(parent), str(self.data)))

    def test_high_variant_is_checked_too(self):
        parent = self.transcript(line(0, 900000))
        result = self.check(parent, agent_type="sdlc:sdlc-implementer-high")
        self.assertIsNotNone(result)

    def test_ceiling_tolerates_bad_transcript(self):
        path = self.root / "t.jsonl"
        self.assertIsNone(ceiling.context_size(path))  # missing
        path.write_text("", encoding="utf-8")
        self.assertIsNone(ceiling.context_size(path))  # empty
        path.write_text(line(10, 1000) + line(10, 2000)[:30], encoding="utf-8")  # last line cut in half
        self.assertEqual(ceiling.context_size(path), 1010)
        path.write_text("not json\n" + line(kind="user"), encoding="utf-8")
        self.assertIsNone(ceiling.context_size(path))

    def test_only_the_tail_is_read(self):
        path = self.root / "big.jsonl"
        path.write_text(line(10, 1000) + "x" * (300 * 1024) + "\n" + line(3, 4), encoding="utf-8")
        self.assertEqual(ceiling.context_size(path), 7)
        path.write_text(line(10, 1000) + "x" * (300 * 1024) + "\n", encoding="utf-8")
        self.assertIsNone(ceiling.context_size(path))  # the only assistant line is out of reach

    def test_hook_script_prints_json_and_never_fails(self):
        parent = self.transcript(line(0, 150000))
        self.claim(CONFIG)
        env = dict(self.env, CLAUDE_PLUGIN_DATA=str(self.data))
        done = subprocess.run([sys.executable, str(CEILING)], input=json.dumps(self.payload(parent)).encode(),
                              capture_output=True, env=env, timeout=TIMEOUT)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("150000 tokens", json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"])
        done = subprocess.run([sys.executable, str(CEILING)], input=b"not json", capture_output=True, env=env, timeout=TIMEOUT)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(done.stdout, b"")


class ConfigTest(unittest.TestCase):
    def problems(self, **extra):
        return sync_plan.config_problems(dict(CONFIG, **extra))

    def test_good_values_pass(self):
        self.assertEqual(self.problems(risk=True, maxParallel=10, contextCeiling=50000), [])
        self.assertEqual(self.problems(maxParallel=1), [])
        self.assertEqual(self.problems(), [])
        self.assertEqual(self.problems(explainer=True), [])
        self.assertEqual(self.problems(explainer=False), [])
        self.assertEqual(self.problems(dailyRunCap=1), [])
        self.assertEqual(self.problems(dailyRunCap=24), [])

    def test_config_rejects_bad_values(self):
        for key, value in (("maxParallel", 0), ("maxParallel", 11), ("maxParallel", True),
                           ("contextCeiling", 1000), ("contextCeiling", True), ("contextCeiling", "150000"),
                           ("risk", "yes"), ("risk", 1), ("explainer", "yes"), ("explainer", 1),
                           ("dailyRunCap", 0), ("dailyRunCap", "3"), ("dailyRunCap", True)):
            problems = self.problems(**{key: value})
            self.assertEqual(len([p for p in problems if '"%s"' % key in p]), 1, (key, value, problems))


if __name__ == "__main__":
    unittest.main()
