#!/usr/bin/env python3
"""Refine one epic or one ticket for /sdlc:refine. Notion is read through the hook.

    refine.py begin EPIC-n|TKT-n --phase read|write   open a run; prints the reads to make
    refine.py gather    gate the epic or ticket, keep a snapshot, say where to read in the repo
    refine.py propose EPIC-n --kind done_when|split   the change on stdin; prints a code to approve
    refine.py draft [--key K]   the sections on stdin as markdown; prints the exact Notion writes
    refine.py check     compare the page, fetched again, with the writes just made; when verified
                        and "explainer" is on, also print the facts the explainer page may use
    refine.py published EPIC-n|TKT-n --slug S   keep the explainer page's slug, to republish it
    refine.py end       close the run; the snapshot stays for the write phase

All take --data <plugin data folder> and --session <session id>.
Exit codes: 0 ok, 2 stop (write nothing), 3 Notion must first be read as {"need": [...]} says.
A Done when change or a split is written only after the user typed "yes <code>": the approval
hook (approval.py) records that, never the model.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
import time
from datetime import date
from pathlib import Path

import replies
from approval import PROPOSAL_LASTS, folder as refine_folder, save as save_file
from implement import HEADING, main_checkout, origin_repo, read_first, run, single
from implement import plain as as_written
from replies import NEEDED, Need, Stop, page_id, relation
from sync_plan import BRANCH_KEY, load_config
from ticket import as_code, flat, no_secrets, unlink

EPIC_HEADINGS = ["Problem", "Wanted outcome", "Constraints", "What already exists", "Open questions"]
BRIEF_HEADINGS = ["Goal", "Epic done when", "Accepted when", "Out of scope", "Start from",
                  "Merging", "Read first"]
NOT_INFERRED = {"Open questions"}  # holds only the questions, or the word None
TRAILER = "Refined by /sdlc:refine on %s."
TRAILER_SEEN = re.compile(r"^Refined by /sdlc:refine on \d{4}-\d{2}-\d{2}\.?$")
TARGET = re.compile(r"^\s*(EPIC|TKT)-(\d+)\s*$", re.IGNORECASE)
CLOSED = ("Done", "Dropped")
MOST_SECTION = 4000
MOST_TITLE = 100
CODE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
SLUG = re.compile(r"[A-Za-z0-9_-]{6,64}")


# --- small helpers -----------------------------------------------------------

def today():
    return date.today().isoformat()


def target(text):
    found = TARGET.match(str(text))
    if not found:
        raise Stop("Name one epic or one ticket: /sdlc:refine EPIC-n, or /sdlc:refine TKT-n")
    return ("epic" if found.group(1).upper() == "EPIC" else "ticket"), int(found.group(2))


def label(kind, number):
    return ("EPIC-%d" if kind == "epic" else "TKT-%d") % number


def heading(line):
    found = HEADING.match(line)
    return found.group(1).strip("*: ") if found else None


def words(line):
    """A line as compared. Notion joins plain lines into one paragraph with <br>: a space here."""
    return flat(re.sub(r"<br\s*/?>", " ", str(line)))


def one_line(text):
    """Text as one line for a property. Code and file names stay in backticks: Notion reads the
    value as markdown, so a bare README.md would be stored as a link to http://README.md."""
    return " ".join(as_code(str(text)).split())


def state_path(data, kind, number):
    return refine_folder(data) / ("%s.json" % label(kind, number))


def load_state(data, kind, number):
    path = state_path(data, kind, number)
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def save_state(data, state):
    save_file(state_path(data, state["kind"], state["number"]), state)


def view_read(config, which):
    return 'Query the %s view (mode "view", page_size 100, filter_properties: %s): %s' % (
        which, ", ".join(NEEDED[which]), config["notion"][which + "View"])


def this_repo(config):
    """The session's repository as the config names it, and its folder."""
    root = main_checkout()
    here = origin_repo(root)
    listed = {r["name"].lower(): r["name"] for r in config["repos"]}
    if (here or "").lower() not in listed:
        raise Stop("This session is in %s, which is not in .claude/sdlc.json. Run it from a "
                   "repository the config lists." % (here or "a repository with no GitHub origin"))
    return listed[here.lower()], root


def pointers(root, epic):
    """Where to read before asking anything: instructions, decision records, the epic's files."""
    out = run(["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard"])
    files = sorted(set(out.stdout.splitlines())) if out.returncode == 0 else []
    return {
        "instructions": [f for f in files if f.rsplit("/", 1)[-1] in ("CLAUDE.md", "AGENTS.md")][:20],
        "decisions": [f for f in files if f.lower().endswith(".md") and re.search(
            r"(^|/)(adrs?|decisions?|decision-records)/", f.lower())][:50],
        "epic_files": [f for f in files if f.startswith("epics/EPIC-%d/" % epic)][:20],
    }


