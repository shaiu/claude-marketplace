#!/usr/bin/env python3
"""Plan one refined epic for /sdlc:plan: the spec and plan as one pull request, then the tickets.

    plan.py begin EPIC-n --phase read|epic|create   open a run; prints the reads to make
    plan.py gate      refuse an epic that is not refined; make the plan's worktree
    plan.py epic      a change to the epic agreed by the user, on stdin as "What: ..." and "Why: ..."
    plan.py propose   the tickets, as JSON in the proposal file the gate names (or on stdin);
                      checks them against spec.md and plan.md
    plan.py approve DIGEST   freeze the proposal the user said yes to
    plan.py pr        commit the spec and plan, push, open the pull request
    plan.py create    the create-pages call for the tickets not yet in Notion
    plan.py link      the update-page calls for Depends on and Hold until
    plan.py check     compare what Notion holds with what was approved
    plan.py end       close the run; the epic's state stays for the next phase

All but approve, propose and pr take --session <session id>; all take --data <plugin data folder>.
Exit codes: 0 ok, 2 stop (write nothing), 3 Notion must first be read as {"need": [...]} says.
An epic's state between phases is kept in <data>/plan/EPIC-n.json.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from datetime import date
from pathlib import Path

import replies
from implement import (HEADING, PR_LINK, gh, git, main_checkout, origin_repo, plain, run,
                       section, version, what_and_why)
from replies import NEEDED, Need, Stop, page_id, relation
from sync_plan import BRANCH_KEY, load_config
from ticket import FILE_LIKE, as_code, flat, no_secrets

EPIC_ID = re.compile(r"^\s*(?:EPIC-)?(\d+)\s*$", re.IGNORECASE)
TICKET_REF = re.compile(r"^TKT-(\d+)$", re.IGNORECASE)
CONTRACT = ("Problem", "Wanted outcome", "Constraints", "What already exists", "Open questions")
SPEC_HEADINGS = ("What is built", "Out of scope", "How each part is checked", "Risks")
PLAN_HEADINGS = ("Files", "Order", "Risks", "Proof", "Coverage", "Why each ticket merges alone")
# The brief goes script -> JSON -> Claude -> Notion; a \u00a0 in it came back as a real
# non-breaking space (EPIC-8). Escapes do not survive that copy, so none go in.
ESCAPE = re.compile(r"\\(u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|x[0-9a-fA-F]{2}|N\{|[nrtbf0])")
ESCAPE_HELP = ("Escape sequences such as \\u00a0 or \\n do not survive the copy into Notion: "
               "name the character in words (\"a non-breaking space\") instead")
TASK_FIELDS = ("goal", "accepted_when", "out_of_scope", "start_from", "merging")
RUNBOOK_FIELDS = ("goal", "steps", "check")
# a line a command wrote, such as "Refined by /sdlc:refine on 2026-12-08." or a dated log line;
# these follow the last heading, so they are not open questions
MARKED = re.compile(r"/sdlc:[a-z]+\b.*\d{4}-\d{2}-\d{2}|\d{4}-\d{2}-\d{2}.*/sdlc:[a-z]+\b")
FEWEST, MOST = 3, 8
RISKS = ("Normal", "High")
LONGEST_RISK_REASON = 200
LONGEST_TITLE = 30
RESERVED_KEY = "plan"
TICKET_FIELDS = NEEDED["tickets"] + ("Owner",)
EPIC_FIELDS = NEEDED["epics"]


# --- small helpers -----------------------------------------------------------

def epic_number(text):
    found = EPIC_ID.match(str(text))
    if not found:
        raise Stop("Name one epic: /sdlc:plan EPIC-n")
    return int(found.group(1))


def state_path(data, number):
    if not data or "$" in str(data):
        raise Stop("--data must be the plugin's data folder.")
    return Path(data) / "plan" / ("EPIC-%d.json" % number)


def load_state(data, number):
    path = state_path(data, number)
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def save_state(data, state):
    path = state_path(data, state["epic"])
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    replies._save(path, state)


def needs_state(data, number):
    state = load_state(data, number)
    if state is None:
        raise Stop("EPIC-%d has not passed the gate on this machine. Run `plan.py begin EPIC-%d "
                   "--phase read`, then `plan.py gate`." % (number, number))
    return state


def text_property(value):
    """A text property as markdown: Notion returns inline code in it as <code> tags."""
    return plain(re.sub(r"</?(?!code)[a-z][^>]*>", "", str(value or "")))


def headings(lines):
    """The headings of a page or file, in order, as written."""
    found = []
    for line in lines:
        heading = HEADING.match(line)
        if heading:
            found.append(heading.group(1).strip("*: "))
    return found


def contract_problems(lines):
    """What keeps an epic page from being a refined epic, in words. Empty if it is one."""
    present = [h for h in headings(lines) if h.lower() in (c.lower() for c in CONTRACT)]
    missing = [c for c in CONTRACT if c.lower() not in (h.lower() for h in present)]
    problems = []
    if missing:
        problems.append("missing heading%s: %s" % ("s" if len(missing) > 1 else "",
                                                   ", ".join(missing)))
    elif [h.lower() for h in present] != [c.lower() for c in CONTRACT]:
        problems.append("the headings are not in this order: %s" % ", ".join(CONTRACT))
    if not missing:
        for name in CONTRACT[:-1]:
            if not flat(section(lines, name) or ""):
                problems.append("nothing under %s" % name)
        left = " ".join(flat(line) for line in (section(lines, "Open questions") or "").splitlines()
                        if not MARKED.search(flat(line)))
        if left and left.strip(". ").lower() != "none":
            problems.append("Open questions is not empty: %s" % left[:300])
    return problems


def ticket_rows(rows, epic_url):
    epic = page_id(epic_url)
    return [r for r in rows if epic in map(page_id, relation(r.get("Epic")))]


def tkt(row):
    number = replies._number(row.get("Ticket ID"))
    return "TKT-%d" % number if number is not None else row["url"]


def digest(proposal, spec, plan):
    text = json.dumps(proposal, sort_keys=True, ensure_ascii=False) + "\0" + spec + "\0" + plan
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def plan_paths(number):
    folder = "epics/EPIC-%d" % number
    return folder + "/spec.md", folder + "/plan.md"


def read_files(state):
    worktree = Path(state["worktree"])
    texts = []
    for path in plan_paths(state["epic"]):
        file = worktree / path
        if not file.is_file():
            raise Stop("%s does not exist in the plan's worktree %s. Write it first."
                       % (path, worktree))
        texts.append(file.read_text(encoding="utf-8"))
    return texts


# --- begin -------------------------------------------------------------------

def begin(args):
    os.chdir(main_checkout())  # the config of the main checkout, also from inside a worktree
    config = load_config()
    number = epic_number(args.epic)
    state = load_state(args.data, number)
    if args.phase != "read" and state is None:
        raise Stop("EPIC-%d has not passed the gate on this machine. Start with --phase read."
                   % number)
    replies.begin(args.data, args.session, config, "plan", {"epic": number, "phase": args.phase})
    views = {
        "epics": 'Query the epics view (mode "view", page_size 100, filter_properties: %s): %s'
                 % (", ".join(EPIC_FIELDS), config["notion"]["epicsView"]),
        "tickets": 'Query the tickets view (mode "view", page_size 100, filter_properties: %s): %s'
                   % (", ".join(TICKET_FIELDS), config["notion"]["ticketsView"]),
    }
    if args.phase == "read":
        # name the page fetch up front, so the gate does not exit 3 once on every run
        read = [views["epics"], views["tickets"],
                "Then fetch the page of EPIC-%d: its URL is in the epics view's result." % number]
    elif args.phase == "epic":
        read = ["Fetch the epic page: %s" % state["url"]]
    else:
        read = [views["tickets"]]
    return {"epic": "EPIC-%d" % number, "phase": args.phase, "read": read}


def opened(args, phase):
    saved = replies.Replies(args.data, args.session, "plan")
    if saved.details.get("phase") != phase:
        raise Stop("The run open in this session is for the %s step, not %s. Run `plan.py begin "
                   "EPIC-n --phase %s` first." % (saved.details.get("phase"), phase, phase))
    return saved, saved.details["epic"]


def fetched(saved, which, url, what):
    found = saved.page(which, url)
    if found is None:
        raise Need(["Fetch the %s: %s" % (what, url)])
    return found


def epic_tickets(saved, epic_url, epic_properties, after):
    """Every ticket of the epic: from the view, and fetched if the epic links one the view hides."""
    rows = saved.view("tickets", after)
    mine = {page_id(r["url"]): r for r in ticket_rows(rows, epic_url)}
    wanted = []
    for url in relation(epic_properties.get("Tickets")):
        if page_id(url) not in mine:
            found = saved.page("tickets", url)
            if found is None:
                wanted.append("Fetch the ticket page: %s" % url.split("?")[0])
            else:
                mine[page_id(url)] = dict(found[0], url=url.split("?")[0])
    if wanted:
        raise Need(wanted)
    return list(mine.values())


# --- gate --------------------------------------------------------------------

def gate(args):
    saved, number = opened(args, "read")
    config = saved.config
    epics = saved.view("epics", 0)
    row = next((r for r in epics if replies._number(r.get("Epic ID")) == number), None)
    if row is None:
        raise Stop("EPIC-%d is not in the epics view; the view may be filtering it out." % number)
    url = row["url"].split("?")[0]
    properties, content = fetched(saved, "epics", url, "epic page")
    status = str(properties.get("Status") or "")
    if status in ("Done", "Dropped"):
        raise Stop("EPIC-%d is %s. Nothing to plan." % (number, status))
    problems = contract_problems(content)
    if problems:
        raise Stop("EPIC-%d is not refined, so it cannot be planned: %s. Run /sdlc:refine "
                   "EPIC-%d first." % (number, "; ".join(problems), number))
    done_when = text_property(properties.get("Done when"))
    if not done_when:
        raise Stop("EPIC-%d has no Done when. Run /sdlc:refine EPIC-%d first." % (number, number))
    existing = epic_tickets(saved, url, properties, 0)

    root = main_checkout()
    here = origin_repo(root)
    listed = {r["name"].lower(): r for r in config["repos"]}
    if (here or "").lower() not in listed:
        raise Stop("This session is in %s, which is not in .claude/sdlc.json. Run /sdlc:plan from "
                   "a checkout of the repository the spec and plan belong in."
                   % (here or "a repository with no GitHub origin"))
    repo, default = listed[here.lower()]["name"], listed[here.lower()]["defaultBranch"]
    branch = "epic-%d/%s" % (number, RESERVED_KEY)
    folder = config.get("worktrees", ".worktrees")
    worktree = root / folder / ("epic-%d-%s" % (number, RESERVED_KEY))
    # beside the worktree, in the git-ignored folder: a heredoc of JSON is refused by some
    # permission modes, so Claude writes the proposal here with its file tool
    proposal_file = root / folder / ("epic-%d-tickets.json" % number)

    state = load_state(args.data, number)
    if state and Path(state["worktree"]).is_dir():
        if state["repo"].lower() != repo.lower():
            raise Stop("EPIC-%d was planned here in %s; this session is in %s. Ask the user."
                       % (number, state["repo"], repo))
        resumed = True
    else:
        if state:
            raise Stop("EPIC-%d was started on this machine, but its worktree %s is gone. Ask the "
                       "user; to start over, they remove %s."
                       % (number, state["worktree"], state_path(args.data, number)))
        if run(["git", "-C", str(root), "check-ignore", "-q",
                str(Path(folder) / "x")]).returncode != 0:
            raise Stop("The worktree folder %s/ is not ignored by git. Add it to .gitignore "
                       "(or .git/info/exclude) first." % folder)
        if worktree.exists():
            raise Stop("%s already exists. Ask the user." % worktree)
        if run(["git", "-C", str(root), "show-ref", "--verify", "--quiet",
                "refs/heads/" + branch]).returncode == 0:
            raise Stop("The branch %s already exists in this checkout. EPIC-%d may already have "
                       "a plan; ask the user." % (branch, number))
        if git(root, "ls-remote", "--heads", "origin", "refs/heads/" + branch):
            raise Stop("The branch %s already exists on GitHub. EPIC-%d may already have a plan; "
                       "ask the user." % (branch, number))
        tracking = "refs/remotes/origin/" + default
        git(root, "fetch", "-q", "origin", "+refs/heads/%s:%s" % (default, tracking))
        for path in plan_paths(number):
            if run(["git", "-C", str(root), "cat-file", "-e",
                    "%s:%s" % (tracking, path)]).returncode == 0:
                raise Stop("%s already exists on %s. EPIC-%d already has a plan; ask the user."
                           % (path, default, number))
        git(root, "worktree", "add", "-q", "--no-track", "-b", branch, str(worktree), tracking)
        state = {"epic": number, "repo": repo, "default": default, "branch": branch,
                 "worktree": str(worktree), "base": git(worktree, "rev-parse", "HEAD"),
                 "created": [], "unconfirmed": []}
        resumed = False

    state.update(url=url, title=str(properties.get("Epic") or ""), done_when=done_when,
                 proposal_file=str(proposal_file))
    if not state.get("approved"):
        # what the epic held before this plan; frozen once approved, so the plan's own tickets
        # are never mistaken for tickets that were there already
        before = [r for r in existing if page_id(r["url"]) not in state["created"]]
        state.update(existing=[page_id(r["url"]) for r in before],
                     existing_keys=sorted({str(r.get("Key") or "").strip() for r in before} - {""}))
    save_state(args.data, state)
    spec, plan = plan_paths(number)
    return {
        "epic": "EPIC-%d" % number, "title": state["title"], "url": url, "done_when": done_when,
        "repo": repo, "worktree": str(worktree), "branch": branch, "resumed": resumed,
        "spec": spec, "plan": plan, "proposal_file": str(proposal_file), "repos": [r["name"] for r in config["repos"]],
        "runbook_owner": config.get("runbookOwner"), "risk": bool(config.get("risk")),
        "existing_tickets": [{"ticket": tkt(r), "title": r.get("Ticket"), "key": r.get("Key") or "",
                              "status": r.get("Status")} for r in existing],
        "approved": bool(state.get("approved")), "pr": state.get("pr"),
    }


# --- a change to the epic ----------------------------------------------------

def epic_change(args):
    saved, number = opened(args, "epic")
    state = needs_state(args.data, number)
    properties, content = fetched(saved, "epics", state["url"], "epic page")
    if state.get("approved"):
        raise Stop("The plan for EPIC-%d is already approved. Changing the epic now means "
                   "planning again; ask the user." % number)
    what, why = what_and_why(sys.stdin.read(), "epic")
    line = "Changed by /sdlc:plan on %s, agreed by the user: %s Reason: %s" % (
        date.today().isoformat(), what, why)
    saved.save("expect", {"line": line})
    return {"url": state["url"], "line": line, "done_when": state["done_when"],
            "section": "Constraints"}


# --- propose -----------------------------------------------------------------

def text_field(ticket, name):
    value = ticket.get(name)
    if isinstance(value, list):
        value = "\n".join("- %s" % str(v).strip() for v in value if str(v).strip())
    return str(value or "").strip()


def validate(proposal, state, config):
    """The tickets as the script will create them, or Stop naming every problem."""
    if not isinstance(proposal, dict) or not isinstance(proposal.get("tickets"), list):
        raise Stop('Give the tickets on stdin as JSON: {"tickets": [{...}, ...]}')
    listed = {r["name"].lower(): r["name"] for r in config["repos"]}
    taken = {k.lower() for k in state.get("existing_keys", [])}
    problems, tickets, keys = [], [], set()
    for index, given in enumerate(proposal["tickets"], 1):
        if not isinstance(given, dict):
            problems.append("ticket %d is not an object" % index)
            continue
        key = str(given.get("key") or "").strip()
        name = key or "ticket %d" % index
        kind = str(given.get("type") or "Task").strip()
        if kind not in ("Task", "Runbook step"):
            problems.append('%s: type must be "Task" or "Runbook step"' % name)
        if not BRANCH_KEY.fullmatch(key) or len(key) > 40:
            problems.append("%s: key must be short and branch-safe (letters, digits, - and _)"
                            % name)
        elif key.lower() == RESERVED_KEY:
            problems.append('%s: the key "%s" is kept for the plan\'s own branch' % (name, key))
        elif key.lower() in keys:
            problems.append("%s: the key is used twice" % name)
        elif key.lower() in taken:
            problems.append("%s: a ticket of this epic already has this key" % name)
        keys.add(key.lower())
        title = " ".join(str(given.get("title") or "").split())
        if not title:
            problems.append("%s: no title" % name)
        elif any(FILE_LIKE.fullmatch(word.strip(".,;:!?()'\"")) for word in title.split()):
            problems.append("%s: the title names a file; Notion turns file names in a title into "
                            "links. Name the thing instead" % name)
        elif ESCAPE.search(title):
            problems.append("%s: %s" % (name, ESCAPE_HELP))
        elif kind == "Task" and len(title) > LONGEST_TITLE:
            problems.append("%s: the title is %d characters; agent tasks get at most %d"
                            % (name, len(title), LONGEST_TITLE))
        repo = str(given.get("repo") or state["repo"]).strip()
        if repo.lower() not in listed:
            problems.append("%s: repo %s is not in .claude/sdlc.json" % (name, repo))
        fields = TASK_FIELDS if kind == "Task" else RUNBOOK_FIELDS
        texts = {f: text_field(given, f) for f in fields}
        empty = [f for f in fields if not texts[f]]
        if empty:
            problems.append("%s: empty %s" % (name, ", ".join(empty)))
        escaped = [f for f in fields if ESCAPE.search(texts[f])]
        if escaped:
            problems.append("%s: %s has an escape sequence. %s"
                            % (name, ", ".join(escaped), ESCAPE_HELP))
        depends = given.get("depends_on") or []
        if not isinstance(depends, list):
            problems.append("%s: depends_on must be a list of keys or TKT-n" % name)
            depends = []
        hold = str(given.get("hold_until") or "").strip() or None
        if hold and kind != "Task":
            problems.append("%s: only a Task can wait on a hold" % name)
        risk, risk_reason = risk_problems(given, name, kind, config, problems)
        tickets.append({"key": key, "title": title, "type": kind, "repo": listed.get(
            repo.lower(), repo), "depends_on": [str(d).strip() for d in depends],
            "hold_until": hold, "fields": texts, "risk": risk, "risk_reason": risk_reason})
    if problems:
        raise Stop("The proposal has problems:\n- " + "\n- ".join(problems))

    by_key = {t["key"].lower(): t for t in tickets}
    tasks = [t for t in tickets if t["type"] == "Task"]
    if len(tasks) > MOST:
        problems.append("%d agent tasks; an epic gets at most %d. Split the epic with "
                        "/sdlc:refine instead of adding more." % (len(tasks), MOST))
    elif len(tasks) < FEWEST:
        problems.append("%d agent tasks; a plan has at least %d. If the epic is smaller than "
                        "that, it does not need /sdlc:plan." % (len(tasks), FEWEST))
    if any(t["type"] == "Runbook step" for t in tickets) and not config.get("runbookOwner"):
        problems.append('runbook steps need "runbookOwner" in .claude/sdlc.json: the Owner '
                        "value of the person who runs them")
    for t in tickets:
        for dep in t["depends_on"]:
            if TICKET_REF.match(dep):
                continue  # an existing ticket; checked against Notion when creating
            if dep.lower() == t["key"].lower():
                problems.append("%s depends on itself" % t["key"])
            elif dep.lower() not in by_key:
                problems.append("%s depends on %s, which is not a proposed key or a TKT-n"
                                % (t["key"], dep))
        if t["hold_until"]:
            held = by_key.get(t["hold_until"].lower())
            if held is None or held["type"] != "Runbook step":
                problems.append("%s: hold_until must be the key of a proposed runbook step, not %s"
                                % (t["key"], t["hold_until"]))
        no_secrets(t["title"], t.get("risk_reason"), *t["fields"].values())
    if not problems:
        cycle = find_cycle(tickets)
        if cycle:
            problems.append("the dependencies go round in a circle: %s" % " -> ".join(cycle))
    if problems:
        raise Stop("The proposal has problems:\n- " + "\n- ".join(problems))
    return tickets


def risk_problems(given, name, kind, config, problems):
    """The ticket's (risk, risk_reason); what is wrong with them goes into `problems`."""
    risk = given.get("risk")
    reason = str(given.get("risk_reason") or "").strip()
    if not config.get("risk"):
        if risk is not None or reason:
            problems.append('%s: risk is off in .claude/sdlc.json; leave out risk and '
                            'risk_reason' % name)
        return None, None
    if kind != "Task":
        if risk is not None or reason:
            problems.append("%s: a runbook step has no risk" % name)
        return None, None
    if risk not in RISKS:
        problems.append('%s: risk must be Normal or High, not "%s"' % (name, risk or ""))
    elif risk == "Normal":
        if reason:
            problems.append("%s: risk_reason goes only with High" % name)
    elif not reason:
        problems.append("%s: High needs a risk_reason, one line saying why" % name)
    elif "\n" in reason or "\r" in reason:
        problems.append("%s: risk_reason must be one line" % name)
    elif ESCAPE.search(reason):
        problems.append("%s: risk_reason: %s" % (name, ESCAPE_HELP))
    elif len(reason) > LONGEST_RISK_REASON:
        problems.append("%s: risk_reason is %d characters; at most %d"
                        % (name, len(reason), LONGEST_RISK_REASON))
    return (risk if risk in RISKS else None), (reason or None)


