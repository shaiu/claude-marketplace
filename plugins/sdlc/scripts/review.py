#!/usr/bin/env python3
"""Review one pull request against its ticket's brief for /sdlc:review. Notion is read through the hook.

    review.py begin [PR]  open a run for the pull request (a number, #n or its URL); with none, the
                          open pull request whose head is the checked-out commit, as in a routine a
                          pull request event started. Prints the reads to make
    review.py gather      find the ticket from the branch epic-<n>/<key>; print its brief and save
                          the pull request's diff to a file
    review.py post        findings on stdin: keep exactly one comment on the pull request with them
                          (the first post creates it, a later post edits it)
    review.py end         close the run

All take --data <plugin data folder> and --session <session id>.
Exit codes: 0 ok, 2 stop (nothing was posted), 3 Notion must first be read as {"need": [...]} says.
The only GitHub write is that one issue comment: never a review, an approval or a merge.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import replies
from replies import Need, Stop, page_id, relation
from sync_plan import BRANCH_KEY, load_config
from implement import brief_section, main_checkout, origin_repo, plain, version
from ticket import no_secrets, unlink

MARKER = "<!-- sdlc:review -->"
EPIC_BRANCH = re.compile(r"epic-(\d+)/(.+)")
PR_URL = re.compile(r"^https://github\.com/([^/\s]+/[^/\s]+)/pull/(\d+)/?$")
PR_NUMBER = re.compile(r"^#?(\d+)$")
FINDING = re.compile(r"^- \[(must-fix|should-fix|note)\] (\S+:\d+(?:-\d+)?): (.+ Fix: .+)$")
RANKS = ("must-fix", "should-fix", "note")
NO_FINDINGS = "No findings."
MOST_FINDINGS = 60000  # characters; GitHub takes a comment of up to 65536
GH_TIMEOUT = 60


# --- GitHub ------------------------------------------------------------------

def gh(*args):
    try:
        done = subprocess.run(["gh", *args], capture_output=True, encoding="utf-8",
                              timeout=GH_TIMEOUT)
    except FileNotFoundError:
        raise Stop("The GitHub CLI (gh) is not installed.")
    except subprocess.TimeoutExpired:
        raise Stop("gh timed out: gh %s" % " ".join(args[:2]))
    if done.returncode != 0:
        raise Stop("gh failed: gh %s\n%s" % (" ".join(args[:2]), done.stderr.strip()))
    return done.stdout


def gh_json(*args):
    try:
        return json.loads(gh(*args))
    except ValueError:
        raise Stop("gh did not answer with JSON: gh %s" % " ".join(args[:2]))


def git_head(root):
    done = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True,
                          encoding="utf-8", timeout=GH_TIMEOUT)
    if done.returncode != 0:
        raise Stop("Could not read the checked-out commit.")
    return done.stdout.strip()


def pull(repo, number):
    return gh_json("api", "repos/%s/pulls/%d" % (repo, number))


def named_pr(text, repo):
    text = str(text).strip()
    found = PR_URL.match(text)
    if found:
        if found.group(1).lower() != repo.lower():
            raise Stop("%s is a pull request in %s, but this checkout is %s. Run this from a "
                       "checkout of %s." % (text, found.group(1), repo, found.group(1)))
        return int(found.group(2))
    found = PR_NUMBER.match(text)
    if found:
        return int(found.group(1))
    raise Stop("Name the pull request as a number, #n or its URL, not %r." % text)


def pr_at_head(repo, root):
    """The one open pull request whose head is the checked-out commit: a routine started by a pull
    request event begins at the pull request's head commit."""
    head = git_head(root)
    found = [p for p in gh_json("api", "repos/%s/commits/%s/pulls" % (repo, head))
             if p.get("state") == "open" and (p.get("head") or {}).get("sha") == head]
    if len(found) != 1:
        raise Stop("%s open pull requests have the checked-out commit %s as their head, so it is "
                   "not clear which one to review. Name it: /sdlc:review <number>."
                   % ("No" if not found else len(found), head[:12]))
    return int(found[0]["number"])