def opened(args, phase):
    saved = replies.Replies(args.data, args.session, "refine")
    details = saved.details
    if details.get("phase") != phase:
        raise Stop("The run open in this session is for the %s step, not %s. Run `refine.py begin "
                   "%s --phase %s` first." % (details.get("phase"), phase,
                                              label(details["kind"], details["number"]), phase))
    return saved, details["kind"], details["number"]


def fetched(saved, which, url, what):
    found = saved.page(which, url)
    if found is None:
        raise Need(["Fetch the %s page: %s" % (what, url)])
    return found


def find_row(rows, field, number):
    return next((r for r in rows if replies._number(r.get(field)) == number), None)


def views(saved, *which):
    got, wanted = {}, []
    for name in which:
        try:
            got[name] = saved.view(name, 0)
        except Need as need:
            wanted += need.reads
    if wanted:
        raise Need(wanted)
    return got


# --- the page's sections ------------------------------------------------------

def region(content, names):
    """(start, end) of the refined sections on a page, or None if it has none of them.

    It starts at the first of the headings and ends at the line that says /sdlc:refine wrote it,
    or at the next other heading. Anything else in between is the user's, so it stops."""
    wanted = {n.lower(): n for n in names}
    found = [(i, wanted[heading(l).lower()]) for i, l in enumerate(content)
             if heading(l) is not None and heading(l).lower() in wanted]
    if not found:
        return None
    seen = [n for _, n in found]
    twice = sorted({n for n in seen if seen.count(n) > 1})
    if twice:
        raise Stop("The page has more than one heading %s. Remove the extra by hand, then run "
                   "this again." % ", ".join("'## %s'" % n for n in twice))
    if seen != [n for n in names if n in seen]:
        raise Stop("The headings on the page are out of order (%s). Put them in this order by "
                   "hand, then run this again: %s." % (", ".join(seen), ", ".join(names)))
    start, last = found[0][0], found[-1][0]
    for line in content[start:last]:
        name = heading(line)
        if name is not None and name.lower() not in wanted:
            raise Stop("'%s' sits among the refined sections. Move it out of them by hand, then "
                       "run this again." % line.strip())
    end = len(content)
    for j in range(last + 1, len(content)):
        if heading(content[j]) is not None:
            end = j
            break
        if TRAILER_SEEN.match(flat(content[j])):
            end = j + 1
            break
    while end > start and not content[end - 1].strip():
        end -= 1
    return start, end


def outside(content, names):
    """The page's other lines, as compared."""
    found = region(content, names)
    lines = content if found is None else content[:found[0]] + content[found[1]:]
    return [words(l) for l in lines if words(l)]


def validate(raw, names, given):
    """The model's sections, checked. `given` are written by the script, not the model."""
    if not isinstance(raw, dict):
        raise Stop("Give the sections on stdin as markdown: '## <heading>' lines, each section "
                   "ending with an 'Inferred: ...' line.")
    for name in raw:
        if name in given:
            raise Stop("'%s' is copied by the script; leave it out." % name)
        if name not in names:
            raise Stop("'## %s' is not one of the sections: %s. A heading inside a section is "
                       "not allowed; use bullets." % (name, ", ".join(names)))
    sections = {}
    for name in names:
        if name in given:
            continue
        item = raw.get(name)
        item = item if isinstance(item, dict) else {"text": item}
        text = "\n".join(line.rstrip() for line in str(item.get("text") or "").strip().splitlines())
        if not text.strip():
            raise Stop("The section '%s' is missing or empty." % name)
        if len(text) > MOST_SECTION:
            raise Stop("The section '%s' is %d characters; keep it under %d."
                       % (name, len(text), MOST_SECTION))
        inferred = " ".join(str(item.get("inferred") or "").split())
        if name not in NOT_INFERRED and not inferred:
            raise Stop("The section '%s' needs a last line 'Inferred: ...': what in it was "
                       "inferred rather than read or answered, or 'nothing'." % name)
        no_secrets(text, inferred)
        sections[name] = {"text": text,
                          "inferred": None if name in NOT_INFERRED else inferred}
    return sections


def sections_from(text):
    """The model's draft: markdown, one '## <heading>' per section, each ending 'Inferred: ...'.

    Markdown, not JSON, because a shell command holding JSON is refused by Claude Code's checks."""
    sections, current = {}, None
    for line in text.splitlines():
        name = heading(line)
        if name is not None:
            if name in sections:
                raise Stop("The draft has '## %s' twice." % name)
            current = sections[name] = []
        elif current is None:
            if line.strip():
                raise Stop("The draft must start with a '## <heading>' line. A heading inside a "
                           "section is not allowed; use bullets.")
        else:
            current.append(line)
    out = {}
    for name, lines in sections.items():
        while lines and not lines[-1].strip():
            lines.pop()
        inferred = None
        if lines and re.match(r"^\s*Inferred:", lines[-1]):
            inferred = re.sub(r"^\s*Inferred:\s*", "", lines.pop())
        out[name] = {"text": "\n".join(lines), "inferred": inferred}
    return out


