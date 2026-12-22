#!/usr/bin/env python3
"""Decide what /sdlc:sync changes in Notion. Reads GitHub through `gh`; writes nothing.

    sync_plan.py config   print the repo's validated .claude/sdlc.json
    sync_plan.py begin    open a run: from now on the hook saves Notion's replies
    sync_plan.py epics    the epics a run with no argument covers
    sync_plan.py plan N   the changes for EPIC-N, from the saved replies
                          (--without-views: from fetched pages only)
    sync_plan.py end      close the run and delete what was saved

All but `config` take --data <plugin data folder> --session <session id>.
Exit codes: 0 ok, 2 stop (nothing to apply), 3 Notion must first be read as {"need": [...]} says.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

import replies
from replies import MARKER, Need, Stop, page_id, relation

CONFIG_PATH = ".claude/sdlc.json"
STATUSES = ("Backlog", "Refined", "Ready", "In progress", "In review", "Held", "Done", "Dropped")
CLOSED_STATUSES = ("Done", "Dropped")
NOT_STARTED = ("Backlog", "Refined", "Ready")
REPO_NAME = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
BRANCH_KEY = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_-]|\.(?!\.))*")
PR_URL = re.compile(r"https://github\.com/([^/\s]+/[^/\s]+)/pull/(\d+)/?")
SAYS_MERGED = re.compile(r"(?<!not )(?<!n't )\bmerged\b", re.IGNORECASE)
# a pull request, as the scripts read it: number, url, state (OPEN, MERGED or CLOSED), isDraft,
# baseRefName, headRefName, isCrossRepository and mergedAt. Built from GitHub's REST answers, because
# Claude Code cloud sessions, where routines run, refuse GraphQL and with it every `gh pr` command.


# --- config ------------------------------------------------------------------

def repo_root():
    found = subprocess.run(["git", "rev-parse", "--show-toplevel"],
                           capture_output=True, text=True)
    return Path(found.stdout.strip()) if found.returncode == 0 else Path.cwd()


def load_config():
    path = repo_root() / CONFIG_PATH
    if not path.is_file():
        raise Stop("No %s in this repo (looked for %s). Copy the plugin's config.example.json "
                   "there and fill it in." % (CONFIG_PATH, path))
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise Stop("%s is not valid JSON: %s" % (CONFIG_PATH, error))
    problems = config_problems(config)
    if problems:
        raise Stop("%s: %s" % (CONFIG_PATH, "; ".join(problems)))
    return config


def config_problems(config):
    if not isinstance(config, dict):
        return ["must be a JSON object"]
    problems = []
    if config.get("version") != 1:
        problems.append('"version" must be 1')
    notion = config.get("notion") or {}
    for name in ("epics", "tickets"):
        value = str(notion.get(name, ""))
        if not value.startswith("collection://") or "<" in value:
            problems.append('"notion.%s" must be the database\'s collection:// URL' % name)
    for name in ("epicsView", "ticketsView"):
        value = str(notion.get(name, ""))
        if not value.startswith("https://") or "?v=" not in value or "<" in value:
            problems.append('"notion.%s" must be the link to a saved view (it contains ?v=)' % name)
    worktrees = config.get("worktrees", ".worktrees")
    if (not isinstance(worktrees, str) or not worktrees.strip() or worktrees.startswith(("/", "~"))
            or ".." in worktrees.replace("\\", "/").split("/")):
        problems.append('"worktrees" must be a folder inside the repository, such as ".worktrees"')
    for name, low, high in (("maxParallel", 1, 10), ("contextCeiling", 50000, None),
                            ("dailyRunCap", 1, None)):
        value = config.get(name)
        # bool is an int in Python, but true is not a number of agents or tokens
        if name in config and (not isinstance(value, int) or isinstance(value, bool) or value < low
                               or (high is not None and value > high)):
            problems.append('"%s" must be a whole number %s' % (
                name, "from %d to %d" % (low, high) if high else "of at least %d" % low))
    if "risk" in config and not isinstance(config["risk"], bool):
        problems.append('"risk" must be true or false')
    if "explainer" in config and not isinstance(config["explainer"], bool):
        problems.append('"explainer" must be true or false')
    repos = config.get("repos")
    if not isinstance(repos, list) or not repos:
        problems.append('"repos" must list at least one repository')
        return problems
    for repo in repos:
        if not isinstance(repo, dict) or not REPO_NAME.fullmatch(str(repo.get("name", ""))):
            problems.append('every entry in "repos" needs a "name" like owner/repo')
        elif not repo.get("defaultBranch"):
            problems.append('repo %s needs a "defaultBranch"' % repo["name"])
    return problems


# --- GitHub ------------------------------------------------------------------

def gh(*args):
    try:
        done = subprocess.run(["gh", *args], capture_output=True, encoding="utf-8", timeout=60)
    except FileNotFoundError:
        raise Stop("The GitHub CLI (gh) is not installed.")
    except subprocess.TimeoutExpired:
        raise Stop("gh timed out: gh %s" % " ".join(args))
    if done.returncode != 0:
        raise Stop("gh failed: gh %s\n%s" % (" ".join(args), done.stderr.strip()))
    return json.loads(done.stdout)


def rest_pr(raw, repo):
    """A pull request from GitHub's REST API, in the shape the scripts read."""
    head = raw.get("head") or {}
    source = str((head.get("repo") or {}).get("full_name") or "")  # empty: a deleted fork
    merged = raw.get("merged_at")
    state = "OPEN" if raw.get("state") == "open" else "MERGED" if merged else "CLOSED"
    return {"number": int(raw["number"]), "url": raw["html_url"], "state": state,
            "isDraft": bool(raw.get("draft")), "baseRefName": (raw.get("base") or {}).get("ref"),
            "headRefName": head.get("ref"), "isCrossRepository": source.lower() != repo.lower(),
            "mergedAt": merged}