def comments(repo, number):
    found, page = [], 1
    while True:
        batch = gh_json("api", "repos/%s/issues/%d/comments?per_page=100&page=%d"
                        % (repo, number, page))
        found += batch
        if len(batch) < 100:
            return found
        page += 1


# --- begin -------------------------------------------------------------------

def begin(args):
    root = main_checkout()
    os.chdir(root)  # the config of the main checkout, also from inside a worktree
    config = load_config()
    repo = origin_repo(root)
    if not repo:
        raise Stop("This checkout's origin is not a GitHub repository.")
    number = named_pr(args.pr, repo) if args.pr else pr_at_head(repo, root)
    pr = pull(repo, number)
    url = pr.get("html_url") or "https://github.com/%s/pull/%d" % (repo, number)
    if pr.get("state") != "open":
        raise Stop("%s is %s, not open. Nothing was posted." % (url, pr.get("state")))
    head_repo = ((pr.get("head") or {}).get("repo") or {}).get("full_name") or ""
    if head_repo.lower() != repo.lower():
        raise Stop("%s comes from another repository (%s). Only a branch of %s has a ticket. "
                   "Nothing was posted." % (url, head_repo or "a deleted fork", repo))
    branch = pr["head"]["ref"]
    found = EPIC_BRANCH.fullmatch(branch)
    if not found or not BRANCH_KEY.fullmatch(found.group(2)):
        raise Stop("%s is on the branch %s, not epic-<n>/<key>, so it has no ticket to review "
                   "against. Nothing was posted." % (url, branch))
    details = {"repo": repo, "pr": number, "url": url, "epic": int(found.group(1)),
               "key": found.group(2), "branch": branch, "head": pr["head"]["sha"],
               "base": pr["base"]["sha"], "base_ref": pr["base"]["ref"]}
    replies.begin(args.data, args.session, config, "review", details)
    notion = config["notion"]
    return {"pr": url, "branch": branch, "read": [
        'Query the tickets view (mode "view", page_size 100, with no property filter): %s'
        % notion["ticketsView"],
        'Query the epics view (mode "view", page_size 100, with no property filter): %s'
        % notion["epicsView"]]}


# --- gather ------------------------------------------------------------------

def opened(args):
    saved = replies.Replies(args.data, args.session, "review")
    if "pr" not in saved.details:
        raise Stop("Run `review.py begin` first.")
    return saved, saved.details


def gather(args):
    saved, run = opened(args)
    views, wanted = {}, []
    for which in ("tickets", "epics"):
        try:
            views[which] = saved.view(which, 0)
        except Need as need:
            wanted += need.reads
    if wanted:
        raise Need(wanted)
    epic = next((r for r in views["epics"] if replies._number(r.get("Epic ID")) == run["epic"]), None)
    if epic is None:
        raise Stop("EPIC-%d is not in the epics view, so %s has no ticket. Nothing was posted."
                   % (run["epic"], run["branch"]))
    epic_id = page_id(epic["url"])
    matches = [r for r in views["tickets"] if plain(r.get("Key")) == run["key"]
               and epic_id in map(page_id, relation(r.get("Epic")))]
    if len(matches) != 1:
        raise Stop("%s tickets in EPIC-%d have the key %s, so it is not clear what %s should be "
                   "reviewed against. Nothing was posted."
                   % ("No" if not matches else len(matches), run["epic"], run["key"], run["url"]))
    row = matches[0]
    number = replies._number(row.get("Ticket ID"))
    url = row["url"].split("?")[0]
    fetched = saved.page("tickets", url)
    if fetched is None:
        raise Need(["Fetch the ticket page: %s" % url])
    brief = unlink("\n".join(fetched[1]))
    accepted = brief_section(brief, "Accepted when")
    if not accepted:
        raise Stop("TKT-%d has no Accepted when in its brief, so there is nothing to review "
                   "against. Refine it first. Nothing was posted." % number)

    diff = gh("api", "repos/%s/pulls/%d" % (run["repo"], run["pr"]),
              "-H", "Accept: application/vnd.github.diff")
    folder = Path(args.data) / "review"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = folder / ("%s-%d.diff" % (run["repo"].replace("/", "-"), run["pr"]))
    path.write_text(diff, encoding="utf-8")
    files = sorted(set(re.findall(r"^diff --git a/\S+ b/(\S+)$", diff, re.MULTILINE)))
    saved.save("gathered", {"ticket": number, "ticket_url": url, "head": run["head"]})
    return {"ticket": "TKT-%d" % number, "title": plain(row.get("Ticket")), "pr": run["url"],
            "base": run["base"], "head": run["head"], "brief": brief,
            "accepted_when": accepted, "diff": str(path), "files": files}