def fields(text, names):
    """'Name: value' fields; a value runs on over the lines up to the next field."""
    found, current = {}, None
    pattern = re.compile(r"^\s*(%s):\s*(.*)$" % "|".join(map(re.escape, names)), re.IGNORECASE)
    for line in text.splitlines():
        match = pattern.match(line)
        if match:
            current = next(n for n in names if n.lower() == match.group(1).lower())
            found[current] = [match.group(2)]
        elif current is not None:
            found[current].append(line)
    return {name: "\n".join(lines).strip() for name, lines in found.items()}


def render(sections, names):
    lines = []
    for name in names:
        lines.append("## " + name)
        lines += [as_code(line) for line in sections[name]["text"].splitlines()]
        if sections[name]["inferred"]:
            lines += ["", "Inferred: %s" % as_code(sections[name]["inferred"])]
        lines.append("")
    return lines + [TRAILER % today()]


def expected(sections, names):
    out = {}
    for name in names:
        lines = sections[name]["text"].splitlines()
        if sections[name]["inferred"]:
            lines.append("Inferred: " + sections[name]["inferred"])
        out[name] = " ".join(words(l) for l in lines if words(l))
    return out


def compare(content, names, wanted):
    problems = []
    try:
        found = region(content, names)
    except Stop as stop:
        return [str(stop)]
    if found is None:
        return ["none of the sections is on the page"]
    lines = content[found[0]:found[1]]
    at = {heading(l).lower(): i for i, l in enumerate(lines) if heading(l) is not None}
    for k, name in enumerate(names):
        if name.lower() not in at:
            problems.append("'## %s' is missing" % name)
            continue
        body = []
        for line in lines[at[name.lower()] + 1:]:
            if heading(line) is not None or TRAILER_SEEN.match(flat(line)):
                break
            if words(line):
                body.append(words(line))
        if " ".join(body) != wanted[name]:
            problems.append("'## %s' is not what was drafted" % name)
    if not any(flat(l) == TRAILER % today() for l in lines):
        problems.append("the line '%s' is missing" % (TRAILER % today()))
    return problems


def kept(before, after):
    problems = []
    rest = list(after)
    for line in before:
        if line in rest:
            rest.remove(line)
        else:
            problems.append("a line was lost from the page: '%s'" % line)
    problems += ["a line appeared on the page that nothing wrote: '%s'" % l for l in rest]
    return problems


def place(url, content, names, block, position):
    """The write that puts the block on the page: an insert, or one in-place update."""
    found = region(content, names)
    if found is None:
        return {"page_id": url, "command": "insert_content", "content": "\n".join(block),
                "position": position, "allow_async": False}
    old = "\n".join(content[found[0]:found[1]])
    if "\n".join(content).count(old) != 1:
        raise Stop("The refined sections on the page could not be told apart from other text. "
                   "Ask the user to tidy the page by hand.")
    return {"page_id": url, "command": "update_content", "allow_async": False,
            "content_updates": [{"old_str": old, "new_str": "\n".join(block)}]}


def heading_line(content, name):
    lines = [l for l in content if (heading(l) or "").lower() == name.lower()]
    return lines[0].strip() if len(lines) == 1 else None


def before_sync_log(content):
    line = heading_line(content, "Sync log")
    return {"type": "before_content", "anchor": line} if line else {"type": "end"}


def update(url, **arguments):
    return {"tool": "update-page", "args": dict({"page_id": url, "allow_async": False}, **arguments)}


# --- begin -------------------------------------------------------------------

def begin(args):
    os.chdir(main_checkout())  # the config of the main checkout, also from inside a worktree
    config = load_config()
    kind, number = target(args.target)
    state = load_state(args.data, kind, number)
    if args.phase == "write" and state is None:
        raise Stop("%s has not been read on this machine. Read it first: run `refine.py begin %s "
                   "--phase read`." % (label(kind, number), label(kind, number)))
    replies.begin(args.data, args.session, config, "refine",
                  {"kind": kind, "number": number, "phase": args.phase})
    if args.phase == "read":
        # name the page fetch up front, so gather does not exit 3 once on every run
        read = ([view_read(config, "epics"),
                 "Then fetch the page of EPIC-%d: its URL is in the epics view's result." % number]
                if kind == "epic" else
                [view_read(config, "tickets"), view_read(config, "epics"),
                 "Then fetch the page of TKT-%d (its URL is in the tickets view's result) and "
                 "the page of its epic (in the ticket's Epic field)." % number])
    elif kind == "epic":
        read = ["Fetch the epic page: %s" % state["url"]]
        if config.get("explainer"):
            read.append(view_read(config, "tickets"))
    else:
        read = [view_read(config, "tickets"), "Fetch the ticket page: %s" % state["url"],
                "Fetch the epic page: %s" % state["epic_url"]]
    return {"target": label(kind, number), "phase": args.phase, "read": read}