def view_pr(repo, number):
    return rest_pr(gh("api", "repos/%s/pulls/%d" % (repo, int(number))), repo)


def _branch_prs(repo, branch, state):
    owner = repo.split("/")[0]
    found = gh("api", "repos/%s/pulls?head=%s:%s&state=%s&per_page=100" % (repo, owner, branch, state))
    # a fork's branch of the same name, which anyone can open, is never this ticket's
    return [pr for pr in (rest_pr(raw, repo) for raw in found) if not pr["isCrossRepository"]]


def branch_prs(repo, branch):
    """Every pull request from the branch, open or not, from this repository only."""
    return _branch_prs(repo, branch, "all")


def open_prs(repo, branch):
    """The open pull requests from the branch, from this repository only."""
    return _branch_prs(repo, branch, "open")


def create_pr(repo, base, head, title, body_file, draft=False):
    """Open a pull request; the body is read from body_file. Returns it in the scripts' shape."""
    args = ["api", "repos/%s/pulls" % repo, "-X", "POST", "-f", "title=" + title,
            "-f", "head=" + head, "-f", "base=" + base, "-F", "body=@" + str(body_file)]
    if draft:
        args += ["-F", "draft=true"]
    return rest_pr(gh(*args), repo)


def branch_exists(repo, branch):
    refs = gh("api", "repos/%s/git/matching-refs/heads/%s" % (repo, branch))
    return any(ref["ref"] == "refs/heads/" + branch for ref in refs)


def pick_pr(prs, default_branch):
    def rank(pr):
        if pr["state"] == "OPEN":
            kind = 3
        elif pr["state"] == "MERGED":
            kind = 2 if pr["baseRefName"] == default_branch else 1
        else:
            kind = 0
        return (kind, pr["number"])

    return max(prs, key=rank) if prs else None


# --- snapshot ----------------------------------------------------------------

