#!/usr/bin/env python3
"""Work one ticket to an open pull request for /sdlc:implement. Notion is read through the hook.

    implement.py begin TKT-n --phase start|amend|finish   open a run; prints the reads to make
    implement.py begin --phase pick     factory mode: open a run to choose one Ready ticket
    implement.py pick     choose it: lowest Order of the eligible tickets (none, or the daily run
                          cap reached: exit 0, no change)
    implement.py begin TKT-n --phase claim, then claim   print the In progress + Run token write;
                          the token starts with the UTC date of the pick, which is how runs are
                          counted against "dailyRunCap"; `check` then backs off ("backed_off") if
                          Run holds another token
    implement.py begin TKT-n --phase abandon, then abandon   a stop after the claim: print the
                          Refined write (Run keeps its token, so the run still counts) and the one
                          Notion comment (STOP and TO FILE on stdin)
    implement.py start    gate the ticket, make its worktree, print the In progress write
    implement.py amend    a change to the ticket, agreed by the user, on stdin as "What: ..." and "Why: ..."
    implement.py verify TKT-n   run the checks (commands on stdin) at the worktree's commit
    implement.py finish   push, open the pull request (summary on stdin), print the status write
    implement.py check    compare the ticket, fetched again, with the write just made
    implement.py end      close the run; the ticket's state stays for the next phase
    implement.py report   a subagent's last step: RESULT/STOP/TO FILE lines on stdin become
                          <data>/implement/TKT-n.report.json

All take --data <plugin data folder>; all but verify take --session <session id>. A subagent's
session is <session>--TKT-n, which is how report finds the ticket.
Exit codes: 0 ok, 2 stop (write nothing), 3 Notion must first be read as {"need": [...]} says.
A ticket's state between phases is kept in <data>/implement/TKT-n.json.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import subprocess
import sys
import secrets
import tempfile
import time
from datetime import date, datetime, timezone
from pathlib import Path

import replies
from replies import NEEDED, Need, Stop, page_id, relation
from sync_plan import BRANCH_KEY, load_config
from ticket import GITHUB_REMOTE, as_code, flat, no_secrets, unlink

PLUGIN = Path(__file__).resolve().parent.parent
TICKET_ID = re.compile(r"^\s*(?:TKT-)?(\d+)\s*$", re.IGNORECASE)
HEADING = re.compile(r"^\s*#{1,6}\s+(?:\d+\.\s*)?(.*?)\s*$")
IN_REPO = re.compile(r"\s+in\s+`([^`/\s]+/[^`/\s]+)`\s*$")
TICKET_SESSION = re.compile(r"--TKT-(\d+)$")
RESULTS = ("DONE", "REVIEW", "STOP", "RESUME", "REFUSED")
PR_LINK = re.compile(r"https://github\.com/[^/\s]+/[^/\s]+/pull/\d+")
CHECK_TIMEOUT = 30 * 60
TAIL_LINES = 30
TAIL_CHARS = 3000
MOST_SUMMARY = 3000
CLAIM_WAIT = 5  # seconds between the claim's write and the re-read of the ticket
DAILY_RUN_CAP = 3  # factory runs a day, across every repository, when the config sets none
TO_FILE = re.compile(r"^\s*TO FILE:\s*(.+?)\s*$", re.IGNORECASE)


# --- small helpers -----------------------------------------------------------

def run(command, cwd=None, timeout=300):
    try:
        done = subprocess.run(command, cwd=str(cwd) if cwd else None, capture_output=True,
                              encoding="utf-8", timeout=timeout)
    except FileNotFoundError:
        raise Stop("%s is not installed." % command[0])
    except subprocess.TimeoutExpired:
        raise Stop("Timed out: %s" % " ".join(command))
    return done


def git(cwd, *args):
    done = run(["git", "-C", str(cwd), *args])
    if done.returncode != 0:
        raise Stop("git %s failed: %s" % (" ".join(args), done.stderr.strip()))
    return done.stdout.strip()


def gh(*args):
    done = run(["gh", *args], timeout=120)
    if done.returncode != 0:
        raise Stop("gh failed: gh %s\n%s" % (" ".join(args[:2]), done.stderr.strip()))
    return done.stdout


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def today_utc():
    return datetime.now(timezone.utc).date().isoformat()


def run_token():
    """A factory run's claim: the UTC date, a dot, then 16 random hex characters. The date is how
    `pick` counts today's runs from Notion, since a cloud run keeps nothing between runs."""
    return "%s.%s" % (today_utc(), secrets.token_hex(8))


def runs_today(rows):
    """How many tickets hold a run token dated today, in any repository and any status."""
    prefix = today_utc() + "."
    return sum(1 for row in rows if plain(row.get("Run")).startswith(prefix))


def version():
    return json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]


def ticket_number(text):
    found = TICKET_ID.match(str(text))
    if not found:
        raise Stop("Name one ticket: /sdlc:implement TKT-n")
    return int(found.group(1))


def plain(value):
    """A text property as it was written: Notion escapes markdown characters in what it returns
    (GREETING\\_LANG), and turns words like greet.py into links."""
    text = re.sub(r"\[([^\]]*)\]\([^)\s]*\)", r"\1", str(value or ""))
    text = re.sub(r"<code>(.*?)</code>", r"`\1`", text)
    text = re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", text)  # any ASCII punctuation, as CommonMark
    return " ".join(html.unescape(text).split())


