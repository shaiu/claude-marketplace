"""Tests for /sdlc:run's script. Notion's replies go through the real hook; the reports, review files
and claims that subagents leave behind are written straight into the plugin data folder.

Run: python3 -m unittest discover -s plugins/sdlc/tests
"""

import json
import subprocess
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_implement import ImplementHarness  # noqa: E402
from test_sync_plan import TIMEOUT, APP, CONFIG, EPIC, SESSION, TOOLS, epic_row, page, ticket  # noqa: E402

PLUGIN = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN / "scripts"))
import run  # noqa: E402

RUN = PLUGIN / "scripts" / "run.py"
IMPLEMENTER, HIGH = "sdlc-implementer", "sdlc-implementer-high"
OTHER_EPIC = page(998)


def row(n, status="Ready", **extra):
    fields = {"Owner": "Agent", "Epic": json.dumps([EPIC])}
    fields.update(extra)
    return ticket(n, status, **fields)


class RunHarness(ImplementHarness):
    def setUp(self):
        super().setUp()
        self.clock = time.time_ns()

    def run_py(self, command, *args, session=True):
        extra = ["--session", SESSION] if session else []
        return subprocess.run(
            [sys.executable, str(RUN), command, *args, "--data", str(self.data), *extra],
            capture_output=True, encoding="utf-8", cwd=str(self.repo), env=self.env, timeout=TIMEOUT)

    def planned(self, rows, risk=None, max_parallel=None, in_epic=None):
        """begin, the reads a run makes, then plan; returns plan's output."""
        config = json.loads((self.repo / ".claude" / "sdlc.json").read_text())
        for key, value in (("risk", risk), ("maxParallel", max_parallel)):
            if value is not None:
                config[key] = value
        self.write_config(config)
        begun = self.ok(self.run_py("begin", "EPIC-3"))
        self.assertEqual(len(begun["read"]), 3)
        self.query("tickets", rows)
        self.query("epics", [epic_row(in_epic if in_epic is not None else [r["url"] for r in rows])])
        self.fetch_epic(in_epic if in_epic is not None else [r["url"] for r in rows])
        return self.ok(self.run_py("plan", "EPIC-3"))

    def tick(self):
        self.clock += 1000
        return self.clock

    def report(self, n, result, **extra):
        record = {"ticket": "TKT-%d" % n, "result": result, "status": None, "pr": None,
                  "checks": [], "notes": [], "stop": None, "to_file": [], "at": self.tick()}
        record.update(extra)
        folder = self.data / "implement"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / ("TKT-%d.report.json" % n)).write_text(json.dumps(record))

    def local_state(self, n):
        folder = self.data / "implement"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / ("TKT-%d.json" % n)).write_text(json.dumps(
            {"number": n, "worktree": "/w/epic-3-k%d" % n, "base": "abc%d" % n, "brief": "b"}))

    def review_file(self, n):
        path = self.data / "implement" / ("TKT-%d.review.md" % n)
        path.parent.mkdir(parents=True, exist_ok=True)
        time.sleep(0.02)  # file times can lag the clock a little
        path.write_text("- [must-fix] x.py:1: bad. Fix: good\n")
        return path

    def claim(self, agent_id, n):
        path = self.data / "claims" / (SESSION + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        claims = json.loads(path.read_text()) if path.is_file() else {}
        claims[agent_id] = {"folder": "%s--TKT-%d" % (SESSION, n), "ceiling": 150000}
        path.write_text(json.dumps(claims))

    def next(self):
        return self.ok(self.run_py("next", "EPIC-3", session=False))["actions"]

    def dispatched(self, n):
        return self.ok(self.run_py("dispatched", "EPIC-3", "TKT-%d" % n, session=False))

    def answer(self, n, choice):
        return self.ok(self.run_py("answer", "EPIC-3", "TKT-%d" % n, choice, session=False))

    def summary(self):
        return self.ok(self.run_py("summary", "EPIC-3", session=False))

    def waiting(self, running, asked=()):
        return [{"do": "wait", "running": list(running), "asked": list(asked)}]

    def kinds(self, actions):
        return [(a["do"], a.get("ticket")) for a in actions]


class Plan(RunHarness):
    def test_begin_lists_both_views_with_all_properties_then_the_epic_page(self):
        begun = self.ok(self.run_py("begin", "EPIC-3"))
        self.assertEqual(begun["epic"], "EPIC-3")
        views = begun["read"][:2]
        self.assertTrue(all("filter_properties" not in text for text in views), views)
        self.assertIn(CONFIG["notion"]["ticketsView"], views[0])
        self.assertIn(CONFIG["notion"]["epicsView"], views[1])
        self.assertIn("EPIC-3", begun["read"][2])
        need = self.needs(self.run_py("plan", "EPIC-3"))
        self.assertEqual(len(need), 2)

    def test_plan_selects_ready_agent_tasks_of_epic(self):
        rows = [
            row(1),
            row(2, Owner="Shai"),
            row(3, Type="Runbook step"),
            row(4, Repo=TOOLS),
            row(5, Epic=json.dumps([OTHER_EPIC])),
            row(6, "Backlog"),
            row(7, "Done"),
            row(8, Owner=json.dumps(["Agent"])),
        ]
        planned = self.planned(rows, in_epic=[r["url"] for r in rows if r["Ticket ID"] != "5"])
        self.assertEqual([t["ticket"] for t in planned["tickets"]], ["TKT-1", "TKT-8"])
        self.assertEqual(planned["epic"], "EPIC-3")
        self.assertEqual(planned["max_parallel"], 3)
        self.assertTrue(planned["risk_off"])
        self.assertEqual(planned["tickets"][0], {"ticket": "TKT-1", "risk": "Normal",
                                                 "agent": IMPLEMENTER, "model": "sonnet",
                                                 "resume": False})
        # the plan ended the Notion run, so no run is open and the state is private
        self.assertFalse((self.data / "runs" / SESSION).exists())
        path = self.data / "run" / "EPIC-3.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)

    def test_plan_resumes_in_progress_with_state(self):
        self.local_state(2)
        planned = self.planned([row(1, "In progress"), row(2, "In progress"), row(3)])
        self.assertEqual([(t["ticket"], t["resume"]) for t in planned["tickets"]],
                         [("TKT-2", True), ("TKT-3", False)])

    def test_plan_ignores_a_report_from_before_the_run(self):
        self.report(1, "DONE", pr="https://github.com/owner/app/pull/1")
        self.planned([row(1)])
        self.assertEqual(self.next()[0]["do"], "dispatch")

    def test_risk_maps_to_agent_and_model(self):
        rows = [row(1, Risk="High", Risk_reason="touches money"), row(2, Risk="Normal"), row(3)]
        planned = self.planned(rows, risk=True)
        self.assertFalse(planned["risk_off"])
        self.assertEqual([(t["risk"], t["agent"], t["model"]) for t in planned["tickets"]],
                         [("High", HIGH, "opus"), ("Normal", IMPLEMENTER, "sonnet"),
                          ("Normal", IMPLEMENTER, "sonnet")])
        self.assertEqual(planned["risk_missing"], ["TKT-3"])

    def test_risk_off_runs_everything_as_normal(self):
        planned = self.planned([row(1, Risk="High", Risk_reason="x"), row(2)])
        self.assertTrue(planned["risk_off"])
        self.assertEqual({(t["risk"], t["agent"], t["model"]) for t in planned["tickets"]},
                         {("Normal", IMPLEMENTER, "sonnet")})
        self.assertEqual(planned["risk_missing"], [])
        self.assertIn("risk", planned["risk_note"])

    def test_max_parallel_comes_from_the_config(self):
        self.assertEqual(self.planned([row(1)], max_parallel=2)["max_parallel"], 2)

    def test_a_done_epic_is_refused(self):
        self.ok(self.run_py("begin", "EPIC-3"))
        self.query("tickets", [row(1)])
        self.query("epics", [epic_row([page(1)], status="Done")])
        self.fetch_epic([page(1)])
        self.stops(self.run_py("plan", "EPIC-3"), "Done")


class Next(RunHarness):
    def test_dispatch_prompt_and_state(self):
        self.planned([row(1)])
        actions = self.next()
        self.assertEqual(actions, [{
            "do": "dispatch", "ticket": "TKT-1", "agent": IMPLEMENTER, "model": "sonnet",
            "prompt": "Work ticket TKT-1. Use --session %s--TKT-1. Phase: start. Follow your "
                      "instructions; end with implement.py report." % SESSION}])
        self.dispatched(1)
        self.assertEqual(self.next(), self.waiting(["TKT-1"], []))  # nothing repeats, the agent still runs

    def test_resume_phase_for_an_interrupted_ticket(self):
        self.local_state(1)
        self.planned([row(1, "In progress")])
        self.assertIn("Phase: resume.", self.next()[0]["prompt"])

    def test_next_respects_max_parallel(self):
        self.planned([row(n) for n in range(1, 6)])
        actions = self.next()
        self.assertEqual(self.kinds(actions), [("dispatch", "TKT-1"), ("dispatch", "TKT-2"),
                                               ("dispatch", "TKT-3")])
        for n in (1, 2, 3):
            self.dispatched(n)
        self.assertEqual(self.next(), self.waiting(["TKT-1","TKT-2","TKT-3"], []))
        self.report(2, "DONE", pr="https://github.com/owner/app/pull/2")
        self.assertEqual(self.kinds(self.next()), [("dispatch", "TKT-4")])

    def test_next_acts_on_each_report_once(self):
        self.planned([row(1)])
        self.next()
        self.dispatched(1)
        self.report(1, "RESUME")
        actions = self.next()
        self.assertEqual(self.kinds(actions), [("dispatch", "TKT-1")])
        self.assertIn("Phase: resume.", actions[0]["prompt"])
        self.dispatched(1)
        self.assertEqual(self.next(), self.waiting(["TKT-1"], []))  # the RESUME report is not acted on twice
        self.report(1, "DONE", pr="https://github.com/owner/app/pull/9")
        self.assertEqual(self.next(), [{"do": "done"}])
        self.assertEqual(self.next(), [{"do": "done"}])

    def test_resume_limit_two(self):
        self.planned([row(1)])
        self.next()
        for _ in range(2):
            self.dispatched(1)
            self.report(1, "RESUME")
            self.assertEqual(self.kinds(self.next()), [("dispatch", "TKT-1")])
        self.dispatched(1)
        self.report(1, "RESUME")
        self.assertEqual(self.next(), [{"do": "done"}])
        self.assertEqual(self.summary()["tickets"][0]["result"], "STOPPED")

    def test_stop_asks_then_amend_sends_to_claimed_agent(self):
        self.planned([row(1), row(2)])
        self.next()
        self.dispatched(1)
        self.dispatched(2)
        self.claim("agent-one", 1)
        self.claim("agent-two", 2)
        self.report(1, "STOP", stop="The brief names a file that does not exist; amend; amend it.")
        self.assertEqual(self.next(), [
            {"do": "ask", "ticket": "TKT-1",
             "stop": "The brief names a file that does not exist; amend; amend it."}])
        self.assertEqual(self.next(), self.waiting(["TKT-2"], ["TKT-1"]))  # asked once; ticket 2 keeps running
        self.answer(1, "amend")
        actions = self.next()
        self.assertEqual(self.kinds(actions), [("send", "TKT-1")])
        self.assertEqual(actions[0]["agent_id"], "agent-one")
        self.assertIn("The user approved the amend you proposed.", actions[0]["message"])
        self.assertEqual(self.next(), self.waiting(["TKT-1","TKT-2"], []))

    def test_wait_names_the_asked_ticket_when_nothing_else_runs(self):
        # the skill must not take an open question for a stuck ticket
        self.planned([row(1), row(2)])
        self.next()
        self.dispatched(1)
        self.dispatched(2)
        self.report(1, "STOP", stop="Wrong; amend; amend.")
        self.report(2, "DONE")
        self.assertEqual(self.kinds(self.next()), [("ask", "TKT-1")])
        self.assertEqual(self.next(), self.waiting([], ["TKT-1"]))

    def test_next_refuses_a_run_planned_in_another_session(self):
        self.planned([row(1)])
        self.stops(self.run_py("next", "EPIC-3", "--session", "another-session", session=False),
                   "This run was planned in another session. Run /sdlc:run EPIC-3 again.")
        state = json.loads((self.data / "run" / "EPIC-3.json").read_text())
        self.assertEqual(state["tickets"]["TKT-1"]["state"], "waiting")  # nothing was dispatched
        same = self.ok(self.run_py("next", "EPIC-3", "--session", SESSION, session=False))
        self.assertEqual(self.kinds(same["actions"]), [("dispatch", "TKT-1")])

    def test_a_claim_in_the_old_string_shape_still_finds_its_agent(self):
        self.planned([row(1)])
        self.next()
        self.dispatched(1)
        path = self.data / "claims" / (SESSION + ".json")
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"agent-one": "%s--TKT-1" % SESSION}))
        self.report(1, "STOP", stop="Wrong; amend; amend.")
        self.next()
        self.answer(1, "amend")
        actions = self.next()
        self.assertEqual((actions[0]["do"], actions[0]["agent_id"]), ("send", "agent-one"))

    def test_an_answer_needs_an_asked_ticket(self):
        self.planned([row(1)])
        self.next()
        self.stops(self.run_py("answer", "EPIC-3", "TKT-1", "amend", session=False), "not waiting")

    def test_amend_without_claim_dispatches_amend_approved(self):
        self.planned([row(1)])
        self.next()
        self.dispatched(1)
        self.report(1, "STOP", stop="Wrong; amend; amend.")
        self.next()
        self.answer(1, "amend")
        actions = self.next()
        self.assertEqual(self.kinds(actions), [("dispatch", "TKT-1")])
        base = ("Work ticket TKT-1. Use --session %s--TKT-1. Phase: amend-approved. Follow your "
                "instructions; end with implement.py report." % SESSION)
        self.assertTrue(actions[0]["prompt"].startswith(base + " "), actions[0]["prompt"])
        # a fresh agent knows nothing of its own: the prompt names the amend the user approved
        self.assertIn("The user approved this amend: Wrong; amend; amend.", actions[0]["prompt"])
        self.assertEqual(actions[0]["agent"], IMPLEMENTER)

    def test_split_send_back_and_stop_end_the_ticket(self):
        for choice in ("split", "send-back", "stop"):
            with self.subTest(choice=choice):
                self.planned([row(1)])
                self.next()
                self.dispatched(1)
                self.report(1, "STOP", stop="Too big; split; split it.")
                self.next()
                self.answer(1, choice)
                self.assertEqual(self.next(), [{"do": "done"}])
                shown = self.summary()["tickets"][0]
                self.assertEqual(shown["result"], "STOPPED")
                self.assertIn("Too big; split; split it.", shown["stop"])
                self.assertIn(choice, shown["stop"])

    def test_review_flow_high_only(self):
        # a Normal ticket asking for a review is stopped
        self.planned([row(1)], risk=True)
        self.next()
        self.dispatched(1)
        self.local_state(1)
        self.report(1, "REVIEW")
        self.assertEqual(self.next(), [{"do": "done"}])
        self.assertEqual(self.summary()["tickets"][0]["result"], "STOPPED")

        # a High ticket gets a review, one fix round, and no second review
        self.planned([row(2, Risk="High", Risk_reason="money")], risk=True)
        self.next()
        self.dispatched(2)
        self.claim("high-agent", 2)
        self.local_state(2)
        self.report(2, "REVIEW")
        actions = self.next()
        self.assertEqual(self.kinds(actions), [("review", "TKT-2")])
        self.assertEqual(actions[0]["prompt"], (
            "Review ticket TKT-2. Worktree: /w/epic-3-k2. Start commit: abc2. State file: %s. "
            "Follow your instructions." % (self.data / "implement" / "TKT-2.json")))
        self.assertEqual(self.next(), self.waiting(["TKT-2"], []))  # the reviewer is still working
        path = self.review_file(2)
        sent = self.next()
        self.assertEqual(self.kinds(sent), [("send", "TKT-2")])
        self.assertEqual(sent[0]["agent_id"], "high-agent")
        self.assertIn(str(path), sent[0]["message"])
        self.assertIn("must-fix", sent[0]["message"])
        self.assertEqual(self.next(), self.waiting(["TKT-2"], []))  # the review is not sent twice
        self.report(2, "REVIEW")
        self.assertEqual(self.next(), [{"do": "done"}])
        shown = self.summary()["tickets"][0]
        self.assertEqual(shown["result"], "STOPPED")
        self.assertEqual((shown["agent"], shown["model"]), (HIGH, "opus"))

    def test_review_without_claim_dispatches_review_fix(self):
        self.planned([row(1, Risk="High", Risk_reason="money")], risk=True)
        self.next()
        self.dispatched(1)
        self.local_state(1)
        self.report(1, "REVIEW")
        self.next()
        self.review_file(1)
        actions = self.next()
        self.assertEqual(self.kinds(actions), [("dispatch", "TKT-1")])
        base = ("Work ticket TKT-1. Use --session %s--TKT-1. Phase: review-fix. Follow your "
                "instructions; end with implement.py report." % SESSION)
        self.assertTrue(actions[0]["prompt"].startswith(base + " "), actions[0]["prompt"])
        # a fresh agent is told where the review is, or it would verify and ask for a second review
        self.assertIn("Read %s;" % (self.data / "implement" / "TKT-1.review.md"), actions[0]["prompt"])
        self.assertIn("must-fix", actions[0]["prompt"])
        self.assertEqual(actions[0]["agent"], HIGH)
        self.dispatched(1)
        self.assertEqual(self.next(), self.waiting(["TKT-1"], []))

    def test_resume_after_the_review_fix_round_gets_the_review_again(self):
        self.planned([row(1, Risk="High", Risk_reason="money")], risk=True)
        self.next()
        self.dispatched(1)
        self.local_state(1)
        self.report(1, "REVIEW")
        self.next()
        path = self.review_file(1)
        self.next()  # the review goes to the fixing agent (here by a fresh dispatch)
        self.dispatched(1)
        self.report(1, "RESUME")  # the fixing agent ran out of context
        actions = self.next()
        self.assertEqual(self.kinds(actions), [("dispatch", "TKT-1")])
        self.assertIn("Phase: review-fix.", actions[0]["prompt"])
        self.assertIn("Read %s;" % path, actions[0]["prompt"])

    def test_resume_before_any_review_stays_resume(self):
        self.planned([row(1, Risk="High", Risk_reason="money")], risk=True)
        self.next()
        self.dispatched(1)
        self.report(1, "RESUME")
        self.assertEqual(self.next()[0]["prompt"], (
            "Work ticket TKT-1. Use --session %s--TKT-1. Phase: resume. Follow your instructions; "
            "end with implement.py report." % SESSION))

    def test_an_old_review_file_is_not_a_new_review(self):
        self.review_file(1)
        self.planned([row(1, Risk="High", Risk_reason="money")], risk=True)
        self.next()
        self.local_state(1)
        time.sleep(0.01)
        self.dispatched(1)
        self.report(1, "REVIEW")
        self.assertEqual(self.kinds(self.next()), [("review", "TKT-1")])
        self.assertEqual(self.next(), self.waiting(["TKT-1"], []))

    def test_a_stale_review_is_ignored_when_dispatched_is_never_called(self):
        self.review_file(1)  # left by an earlier run
        self.planned([row(1, Risk="High", Risk_reason="money")], risk=True)
        self.claim("high-agent", 1)
        self.local_state(1)
        self.next()
        self.report(1, "REVIEW")
        self.assertEqual(self.kinds(self.next()), [("review", "TKT-1")])  # and no send
        self.assertEqual(self.next(), self.waiting(["TKT-1"], []))
        path = self.review_file(1)
        sent = self.next()
        self.assertEqual(self.kinds(sent), [("send", "TKT-1")])
        self.assertIn(str(path), sent[0]["message"])

    def test_dispatched_may_stamp_a_reviewing_ticket_again(self):
        self.planned([row(1, Risk="High", Risk_reason="money")], risk=True)
        self.next()
        self.local_state(1)
        self.report(1, "REVIEW")
        self.next()
        self.dispatched(1)
        self.assertEqual(self.next(), self.waiting(["TKT-1"], []))

    def test_send_failed_review_fix_dispatches_a_fresh_high_implementer(self):
        self.planned([row(1, Risk="High", Risk_reason="money")], risk=True)
        self.next()
        self.claim("high-agent", 1)
        self.local_state(1)
        self.report(1, "REVIEW")
        self.next()
        path = self.review_file(1)
        self.assertEqual(self.kinds(self.next()), [("send", "TKT-1")])
        self.ok(self.run_py("send-failed", "EPIC-3", "TKT-1", session=False))
        actions = self.next()
        self.assertEqual(self.kinds(actions), [("dispatch", "TKT-1")])
        self.assertIn("Phase: review-fix.", actions[0]["prompt"])
        self.assertIn("Read %s;" % path, actions[0]["prompt"])
        self.assertEqual(actions[0]["agent"], HIGH)
        self.assertEqual(self.next(), self.waiting(["TKT-1"], []))

    def test_send_failed_amend_dispatches_amend_approved(self):
        self.planned([row(1)])
        self.next()
        self.claim("agent-one", 1)
        self.report(1, "STOP", stop="Wrong; amend; amend.")
        self.next()
        self.answer(1, "amend")
        self.assertEqual(self.kinds(self.next()), [("send", "TKT-1")])
        self.ok(self.run_py("send-failed", "EPIC-3", "TKT-1", session=False))
        actions = self.next()
        self.assertEqual(self.kinds(actions), [("dispatch", "TKT-1")])
        self.assertIn("Phase: amend-approved.", actions[0]["prompt"])

    def test_send_failed_needs_a_send(self):
        self.planned([row(1)])
        self.next()
        self.stops(self.run_py("send-failed", "EPIC-3", "TKT-1", session=False), "no message")

    def test_parallel_updates_are_all_kept(self):
        self.planned([row(n) for n in range(1, 13)], max_parallel=10)
        self.next()
        for n in range(1, 7):
            self.report(n, "STOP", stop="t%d; amend; amend." % n)
        self.next()
        path = self.data / "run" / "EPIC-3.json"
        before = json.loads(path.read_text())["tickets"]
        calls = [("answer", "TKT-%d" % n, "amend") for n in range(1, 7)] \
            + [("dispatched", "TKT-%d" % n) for n in range(7, 11)]
        processes = [subprocess.Popen(
            [sys.executable, str(RUN), command, "EPIC-3", *rest, "--data", str(self.data)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", cwd=str(self.repo),
            env=self.env) for command, *rest in calls]
        for process, call in zip(processes, calls):
            out, err = process.communicate(timeout=TIMEOUT)
            self.assertEqual(process.returncode, 0, (call, err))
        after = json.loads(path.read_text())["tickets"]
        for n in range(1, 7):
            self.assertEqual(after["TKT-%d" % n]["answer"], "amend")
        for n in range(7, 11):
            name = "TKT-%d" % n
            self.assertGreater(after[name]["dispatched_at"], before[name]["dispatched_at"])
        self.assertEqual([p.name for p in path.parent.iterdir()], [path.name])

    def test_refused_keeps_its_message_for_the_summary(self):
        self.planned([row(1)])
        self.next()
        self.dispatched(1)
        self.report(1, "REFUSED", stop="TKT-1 waits on its dependencies: TKT-0 is In progress.")
        self.assertEqual(self.next(), [{"do": "done"}])
        shown = self.summary()["tickets"][0]
        self.assertEqual(shown["result"], "STOPPED")
        self.assertEqual(shown["stop"], "TKT-1 waits on its dependencies: TKT-0 is In progress.")

    def test_nothing_to_do_is_done(self):
        self.planned([row(1, "Backlog")])
        self.assertEqual(self.next(), [{"do": "done"}])

    def test_summary_lists_to_file_lines(self):
        self.planned([row(1), row(2)])
        self.next()
        self.dispatched(1)
        self.dispatched(2)
        pr = "https://github.com/owner/app/pull/5"
        self.report(1, "DONE", pr=pr, to_file=["Retry loop also lacks a cap"])
        self.report(2, "DONE", pr=None, to_file=["Docs mention the old flag", "Rename config key"])
        self.assertEqual(self.next(), [{"do": "done"}])
        shown = self.summary()
        self.assertTrue(shown["risk_off"])
        self.assertEqual(shown["tickets"][0], {
            "ticket": "TKT-1", "result": "DONE", "pr": pr, "agent": IMPLEMENTER,
            "model": "sonnet", "stop": None})
        self.assertEqual(shown["to_file"], ["TKT-1: Retry loop also lacks a cap",
                                            "TKT-2: Docs mention the old flag",
                                            "TKT-2: Rename config key"])


class Pure(unittest.TestCase):
    """next_actions takes and returns plain data."""

    def state(self, n=2):
        plan = [{"ticket": "TKT-%d" % i, "risk": "Normal", "agent": IMPLEMENTER, "model": "sonnet",
                 "resume": False} for i in range(1, n + 1)]
        return run.new_state(3, SESSION, plan, 3, True, [], {})

    def test_it_does_not_change_its_input(self):
        state = self.state()
        before = json.dumps(state, sort_keys=True)
        actions, new_state = run.next_actions(state, {}, {}, {}, SESSION)
        self.assertEqual(json.dumps(state, sort_keys=True), before)
        self.assertEqual([a["do"] for a in actions], ["dispatch", "dispatch"])
        self.assertEqual({t["state"] for t in new_state["tickets"].values()}, {"running"})


if __name__ == "__main__":
    unittest.main()