# --- gather ------------------------------------------------------------------

def gather(args):
    saved, kind, number = opened(args, "read")
    return (gather_epic if kind == "epic" else gather_ticket)(args, saved, number)


def open_epic(saved, rows, url_or_number):
    if isinstance(url_or_number, int):
        row = find_row(rows, "Epic ID", url_or_number)
        name = "EPIC-%d" % url_or_number
    else:
        row = next((r for r in rows if page_id(r["url"]) == page_id(url_or_number)), None)
        name = "The ticket's epic"
    if row is None:
        raise Stop("%s is not in the epics view; the view may be filtering it out." % name)
    url = row["url"].split("?")[0]
    properties, content = fetched(saved, "epics", url, "epic")
    number = replies._number(properties.get("Epic ID") or row.get("Epic ID"))
    status = str(properties.get("Status") or "")
    if status in CLOSED:
        raise Stop("EPIC-%d is %s. Only an open epic is refined." % (number, status))
    return url, number, properties, content


def gather_epic(args, saved, number):
    rows = views(saved, "epics")["epics"]
    url, number, properties, content = open_epic(saved, rows, number)
    repo, root = this_repo(saved.config)
    old = load_state(args.data, "epic", number) or {}
    state = {"kind": "epic", "number": number, "url": url,
             "title": str(properties.get("Epic") or ""),
             "done_when": unlink(properties.get("Done when") or ""), "repo": repo,
             "read_at": time.time_ns(),
             "proposals": [p for p in old.get("proposals", []) if p.get("applied")]}
    if old.get("explainer_slug"):
        state["explainer_slug"] = old["explainer_slug"]
    save_state(args.data, state)
    present = [heading(l) for l in content if heading(l) in EPIC_HEADINGS]
    return {
        "epic": "EPIC-%d" % number, "title": state["title"], "url": url,
        "status": str(properties.get("Status") or ""), "done_when": state["done_when"],
        "tickets": len(relation(properties.get("Tickets"))), "repo": repo,
        "sections_present": present,
        "has_sync_log": heading_line(content, "Sync log") is not None,
        "read": pointers(root, number),
    }


def ticket_gates(name, properties):
    if str(properties.get("Type") or "") != "Task":
        raise Stop("%s is a %s, not a Task. Runbook steps are written by /sdlc:plan."
                   % (name, properties.get("Type") or "ticket with no Type"))
    status = str(properties.get("Status") or "")
    if status != "Backlog":
        raise Stop("%s is %s, not Backlog. Only a Backlog ticket is refined."
                   % (name, status or "without a status"))
    epics = relation(properties.get("Epic"))
    if len(epics) != 1:
        raise Stop("%s is not linked to an epic (or to more than one). Link it to one epic first: "
                   "its brief copies the epic's Done when." % name)
    return epics[0]


def ticket_repo(name, properties, config):
    repo, root = this_repo(config)
    named = str(properties.get("Repo") or "")
    if named and named.lower() != repo.lower():
        raise Stop("%s is in %s, but this session is in %s. Run it from a checkout of %s."
                   % (name, named, repo, named))
    return repo, root


def gather_ticket(args, saved, number):
    name = "TKT-%d" % number
    got = views(saved, "tickets", "epics")
    row = find_row(got["tickets"], "Ticket ID", number)
    if row is None:
        raise Stop("%s is not in the tickets view." % name)
    url = row["url"].split("?")[0]
    properties, content = fetched(saved, "tickets", url, "ticket")
    epic_link = ticket_gates(name, properties)
    epic_url, epic, epic_props, _ = open_epic(saved, got["epics"], epic_link)
    done_when = unlink(epic_props.get("Done when") or "").strip()
    if not done_when:
        raise Stop("EPIC-%d has no Done when. Refine the epic first: /sdlc:refine EPIC-%d"
                   % (epic, epic))
    repo, root = ticket_repo(name, properties, saved.config)
    state = {"kind": "ticket", "number": number, "url": url, "epic": epic, "epic_url": epic_url,
             "title": str(properties.get("Ticket") or ""), "repo": repo, "read_at": time.time_ns()}
    old = load_state(args.data, "ticket", number) or {}
    if old.get("explainer_slug"):
        state["explainer_slug"] = old["explainer_slug"]
    save_state(args.data, state)
    keys = sorted({str(r.get("Key") or "").strip() for r in got["tickets"]
                   if page_id(r["url"]) != page_id(url) and str(r.get("Key") or "").strip()
                   and page_id(epic_url) in map(page_id, relation(r.get("Epic")))})
    return {
        "ticket": name, "title": state["title"], "url": url, "epic": "EPIC-%d" % epic,
        "epic_done_when": done_when, "key": str(properties.get("Key") or ""), "repo": repo,
        "keys_in_epic": keys,
        "sections_present": [heading(l) for l in content if heading(l) in BRIEF_HEADINGS],
        "read_first": [p for p in ("epics/EPIC-%d/spec.md" % epic, "epics/EPIC-%d/plan.md" % epic)
                       if (root / p).is_file()],
        "read": pointers(root, epic),
    }