def single(value):
    """A select or person value however Notion wraps it: a string, a list, or a list in a string."""
    values = relation(value) if value else []
    return values[0] if len(values) == 1 else ("" if not values else ", ".join(values))


def section(lines, name):
    """The text under a heading of the brief, or None if there is no such heading."""
    found = None
    for line in lines:
        heading = HEADING.match(line)
        if heading:
            if found is not None:
                break
            if heading.group(1).strip("*: ").lower() == name.lower():
                found = []
            continue
        if found is not None:
            found.append(line)
    return "\n".join(found).strip() if found is not None else None


# a brief written by /sdlc:refine or /sdlc:plan ends with this line; below it is the text the
# ticket was filed with, and later a ## Changes log, neither of which is part of the brief
BRIEF_END = re.compile(r"^(Refined by /sdlc:refine|Planned by /sdlc:plan) on \d{4}-\d{2}-\d{2}\b")
INFERRED = re.compile(r"^Inferred:")  # /sdlc:refine's note on how a section was worked out


def brief_section(brief, name):
    """The text under a heading of the brief itself, without refine's Inferred notes."""
    lines = []
    for line in brief.splitlines():
        if BRIEF_END.match(line.strip()):
            break
        if not INFERRED.match(line.strip()):
            lines.append(line)
    return section(lines, name)


def read_first_paths(brief):
    """The brief's Read first paths as (path, repo); repo is None for this ticket's own repo.
    A path in another repository is written `path` in `owner/repo`."""
    # Notion's fetch shows inline code as <code>...</code>; a brief written by hand uses backticks
    text = re.sub(r"</?code>", "`", brief_section(brief, "Read first") or "")
    paths = []
    for line in text.splitlines():
        elsewhere = IN_REPO.search(line)
        repo = elsewhere.group(1) if elsewhere else None
        line = line[:elsewhere.start()] if elsewhere else line
        quoted = re.findall(r"`([^`\s]+)`", line)
        bare = re.sub(r"<[^>]+>", "", line).strip("-*• \t")
        paths += [(path, repo) for path in quoted or ([bare] if bare and " " not in bare else [])]
    return paths


def read_first(brief, worktree):
    return [{"path": path, "exists": (Path(worktree) / path).exists()} if repo is None else
            {"path": path, "repo": repo, "exists": True}  # checked on GitHub at the start
            for path, repo in read_first_paths(brief)]


def unmerged_reading(brief, root, repo, default, config):
    """Read first paths missing from the default branch of the repository that holds them."""
    listed = {r["name"].lower(): r for r in config["repos"]}
    missing = []
    for path, elsewhere in read_first_paths(brief):
        if elsewhere is None or elsewhere.lower() == repo.lower():
            there = run(["git", "-C", str(root), "cat-file", "-e",
                         "refs/remotes/origin/%s:%s" % (default, path)]).returncode == 0
            missing += [] if there else ["%s on %s" % (path, default)]
            continue
        entry = listed.get(elsewhere.lower())
        if entry is None:
            raise Stop("The brief's Read first names %s, which is not in .claude/sdlc.json."
                       % elsewhere)
        done = run(["gh", "api", "repos/%s/contents/%s?ref=%s"
                    % (entry["name"], path, entry["defaultBranch"]), "--silent"], timeout=120)
        if done.returncode != 0:
            missing.append("%s on %s of %s" % (path, entry["defaultBranch"], entry["name"]))
    return missing


# --- the ticket's state, kept between phases ---------------------------------

def state_path(data, number):
    if not data or "$" in str(data):
        raise Stop("--data must be the plugin's data folder.")
    return Path(data) / "implement" / ("TKT-%d.json" % number)


def load_state(data, number):
    path = state_path(data, number)
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def save_state(data, state):
    path = state_path(data, state["number"])
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    replies._save(path, state)


def claim_path(data, number):
    return state_path(data, number).with_name("TKT-%d.claim.json" % number)


def load_claim(data, number):
    """What factory mode picked: {"number", "url", "token"}. It exists from `pick` until the
    claim is lost or the ticket is handed back."""
    path = claim_path(data, number)
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def unlink_claim(data, number):
    try:
        claim_path(data, number).unlink()
    except OSError:
        pass


def agent_task(row, here):
    """A row of the tickets view that an agent may work in the repository `here` (lower case):
    a Task owned by Agent whose Repo is this one. /sdlc:run and factory mode share it."""
    return (row.get("Type") == "Task" and single(row.get("Owner")) == "Agent"
            and str(row.get("Repo") or "").lower() == here)


def order_key(row):
    """Lowest Order first, then lowest Ticket ID; a ticket with no Order comes after all that have one."""
    try:
        order = float(row.get("Order"))
    except (TypeError, ValueError):
        order = None
    return (order is None, order or 0, replies._number(row.get("Ticket ID")) or 0)


# --- where the session is ----------------------------------------------------

def main_checkout():
    """The repository's main folder, also when the session is inside one of its worktrees."""
    common = run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"])
    if common.returncode != 0:
        raise Stop("Run this from inside the ticket's repository.")
    return Path(common.stdout.strip()).parent