# --- post --------------------------------------------------------------------

def findings_from(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if lines == [NO_FINDINGS]:
        return []
    if not lines:
        raise Stop("Give the findings on stdin, one per line, or the single line \"%s\"."
                   % NO_FINDINGS)
    found = []
    for line in lines:
        match = FINDING.match(line)
        if not match:
            raise Stop("Not a finding: %r. Write each as \"- [must-fix|should-fix|note] "
                       "file:line: problem. Fix: ...\", or the single line \"%s\"."
                       % (line[:200], NO_FINDINGS))
        found.append((match.group(1), line))
    return found


def body(run, gathered, found):
    counts = {rank: sum(1 for r, _ in found if r == rank) for rank in RANKS}
    lines = [MARKER,
             "**sdlc review of TKT-%d** at `%s`: %d must-fix, %d should-fix, %d note."
             % (gathered["ticket"], run["head"][:12], counts["must-fix"], counts["should-fix"],
                counts["note"]),
             "",
             "Checked against the ticket's brief in Notion, `Accepted when` included.",
             ""]
    ranked = sorted(found, key=lambda item: RANKS.index(item[0]))
    lines += [line for _, line in ranked] if ranked else [NO_FINDINGS]
    lines += ["", "Posted by /sdlc:review (sdlc %s). It only comments: it never approves, "
                  "requests changes or merges." % version()]
    return "\n".join(lines) + "\n", counts


def post(args):
    saved, run = opened(args)
    gathered = saved.load("gathered")
    if gathered is None:
        raise Stop("Run `review.py gather` first.")
    text = sys.stdin.read()
    if len(text) > MOST_FINDINGS:
        raise Stop("Keep the findings under %d characters." % MOST_FINDINGS)
    found = findings_from(text)
    no_secrets(*(line for _, line in found))
    pr = pull(run["repo"], run["pr"])
    if pr.get("state") != "open":
        raise Stop("%s is no longer open. Nothing was posted." % run["url"])
    if pr["head"]["sha"] != run["head"]:
        raise Stop("%s has new commits since the review started (%s, not %s). Start again with "
                   "`review.py begin`. Nothing was posted."
                   % (run["url"], pr["head"]["sha"][:12], run["head"][:12]))
    text, counts = body(run, gathered, found)
    me = gh_json("api", "user").get("login")
    mine = [c for c in comments(run["repo"], run["pr"])
            if (c.get("user") or {}).get("login") == me and MARKER in (c.get("body") or "")]
    if mine:
        comment = gh_json("api", "repos/%s/issues/comments/%d" % (run["repo"], mine[0]["id"]),
                          "-X", "PATCH", "-f", "body=" + text)
    else:
        comment = gh_json("api", "repos/%s/issues/%d/comments" % (run["repo"], run["pr"]),
                          "-X", "POST", "-f", "body=" + text)
    return {"comment": comment.get("html_url"), "updated": bool(mine), "ticket":
            "TKT-%d" % gathered["ticket"], "counts": counts}


# --- command line ------------------------------------------------------------

def arguments(argv):
    parser = argparse.ArgumentParser(prog="review.py")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("begin", "gather", "post", "end"):
        command = commands.add_parser(name)
        if name == "begin":
            command.add_argument("pr", nargs="?")
        command.add_argument("--data", required=True)
        command.add_argument("--session", required=True)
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
            result = {"begin": begin, "gather": gather, "post": post}[args.command](args)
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