# --- propose: a change only the user's typed yes allows ----------------------

def propose(args):
    kind, number = target(args.target)
    if kind != "epic":
        raise Stop("Only an epic's Done when or a split is proposed.")
    state = load_state(args.data, kind, number)
    if state is None:
        raise Stop("Read EPIC-%d first: run `refine.py begin EPIC-%d --phase read`."
                   % (number, number))
    asked = fields(sys.stdin.read(), ("New", "Why") if args.kind == "done_when"
                   else ("Title", "Scope"))
    now = time.time_ns()
    name = "EPIC-%d" % number
    if args.kind == "done_when":
        new = " ".join(str(asked.get("New") or "").split())
        why = " ".join(str(asked.get("Why") or "").split())
        if not new or not why:
            raise Stop("Both 'New:' (the new Done when) and 'Why:' are needed.")
        if flat(new) == flat(state["done_when"]):
            raise Stop("That is the Done when already on %s." % name)
        no_secrets(new, why)
        proposal = {"kind": "done_when", "old": state["done_when"], "new": new, "why": why}
        prefix = "DW"
        show = ('Change the Done when of %s?\n  Now: "%s"\n  New: "%s"\n  Why: %s'
                % (name, state["done_when"], new, why))
    else:
        title = " ".join(str(asked.get("Title") or "").split())
        scope = "\n".join(l.rstrip() for l in str(asked.get("Scope") or "").strip().splitlines())
        if not title or not scope:
            raise Stop("Both 'Title:' (the new epic) and 'Scope:' (what moves to it) are needed.")
        if len(title) > MOST_TITLE or len(scope) > MOST_SECTION:
            raise Stop("Keep the title under %d characters and the scope under %d."
                       % (MOST_TITLE, MOST_SECTION))
        if any(heading(l) is not None for l in scope.splitlines()):
            raise Stop("The scope holds a heading line. Use bullets instead.")
        no_secrets(title, scope)
        proposal = {"kind": "split", "title": title, "scope": scope}
        prefix = "SP"
        show = 'Split %s: create a new epic "%s" with this scope?\n%s' % (name, title, scope)
    code = "%s-%s" % (prefix, "".join(secrets.choice(CODE_CHARS) for _ in range(4)))
    proposal.update(code=code, session=args.session, at=now, applied=False)
    state["proposals"] = [p for p in state.get("proposals", [])
                          if p.get("applied") or p["kind"] != proposal["kind"]] + [proposal]
    save_state(args.data, state)

    pending = refine_folder(args.data) / "pending" / ("%s.json" % args.session)
    codes = json.loads(pending.read_text(encoding="utf-8"))["codes"] if pending.is_file() else []
    codes = [c for c in codes if c["at"] > now - PROPOSAL_LASTS] + [{"code": code, "at": now}]
    save_file(pending, {"codes": codes})
    return {"code": code, "show": "%s\n\nTo approve, reply: yes %s" % (show, code)}


def approved(data, proposal):
    path = refine_folder(data) / "approvals" / ("%s.json" % proposal["code"])
    if proposal.get("applied") or not path.is_file():
        return False
    record = json.loads(path.read_text(encoding="utf-8"))
    return record.get("session") == proposal["session"] and record.get("at", 0) > proposal["at"]


# --- draft -------------------------------------------------------------------

def draft(args):
    saved, kind, number = opened(args, "write")
    asked = sections_from(sys.stdin.read())
    return (draft_epic if kind == "epic" else draft_ticket)(args, saved, number, asked)


# a line saying a path is absent ("No `tests/` folder yet") names it on purpose
ABSENT = re.compile(r"\b(no|not|none|missing|absent|without|lacks?|yet)\b|n't\b", re.IGNORECASE)


def missing_paths(text, root):
    missing = []
    lines = re.sub(r"</?code>", "`", text).splitlines()
    present = "\n".join(l for l in lines if not ABSENT.search(re.sub(r"`[^`]*`", "", l)))
    for token in re.findall(r"`([^`]+)`", present):
        if (" " in token or "://" in token or "/" not in token
                or any(c in token for c in "()*<>{}$[]")):
            continue
        path = re.sub(r"(:\d+(-\d+)?|#.*)$", "", token)
        if not (root / path).exists():
            missing.append(token)
    return missing