def origin_repo(root):
    # the URL as configured, before any insteadOf rewriting
    url = run(["git", "-C", str(root), "config", "--get", "remote.origin.url"]).stdout.strip()
    found = GITHUB_REMOTE.search(url)
    return found.group(1) if found else None


# --- begin -------------------------------------------------------------------

def begin(args):
    os.chdir(main_checkout())  # the config of the main checkout, also from inside a worktree
    config = load_config()
    if args.phase == "pick":
        replies.begin(args.data, args.session, config, "implement", {"factory": True, "phase": "pick"})
        return {"phase": "pick", "read": [
            'Query the tickets view (mode "view", page_size 100, with no property filter, so every '
            'property comes back): %s' % config["notion"]["ticketsView"]]}
    if not args.ticket:
        raise Stop("Name one ticket: implement.py begin TKT-n --phase %s" % args.phase)
    number = ticket_number(args.ticket)
    state = load_state(args.data, number)
    claim = load_claim(args.data, number)
    if args.phase in ("claim", "abandon"):
        if claim is None and (args.phase == "claim" or state is None):
            raise Stop("TKT-%d was not picked or started on this machine. Run `implement.py begin "
                       "--phase pick` and `pick` first." % number)
    elif args.phase != "start" and state is None:
        raise Stop("TKT-%d has not been started on this machine. Run /sdlc:implement TKT-%d first."
                   % (number, number))
    replies.begin(args.data, args.session, config, "implement",
                  {"ticket": number, "phase": args.phase})
    if args.phase == "start":
        read = ['Query the tickets view (mode "view", page_size 100, filter_properties: %s): %s'
                % (", ".join(NEEDED["tickets"]), config["notion"]["ticketsView"]),
                'Query the epics view (mode "view", page_size 100, filter_properties: %s): %s'
                % (", ".join(NEEDED["epics"]), config["notion"]["epicsView"]),
                "Then fetch the page of TKT-%d: its URL is in the tickets view's result." % number]
    else:
        read = ["Fetch the ticket page: %s" % (state or claim)["url"]]
    return {"ticket": "TKT-%d" % number, "phase": args.phase, "read": read}


def opened(args, phase):
    saved = replies.Replies(args.data, args.session, "implement")
    if saved.details.get("phase") != phase:
        raise Stop("The run open in this session is for the %s step, not %s. Run `implement.py "
                   "begin TKT-n --phase %s` first." % (saved.details.get("phase"), phase, phase))
    return saved, saved.details["ticket"]


def fetched_ticket(saved, url):
    found = saved.page("tickets", url)
    if found is None:
        raise Need(["Fetch the ticket page: %s" % url])
    return found


# --- factory: pick, claim, abandon -------------------------------------------

def pick(args):
    """Choose the ticket a factory run works: Ready, a Task owned by Agent, in this repository, every
    dependency Done, from any epic. Nothing is written when there is none."""
    saved = replies.Replies(args.data, args.session, "implement")
    if saved.details.get("phase") != "pick":
        raise Stop("The run open in this session is not a pick. Run `implement.py begin --phase "
                   "pick` first.")
    rows = saved.view("tickets", 0)
    here = (origin_repo(main_checkout()) or "").lower()
    cap = saved.config.get("dailyRunCap", DAILY_RUN_CAP)
    counted = runs_today(rows)
    if counted >= cap:
        return {"picked": None, "reason": "The daily run cap is reached: %d of %d factory runs "
                                          "today (UTC), across every repository." % (counted, cap)}
    by_id = {page_id(r["url"]): r for r in rows}
    eligible = []
    for row in rows:
        if row.get("Status") != "Ready" or not agent_task(row, here):
            continue
        # a dependency that is not in the view cannot be shown Done
        if any((by_id.get(page_id(url)) or {}).get("Status") != "Done"
               for url in relation(row.get("Depends on"))):
            continue
        eligible.append(row)
    if not eligible:
        return {"picked": None, "reason": "No Ready Task owned by Agent in %s has every dependency "
                                           "Done." % (here or "this repository")}
    row = min(eligible, key=order_key)
    number = replies._number(row.get("Ticket ID"))
    url = row["url"].split("?")[0]
    path = claim_path(args.data, number)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    replies._save(path, {"number": number, "url": url, "token": run_token()})
    return {"picked": "TKT-%d" % number, "url": url}


def claim(args):
    """Print the write that claims the picked ticket. `check` then reads the ticket again."""
    saved, number = opened(args, "claim")
    picked = load_claim(args.data, number)
    properties, _ = fetched_ticket(saved, picked["url"])
    status = str(properties.get("Status") or "")
    if status != "Ready":
        unlink_claim(args.data, number)
        raise Stop("TKT-%d is %s, not Ready. Nothing was claimed." % (number, status or "without a status"))
    saved.save("expect", {"Status": "In progress", "Run": picked["token"]})
    return {"ticket": "TKT-%d" % number,
            "update": {"url": picked["url"], "set": {"Status": "In progress", "Run": picked["token"]}},
            "wait_seconds": CLAIM_WAIT}