def find_cycle(tickets):
    graph = {t["key"].lower(): [d.lower() for d in t["depends_on"] if not TICKET_REF.match(d)]
             for t in tickets}
    names = {t["key"].lower(): t["key"] for t in tickets}
    seen, path = set(), []

    def visit(key):
        if key in path:
            return [names[k] for k in path[path.index(key):]] + [names[key]]
        if key in seen:
            return None
        seen.add(key)
        path.append(key)
        for dep in graph.get(key, []):
            found = visit(dep)
            if found:
                return found
        path.pop()
        return None

    for key in graph:
        found = visit(key)
        if found:
            return found
    return None


def file_problems(state, tickets, spec, plan):
    epic = "EPIC-%d" % state["epic"]
    problems = []
    for name, text, wanted in (("spec.md", spec, SPEC_HEADINGS), ("plan.md", plan, PLAN_HEADINGS)):
        have = {h.lower() for h in headings(text.splitlines())}
        missing = [h for h in wanted if h.lower() not in have]
        if missing:
            problems.append("%s has no heading: %s" % (name, ", ".join(missing)))
        if not re.search(r"\b%s\b" % epic, text):
            problems.append("%s does not name %s" % (name, epic))
    if problems:
        return problems
    lines = plan.splitlines()
    tasks = [t for t in tickets if t["type"] == "Task"]
    runbook = [t for t in tickets if t["type"] == "Runbook step"]
    held = [t for t in tickets if t["hold_until"]]

    def names(text, key):
        return re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(key), flat(text or "")) is not None

    coverage = section(lines, "Coverage") or ""
    rows = [r for r in coverage.splitlines()
            if r.strip().startswith("|") and not re.fullmatch(r"[\s|:-]+", r.strip())]
    if len(rows) < 2:
        problems.append("plan.md's Coverage section has no table from spec items to tickets")
    else:
        keys = [t["key"] for t in tickets]
        for row in rows[1:]:  # the first row is the header
            if not any(names(row, k) for k in keys):
                problems.append("a Coverage row names no ticket key: %s" % row.strip())
    for t in tasks:
        if not names(coverage, t["key"]):
            problems.append("plan.md's Coverage table does not name the task %s" % t["key"])
        if not names(section(lines, "Why each ticket merges alone"), t["key"]):
            problems.append("plan.md does not say why %s can merge alone" % t["key"])
    if runbook:
        text = section(lines, "Runbook")
        if text is None:
            problems.append("plan.md has runbook steps but no Runbook heading")
        else:
            problems += ["plan.md's Runbook section does not name %s" % t["key"]
                         for t in runbook if not names(text, t["key"])]
    if held:
        text = section(lines, "Holds")
        if text is None:
            problems.append("plan.md has held tickets but no Holds heading saying how each hold "
                            "is enforced")
        else:
            problems += ["plan.md's Holds section does not name %s" % t["key"]
                         for t in held if not names(text, t["key"])]
    return problems


