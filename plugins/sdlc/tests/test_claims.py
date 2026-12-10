"""Tests for routing a subagent's Notion replies: claim.py records which ticket run an agent works
on, and replies.py saves that agent's replies into the ticket run's folder.

Run: python3 -m unittest discover -s plugins/sdlc/tests
"""

import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # also when run by file path
from test_sync_plan import TIMEOUT, CONFIG, PLUGIN, QUERY, SESSION, Harness  # noqa: E402

sys.path.insert(0, str(PLUGIN / "scripts"))
import replies  # noqa: E402

CLAIM = PLUGIN / "scripts" / "claim.py"
DAY = 24 * 3600


class ClaimTest(Harness):
    def claim(self, agent_id, run_session, session=SESSION, command=None, cwd=None):
        payload = {
            "session_id": session,
            "transcript_path": str(self.root / "project" / (session + ".jsonl")),
            "tool_name": "Bash",
            "tool_input": {"command": command or "python3 /x/implement.py begin TKT-12 --phase start "
                                                 "--data %s --session %s" % (self.data, run_session)},
        }
        if agent_id:
            payload.update(agent_id=agent_id, agent_type="sdlc:sdlc-implementer")
        if cwd:
            payload["cwd"] = str(cwd)
        done = subprocess.run([sys.executable, str(CLAIM)], input=json.dumps(payload).encode("utf-8"),
                              capture_output=True, env=dict(self.env, CLAUDE_PLUGIN_DATA=str(self.data)), timeout=TIMEOUT)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stderr, b"")

    def raw_claims(self):
        path = self.data / "claims" / (SESSION + ".json")
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None

    def claims(self):
        """{agent: run folder name}, whatever shape the claims file keeps its values in."""
        raw = self.raw_claims()
        return None if raw is None else {a: replies.claim_folder_name(v) for a, v in raw.items()}

    def begin_ticket(self, number):
        replies.begin(str(self.data), "%s--TKT-%d" % (SESSION, number), CONFIG, "implement")

    def view_reply(self, agent_id, title):
        data = {"mode": "view", "view_url": CONFIG["notion"]["ticketsView"], "page_size": 100}
        self.hook(QUERY, {"data": data}, {"results": [{"url": "u", "Ticket": title}], "has_more": False},
                  agent_id=agent_id)

    def saved(self, folder):
        return [json.loads(p.read_text(encoding="utf-8"))
                for p in sorted((self.data / "runs" / folder).glob("[0-9]*.json"))]

    def test_claim_records_agent_for_ticket_session(self):
        self.claim("a1", SESSION + "--TKT-12")
        self.assertEqual(self.claims(), {"a1": SESSION + "--TKT-12"})
        path = self.data / "claims" / (SESSION + ".json")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual([p.name for p in path.parent.iterdir()], [path.name])

    def test_claim_keeps_the_ceiling_of_the_repos_config(self):
        # the run folder is deleted by `implement.py end`, long before the work is done: the
        # ceiling is recorded with the claim, from the config of the repository the agent is in
        self.write_config(dict(CONFIG, contextCeiling=60000))
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True, timeout=TIMEOUT)
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t",
                        "commit", "-q", "--allow-empty", "-m", "x"], check=True, timeout=TIMEOUT)
        self.claim("a1", SESSION + "--TKT-12", cwd=self.repo)
        self.assertEqual(self.raw_claims(), {"a1": {"folder": SESSION + "--TKT-12", "ceiling": 60000}})
        # from a worktree the main checkout's config is the one that counts
        worktree = self.root / "wt"
        subprocess.run(["git", "-C", str(self.repo), "worktree", "add", "-q", "-b", "b", str(worktree)],
                       check=True, timeout=TIMEOUT)
        self.write_config(dict(CONFIG, contextCeiling=70000))
        self.claim("a2", SESSION + "--TKT-13", cwd=worktree)
        self.assertEqual(self.raw_claims()["a2"], {"folder": SESSION + "--TKT-13", "ceiling": 70000})

    def test_claim_ceiling_defaults_and_is_kept_when_the_config_is_unreadable(self):
        self.claim("a1", SESSION + "--TKT-12")  # no cwd in the payload
        self.assertEqual(self.raw_claims()["a1"], {"folder": SESSION + "--TKT-12", "ceiling": 150000})
        replies.save_claim(str(self.data), SESSION, "a1", SESSION + "--TKT-12", 80000)
        self.claim("a1", SESSION + "--TKT-12", cwd=self.root / "not-a-repo")  # claimed again
        self.assertEqual(self.raw_claims()["a1"], {"folder": SESSION + "--TKT-12", "ceiling": 80000})

    def test_old_string_claims_are_still_read(self):
        path = self.data / "claims" / (SESSION + ".json")
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"a1": SESSION + "--TKT-12"}))
        self.assertEqual(replies.claimed_folder(str(self.data), SESSION, "a1"),
                         self.data / "runs" / (SESSION + "--TKT-12"))
        self.assertIsNone(replies.claimed_ceiling(str(self.data), SESSION, "a1"))
        self.claim("a2", SESSION + "--TKT-13")  # a new claim keeps the old entry as it was
        self.assertEqual(self.claims(), {"a1": SESSION + "--TKT-12", "a2": SESSION + "--TKT-13"})

    def test_parallel_claims_are_all_kept(self):
        env = dict(self.env, CLAUDE_PLUGIN_DATA=str(self.data))
        running = []
        for n in range(16):
            payload = {"session_id": SESSION, "agent_id": "a%d" % n,
                       "tool_input": {"command": "python3 /x/implement.py begin TKT-%d --session %s--TKT-%d"
                                                 % (n, SESSION, n)}}
            process = subprocess.Popen([sys.executable, str(CLAIM)], stdin=subprocess.PIPE,
                                       stderr=subprocess.PIPE, env=env)
            running.append((process, json.dumps(payload).encode("utf-8")))
        for process, payload in running:
            process.stdin.write(payload)
            process.stdin.close()
        for process, _ in running:
            self.assertEqual(process.wait(timeout=TIMEOUT), 0)
            self.assertEqual(process.stderr.read(), b"")
            process.stderr.close()
        self.assertEqual(self.claims(), {"a%d" % n: "%s--TKT-%d" % (SESSION, n) for n in range(16)})

    def test_claim_across_continued_lines(self):
        self.claim("a1", None, command="python3 /x/implement.py begin TKT-12 \\\n  --phase start \\\n"
                                       "  --session %s--TKT-12" % SESSION)
        self.assertEqual(self.claims(), {"a1": SESSION + "--TKT-12"})

    def test_claim_with_session_equals(self):
        self.claim("a1", None, command="python3 /x/implement.py begin TKT-12 --session=%s--TKT-12"
                                       % SESSION)
        self.assertEqual(self.claims(), {"a1": SESSION + "--TKT-12"})

    def test_claim_ignores_foreign_session_on_continued_lines(self):
        self.claim("a1", None, command="python3 /x/implement.py begin TKT-12 \\\n"
                                       "  --session=OTHER--TKT-12")
        self.assertIsNone(self.claims())

    def test_claim_ignores_foreign_session(self):
        self.claim("a1", "OTHER--TKT-12")
        self.assertIsNone(self.claims())

    def test_claim_ignores_main_session(self):
        self.claim(None, SESSION + "--TKT-12")
        self.assertIsNone(self.claims())

    def test_two_agents_replies_do_not_mix(self):
        self.begin_ticket(12)
        self.begin_ticket(13)
        self.claim("a1", SESSION + "--TKT-12")
        self.claim("a2", SESSION + "--TKT-13")
        self.assertEqual(self.claims(), {"a1": SESSION + "--TKT-12", "a2": SESSION + "--TKT-13"})
        self.view_reply("a1", "twelve")
        self.view_reply("a2", "thirteen")
        twelve, thirteen = self.saved(SESSION + "--TKT-12"), self.saved(SESSION + "--TKT-13")
        self.assertEqual([r["reply"]["results"][0]["Ticket"] for r in twelve], ["twelve"])
        self.assertEqual([r["reply"]["results"][0]["Ticket"] for r in thirteen], ["thirteen"])
        self.assertFalse((self.data / "runs" / SESSION).exists())

    def test_unclaimed_agent_saves_nothing(self):
        self.begin()
        self.begin_ticket(12)
        self.claim("a1", SESSION + "--TKT-12")
        self.view_reply("zz", "stray")
        self.assertEqual(self.saved(SESSION), [])
        self.assertEqual(self.saved(SESSION + "--TKT-12"), [])

    def test_session_begin_keeps_ticket_folders(self):
        self.begin_ticket(12)
        self.claim("a1", SESSION + "--TKT-12")
        self.begin()
        (self.data / "runs" / SESSION / "stale.json").write_text("{}")
        self.begin()
        runs = self.data / "runs"
        self.assertTrue((runs / (SESSION + "--TKT-12") / "run.json").is_file())
        self.assertEqual(self.claims(), {"a1": SESSION + "--TKT-12"})
        self.assertEqual(sorted(p.name for p in (runs / SESSION).iterdir()), ["run.json"])

    def test_session_begin_removes_day_old_claims(self):
        self.claim("a1", SESSION + "--TKT-12")
        old = self.data / "claims" / "old-session.json"
        old.write_text("{}")
        long_ago = time.time() - DAY - 60
        os.utime(str(old), (long_ago, long_ago))
        self.begin()
        self.assertFalse(old.exists())
        self.assertEqual(self.claims(), {"a1": SESSION + "--TKT-12"})

    def test_main_session_capture_unchanged(self):
        self.begin()
        self.begin_ticket(12)
        self.claim("a1", SESSION + "--TKT-12")
        self.view_reply(None, "main")
        self.assertEqual([r["reply"]["results"][0]["Ticket"] for r in self.saved(SESSION)], ["main"])
        self.assertEqual(self.saved(SESSION + "--TKT-12"), [])


if __name__ == "__main__":
    unittest.main()
