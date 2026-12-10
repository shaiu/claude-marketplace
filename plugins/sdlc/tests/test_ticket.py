"""Tests for /sdlc:ticket's script. Notion's replies go through the real hook, as in a session.

Run: python3 -m unittest discover -s plugins/sdlc/tests
"""

import json
import subprocess
import sys
import unittest
from datetime import date
from pathlib import Path

from test_sync_plan import TIMEOUT, APP, CONFIG, FETCH, SESSION, UPDATE, Harness, page, page_reply

PLUGIN = Path(__file__).resolve().parent.parent
TICKET = PLUGIN / "scripts" / "ticket.py"
SYNC = PLUGIN / "scripts" / "sync_plan.py"
CREATE = "mcp__any_notion__notion-create-pages"
TODAY = date.today().isoformat()
SOURCE_ID = CONFIG["notion"]["tickets"][len("collection://"):]
NEW = page(500)
EPIC_7 = page(707)
CONTEXT = "The retry loop in fetch.py never backs off. Seen while testing EPIC-3's importer. It hammers the API."


class TicketHarness(Harness):
    def setUp(self):
        super().setUp()
        git = ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(git[:3] + ["init", "-q", "-b", "feature/retry"], check=True, timeout=TIMEOUT)
        subprocess.run(git[:3] + ["remote", "add", "origin", "git@github.com:Owner/App.git"],
                       check=True, timeout=TIMEOUT)
        subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "start"], check=True, timeout=TIMEOUT)

    def checkout(self, branch):
        subprocess.run(["git", "-C", str(self.repo), "checkout", "-q", "-b", branch], check=True, timeout=TIMEOUT)

    def ticket(self, command, stdin="", *args):
        return subprocess.run(
            [sys.executable, str(TICKET), command, *args, "--data", str(self.data),
             "--session", SESSION],
            input=stdin, capture_output=True, encoding="utf-8", cwd=str(self.repo), env=self.env, timeout=TIMEOUT)

    def ok(self, result):
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return json.loads(result.stdout)

    def open(self, line="Retry loop never backs off"):
        return self.ok(self.ticket("begin", line))

    def epics(self, *rows):
        self.query("epics", list(rows))

    def draft(self, context=CONTEXT):
        return self.ok(self.ticket("draft", context))

    def create(self, payload, url=NEW, properties=None):
        reply = {"pages": [{"id": url[-32:], "url": url + "?pvs=204",
                            "properties": properties or payload["pages"][0]["properties"]}]}
        self.hook(CREATE, payload, reply)

    def fetch_new(self, properties, content, url=NEW):
        lines = content.splitlines()
        self.hook(FETCH, {"id": url}, page_reply(url, CONFIG["notion"]["tickets"], properties, lines))

    def as_notion_shows(self, payload, number=41, **changes):
        """What fetching the created page returns: Notion's own rendering of what was sent."""
        sent = payload["pages"][0]["properties"]
        properties = {"Ticket": sent["Ticket"], "Status": sent["Status"], "Type": sent["Type"],
                      "Ticket ID": "TKT-%d" % number, "Key": "", "Branch": "", "PR": "",
                      "Hold until": ""}
        if "Repo" in sent:
            properties["Repo"] = sent["Repo"]
        if "Epic" in sent:
            properties["Epic"] = json.dumps(sent["Epic"])
        properties.update(changes)
        content = payload["pages"][0]["content"]
        # Notion renders inline markdown as tags, escapes underscores and spaces out headings.
        content = (content.replace("`fetch.py`", "<code>fetch.py</code>")
                   .replace("_", "\\_").replace("## Context\n", "## Context\n\n"))
        return properties, content

    def check(self):
        return self.ticket("check")

    def file(self, line="Retry loop never backs off", context=CONTEXT, rows=None):
        """A whole filing up to the check."""
        start = self.open(line)
        if start["read"]:
            self.epics(*(rows or []))
        payload = self.draft(context)
        self.create(payload)
        self.fetch_new(*self.as_notion_shows(payload))
        return start, payload


def epic(number, url, status="In progress"):
    return {"url": url, "Epic": "Epic %d" % number, "Epic ID": "EPIC-%d" % number,
            "Status": status, "Tickets": json.dumps([page(1)])}


