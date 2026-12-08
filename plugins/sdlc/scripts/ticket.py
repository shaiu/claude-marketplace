#!/usr/bin/env python3
"""File one Backlog ticket for /sdlc:ticket. Builds the page Claude creates, then checks it landed.

    ticket.py begin   open a run; the one-line request on stdin. Prints title, epic, repo, branch
    ticket.py draft   the context sentences on stdin. Prints the exact create-pages arguments
    ticket.py check   compare the created page, fetched again, with the draft
    ticket.py end     close the run and delete what was saved

All take --data <plugin data folder> --session <session id>.
Exit codes: 0 ok, 2 stop (create nothing), 3 Notion must first be read as {"need": [...]} says.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import subprocess
import sys
from datetime import date

import replies
from replies import Need, Stop, page_id, relation
from sync_plan import load_config

EPIC_AT_END = re.compile(r"^\s*EPIC-(\d+)\b\s*|\s*\bEPIC-(\d+)\s*$", re.IGNORECASE)
EPIC_BRANCH = re.compile(r"^epic-(\d+)/")
GITHUB_REMOTE = re.compile(r"github\.com[:/]+([^/\s]+/[^/\s]+?)(?:\.git)?/?$")
MOST_CONTEXT = 1200
# a word ending in .something: Notion makes it a link (".sh", ".py" and ".md" are also domains)
FILE_LIKE = re.compile(r"[\w~./-]*\w\.[A-Za-z][A-Za-z0-9]{0,9}[\w./-]*")
EDGES = "\"'([{<"
SECRETS = [
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\b(?:ntn|secret)_[A-Za-z0-9]{30,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]+"),
    re.compile(r"(?i)\b(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key)\b"
               r"\s*[:=]\s*['\"]?[^\s'\"]{8,}"),
]


# --- where the session is ------------------------------------------------------

def git(*args):
    done = subprocess.run(["git", *args], capture_output=True, encoding="utf-8")
    return done.stdout.strip() if done.returncode == 0 else ""


def no_secrets(*texts):
    for text in texts:
        for pattern in SECRETS:
            if pattern.search(text or ""):
                raise Stop("This looks like it holds a secret (a token, key or password). "
                           "Nothing was filed. Describe the problem without the secret itself.")


def parse_request(line):
    """The title and a named epic from the one-line request."""
    line = line.strip()
    if "\n" in line:
        raise Stop("The ticket title must be one line.")
    epic = None
    found = EPIC_AT_END.search(line)
    if found:
        epic = int(found.group(1) or found.group(2))
        line = (line[:found.start()] + line[found.end():]).strip()
    title = line.strip().strip("\"'").strip()
    if not title:
        raise Stop("Give the ticket a one-line title: /sdlc:ticket <what you noticed> [EPIC-n]")
    return title, epic


def where(config):
    remote = GITHUB_REMOTE.search(git("remote", "get-url", "origin"))
    remote = remote.group(1) if remote else None
    listed = {r["name"].lower(): r["name"] for r in config["repos"]}
    branch = git("symbolic-ref", "--quiet", "--short", "HEAD")
    return {
        "repo": listed.get((remote or "").lower()),
        "remote": remote,
        "branch": branch or None,
        "commit": git("rev-parse", "--short", "HEAD") or None,
        "branch_epic": int(EPIC_BRANCH.match(branch).group(1)) if EPIC_BRANCH.match(branch) else None,
    }


def begin(args):
    config = load_config()
    title, named = parse_request(sys.stdin.read())
    no_secrets(title)
    details = dict(where(config), title=title, named_epic=named)
    details["epic"] = named if named is not None else details["branch_epic"]
    replies.begin(args.data, args.session, config, "ticket", details)
    read = []
    if details["epic"] is not None:
        read.append('Query the epics view (mode "view", page_size 100, filter_properties: Epic, '
                    "Epic ID, Status, Tickets): %s" % config["notion"]["epicsView"])
    return {key: details[key] for key in ("title", "epic", "repo", "remote", "branch", "commit")} \
        | {"read": read}


# --- the page to create ------------------------------------------------------

def epic_link(saved, details):
    """The epic page to link, or None, with notes on why not."""
    number = details["epic"]
    if number is None:
        return None, []
    rows = saved.view("epics", 0)
    row = next((r for r in rows if replies._number(r.get("Epic ID")) == number), None)
    named = details["named_epic"] is not None
    if row is None:
        if named:
            raise Stop("EPIC-%d is not in the epics view. Nothing was filed. Check the number, or "
                       "file without an epic." % number)
        return None, ["The branch names EPIC-%d, which is not in the epics view, so the ticket "
                      "is not linked to an epic." % number]
    status = str(row.get("Status") or "")
    if status in ("Done", "Dropped"):
        if named:
            raise Stop("EPIC-%d is %s. Nothing was filed. Name an open epic, or file without one."
                       % (number, status))
        return None, ["The branch names EPIC-%d, which is %s, so the ticket is not linked to an "
                      "epic." % (number, status)]
    return row["url"].split("?")[0], []


def unlink(text):
    """Notion's autolinks (a file name it took for a web address) back to the words they were."""
    def back(found):
        words, target = found.group(1), re.sub(r"^https?://", "", found.group(2)).rstrip("/")
        return words if target == words else found.group(0)
    return re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", back, str(text))