def draft_epic(args, saved, number, asked):
    if any(c.get("which") == "epics" for c in saved.creates):
        raise Stop("A new epic was already created in this run. Do not create it again: fetch the "
                   "pages and run `refine.py check`.")
    state = load_state(args.data, "epic", number)
    url = state["url"]
    properties, content = fetched(saved, "epics", url, "epic")
    status = str(properties.get("Status") or "")
    if status in CLOSED:
        raise Stop("EPIC-%d is %s. Nothing was written." % (number, status))
    done_when = str(properties.get("Done when") or "")
    if flat(done_when) != flat(state["done_when"]):
        raise Stop('Done when changed in Notion since the read ("%s", was "%s"). Run '
                   "/sdlc:refine EPIC-%d again." % (done_when, state["done_when"], number))
    _, root = this_repo(saved.config)
    sections = validate(asked, EPIC_HEADINGS, ())
    missing = missing_paths(sections["What already exists"]["text"], root)
    if missing:
        raise Stop("'What already exists' names paths that are not in this repository: %s. "
                   "Correct them." % ", ".join(missing))

    writes = [update(**dict(place(url, content, EPIC_HEADINGS, render(sections, EPIC_HEADINGS),
                                  before_sync_log(content)), url=url))]
    changes, applying, wanted_done_when, split, properties_set = [], [], done_when, None, {}
    for proposal in state.get("proposals", []):
        if not approved(args.data, proposal):
            continue
        applying.append(proposal["code"])
        if proposal["kind"] == "done_when":
            wanted_done_when = proposal["new"]
            properties_set["Done when"] = proposal["new"]
            changes.append('- %s: Done when changed from "%s" to "%s". Reason: %s Approved by the '
                           "user (/sdlc:refine)." % (today(), proposal["old"], proposal["new"],
                                                     proposal["why"].rstrip(".") + "."))
        else:
            split = {"title": proposal["title"]}
            changes.append('- %s: Split. Moved to a new epic, "%s": %s Approved by the user '
                           "(/sdlc:refine)." % (today(), proposal["title"],
                                                " ".join(proposal["scope"].split())))
            writes.append({"tool": "create-pages", "args": {
                "parent": {"type": "data_source_id",
                           "data_source_id": saved.config["notion"]["epics"][len("collection://"):]},
                "pages": [{"properties": {"Epic": proposal["title"]}, "content": "\n".join(
                    ["Split from [EPIC-%d](%s) by /sdlc:refine on %s." % (number, url, today()),
                     "", "## Scope"] + [as_code(l) for l in proposal["scope"].splitlines()])}],
                "allow_async": False}})
    changes = [as_code(line) for line in changes]
    new_heading = False
    if changes:
        anchor = heading_line(content, "Changes")
        if anchor:
            writes.insert(1, update(url, command="insert_content", content="\n".join(changes),
                                    position={"type": "after_content", "anchor": anchor}))
        else:
            new_heading = True
            writes.insert(1, update(url, command="insert_content",
                                    content="\n".join(["## Changes"] + changes),
                                    position=before_sync_log(content)))
    if properties_set:
        writes.append(update(url, command="update_properties", properties=properties_set))

    saved.save("expect", {
        "block": expected(sections, EPIC_HEADINGS), "outside": outside(content, EPIC_HEADINGS),
        "changes": [words(c) for c in changes], "new_heading": new_heading,
        "done_when": wanted_done_when, "applying": applying, "split": split})
    return {"epic": "EPIC-%d" % number, "writes": writes}