class Begin(TicketHarness):
    def test_it_reads_where_the_session_is(self):
        start = self.open()
        self.assertEqual(start["title"], "Retry loop never backs off")
        self.assertEqual(start["repo"], APP)  # matched to the config whatever the case
        self.assertEqual(start["branch"], "feature/retry")
        self.assertRegex(start["commit"], r"^[0-9a-f]{7,}$")
        self.assertIsNone(start["epic"])
        self.assertEqual(start["read"], [])

    def test_an_epic_named_at_either_end_of_the_line_is_taken_out_of_the_title(self):
        for line in ("EPIC-7 Retry loop never backs off", "Retry loop never backs off epic-7",
                     '"Retry loop never backs off" EPIC-7'):
            start = self.open(line)
            self.assertEqual((start["title"], start["epic"]), ("Retry loop never backs off", 7), line)
            self.assertIn(CONFIG["notion"]["epicsView"], start["read"][0])

    def test_an_epic_in_the_middle_of_the_line_is_part_of_the_title(self):
        start = self.open("Parser for EPIC-7 exports drops rows")
        self.assertEqual(start["title"], "Parser for EPIC-7 exports drops rows")
        self.assertIsNone(start["epic"])

    def test_a_branch_of_an_epic_links_the_ticket_to_it(self):
        self.checkout("epic-12/importer")
        self.assertEqual(self.open()["epic"], 12)

    def test_a_named_epic_wins_over_the_branch(self):
        self.checkout("epic-12/importer")
        self.assertEqual(self.open("Retry loop never backs off EPIC-7")["epic"], 7)

    def test_a_repo_the_config_does_not_list_is_named_but_not_set(self):
        subprocess.run(["git", "-C", str(self.repo), "remote", "set-url", "origin",
                        "https://github.com/someone/else.git"], check=True, timeout=TIMEOUT)
        start = self.open()
        self.assertIsNone(start["repo"])
        self.assertEqual(start["remote"], "someone/else")

    def test_an_empty_or_multi_line_title_is_refused(self):
        for line in ("", "   ", "EPIC-7", "first line\nsecond line"):
            result = self.ticket("begin", line)
            self.assertEqual(result.returncode, 2, repr(line))

    def test_a_missing_config_stops(self):
        (self.repo / ".claude" / "sdlc.json").unlink()
        result = self.ticket("begin", "Retry loop never backs off")
        self.assertEqual(result.returncode, 2)
        self.assertIn(".claude/sdlc.json", result.stderr)