def table(tickets, config):
    risk = bool(config.get("risk"))
    lines = ["| Key | Title | Type | Owner | Repo | Status | Depends on | Hold until |"
             + (" Risk |" if risk else ""), "|---" * (9 if risk else 8) + "|"]
    for t in tickets:
        lines.append("| `%s` | %s | %s | %s | %s | %s | %s | %s |%s" % (
            t["key"], t["title"].replace("|", "/"), t["type"], owner(t, config), t["repo"],
            "Ready" if not t["depends_on"] else "Refined (until its dependencies are Done)",
            ", ".join("`%s`" % d for d in t["depends_on"]) or "-",
            "`%s`" % t["hold_until"] if t["hold_until"] else "-",
            " %s |" % (t.get("risk") or "-") if risk else ""))
    return "\n".join(lines)


def owner(ticket, config):
    return "Agent" if ticket["type"] == "Task" else config.get("runbookOwner")


def propose(args):
    number = epic_number(args.epic)
    state = needs_state(args.data, number)
    os.chdir(main_checkout())
    config = load_config()
    if state.get("pr"):
        raise Stop("The plan for EPIC-%d is already approved and its pull request is open (%s). "
                   "Go on to the tickets." % (number, state["pr"]))
    given = "" if sys.stdin.isatty() else sys.stdin.read()
    if not given.strip():
        file = Path(state.get("proposal_file") or "")
        if not file.is_file():
            raise Stop("Write the tickets as JSON to %s first." % file)
        given = file.read_text(encoding="utf-8")
    try:
        proposal = json.loads(given)
    except ValueError as error:
        raise Stop("The proposal is not valid JSON: %s" % error)
    tickets = validate(proposal, state, config)
    spec, plan = read_files(state)
    problems = file_problems(state, tickets, spec, plan)
    if problems:
        raise Stop("Fix spec.md and plan.md first:\n- " + "\n- ".join(problems))
    state["proposal"] = tickets
    state["digest"] = digest(tickets, spec, plan)
    state.pop("approved", None)
    save_state(args.data, state)
    return {"epic": "EPIC-%d" % number, "digest": state["digest"], "table": table(tickets, config),
            "tasks": sum(t["type"] == "Task" for t in tickets),
            "runbook_steps": sum(t["type"] == "Runbook step" for t in tickets)}