def draft_ticket(args, saved, number, asked):
    name = "TKT-%d" % number
    state = load_state(args.data, "ticket", number)
    rows = views(saved, "tickets")["tickets"]
    wanted = []
    for which, url, what in (("tickets", state["url"], "ticket"), ("epics", state["epic_url"], "epic")):
        if saved.page(which, url) is None:
            wanted.append("Fetch the %s page: %s" % (what, url))
    if wanted:
        raise Need(wanted)
    properties, content = saved.page("tickets", state["url"])
    epic_props, _ = saved.page("epics", state["epic_url"])
    if page_id(ticket_gates(name, properties)) != page_id(state["epic_url"]):
        raise Stop("%s moved to another epic since the read. Run /sdlc:refine %s again."
                   % (name, name))
    if str(epic_props.get("Status") or "") in CLOSED:
        raise Stop("EPIC-%d is %s. Nothing was written." % (state["epic"], epic_props["Status"]))
    done_when = unlink(epic_props.get("Done when") or "").strip()
    if not done_when:
        raise Stop("EPIC-%d has no Done when. Refine the epic first." % state["epic"])
    repo, root = ticket_repo(name, properties, saved.config)

    sections = validate(asked, BRIEF_HEADINGS, ("Epic done when",))
    sections["Epic done when"] = {"text": done_when,
                                  "inferred": "nothing; copied from EPIC-%d" % state["epic"]}
    missing = missing_paths(sections["Start from"]["text"], root)
    if missing:
        raise Stop("'Start from' names paths that are not in this repository: %s. Correct them."
                   % ", ".join(missing))
    paths = read_first("## Read first\n" + sections["Read first"]["text"], root)
    if not paths or not all(p["exists"] for p in paths):
        raise Stop("'Read first' must name at least one path, in backticks, and each must exist "
                   "in this repository. Not found: %s."
                   % (", ".join(p["path"] for p in paths if not p["exists"]) or "no path given"))

    key = str(args.key or properties.get("Key") or "").strip()
    if not BRANCH_KEY.fullmatch(key):
        raise Stop("The Key %r is not valid. Give a short, branch-safe key (letters, digits, - "
                   "and _) with --key." % key)
    twins = ["TKT-%s" % replies._number(r.get("Ticket ID")) for r in rows
             if page_id(r["url"]) != page_id(state["url"]) and str(r.get("Key") or "").strip() == key
             and page_id(state["epic_url"]) in map(page_id, relation(r.get("Epic")))]
    if twins:
        raise Stop("%s already has the key %r in EPIC-%d. Keys must be unique within an epic."
                   % (", ".join(twins), key, state["epic"]))

    block = place(state["url"], content, BRIEF_HEADINGS, render(sections, BRIEF_HEADINGS),
                  {"type": "start"})
    wanted_props = {"Status": "Refined", "Key": key, "Owner": "Agent"}
    if not str(properties.get("Repo") or ""):
        wanted_props["Repo"] = repo
    if "Acceptance" in properties:
        wanted_props["Acceptance"] = one_line(sections["Accepted when"]["text"])
    writes = [update(**dict(block, url=state["url"])),
              update(state["url"], command="update_properties", properties=wanted_props)]
    saved.save("expect", {"block": expected(sections, BRIEF_HEADINGS),
                          "outside": outside(content, BRIEF_HEADINGS), "properties": wanted_props})
    return {"ticket": name, "writes": writes}


# --- check -------------------------------------------------------------------

def check(args):
    saved = replies.Replies(args.data, args.session, "refine")
    kind, number = saved.details["kind"], saved.details["number"]
    expect = saved.load("expect")
    if expect is None:
        raise Stop("Nothing to check: run `refine.py draft` first.")
    if not saved.writes:
        raise Stop("No write to Notion was saved in this run. If you made one, Claude Code must "
                   "be restarted after installing or updating the plugin, and hooks must be allowed.")
    state = load_state(args.data, kind, number)
    which = "epics" if kind == "epic" else "tickets"
    wanted = []
    page = saved.page(which, state["url"])
    if page is None:
        wanted.append("Fetch the %s page: %s" % ("epic" if kind == "epic" else "ticket", state["url"]))
    created = []
    if kind == "epic" and expect.get("split"):
        made = [p for c in saved.creates if c.get("which") == "epics" for p in c["pages"]]
        for url in made:
            new = saved.page("epics", url)
            if new is None:
                wanted.append("Fetch the new epic page: %s" % url)
            else:
                created.append(new)
    explaining = bool(saved.config.get("explainer"))
    if explaining:
        try:
            saved.view("tickets", 0)
        except Need as need:
            wanted += need.reads
    if wanted:
        raise Need(wanted)
    properties, content = page
    names = EPIC_HEADINGS if kind == "epic" else BRIEF_HEADINGS
    problems = compare(content, names, expect["block"])

    added = list(expect.get("changes") or [])
    if expect.get("new_heading"):
        added.append(words("## Changes"))
    if region_ok(content, names):  # otherwise compare() has said why
        after = outside(content, names)
        for line in added:
            if line in after:
                after.remove(line)
            else:
                problems.append("the Changes line is not on the page: '%s'" % line)
        problems += kept(expect["outside"], after)

    result = {}
    if kind == "epic":
        now = str(properties.get("Done when") or "")
        if flat(now) != flat(expect["done_when"]):
            problems.append('Done when is "%s", not "%s". It changes only with the user\'s typed '
                            "yes." % (now, expect["done_when"]))
        if expect.get("split"):
            if not created:
                problems.append("the new epic was not created")
            for new_props, _ in created:
                if flat(new_props.get("Epic") or "") != flat(expect["split"]["title"]):
                    problems.append("the new epic is titled '%s'" % new_props.get("Epic"))
            result["created"] = ["EPIC-%s" % replies._number(p.get("Epic ID")) for p, _ in created]
        if not problems:
            for proposal in state.get("proposals", []):
                if proposal["code"] in expect["applying"]:
                    proposal["applied"] = today()
            state["done_when"] = unlink(now)
            save_state(args.data, state)
    else:
        for name, value in expect["properties"].items():
            got = single(properties.get(name)) if name in ("Status", "Owner", "Repo") \
                else str(properties.get(name) or "")
            if as_written(got) != as_written(value):
                problems.append('%s is "%s", not "%s"' % (name, got, value))
    if explaining and not problems:
        result["explainer"] = explainer(saved, state, properties, content)
    return dict({"verified": not problems, "problems": problems}, **result)