class Ticket:
    def __init__(self, row):
        for name in ("url", "Ticket ID", "Ticket", "Status"):
            if not row.get(name):
                raise Stop('A ticket row has no "%s": %s' % (name, json.dumps(row)))
        number = re.search(r"\d+$", str(row["Ticket ID"]))
        if not number:
            raise Stop('"Ticket ID" has no number: %r' % row["Ticket ID"])
        self.number = int(number.group(0))
        self.name = "TKT-%d" % self.number
        self.url = row["url"]
        self.id = page_id(self.url)
        self.title = str(row["Ticket"])
        self.original_status = self.status = str(row["Status"])
        self.type = str(row.get("Type") or "")
        self.key = str(row.get("Key") or "").strip()
        self.repo = str(row.get("Repo") or "").strip()
        self.branch = str(row.get("Branch") or "").strip()
        self.original_pr = self.pr = str(row.get("PR") or "").strip()
        self.hold = str(row.get("Hold until") or "").strip()
        self.depends = relation(row.get("Depends on"))
        self.found = None  # the pull request this run looked at
        self.why = []


def read_snapshot(snapshot):
    tickets = sorted((Ticket(row) for row in snapshot["tickets"]), key=lambda t: t.number)
    outside = [Ticket(row) for row in snapshot["dependencies"]]
    return snapshot["epic"]["number"], tickets, {t.id: t for t in outside + tickets}


# --- rules -------------------------------------------------------------------

def written_down(ticket, page):
    """Whether any line of the epic page, whoever wrote it, links this ticket's PR as merged."""
    if not PR_URL.fullmatch(ticket.pr):
        return False
    link = re.compile(re.escape(ticket.pr.rstrip("/")) + r"(?!\d)", re.IGNORECASE)
    return any(link.search(line) and SAYS_MERGED.search(line) for line in page)