def abandon(args):
    """A factory run stopped after the claim: print the write that hands the ticket back to Refined
    (never Ready), and the one comment that says why. Run keeps the token: the run used the day's
    usage all the same, so it still counts against the daily run cap."""
    saved, number = opened(args, "abandon")
    state, picked = load_state(args.data, number), load_claim(args.data, number)
    url = (state or picked)["url"]
    properties, _ = fetched_ticket(saved, url)
    status = str(properties.get("Status") or "")
    if status != "In progress":
        raise Stop("TKT-%d is %s, not In progress, so there is nothing to hand back." % (number, status))
    found = report_lines(sys.stdin.read())
    stop = " ".join(" ".join(found["STOP"]).split())
    if not stop:
        raise Stop("Give a line \"STOP: <the problem; amend, split or send back; your recommendation>\" "
                   "on stdin.")
    to_file = [line for line in found["TO FILE"] if line]
    no_secrets(stop, *to_file)
    text = "sdlc factory run stopped on TKT-%d at %s.\n\nSTOP: %s" % (number, now(), stop)
    if to_file:
        text += "\n\nTO FILE:\n" + "\n".join("- " + line for line in to_file)
    text += "\n\nThe ticket is back in Refined; nobody has set it Ready again."
    saved.save("expect", {"Status": "Refined"})
    # the claim file stays until `check` has read the ticket back: it holds the ticket's URL
    return {"ticket": "TKT-%d" % number,
            "update": {"url": url, "set": {"Status": "Refined"}},
            "comment": {"url": url, "text": text}}


# --- start -------------------------------------------------------------------

def start(args):
    saved, number = opened(args, "start")
    config = saved.config
    views, wanted = {}, []
    for which in ("tickets", "epics"):
        try:
            views[which] = saved.view(which, 0)
        except Need as need:
            wanted += need.reads
    if wanted:
        raise Need(wanted)
    rows = views["tickets"]
    row = next((r for r in rows if replies._number(r.get("Ticket ID")) == number), None)
    if row is None:
        raise Stop("TKT-%d is not in the tickets view." % number)
    url = row["url"].split("?")[0]
    properties, content = fetched_ticket(saved, url)
    brief = unlink("\n".join(content))
    name = "TKT-%d" % number
    state = load_state(args.data, number)
    status = str(properties.get("Status") or "")

    if state and state.get("pr"):
        raise Stop("%s already has a pull request (%s). Run the finish step, or /sdlc:sync."
                   % (name, state["pr"]))
    if str(properties.get("Type") or "") != "Task":
        raise Stop("%s is a %s, not a Task. A person runs those; this command never does."
                   % (name, properties.get("Type") or "ticket with no Type"))
    if "Owner" not in properties:
        raise Stop("%s has no Owner field. Add Owner (Agent, or a person) to the tickets database."
                   % name)
    owner = single(properties.get("Owner"))
    if owner != "Agent":
        raise Stop("%s is owned by %s, not Agent." % (name, owner or "nobody"))
    picked = load_claim(args.data, number)
    claimed = False
    if picked and not state and status == "In progress":
        # a factory run that claimed this ticket: it must still hold the claim
        if str(properties.get("Run") or "").strip() != picked["token"]:
            raise Stop("%s is held by another run, not this one (its Run is not this run's token). "
                       "Back off; change nothing." % name)
        claimed = True
    allowed = ("Ready", "In progress") if state or claimed else ("Ready",)
    if status not in allowed:
        raise Stop("%s is %s, not Ready." % (name, status or "without a status"))

    epics = relation(properties.get("Epic"))
    if len(epics) != 1:
        raise Stop("%s is not linked to an epic (or to more than one), so it has no branch name."
                   % name)
    epic_row = next((r for r in views["epics"] if page_id(r["url"]) == page_id(epics[0])), None)
    if epic_row is None:
        raise Stop("%s's epic is not in the epics view." % name)
    epic = replies._number(epic_row.get("Epic ID"))
    if str(epic_row.get("Status") or "") in ("Done", "Dropped"):
        raise Stop("EPIC-%d is %s. Nothing was started." % (epic, epic_row.get("Status")))

    key = str(properties.get("Key") or "").strip()
    if not BRANCH_KEY.fullmatch(key):
        raise Stop("%s has no valid Key, so it has no branch name. Give it a short key "
                   "(letters, digits, - and _)." % name)
    twins = ["TKT-%s" % replies._number(r.get("Ticket ID")) for r in rows
             if page_id(r["url"]) != page_id(url) and str(r.get("Key") or "").strip() == key
             and page_id(epics[0]) in map(page_id, relation(r.get("Epic")))]
    if twins:
        raise Stop("%s also has the key %r in EPIC-%d. Keys must be unique within an epic."
                   % (", ".join(twins), key, epic))

    repo = str(properties.get("Repo") or "")
    listed = {r["name"].lower(): r for r in config["repos"]}
    if repo.lower() not in listed:
        raise Stop("%s's Repo (%s) is not in .claude/sdlc.json." % (name, repo or "empty"))
    repo, default = listed[repo.lower()]["name"], listed[repo.lower()]["defaultBranch"]
    root = main_checkout()
    here = origin_repo(root)
    if (here or "").lower() != repo.lower():
        raise Stop("%s is in %s, but this session is in %s. Run it from a checkout of %s."
                   % (name, repo, here or "a repository with no GitHub origin", repo))

    by_id = {page_id(r["url"]): r for r in rows}
    blocked, missing = [], []
    for dep_url in relation(properties.get("Depends on")):
        dep = by_id.get(page_id(dep_url))
        if dep is None:
            found = saved.page("tickets", dep_url)
            if found is None:
                missing.append("Fetch the ticket page: %s" % dep_url.split("?")[0])
                continue
            dep = found[0]
        if dep.get("Status") != "Done":
            blocked.append("TKT-%s is %s" % (replies._number(dep.get("Ticket ID")),
                                             dep.get("Status") or "without a status"))
    if missing:
        raise Need(missing)
    if blocked:
        raise Stop("%s waits on its dependencies: %s." % (name, "; ".join(blocked)))

    branch = "epic-%d/%s" % (epic, key)
    folder = config.get("worktrees", ".worktrees")
    worktree = root / folder / ("epic-%d-%s" % (epic, key))
    hold = plain(properties.get("Hold until")) or None

    if state:
        if state["repo"].lower() != repo.lower() or state["branch"] != branch:
            raise Stop("%s was started here as %s in %s; it is now %s in %s. Ask the user."
                       % (name, state["branch"], state["repo"], branch, repo))
        worktree = Path(state["worktree"])
        if not worktree.is_dir() or git(worktree, "branch", "--show-current") != branch:
            raise Stop("%s was started on this machine, but its worktree %s is gone or not on %s. "
                       "Ask the user; to start over, they remove %s."
                       % (name, worktree, branch, state_path(args.data, number)))
        resumed = True
    else:
        if run(["git", "-C", str(root), "check-ignore", "-q",
                str(Path(folder) / "x")]).returncode != 0:
            raise Stop("The worktree folder %s/ is not ignored by git. Add it to .gitignore "
                       "(or .git/info/exclude) first." % folder)
        if worktree.exists():
            raise Stop("%s already exists. Ask the user." % worktree)
        if run(["git", "-C", str(root), "show-ref", "--verify", "--quiet",
                "refs/heads/" + branch]).returncode == 0:
            raise Stop("The branch %s already exists in this checkout. Someone may have started "
                       "%s; ask the user." % (branch, name))
        if git(root, "ls-remote", "--heads", "origin", "refs/heads/" + branch):
            raise Stop("The branch %s already exists on GitHub. Someone may have started %s; "
                       "ask the user." % (branch, name))
        tracking = "refs/remotes/origin/" + default
        # Parallel starts (/sdlc:run) share this checkout. Two fetches at once can fail on the
        # ref lock, so the fetch and the worktree are made one start at a time.
        with replies.exclusive(state_path(args.data, number).parent):
            git(root, "fetch", "-q", "origin", "+refs/heads/%s:%s" % (default, tracking))
            missing = unmerged_reading(brief, root, repo, default, config)
            if missing:
                raise Stop("%s's Read first is not merged yet: %s. If it is the spec or plan of "
                           "EPIC-%d, its pull request must be merged before this ticket starts."
                           % (name, "; ".join(missing), epic))
            git(root, "worktree", "add", "-q", "--no-track", "-b", branch, str(worktree), tracking)
            state = {
                "number": number, "url": url, "title": plain(properties.get("Ticket")),
                "epic": epic, "key": key, "repo": repo, "default": default, "branch": branch,
                "worktree": str(worktree), "base": git(worktree, "rev-parse", "HEAD"),
                "brief": brief, "first_brief": brief, "read_at": now(), "amendments": [],
            }
            save_state(args.data, state)
        resumed = False

    update = None
    if status != "In progress" or str(properties.get("Branch") or "") != branch:
        update = {"url": url, "set": {"Status": "In progress", "Branch": branch}}
    saved.save("expect", {"Status": "In progress", "Branch": branch})
    return {
        "ticket": name, "epic": "EPIC-%d" % epic, "title": state["title"], "repo": repo,
        "branch": branch, "worktree": str(worktree), "resumed": resumed, "hold": hold,
        "brief": state["brief"], "read_first": read_first(state["brief"], worktree),
        "update": update,
    }