def approve(args):
    number = epic_number(args.epic)
    state = needs_state(args.data, number)
    if not state.get("proposal"):
        raise Stop("There is no proposal for EPIC-%d. Run `plan.py propose` first." % number)
    spec, plan = read_files(state)
    if digest(state["proposal"], spec, plan) != state["digest"]:
        raise Stop("spec.md or plan.md changed after the proposal. Run `plan.py propose` again "
                   "and show the user the new table.")
    if args.digest != state["digest"]:
        raise Stop("That is not the digest of the proposal shown (%s). Show the user the table "
                   "from the latest `plan.py propose` and ask again." % state["digest"])
    state["approved"] = {"digest": state["digest"], "at": date.today().isoformat()}
    save_state(args.data, state)
    return {"epic": "EPIC-%d" % number, "approved": state["digest"]}


# --- the pull request --------------------------------------------------------

def pr_body(state, config):
    spec, plan = plan_paths(state["epic"])
    lines = ["## EPIC-%d: %s" % (state["epic"], state["title"]), "",
             "- Spec: `%s`" % spec, "- Plan: `%s`" % plan, "",
             "## Tickets created in Notion when this was approved", "",
             table(state["proposal"], config), "",
             "Opened by /sdlc:plan (sdlc %s) on %s." % (version(), date.today().isoformat()), "",
             "Epic: EPIC-%d" % state["epic"], "Task: %s" % RESERVED_KEY]
    return "\n".join(lines) + "\n"