class Draft(TicketHarness):
    def test_the_payload_files_a_backlog_task_and_nothing_more(self):
        self.open()
        payload = self.draft()
        self.assertEqual(payload["parent"], {"type": "data_source_id", "data_source_id": SOURCE_ID})
        self.assertIs(payload["allow_async"], False)
        self.assertEqual(len(payload["pages"]), 1)
        self.assertEqual(payload["pages"][0]["properties"], {
            "Ticket": "Retry loop never backs off", "Status": "Backlog", "Type": "Task",
            "Repo": APP})

    def test_the_body_holds_the_context_where_it_was_seen_and_who_wrote_it(self):
        start = self.open()
        body = self.draft()["pages"][0]["content"]
        self.assertTrue(body.startswith("## Context\n" + CONTEXT.replace("fetch.py", "`fetch.py`")))
        self.assertIn("- Branch: `feature/retry`", body)
        self.assertIn("- Commit: `%s`" % start["commit"], body)
        self.assertIn("- Repo: `%s`" % APP, body)
        self.assertTrue(body.endswith("Filed by /sdlc:ticket on %s." % TODAY))

    def test_paths_and_file_names_are_sent_as_code_so_notion_does_not_make_them_links(self):
        self.open()
        body = self.draft("Running scripts/import.sh hit lib/fetch.py. See README.md, e.g. the "
                          "notes; https://example.com/a.html stays a link and `x.py` stays as is. "
                          "Version 2.5 too.")["pages"][0]["content"]
        self.assertIn("Running `scripts/import.sh` hit `lib/fetch.py`. See `README.md`, e.g. the", body)
        self.assertIn("https://example.com/a.html stays", body)
        self.assertIn("`x.py` stays", body)
        self.assertIn("Version 2.5 too.", body)

    def test_where_it_was_noticed_is_sent_as_code(self):
        self.checkout("fix/readme.md")
        self.open()
        body = self.draft()["pages"][0]["content"]
        self.assertIn("- Branch: `fix/readme.md`", body)
        self.assertIn("- Repo: `%s`" % APP, body)

    def test_the_session_branch_never_goes_in_the_branch_or_key_fields(self):
        self.checkout("epic-12/someone-elses-work")
        self.open()
        self.epics(epic(12, EPIC_7))
        properties = self.draft()["pages"][0]["properties"]
        self.assertNotIn("Branch", properties)
        self.assertNotIn("Key", properties)
        self.assertNotIn("PR", properties)

    def test_a_named_epic_needs_the_epics_view_then_links_its_page(self):
        self.open("Retry loop never backs off EPIC-7")
        result = self.ticket("draft", CONTEXT)
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn(CONFIG["notion"]["epicsView"], json.loads(result.stdout)["need"][0])
        self.epics(epic(3, page(703)), epic(7, EPIC_7))
        self.assertEqual(self.draft()["pages"][0]["properties"]["Epic"], [EPIC_7])

    def test_a_named_epic_that_does_not_exist_stops(self):
        self.open("Retry loop never backs off EPIC-8")
        self.epics(epic(7, EPIC_7))
        result = self.ticket("draft", CONTEXT)
        self.assertEqual(result.returncode, 2)
        self.assertIn("EPIC-8", result.stderr)

    def test_a_named_epic_that_is_closed_stops(self):
        for status in ("Done", "Dropped"):
            self.open("Retry loop never backs off EPIC-7")
            self.epics(epic(7, EPIC_7, status=status))
            result = self.ticket("draft", CONTEXT)
            self.assertEqual(result.returncode, 2, status)
            self.assertIn(status, result.stderr)

    def test_a_closed_epic_from_the_branch_files_the_ticket_unlinked_and_says_so(self):
        self.checkout("epic-7/old-work")
        self.open()
        self.epics(epic(7, EPIC_7, status="Done"))
        payload = self.draft()
        self.assertNotIn("Epic", payload["pages"][0]["properties"])
        self.assertIn("EPIC-7", " ".join(payload["notes"]))

    def test_a_repo_not_in_the_config_is_written_in_the_body_only(self):
        subprocess.run(["git", "-C", str(self.repo), "remote", "set-url", "origin",
                        "https://github.com/someone/else"], check=True, timeout=TIMEOUT)
        self.open()
        payload = self.draft()
        self.assertNotIn("Repo", payload["pages"][0]["properties"])
        self.assertIn("- Repo: `someone/else`", payload["pages"][0]["content"])

    def test_text_that_looks_like_a_secret_is_refused(self):
        secrets = [
            "ghp_" + "a" * 36,
            "github_pat_" + "a" * 40,
            "sk-ant-api03-" + "a" * 30,
            "AKIA" + "ABCDEFGHIJKLMNOP",
            "xoxb-1234567890-abcdefghij",
            "-----BEGIN RSA PRIVATE KEY-----",
            "ntn_" + "a" * 40,
            "password: hunter2hunter2",
            "API_KEY=abcdef0123456789",
            "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abc",
        ]
        for secret in secrets:
            self.open()
            result = self.ticket("draft", "Seen in the logs: %s here." % secret)
            self.assertEqual(result.returncode, 2, secret)
            self.assertIn("secret", result.stderr.lower())
            self.assertNotIn(secret, result.stderr)  # never echoed back
        result = self.ticket("begin", "Rotate " + secrets[0])
        self.assertEqual(result.returncode, 2)

    def test_ordinary_words_about_secrets_are_not_refused(self):
        self.open("Password reset email has a typo")
        self.draft("The token refresh path logs the user id. The API key loader reads .env twice.")

    def test_context_is_required_and_kept_short(self):
        self.open()
        self.assertEqual(self.ticket("draft", "  \n").returncode, 2)
        self.assertEqual(self.ticket("draft", "word " * 400).returncode, 2)

    def test_draft_without_begin_is_refused(self):
        result = self.ticket("draft", CONTEXT)
        self.assertEqual(result.returncode, 2)
        self.assertIn("begin", result.stderr)

    def test_a_second_draft_after_the_page_was_created_is_refused(self):
        self.open()
        payload = self.draft()
        self.create(payload)
        result = self.ticket("draft", CONTEXT)
        self.assertEqual(result.returncode, 2)
        self.assertIn("already", result.stderr)
        self.assertIn(NEW, result.stderr)