class Run:
    def __init__(self, config, epic):
        self.epic = epic
        self.defaults = {r["name"].lower(): r["defaultBranch"] for r in config["repos"]}
        self.warnings = []

    def warn(self, ticket, message):
        self.warnings.append("%s: %s" % (ticket.name, message))

    def default_branch(self, ticket, repo):
        branch = self.defaults.get(repo.lower())
        if branch is None:
            self.warn(ticket, "repo %s is not in %s; skipped" % (repo, CONFIG_PATH))
        return branch

    def linked_pr(self, ticket):
        """The pull request the ticket's PR field names, as (repo, pr), or None."""
        parsed = PR_URL.fullmatch(ticket.pr)
        if not parsed:
            self.warn(ticket, "the PR field is not a GitHub pull request link: %s" % ticket.pr)
            return None
        repo = parsed.group(1)
        if self.default_branch(ticket, repo) is None:
            return None
        if ticket.repo and ticket.repo.lower() != repo.lower():
            self.warn(ticket, "Repo is %s but the PR link is in %s; skipped" % (ticket.repo, repo))
            return None
        return repo, view_pr(repo, int(parsed.group(2)))

    def follow_github(self, ticket, shared_keys):
        if ticket.status in CLOSED_STATUSES or ticket.type == "Runbook step":
            return
        if ticket.type != "Task":
            if ticket.pr or ticket.key:
                self.warn(ticket, 'Type is not "Task" or "Runbook step"; '
                                  "GitHub was not checked")
            return

        if ticket.pr:
            linked = self.linked_pr(ticket)
            if linked:
                self.apply_pr(ticket, *linked)
            return

        if not ticket.key or ticket.key in shared_keys:
            return
        if not BRANCH_KEY.fullmatch(ticket.key):
            self.warn(ticket, "Key %r cannot be used in a branch name" % ticket.key)
            return
        if not ticket.repo:
            if ticket.status not in NOT_STARTED:
                self.warn(ticket, "no Repo and no PR link, so GitHub cannot be checked")
            return
        default = self.default_branch(ticket, ticket.repo)
        if default is None:
            return

        branch = "epic-%d/%s" % (self.epic, ticket.key)
        if ticket.branch and ticket.branch != branch:
            self.warn(ticket, "Branch %s ignored; this ticket's branch is %s"
                              % (ticket.branch, branch))
        pr = pick_pr(branch_prs(ticket.repo, branch), default)
        if pr:
            self.apply_pr(ticket, ticket.repo, pr)
        elif branch_exists(ticket.repo, branch):
            if ticket.status in NOT_STARTED:
                ticket.status = "In progress"
                ticket.why.append("branch %s exists, no pull request yet" % branch)
            elif ticket.status != "In progress":
                self.warn(ticket, "is %s but branch %s has no pull request"
                                  % (ticket.status, branch))

    def apply_pr(self, ticket, repo, pr):
        ticket.found = pr
        hold = ticket.hold.rstrip(" .;")  # it is quoted inside a longer sentence
        label = "%s#%d" % (repo, pr["number"])
        if pr["state"] == "CLOSED":
            self.warn(ticket, "%s was closed without merging; nothing changed" % label)
            return
        if pr["state"] == "MERGED":
            default = self.defaults[repo.lower()]
            if pr["baseRefName"] != default:
                self.warn(ticket, "%s was merged into %s, not %s; nothing changed"
                                  % (label, pr["baseRefName"], default))
                return
            status, why = "Done", "%s merged into %s" % (label, default)
            if ticket.hold:
                self.warn(ticket, '%s was merged while "Hold until" still says: %s. Check that '
                                  "this was met" % (label, hold))
        elif not pr["isDraft"]:
            status, why = "In review", "%s is open" % label
            if ticket.hold:
                self.warn(ticket, '%s is ready to merge but "Hold until" still says: %s'
                                  % (label, ticket.hold))
        elif ticket.hold:
            status, why = "Held", "%s is a draft, held until %s" % (label, hold)
        else:
            status, why = "In progress", "%s is a draft" % label

        if status != ticket.status:
            ticket.status = status
            ticket.why.append(why)
        if not ticket.pr:
            ticket.pr = pr["url"]
            ticket.why.append("found %s" % label)

    def promote(self, ticket, known):
        if ticket.status != "Refined":
            return
        needed = [known[page_id(url)] for url in ticket.depends]
        dropped = [d.name for d in needed if d.status == "Dropped"]
        if dropped:
            self.warn(ticket, "depends on %s, which is Dropped" % ", ".join(dropped))
        if all(d.status == "Done" for d in needed):
            ticket.status = "Ready"
            ticket.why.append("every dependency is Done")

    def done_line(self, ticket, today):
        pr = ticket.found
        if pr is None and ticket.pr:
            linked = self.linked_pr(ticket)
            pr = linked[1] if linked else None
        if pr and pr["state"] == "MERGED":
            repo = PR_URL.fullmatch(pr["url"]).group(1)
            if pr["baseRefName"] == self.defaults.get(repo.lower()):
                merged = datetime.fromisoformat(pr["mergedAt"].replace("Z", "+00:00"))
                return '%s · %s merged: "%s" → %s · %s %s' % (
                    merged.astimezone().date().isoformat(), ticket.name, ticket.title,
                    pr["baseRefName"], MARKER, today)
        return '%s · %s done: "%s" · %s %s' % (today, ticket.name, ticket.title, MARKER, today)

    def log_lines(self, tickets, log, today):
        """The lines the epic page is missing. The page itself is the record of what was said."""
        page = [line.replace("\\", "") for line in log]
        ours = [line for line in page if MARKER in line]
        reported = {int(n) for line in ours
                    for n in re.findall(r"\bTKT-(\d+) (?:merged|done):", line)}
        lines = []
        for ticket in tickets:
            if (ticket.status == "Done" and ticket.number not in reported
                    and not written_down(ticket, page)):
                try:
                    lines.append(self.done_line(ticket, today))
                except Stop as stop:
                    raise Stop("While checking %s. %s" % (ticket.name, stop))

        live = [t for t in tickets if t.status != "Dropped"]
        close = "EPIC-%d: all tickets are done" % self.epic
        already_closed = bool(ours) and close in ours[-1]
        if live and all(t.status == "Done" for t in live) and (lines or not already_closed):
            lines.append("%s · %s; ready to close · %s" % (today, close, MARKER))
        return lines