# --- amend -------------------------------------------------------------------

def what_and_why(text, thing):
    """A change agreed by the user, given as two lines, "What: ..." then "Why: ...".

    Plain lines, not JSON: Claude Code refuses a shell command holding a JSON heredoc.
    A line may wrap; each part is folded to one line.
    """
    asked = re.match(r"\s*What:\s*(.*?)\s*\n\s*Why:\s*(.*?)\s*$", text,
                     re.DOTALL | re.IGNORECASE)
    what, why = (" ".join(g.split()) for g in asked.groups()) if asked else ("", "")
    if not what or not why:
        raise Stop("Give the change on stdin as two lines: \"What: <what changes in the %s>\" "
                   "and \"Why: <the reason>\"." % thing)
    no_secrets(what, why)
    return what, why


def amend(args):
    saved, number = opened(args, "amend")
    state = load_state(args.data, number)
    if state.get("pr"):
        raise Stop("TKT-%d already has a pull request; change it there, not the ticket." % number)
    _, content = fetched_ticket(saved, state["url"])
    what, why = what_and_why(sys.stdin.read(), "ticket")
    # file names in backticks: Notion turns a bare spec.md into a link to http://spec.md
    line = "- %s: %s Reason: %s (/sdlc:implement, agreed by the user)" % (
        date.today().isoformat(), as_code(what), as_code(why))
    has_heading = any((HEADING.match(l) or [None, ""])[1].strip("*: ").lower() == "changes"
                      for l in content)
    saved.save("expect", {"line": line, "what": what, "why": why})
    return {"url": state["url"], "heading": "## Changes", "has_heading": has_heading, "line": line}