def open_pr(args):
    number = epic_number(args.epic)
    state = needs_state(args.data, number)
    os.chdir(main_checkout())
    config = load_config()
    if not state.get("approved") or state["approved"]["digest"] != state.get("digest"):
        raise Stop("The proposal for EPIC-%d is not approved. Show the user the table and run "
                   "`plan.py approve DIGEST` only after their yes." % number)
    notes = []
    if not state.get("pr"):
        worktree = Path(state["worktree"])
        if not worktree.is_dir() or git(worktree, "branch", "--show-current") != state["branch"]:
            raise Stop("The worktree %s is gone or not on %s." % (worktree, state["branch"]))
        spec, plan = read_files(state)
        if digest(state["proposal"], spec, plan) != state["digest"]:
            raise Stop("spec.md or plan.md changed after the user approved them. Run `plan.py "
                       "propose` again and ask the user again.")
        paths = plan_paths(number)
        changed = [line[3:] for line in git(worktree, "status", "--porcelain",
                                            "--untracked-files=all").splitlines()]
        others = [p for p in changed if p.strip('"') not in paths]
        if others:
            raise Stop("Only the spec and plan go in this pull request. In %s, undo or remove: %s"
                       % (worktree, ", ".join(others)))
        if changed:
            git(worktree, "add", "--", *paths)
            git(worktree, "commit", "-q", "-m",
                "EPIC-%d: spec and plan\n\nEpic: EPIC-%d\nTask: %s" % (number, number, RESERVED_KEY))
        files = git(worktree, "diff", "--name-only", "%s..HEAD" % state["base"]).splitlines()
        if sorted(files) != sorted(paths):
            raise Stop("The branch %s changes %s; it must change exactly %s."
                       % (state["branch"], ", ".join(files) or "nothing", ", ".join(paths)))
        git(worktree, "push", "-q", "-u", "origin", state["branch"])
        existing = json.loads(gh("pr", "list", "-R", state["repo"], "--head", state["branch"],
                                 "--state", "open", "--json", "url") or "[]")
        if existing:
            url = existing[0]["url"]
            notes.append("A pull request was already open for %s; it was kept." % state["branch"])
        else:
            with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False,
                                             encoding="utf-8") as file:
                file.write(pr_body(state, config))
            try:
                out = gh("pr", "create", "-R", state["repo"], "--base", state["default"],
                         "--head", state["branch"], "--title",
                         "EPIC-%d: spec and plan" % number, "--body-file", file.name)
            finally:
                os.unlink(file.name)
            links = PR_LINK.findall(out)
            if not links:
                raise Stop("gh did not print the pull request's URL:\n%s" % out.strip())
            url = links[-1]
        state["pr"] = url
        save_state(args.data, state)
    return {"epic": "EPIC-%d" % number, "pr": state["pr"], "notes": notes}