class Check(TicketHarness):
    def test_a_ticket_that_reads_back_as_drafted_is_verified(self):
        self.file()
        result = self.ok(self.check())
        self.assertEqual(result, {"ticket": "TKT-41", "url": NEW, "epic": None,
                                  "verified": True, "problems": [], "notes": []})

    def test_a_linked_ticket_reports_its_epic(self):
        self.file("Retry loop never backs off EPIC-7", rows=[epic(7, EPIC_7)])
        self.assertEqual(self.ok(self.check())["epic"], "EPIC-7")

    def test_the_new_page_must_be_fetched_after_it_was_created(self):
        self.open()
        payload = self.draft()
        self.fetch_new(*self.as_notion_shows(payload))  # before the create: does not count
        self.create(payload)
        result = self.check()
        self.assertEqual(result.returncode, 3, result.stderr + result.stdout)
        self.assertIn(NEW, json.loads(result.stdout)["need"][0])

    def test_no_saved_create_says_not_to_create_again(self):
        self.open()
        self.draft()
        result = self.check()
        self.assertEqual(result.returncode, 2)
        self.assertIn("not create it again", result.stderr)

    def test_a_field_that_did_not_land_is_reported(self):
        self.open("Retry loop never backs off EPIC-7")
        self.epics(epic(7, EPIC_7))
        payload = self.draft()
        self.create(payload)
        properties, content = self.as_notion_shows(payload, Status="Ready", Epic="")
        self.fetch_new(properties, content)
        result = self.ok(self.check())
        self.assertIs(result["verified"], False)
        self.assertEqual(len(result["problems"]), 2, result["problems"])
        self.assertTrue(any("Status" in p for p in result["problems"]))
        self.assertTrue(any("Epic" in p for p in result["problems"]))

    def test_a_link_notion_made_by_itself_still_counts_as_the_text_sent(self):
        self.open()
        payload = self.draft("The host example.org returns 503 under load.")
        self.create(payload)
        properties, content = self.as_notion_shows(payload)
        content = content.replace("`example.org`", "[example.org](http://example.org)")
        self.fetch_new(properties, content)
        self.assertIs(self.ok(self.check())["verified"], True)

    def test_a_body_that_did_not_land_is_reported(self):
        self.open()
        payload = self.draft()
        self.create(payload)
        properties, _ = self.as_notion_shows(payload)
        self.fetch_new(properties, "## Context\n\nSomething else entirely.")
        result = self.ok(self.check())
        self.assertIs(result["verified"], False)
        self.assertTrue(any("body" in p for p in result["problems"]))

    def test_two_creates_in_one_run_are_reported(self):
        self.open()
        payload = self.draft()
        self.create(payload)
        self.create(payload, url=page(501))
        result = self.check()
        self.assertEqual(result.returncode, 2)
        self.assertIn(page(501), result.stderr)
        self.assertIn("Dropped", result.stderr)

    def test_a_create_in_another_database_is_not_saved(self):
        self.open()
        payload = self.draft()
        other = dict(payload, parent={"type": "data_source_id", "data_source_id": "diary"})
        self.create(other)
        self.assertEqual(self.check().returncode, 2)


class Runs(TicketHarness):
    def test_end_removes_the_run(self):
        self.file()
        self.ok(self.ticket("end"))
        self.assertEqual([p for p in self.data.rglob("*") if p.is_file()], [])

    def test_a_sync_cannot_read_a_ticket_run_and_the_other_way_round(self):
        self.open()
        result = subprocess.run(
            [sys.executable, str(SYNC), "plan", "3", "--data", str(self.data), "--session", SESSION],
            capture_output=True, encoding="utf-8", cwd=str(self.repo), env=self.env, timeout=TIMEOUT)
        self.assertEqual(result.returncode, 2)
        self.assertIn("sync", result.stderr)
        self.begin()  # a sync run in the same session replaces the ticket run
        result = self.ticket("draft", CONTEXT)
        self.assertEqual(result.returncode, 2)
        self.assertIn("ticket", result.stderr)

    def test_the_hook_matches_page_creation(self):
        hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]["PostToolUse"]
        self.assertRegex(CREATE, hooks[0]["matcher"])
        self.assertRegex("mcp__plugin_x__notion-create-pages", hooks[0]["matcher"])

    def test_a_ticket_filed_from_someone_elses_epic_branch_moves_nothing_in_sync(self):
        """The new ticket has no Key, so sync never looks for a branch or PR for it."""
        self.checkout("epic-3/someone-elses-work")
        _, payload = self.file(rows=[epic(3, page(999))])
        sent = payload["pages"][0]["properties"]
        row = {"url": NEW, "Ticket ID": "41", "Ticket": sent["Ticket"], "Status": "Backlog",
               "Type": "Task", "Repo": APP, "Epic": json.dumps(sent["Epic"])}
        self.ticket("end")
        plan = self.plan([row], prs=[{"number": 9, "headRefName": "epic-3/someone-elses-work",
                                      "state": "OPEN", "isDraft": False, "baseRefName": "main",
                                      "isCrossRepository": False, "mergedAt": None}],
                         branches={APP: ["epic-3/someone-elses-work"]})
        self.assertEqual((plan["changes"], plan["warnings"]), ([], []))


if __name__ == "__main__":
    unittest.main()