# --- verify ------------------------------------------------------------------

def verify(args):
    number = ticket_number(args.ticket)
    state = load_state(args.data, number)
    if state is None:
        raise Stop("TKT-%d has not been started on this machine." % number)
    worktree = Path(state["worktree"])
    if not worktree.is_dir():
        raise Stop("The worktree %s is gone." % worktree)
    dirty = git(worktree, "status", "--porcelain")
    if dirty:
        raise Stop("The checks must run on exactly the commit. In %s, commit, delete or git-ignore "
                   "first:\n%s" % (worktree, dirty))
    commands = [line.strip() for line in sys.stdin.read().splitlines()
                if line.strip() and not line.strip().startswith("#")]
    if not commands:
        raise Stop("Give the check commands on stdin, one per line: the tests the brief's "
                   "Accepted when names.")
    commit = git(worktree, "rev-parse", "HEAD")
    notes = []
    results = [dict(command=command, **run_check(command, worktree)) for command in commands]
    moved = git(worktree, "rev-parse", "HEAD") != commit
    if moved:
        notes.append("The commit changed while the checks ran.")
    clean_up(worktree, notes)
    # A check that passes before the work proves nothing about it, so each one also runs at the
    # start commit, once per command (the start never changes).
    at_start = state.setdefault("at_start", {})
    missing = [command for command in commands if command not in at_start]
    if missing and not moved:
        git(worktree, "checkout", "-q", "--detach", state["base"])
        try:
            for command in missing:
                at_start[command] = run_check(command, worktree)["exit"]
            clean_up(worktree, notes)
        finally:
            git(worktree, "checkout", "-q", state["branch"])
        save_state(args.data, state)
    for result in results:
        result["at_start"] = at_start.get(result["command"])
    shows_work = any(r["at_start"] not in (None, 0) for r in results)
    if not moved and not shows_work:
        notes.append("Every check also passes at the start commit %s, before any of this work, so "
                     "none of them shows the work. Add the check that fails without the work and "
                     "passes with it, such as the new test the brief's Accepted when names. If the "
                     "brief names no such check, stop and report: the brief needs one."
                     % state["base"][:12])
    passed = not moved and shows_work and all(r["exit"] == 0 for r in results)
    state["verify"] = {"commit": commit, "at": now(), "passed": passed, "results": results}
    save_state(args.data, state)
    return {"commit": commit, "passed": passed, "notes": notes,
            "results": [{"command": r["command"], "exit": r["exit"], "at_start": r["at_start"]}
                        for r in results]}


def run_check(command, worktree):
    try:
        done = subprocess.run(["bash", "-c", command], cwd=str(worktree), capture_output=True,
                              encoding="utf-8", errors="replace", timeout=CHECK_TIMEOUT)
        code, output = done.returncode, done.stdout + done.stderr
    except subprocess.TimeoutExpired:
        code, output = -1, "timed out after %d seconds" % CHECK_TIMEOUT
    return {"exit": code, "tail": "\n".join(output.rstrip().splitlines()[-TAIL_LINES:])[-TAIL_CHARS:]}


def clean_up(worktree, notes):
    """The tree was clean before the checks, so every untracked file now is one they made."""
    left = git(worktree, "clean", "-fd", "--dry-run")
    if left:
        git(worktree, "clean", "-fdq")
        notes.append("Removed what the checks left in the worktree: %s"
                     % ", ".join(line.replace("Would remove ", "") for line in left.splitlines()))


# --- finish ------------------------------------------------------------------

def pr_body(state, summary, changed, to_file=()):
    lines = ["## Brief, as read from Notion",
             "Read at %s from TKT-%d (%s). Notion has no review gate, so this is the brief the "
             "work was done against." % (state["read_at"], state["number"], state["url"]),
             "", state["brief"], ""]
    if changed:
        lines += ["## Note", "The brief changed in Notion after it was read. The copy above is "
                  "the one this work follows; see the ticket for the current text.", ""]
    # amendments need no section of their own: the brief above holds the ticket's ## Changes
    first = brief_section(state["first_brief"], "Accepted when")
    latest = brief_section(state["brief"], "Accepted when")
    if flat(first or "") != flat(latest or ""):
        lines += ["## Acceptance changed", "When work started, Accepted when said:", "",
                  first or "(nothing)", "", "It now says what the brief above shows.", ""]
    lines += ["## What was done", summary, ""]
    if to_file:
        lines += ["## To file", "New work found along the way, left for a ticket:"]
        lines += ["- " + line for line in to_file] + [""]
    lines += ["## Verification",
              "At commit `%s` (%s):" % (state["verify"]["commit"][:12], state["verify"]["at"])]
    for result in state["verify"]["results"]:
        start = result.get("at_start")
        lines += ["", "- `%s`: exit %d%s" % (result["command"], result["exit"],
                                             "" if start is None else
                                             " (at the start commit: exit %d)" % start), "",
                  "~~~", result["tail"] or "(no output)", "~~~"]
    lines += ["", "Opened by /sdlc:implement (sdlc %s) on %s." % (version(), date.today().isoformat()),
              "", "Epic: EPIC-%d" % state["epic"], "Ticket: TKT-%d" % state["number"],
              "Task: %s" % state["key"]]
    return "\n".join(lines) + "\n"