# --- the tickets -------------------------------------------------------------

def brief(ticket, state):
    spec, plan = plan_paths(state["epic"])
    where = "" if ticket["repo"].lower() == state["repo"].lower() else " in `%s`" % state["repo"]
    # line by line: a file name at the start of a list item is a word of its own
    f = {name: "\n".join(as_code(line) for line in text.splitlines())
         for name, text in ticket["fields"].items()}
    read_first = ["- `%s`%s" % (spec, where), "- `%s`%s" % (plan, where)]
    if ticket["type"] == "Task":
        merging = f["merging"]
        if ticket["hold_until"]:
            merging += ("\n\nMust not merge until the runbook step `%s` is done; see Hold until."
                        % ticket["hold_until"])
        parts = [("Goal", f["goal"]), ("Epic done when", state["done_when"]),
                 ("Accepted when", f["accepted_when"]), ("Out of scope", f["out_of_scope"]),
                 ("Start from", f["start_from"]), ("Merging", merging),
                 ("Read first", "\n".join(read_first))]
    else:
        parts = [("Goal", f["goal"]), ("Steps", f["steps"]), ("Check", f["check"]),
                 ("Epic done when", state["done_when"]), ("Read first", "\n".join(read_first))]
    body = "\n\n".join("## %s\n%s" % part for part in parts)
    return body + "\n\nPlanned by /sdlc:plan on %s, approved by the user." % state["approved"]["at"]


def properties(ticket, state, config):
    found = {"Ticket": ticket["title"], "Type": ticket["type"], "Owner": owner(ticket, config),
             "Key": ticket["key"], "Repo": ticket["repo"], "Epic": [state["url"]]}
    if ticket["type"] == "Task":
        found["Branch"] = "epic-%d/%s" % (state["epic"], ticket["key"])
    if config.get("risk"):  # off since the proposal was approved: write nothing
        if ticket.get("risk"):
            found["Risk"] = ticket["risk"]
        if ticket.get("risk_reason"):
            found["Risk reason"] = ticket["risk_reason"]
    return found


def harvest(saved, state, data):
    """Keep the pages this run created in the epic's state, so a later run cannot miss them."""
    for record in saved.creates:
        if record["at"] in state.get("seen_creates", []):
            continue
        state.setdefault("seen_creates", []).append(record["at"])
        if record["pages"]:
            state["created"] = sorted(set(state["created"]) | {page_id(p) for p in record["pages"]})
        else:
            sent = state.get("sending") or []
            state["unconfirmed"] = sorted(set(state["unconfirmed"]) | set(sent))
    save_state(data, state)


def landed(saved, state):
    """The epic's planned tickets as Notion holds them now: {key: [rows]}. Reads the tickets view
    (after the last write) and fetches created pages the view does not show yet. A Dropped
    ticket does not count: that is how a ticket created twice is set aside."""
    rows = saved.view("tickets", saved.after_write)
    by_id = {page_id(r["url"]): r for r in ticket_rows(rows, state["url"])}
    wanted = []
    for created in state["created"]:
        if created not in by_id:
            found = saved.page("tickets", "https://app.notion.com/p/%s" % created)
            if found is None:
                wanted.append("Fetch the ticket page: https://app.notion.com/p/%s" % created)
            else:
                by_id[created] = dict(found[0], url="https://app.notion.com/p/%s" % created)
    if wanted:
        raise Need(wanted)
    keys = {t["key"].lower() for t in state["proposal"]}
    existing = set(state.get("existing", []))
    found = {}
    for ident, row in by_id.items():
        key = str(row.get("Key") or "").strip().lower()
        if key in keys and ident not in existing and row.get("Status") != "Dropped":
            found.setdefault(key, []).append(row)
    return found


def approved_state(args, phase):
    saved, number = opened(args, phase)
    state = needs_state(args.data, number)
    if not state.get("approved") or not state.get("pr"):
        raise Stop("EPIC-%d's plan is not approved with its pull request open yet. Run `plan.py "
                   "approve` and `plan.py pr` first." % number)
    harvest(saved, state, args.data)
    return saved, number, state