def as_code(text):
    """Paths and file names in backticks, so Notion keeps them as text. Code and URLs stay as they are."""
    parts = text.split("`")
    for i in range(0, len(parts), 2):  # outside backticks only
        words = parts[i].split(" ")
        for j, word in enumerate(words):
            start = len(word) - len(word.lstrip(EDGES))
            core = word[start:].rstrip(".,;:!?)]}\"'>")
            end = start + len(core)
            if "://" in word or not FILE_LIKE.fullmatch(core):
                continue
            if all(len(piece) == 1 for piece in core.split(".")):  # e.g, i.e
                continue
            words[j] = "%s`%s`%s" % (word[:start], core, word[end:])
        parts[i] = " ".join(words)
    return "`".join(parts)


def body(details, context, today):
    lines = ["## Context", as_code(context), "", "## Noticed in"]
    lines.append("- Repo: %s" % ("`%s`" % (details["repo"] or details["remote"])
                                 if details["repo"] or details["remote"] else "no GitHub remote"))
    lines.append("- Branch: %s" % ("`%s`" % details["branch"] if details["branch"]
                                   else "none (detached HEAD)"))
    if details["commit"]:
        lines.append("- Commit: `%s`" % details["commit"])
    lines += ["", "Filed by /sdlc:ticket on %s." % today]
    return "\n".join(lines)


def draft(args):
    saved = replies.Replies(args.data, args.session, "ticket")
    if saved.creates:
        made = [p for c in saved.creates for p in c["pages"]]
        raise Stop("A ticket was already created in this run (%s). Do not file it again: run "
                   "`ticket.py check`." % (", ".join(made) or "Notion returned no page"))
    details = saved.details
    context = " ".join(sys.stdin.read().split())
    if not context:
        raise Stop("Give two or three sentences of context on stdin: what was seen, where, and "
                   "why it matters.")
    if len(context) > MOST_CONTEXT:
        raise Stop("The context is %d characters; keep it to two or three sentences (at most %d)."
                   % (len(context), MOST_CONTEXT))
    no_secrets(details["title"], context, details["branch"])

    epic, notes = epic_link(saved, details)
    properties = {"Ticket": details["title"], "Status": "Backlog", "Type": "Task"}
    if details["repo"]:
        properties["Repo"] = details["repo"]
    if epic:
        properties["Epic"] = [epic]
    page = {"properties": properties, "content": body(details, context, date.today().isoformat())}
    saved.save("draft", {"page": page, "epic": details["epic"] if epic else None, "notes": notes})
    return {
        "parent": {"type": "data_source_id",
                   "data_source_id": saved.config["notion"]["tickets"][len("collection://"):]},
        "pages": [page],
        "allow_async": False,
        "notes": notes,
    }


# --- did it land -------------------------------------------------------------

def flat(text):
    """Text as compared: Notion turns inline markdown into tags and escapes characters."""
    text = html.unescape(re.sub(r"</?[a-z][^>]*>", "", str(text)))
    text = re.sub(r"\[([^\]]*)\]\([^)\s]*\)", r"\1", text)  # a link counts as its text
    text = re.sub(r"[\\`*_~]", "", text)
    return " ".join(text.split())


def check(args):
    saved = replies.Replies(args.data, args.session, "ticket")
    wrote = saved.load("draft")
    if wrote is None:
        raise Stop("There is no draft in this run. Run `ticket.py draft` first.")
    made = [p for c in saved.creates for p in c["pages"]]
    if not saved.creates:
        raise Stop("No page creation was saved in this run. If you did create the page, do not "
                   "create it again: Claude Code must be restarted after installing or updating "
                   "the plugin, and hooks must be allowed. Find the new ticket by its title in "
                   "Notion instead.")
    if len(made) != 1:
        raise Stop("This run created %d pages, not one: %s. Keep the first; set any others to "
                   "Dropped in Notion and say they were filed twice by mistake."
                   % (len(made), ", ".join(made) or "none returned"))
    url = made[0]
    fetched = saved.page("tickets", url)
    if fetched is None:
        raise Need(["Fetch the new ticket page: %s" % url])
    found, content = fetched

    sent = wrote["page"]["properties"]
    problems = []
    for name in ("Ticket", "Status", "Type", "Repo"):
        if str(found.get(name) or "") != str(sent.get(name) or ""):
            problems.append('%s is "%s", not "%s"' % (name, found.get(name) or "", sent.get(name) or ""))
    linked = sorted(map(page_id, relation(found.get("Epic"))))
    if linked != sorted(map(page_id, sent.get("Epic", []))):
        problems.append("Epic links %s, not %s" % (linked or "nothing", sent.get("Epic") or "nothing"))
    if flat(wrote["page"]["content"]) not in flat("\n".join(content)):
        problems.append("the page body is not the body that was sent")
    number = replies._number(found.get("Ticket ID"))
    return {
        "ticket": "TKT-%d" % number if number is not None else None,
        "url": url,
        "epic": "EPIC-%d" % wrote["epic"] if wrote["epic"] is not None else None,
        "verified": not problems,
        "problems": problems,
        "notes": wrote["notes"],
    }


# --- command line ------------------------------------------------------------

def arguments(argv):
    parser = argparse.ArgumentParser(prog="ticket.py")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("begin", "draft", "check", "end"):
        command = commands.add_parser(name)
        command.add_argument("--data", required=True)
        command.add_argument("--session", required=True)
    return parser.parse_args(argv)


def main(argv):
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # titles may be in any language
    args = arguments(argv)
    try:
        if args.command == "begin":
            result = begin(args)
        elif args.command == "draft":
            result = draft(args)
        elif args.command == "check":
            result = check(args)
        else:
            replies.end(args.data, args.session)
            result = {"ended": True}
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