def finish(args):
    saved, number = opened(args, "finish")
    state = load_state(args.data, number)
    properties, content = fetched_ticket(saved, state["url"])
    status = str(properties.get("Status") or "")
    hold = plain(properties.get("Hold until")) or None
    notes = []

    if state.get("pr"):
        if status not in ("In progress", "Held", "In review"):
            raise Stop("TKT-%d is %s; its pull request is %s. Ask the user."
                       % (number, status, state["pr"]))
        target = state["target"]
    else:
        if status != "In progress":
            raise Stop("TKT-%d is %s, not In progress. Someone changed it; ask the user."
                       % (number, status or "without a status"))
        text = sys.stdin.read()
        to_file = [m.group(1) for m in map(TO_FILE.match, text.splitlines()) if m]
        summary = "\n".join(l for l in text.splitlines() if not TO_FILE.match(l)).strip()
        if not summary:
            raise Stop("Give a short account of what was done on stdin.")
        if len(summary) > MOST_SUMMARY:
            raise Stop("Keep the account under %d characters." % MOST_SUMMARY)
        worktree = Path(state["worktree"])
        if not worktree.is_dir() or git(worktree, "branch", "--show-current") != state["branch"]:
            raise Stop("The worktree %s is gone or not on %s." % (worktree, state["branch"]))
        # untracked files are not pushed: the checks ran on a tree equal to the commit, and
        # what they leave behind (caches, reports) changes nothing in the pull request
        changed = git(worktree, "status", "--porcelain", "--untracked-files=no")
        if changed:
            raise Stop("Commit or undo these changes in %s first:\n%s" % (worktree, changed))
        left = git(worktree, "status", "--porcelain", "--untracked-files=normal")
        left = [line[3:] for line in left.splitlines() if line.startswith("??")]
        if left:
            notes.append("Not in the pull request (untracked in the worktree): %s"
                         % ", ".join(left))
        head = git(worktree, "rev-parse", "HEAD")
        if git(worktree, "rev-list", "--count", "%s..HEAD" % state["base"]) == "0":
            raise Stop("The branch has no commits; there is nothing to open a pull request for.")
        checked = state.get("verify")
        if not checked or checked["commit"] != head:
            raise Stop("The checks have not run at the current commit. Run `implement.py verify` "
                       "again.")
        if not checked["passed"]:
            raise Stop("The last checks did not pass. Fix the code, or stop and report.")
        no_secrets(summary, *to_file, *(r["tail"] for r in checked["results"]))

        changed = flat("\n".join(content)) != flat(state["brief"])
        if changed:
            notes.append("The brief changed in Notion after it was read; the pull request says so.")
        title = state["title"] if not hold else "HOLD until %s: %s" % (hold, state["title"])
        body = pr_body(state, summary, changed, to_file)

        git(worktree, "push", "-q", "-u", "origin", state["branch"])
        existing = json.loads(gh("pr", "list", "-R", state["repo"], "--head", state["branch"],
                                 "--state", "open", "--json", "url,isDraft") or "[]")
        if existing:
            url, draft = existing[0]["url"], bool(existing[0].get("isDraft"))
            notes.append("A pull request was already open for %s; it was kept, not opened again."
                         % state["branch"])
            if hold and not draft:
                notes.append("The ticket has a hold, but that pull request is not a draft. "
                             "Mark it as a draft by hand.")
        else:
            with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False,
                                             encoding="utf-8") as file:
                file.write(body)
            try:
                command = ["pr", "create", "-R", state["repo"], "--base", state["default"],
                           "--head", state["branch"], "--title", title, "--body-file", file.name]
                out = gh(*(command + (["--draft"] if hold else [])))
            finally:
                os.unlink(file.name)
            links = PR_LINK.findall(out)
            if not links:
                raise Stop("gh did not print the pull request's URL:\n%s" % out.strip())
            url, draft = links[-1], bool(hold)
        target = "Held" if hold else "In review"
        state.update(pr=url, draft=draft, target=target, summary=summary, notes=notes,
                     to_file=to_file)
        save_state(args.data, state)

    saved.save("expect", {"Status": target, "PR": state["pr"]})
    update = None
    if status != target or str(properties.get("PR") or "") != state["pr"]:
        update = {"url": state["url"], "set": {"Status": target, "PR": state["pr"]}}
    return {"ticket": "TKT-%d" % number, "pr": state["pr"], "draft": state["draft"],
            "update": update, "notes": notes}


# --- check -------------------------------------------------------------------

def check(args):
    saved = replies.Replies(args.data, args.session, "implement")
    number, phase = saved.details["ticket"], saved.details["phase"]
    expect = saved.load("expect")
    if expect is None:
        raise Stop("Nothing to check: run the %s step first." % phase)
    if not saved.writes:
        raise Stop("No write to Notion was saved in this run. If you made one, Claude Code must "
                   "be restarted after installing or updating the plugin, and hooks must be allowed.")
    state = load_state(args.data, number)
    properties, content = fetched_ticket(saved, (state or load_claim(args.data, number))["url"])
    problems = []
    if phase == "claim":
        held = str(properties.get("Run") or "").strip()
        if held and held != expect["Run"]:
            # another run wrote its token after ours: it owns the ticket, and this run changes nothing more
            unlink_claim(args.data, number)
            return {"verified": False, "backed_off": True,
                    "problems": ["Run holds another run's token: TKT-%d was claimed by someone else. "
                                 "Back off and change nothing." % number]}
    if phase == "amend":
        if flat(expect["line"]) not in flat("\n".join(content)):
            problems.append("the Changes line is not on the ticket")
        else:
            state["brief"] = unlink("\n".join(content))
            state["read_at"] = now()
            state["amendments"].append({"line": expect["line"], "what": expect["what"],
                                        "why": expect["why"]})
            save_state(args.data, state)
    else:
        for name, wanted in expect.items():
            if str(properties.get(name) or "") != wanted:
                problems.append('%s is "%s", not "%s"' % (name, properties.get(name) or "", wanted))
    if phase == "abandon" and not problems:
        unlink_claim(args.data, number)
    return {"verified": not problems, "problems": problems}