def create(args):
    saved, number, state = approved_state(args, "create")
    config = saved.config
    if state.get("done"):
        raise Stop("EPIC-%d's tickets were all created and checked on %s. Nothing to create."
                   % (number, state["done"]))
    found = landed(saved, state)
    lost = [k for k in state["unconfirmed"] if k.lower() not in found]
    if lost and not args.unconfirmed_ok:
        raise Stop("An earlier create returned no pages, and these tickets are still not in the "
                   "tickets view: %s. They may yet appear. Wait a minute and run this phase again. "
                   "If they are still missing, ask the user to search Notion for them; only after "
                   "the user says they are not there, run `plan.py create --unconfirmed-ok`."
                   % ", ".join(lost))
    rows = saved.view("tickets", saved.after_write)
    by_number = {replies._number(r.get("Ticket ID")): r for r in rows}
    pages, sending = [], []
    for t in state["proposal"]:
        if t["key"].lower() in found:
            continue
        status = "Ready"
        for dep in t["depends_on"]:
            ref = TICKET_REF.match(dep)
            if not ref:
                status = "Refined"
                continue
            row = by_number.get(int(ref.group(1)))
            if row is None:
                raise Stop("%s depends on %s, which is not in the tickets view." % (t["key"], dep))
            if str(row.get("Status") or "") != "Done":
                status = "Refined"
        page = {"properties": dict(properties(t, state, config), Status=status),
                "content": brief(t, state)}
        pages.append(page)
        sending.append(t["key"])
    state["sending"] = sending
    state["unconfirmed"] = [] if args.unconfirmed_ok else state["unconfirmed"]
    state["statuses"] = dict(state.get("statuses", {}),
                             **{p["properties"]["Key"].lower(): p["properties"]["Status"]
                                for p in pages})
    save_state(args.data, state)
    if not pages:
        return {"epic": "EPIC-%d" % number, "create": None,
                "already": sorted(found), "next": before_link(state)}
    return {
        "epic": "EPIC-%d" % number,
        "create": {"parent": {"type": "data_source_id",
                              "data_source_id": config["notion"]["tickets"][len("collection://"):]},
                   "pages": pages, "allow_async": False},
        "already": sorted(found),
        "next": before_link(state),
    }


def before_link(state):
    return ("Re-read the tickets view and fetch the epic page: %s, then plan.py link"
            % state["url"])


def wanted_links(state, found, by_number):
    """For each planned ticket: the Depends on page ids and the Hold until text it must have."""
    by_key = {k: rows[0] for k, rows in found.items()}
    titles = {t["key"].lower(): t["title"] for t in state["proposal"]}
    links = {}
    for t in state["proposal"]:
        deps = []
        for dep in t["depends_on"]:
            ref = TICKET_REF.match(dep)
            row = by_number.get(int(ref.group(1))) if ref else by_key.get(dep.lower())
            if row is None:
                raise Stop("%s depends on %s, which is not in Notion." % (t["key"], dep))
            deps.append(row["url"].split("?")[0])
        hold = ""
        if t["hold_until"]:
            holder = by_key[t["hold_until"].lower()]
            hold = "%s done: %s" % (tkt(holder), titles[t["hold_until"].lower()])
        links[t["key"].lower()] = {"Depends on": deps, "Hold until": hold}
    return links


def all_landed(state, found):
    missing = [t["key"] for t in state["proposal"] if t["key"].lower() not in found]
    if missing:
        raise Stop("These tickets are not in Notion yet: %s. Run `plan.py create` first."
                   % ", ".join(missing))
    return {k: rows for k, rows in found.items() if len(rows) > 1}


def link(args):
    saved, number, state = approved_state(args, "create")
    found = landed(saved, state)
    twice = all_landed(state, found)
    if twice:
        raise Stop("Some keys were created twice: %s. Run `plan.py check` to see which to drop."
                   % ", ".join(sorted(twice)))
    rows = saved.view("tickets", saved.after_write)
    by_number = {replies._number(r.get("Ticket ID")): r for r in rows}
    updates = []
    for key, want in wanted_links(state, found, by_number).items():
        row = found[key][0]
        have = sorted(map(page_id, relation(row.get("Depends on"))))
        hold = plain(row.get("Hold until"))
        change = {}
        if have != sorted(map(page_id, want["Depends on"])):
            change["Depends on"] = want["Depends on"]
        if hold != want["Hold until"]:
            change["Hold until"] = want["Hold until"]
        if change:
            updates.append({"url": row["url"].split("?")[0], "ticket": tkt(row), "set": change})
    epic_page = saved.page("epics", state["url"])
    if epic_page is None:
        raise Need(["Fetch the epic page: %s" % state["url"]])
    made = [tkt(found[t["key"].lower()][0]) for t in state["proposal"]]
    line = "%s: /sdlc:plan opened %s and created %s." % (
        date.today().isoformat(), state["pr"], ", ".join(made))
    state["log"] = line
    save_state(args.data, state)
    log = None if logged(state, epic_page[1]) else {"url": state["url"], "line": line}
    return {"epic": "EPIC-%d" % number, "updates": updates, "log": log,
            "next": "After these writes, re-read the tickets view and fetch these pages: %s, "
                    "then plan.py check" % ", ".join(
                        [found[t["key"].lower()][0]["url"].split("?")[0] for t in state["proposal"]]
                        + [state["url"]])}


def logged(state, content):
    on_page = flat("\n".join(content))
    return state["pr"] in on_page and "/sdlc:plan" in on_page.replace("\\", "")