def make_plan(config, snapshot, today):
    epic, tickets, known = read_snapshot(snapshot)
    run = Run(config, epic)

    by_key = {}
    for ticket in tickets:
        if ticket.key and ticket.status != "Dropped":
            by_key.setdefault(ticket.key, []).append(ticket.name)
    shared_keys = {key for key, names in by_key.items() if len(names) > 1}
    for key in sorted(shared_keys):
        run.warnings.append("%s share the Key %s; their branch was not looked up"
                            % (" and ".join(by_key[key]), key))

    current = None
    try:
        for current in tickets:
            if current.status not in STATUSES:
                run.warn(current, "unknown Status %r; left alone" % current.status)
                continue
            run.follow_github(current, shared_keys)
        for current in tickets:
            run.promote(current, known)
    except Stop as stop:
        raise Stop("%s%s" % ("While checking %s. " % current.name if current else "", stop))
    lines = run.log_lines(tickets, snapshot["log"], today)

    changes = []
    for ticket in tickets:
        new, was = {}, {}
        if ticket.status != ticket.original_status:
            new["Status"], was["Status"] = ticket.status, ticket.original_status
        if ticket.pr != ticket.original_pr:
            new["PR"], was["PR"] = ticket.pr, ticket.original_pr
        if new:
            changes.append({"ticket": ticket.name, "url": ticket.url, "set": new,
                            "was": was, "why": "; ".join(ticket.why)})

    return {
        "epic": "EPIC-%d" % epic,
        "changes": changes,
        "lines": lines,
        "warnings": list(dict.fromkeys(run.warnings)),
        "summary": {status: sum(t.status == status for t in tickets)
                    for status in STATUSES if any(t.status == status for t in tickets)},
    }


def verdict(saved, snapshot, plan):
    """After writing to this epic: does Notion, read again, now match? None if nothing was written."""
    mine = {page_id(snapshot["epic"]["url"])}
    mine.update(page_id(row["url"]) for row in snapshot["tickets"])
    if not any(write.get("page") in mine for write in saved.writes):
        return None
    return not (plan["changes"] or plan["lines"])


def arguments(argv):
    parser = argparse.ArgumentParser(prog="sync_plan.py")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("config")
    for name in ("begin", "epics", "plan", "end"):
        command = commands.add_parser(name)
        command.add_argument("--data", required=True)
        command.add_argument("--session", required=True)
        if name == "plan":
            command.add_argument("epic", type=int)
            command.add_argument("--without-views", action="store_true")
    return parser.parse_args(argv)


def main(argv):
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # titles may be in any language
    args = arguments(argv)
    try:
        if args.command == "config":
            result = load_config()
        elif args.command == "begin":
            result = load_config()
            replies.begin(args.data, args.session, result)
        elif args.command == "end":
            replies.end(args.data, args.session)
            result = {"ended": True}
        else:
            saved = replies.Replies(args.data, args.session)
            if args.command == "epics":
                result = replies.open_epics(saved)
            else:
                snapshot = replies.assemble(saved, args.epic, args.without_views)
                result = make_plan(load_config(), snapshot, date.today().isoformat())
                result["verified"] = verdict(saved, snapshot, result)
    except Need as need:
        print(json.dumps({"need": need.reads}, ensure_ascii=False))
        return 3
    except Stop as stop:
        print(stop, file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