# --- report ------------------------------------------------------------------

def report_ticket(data, session):
    """The ticket a report is about: the one in the session's name (a subagent's session is
    <session>--TKT-n, and `end` has already closed that run), or else the open run's."""
    named = TICKET_SESSION.search(session or "")
    if named:
        return int(named.group(1))
    try:
        folder = replies.run_folder(data, session)
        details = json.loads((folder / "run.json").read_text(encoding="utf-8")).get("details") or {}
        return int(details["ticket"])
    except (OSError, ValueError, KeyError, TypeError):
        raise Stop("No ticket to report on: the session is not <session>--TKT-n and no ticket run "
                   "is open.")


def report_lines(text):
    """RESULT, STOP and TO FILE from the report's stdin. A STOP or TO FILE that wraps over several
    lines keeps them all: a line with no label, straight after one, continues it. A blank line ends
    that. Any other line is ignored, and so is anything after RESULT."""
    found = {"RESULT": [], "STOP": [], "TO FILE": []}
    last = None  # the list whose newest entry a plain line continues
    for line in text.splitlines():
        label, colon, rest = line.partition(":")
        name = label.strip().upper() if colon else None
        if name in found:
            found[name].append(" ".join(rest.split()))
            last = found[name] if name != "RESULT" else None
        elif last is not None and line.strip():
            last[-1] += "\n" + " ".join(line.split())
        else:
            last = None
    return found


def report(args):
    number = report_ticket(args.data, args.session)
    state = load_state(args.data, number)
    found = report_lines(sys.stdin.read())
    result = found["RESULT"][0].upper() if len(found["RESULT"]) == 1 else None
    if result not in RESULTS:
        raise Stop("Give one line \"RESULT: <result>\" on stdin, with the result one of %s."
                   % ", ".join(RESULTS))
    stop = " ".join(line for line in found["STOP"] if line) or None
    if result == "STOP" and not stop:
        raise Stop("RESULT: STOP needs a line \"STOP: <the problem; amend, split or send back; "
                   "your recommendation>\".")
    if result == "REFUSED" and not stop:
        raise Stop("RESULT: REFUSED needs a line \"STOP: <the refusal's message, word for word>\".")
    if state is None:
        # `start` refusing the first time leaves no state; only that report can do without it
        if result != "REFUSED":
            raise Stop("TKT-%d has not been started on this machine." % number)
        state = {}
    if result == "DONE" and not state.get("pr"):
        raise Stop("RESULT: DONE needs a pull request, and TKT-%d has none. Run the finish step."
                   % number)
    verified = state.get("verify") or {}
    if result == "REVIEW":
        worktree = Path(state["worktree"])
        if not worktree.is_dir() or not verified.get("passed") \
                or verified.get("commit") != git(worktree, "rev-parse", "HEAD"):
            raise Stop("RESULT: REVIEW needs checks that passed at the current commit. Run "
                       "`implement.py verify` again.")
    record = {
        "ticket": "TKT-%d" % number, "result": result, "status": state.get("target"),
        "pr": state.get("pr"),
        "checks": [{"command": r["command"], "exit": r["exit"]} for r in verified.get("results", [])],
        "notes": state.get("notes", []), "stop": stop,
        "to_file": [line for line in found["TO FILE"] if line], "at": time.time_ns(),
    }
    path = state_path(args.data, number).with_name("TKT-%d.report.json" % number)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)  # no state yet after a first refusal
    replies._save(path, record)
    return {"reported": record["ticket"], "result": result}


# --- command line ------------------------------------------------------------

def arguments(argv):
    parser = argparse.ArgumentParser(prog="implement.py")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("begin", "start", "amend", "verify", "finish", "check", "end", "report", "pick",
                 "claim", "abandon"):
        command = commands.add_parser(name)
        command.add_argument("--data", required=True)
        if name == "verify":
            command.add_argument("ticket")
        if name == "begin":
            command.add_argument("ticket", nargs="?")
            command.add_argument("--phase", required=True,
                                 choices=("start", "amend", "finish", "pick", "claim", "abandon"))
        command.add_argument("--session", required=name != "verify")
    return parser.parse_args(argv)


def main(argv):
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    args = arguments(argv)
    try:
        if args.command == "end":
            replies.end(args.data, args.session)
            result = {"ended": True}
        else:
            result = {"begin": begin, "start": start, "amend": amend, "verify": verify,
                      "finish": finish, "check": check, "report": report, "pick": pick,
                      "claim": claim, "abandon": abandon}[args.command](args)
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