def check(args):
    saved = replies.Replies(args.data, args.session, "plan")
    phase = saved.details.get("phase")
    if phase == "epic":
        return check_epic(args, saved)
    saved, number, state = approved_state(args, "create")
    config = saved.config
    found = landed(saved, state)
    twice = all_landed(state, found)
    problems, drop = [], []
    for key, rows in twice.items():
        live = sorted(rows, key=lambda r: replies._number(r.get("Ticket ID")) or 0)
        for extra in live[1:]:
            drop.append({"url": extra["url"].split("?")[0], "ticket": tkt(extra), "key": key,
                         "keep": tkt(live[0]), "set": {"Status": "Dropped"}})
    if drop:
        problems.append("keys created twice: %s" % ", ".join(sorted(twice)))
    found = {k: sorted(rows, key=lambda r: replies._number(r.get("Ticket ID")) or 0)[:1]
             for k, rows in found.items()}
    rows = saved.view("tickets", saved.after_write)
    by_number = {replies._number(r.get("Ticket ID")): r for r in rows}
    links = wanted_links(state, found, by_number)
    wanted, made = [], []
    risk_fields = ("Risk", "Risk reason") if config.get("risk") else ()
    for t in state["proposal"]:
        row = found[t["key"].lower()][0]
        url = row["url"].split("?")[0]
        page = saved.page("tickets", url)
        if page is None:
            wanted.append("Fetch the ticket page: %s" % url)
            continue
        have, content = page
        name = "%s (%s)" % (tkt(row), t["key"])
        sent = properties(t, state, config)
        for field in ("Ticket", "Type", "Owner", "Key", "Repo", "Branch") + risk_fields:
            want = str(sent.get(field) or "")
            if plain(have.get(field)) != want and not (
                    field == "Owner" and replies.relation(have.get(field)) == [want]):
                problems.append('%s: %s is "%s", not "%s"' % (name, field, have.get(field) or "",
                                                              want))
        status = str(have.get("Status") or "")
        planned = state.get("statuses", {}).get(t["key"].lower())
        if planned and status != planned and status not in ("Ready", "In progress", "In review",
                                                            "Held", "Done"):
            problems.append('%s: Status is "%s", not "%s"' % (name, status, planned))
        if page_id(state["url"]) not in map(page_id, relation(have.get("Epic"))):
            problems.append("%s: not linked to EPIC-%d" % (name, state["epic"]))
        want = links[t["key"].lower()]
        if sorted(map(page_id, relation(have.get("Depends on")))) != \
                sorted(map(page_id, want["Depends on"])):
            problems.append("%s: Depends on is not what was planned; run `plan.py link`" % name)
        if plain(have.get("Hold until")) != want["Hold until"]:
            problems.append('%s: Hold until is "%s", not "%s"'
                            % (name, have.get("Hold until") or "", want["Hold until"]))
        if flat(brief(t, state)) not in flat("\n".join(content)):
            problems.append("%s: the page body is not the brief that was approved" % name)
        made.append({"key": t["key"], "ticket": tkt(row), "url": url, "status": status})
    epic_page = saved.page("epics", state["url"])
    if epic_page is None:
        wanted.append("Fetch the epic page: %s" % state["url"])
    if wanted:
        raise Need(wanted)

    log = None
    if not logged(state, epic_page[1]):
        log = {"url": state["url"], "line": state.get("log") or "%s: /sdlc:plan opened %s and "
               "created %s." % (date.today().isoformat(), state["pr"],
                                ", ".join(m["ticket"] for m in made))}
        problems.append("the epic page has no line saying what /sdlc:plan did")
    verified = not problems and not drop
    if verified:
        state["done"] = date.today().isoformat()
        save_state(args.data, state)
    return {"epic": "EPIC-%d" % number, "pr": state["pr"], "tickets": made,
            "verified": verified, "problems": problems, "drop": drop, "log": log}


def check_epic(args, saved):
    number = saved.details["epic"]
    state = needs_state(args.data, number)
    expect = saved.load("expect")
    if expect is None:
        raise Stop("Nothing to check: run `plan.py epic` first.")
    if not saved.writes:
        raise Stop("No write to Notion was saved in this run. If you made one, Claude Code must "
                   "be restarted after installing or updating the plugin, and hooks must be allowed.")
    properties, content = fetched(saved, "epics", state["url"], "epic page")
    problems = ["the epic is no longer refined: %s" % p for p in contract_problems(content)]
    done_when = text_property(properties.get("Done when"))
    if done_when != state["done_when"]:
        problems.append('Done when changed from "%s" to "%s"; it is never reworded without the '
                        "user's yes. Put it back." % (state["done_when"], done_when))
    if flat(expect["line"]) not in flat("\n".join(content)):
        problems.append("the line saying what /sdlc:plan changed is not on the epic page")
    return {"epic": "EPIC-%d" % number, "verified": not problems, "problems": problems}


def end(args):
    try:
        saved = replies.Replies(args.data, args.session, "plan")
        state = load_state(args.data, saved.details["epic"])
        if state:
            harvest(saved, state, args.data)
    except Stop:
        pass
    replies.end(args.data, args.session)
    return {"ended": True}


# --- command line ------------------------------------------------------------

def arguments(argv):
    parser = argparse.ArgumentParser(prog="plan.py")
    commands = parser.add_subparsers(dest="command", required=True)
    with_epic = ("begin", "propose", "approve", "pr")
    for name in ("begin", "gate", "epic", "propose", "approve", "pr", "create", "link", "check",
                 "end"):
        command = commands.add_parser(name)
        command.add_argument("--data", required=True)
        if name in with_epic:
            command.add_argument("epic")
        if name == "approve":
            command.add_argument("digest")
        if name == "begin":
            command.add_argument("--phase", required=True, choices=("read", "epic", "create"))
        if name == "create":
            command.add_argument("--unconfirmed-ok", action="store_true")
        command.add_argument("--session", required=name not in ("propose", "approve", "pr"))
    return parser.parse_args(argv)


def main(argv):
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    args = arguments(argv)
    try:
        result = {"begin": begin, "gate": gate, "epic": epic_change, "propose": propose,
                  "approve": approve, "pr": open_pr, "create": create, "link": link,
                  "check": check, "end": end}[args.command](args)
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