# --- the explainer page: only facts from the verified page --------------------

def sections_on(content, names):
    """The refined sections as they read on the page: Notion's markup made plain, line by line."""
    found = region(content, names)
    if found is None:
        return {}
    out, current = {}, None
    for line in content[found[0]:found[1]]:
        name = heading(line)
        if name is not None:
            current = out[name] = []
        elif TRAILER_SEEN.match(flat(line)):
            break
        elif current is not None:
            current += [as_written(part) for part in re.split(r"<br\s*/?>", line)
                        if as_written(part)]
    sections = {}
    for name, lines in out.items():
        inferred = None
        if lines and lines[-1].startswith("Inferred:"):
            inferred = lines.pop()[len("Inferred:"):].strip()
        sections[name] = {"text": "\n".join(lines), "inferred": inferred}
    return sections


def explainer(saved, state, properties, content):
    kind = state["kind"]
    epic_url = state["url"] if kind == "epic" else state["epic_url"]
    tickets = []
    for row in saved.view("tickets", 0):
        if page_id(epic_url) not in map(page_id, relation(row.get("Epic"))):
            continue
        number = replies._number(row.get("Ticket ID"))
        status, key = single(row.get("Status")), str(row.get("Key") or "")
        if kind == "ticket" and page_id(row["url"]) == page_id(state["url"]):
            # the view was read before the write: show what check just verified
            status, key = single(properties.get("Status")), str(properties.get("Key") or "")
        tickets.append({"id": "TKT-%s" % number, "title": str(row.get("Ticket") or ""),
                        "status": status, "key": key, "_n": number or 0})
    tickets.sort(key=lambda t: t.pop("_n"))
    facts = {"target": label(kind, state["number"]), "kind": kind, "url": state["url"],
             "title": str(properties.get("Epic" if kind == "epic" else "Ticket") or ""),
             "sections": sections_on(content, EPIC_HEADINGS if kind == "epic" else BRIEF_HEADINGS)}
    if kind == "epic":
        facts["done_when"] = as_written(unlink(properties.get("Done when") or ""))
    else:
        # a ticket's refine never writes its epic, so the fetch made for draft still holds
        epic_props, epic_content = saved.page("epics", epic_url, since=0)
        try:
            epic_sections = sections_on(epic_content, EPIC_HEADINGS)
        except Stop:  # the epic page is untidy; its sections are left out, not guessed
            epic_sections = {}
        facts["done_when"] = as_written(unlink(epic_props.get("Done when") or ""))
        facts["epic"] = {"id": "EPIC-%d" % state["epic"], "url": epic_url,
                         "title": str(epic_props.get("Epic") or ""), "sections": epic_sections}
    facts["tickets"] = tickets
    facts["slug"] = state.get("explainer_slug")
    return facts


def published(args):
    kind, number = target(args.target)
    state = load_state(args.data, kind, number)
    if state is None:
        raise Stop("%s has not been read on this machine, so it has no explainer page."
                   % label(kind, number))
    if not SLUG.fullmatch(args.slug or ""):
        raise Stop("--slug must be the artifact's slug (letters, digits, - and _), not %r."
                   % args.slug)
    state["explainer_slug"] = args.slug
    save_state(args.data, state)
    return {"target": label(kind, number), "slug": args.slug}


def region_ok(content, names):
    try:
        region(content, names)
        return True
    except Stop:
        return False


# --- command line ------------------------------------------------------------

def arguments(argv):
    parser = argparse.ArgumentParser(prog="refine.py")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("begin", "gather", "propose", "draft", "check", "published", "end"):
        command = commands.add_parser(name)
        command.add_argument("--data", required=True)
        command.add_argument("--session", required=True)
        if name in ("begin", "propose", "published"):
            command.add_argument("target")
        if name == "published":
            command.add_argument("--slug", required=True)
        if name == "propose":
            command.add_argument("--kind", required=True, choices=("done_when", "split"))
        if name == "draft":
            command.add_argument("--key")
        if name == "begin":
            command.add_argument("--phase", required=True, choices=("read", "write"))
    return parser.parse_args(argv)


def main(argv):
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    args = arguments(argv)
    try:
        if not re.fullmatch(r"[A-Za-z0-9-]+", args.session or ""):
            raise Stop("--session must be this session's id.")
        if args.command == "end":
            replies.end(args.data, args.session)
            result = {"ended": True}
        else:
            result = {"begin": begin, "gather": gather, "propose": propose, "draft": draft,
                      "check": check, "published": published}[args.command](args)
    except Need as need:
        print(json.dumps({"need": need.reads}, ensure_ascii=False))
        return 3
    except Stop as stop:
        print(stop, file=sys.stderr)
        return 2
    except ValueError as error:  # e.g. no plugin data folder
        print(error, file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
