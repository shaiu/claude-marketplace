#!/usr/bin/env python3
"""Decide each step of an epic run for /sdlc:run. Claude dispatches what this says and nothing more.

    run.py begin EPIC-n    open a run; prints the Notion reads to make (both views, then the epic)
    run.py plan EPIC-n     choose the tickets, give each a Risk, agent and model; save run/EPIC-n.json
    run.py next EPIC-n     the actions to do now: dispatch, send, review, ask, wait or done
                           (--session <id>, if given, must be the session that planned the run)
    run.py dispatched EPIC-n TKT-n   a dispatch was made: stamp the time again (next stamps it too)
    run.py send-failed EPIC-n TKT-n  a SendMessage failed: next starts a fresh subagent instead
    run.py answer EPIC-n TKT-n amend|split|send-back|stop   the user's answer to an ask
    run.py summary EPIC-n  what to tell the user at the end
    run.py end             close the Notion run (plan already does)

All take --data <plugin data folder>; begin, plan and end take --session <session id>, next may. After plan, only
local files are read: the run state <data>/run/EPIC-n.json, the subagents' reports
(implement/TKT-n.report.json), the reviewer's files (implement/TKT-n.review.md) and the claims
(claims/<session>.json) that say which subagent works on which ticket.
Exit codes: 0 ok, 2 stop (message on stderr), 3 Notion must first be read as {"need": [...]} says.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import fcntl
import json
import os
import sys
import time
from pathlib import Path

import replies
from implement import ticket_number, load_state, main_checkout, origin_repo, single, state_path
from plan import epic_number
from replies import Need, Stop, page_id, relation
from sync_plan import load_config

NORMAL, HIGH = "sdlc-implementer", "sdlc-implementer-high"
RISKS = ("Normal", "High")
CHOICES = ("amend", "split", "send-back", "stop")
RESUMES = 2  # a ticket is resumed at most this often
FINISHED = ("done", "stopped")
RISK_OFF = ("Add Risk and Risk reason to the tickets database, and set \"risk\": true in "
            ".claude/sdlc.json, to use High.")


# --- the run state: run/EPIC-n.json ------------------------------------------

def run_path(data, epic):
    if not data or "$" in str(data):
        raise Stop("--data must be the plugin's data folder.")
    return Path(data) / "run" / ("EPIC-%d.json" % epic)


def load_run(data, epic):
    path = run_path(data, epic)
    if not path.is_file():
        raise Stop("EPIC-%d has no run on this machine. Run `run.py begin EPIC-%d` and plan it first."
                   % (epic, epic))
    return json.loads(path.read_text(encoding="utf-8"))


def save_run(data, state):
    path = run_path(data, state["epic"])
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # a reader never sees half a file: write beside it, then swap
    temp = path.with_name("%s.%d.tmp" % (path.name, os.getpid()))
    replies._save(temp, state)
    os.replace(str(temp), str(path))


@contextlib.contextmanager
def locked(data):
    """Held around load -> change -> save, so parallel calls cannot undo one another."""
    folder = run_path(data, 1).parent
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = os.open(str(folder), os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield
    finally:
        os.close(lock)


def new_state(epic, session, plan, max_parallel, risk_off, risk_missing, seen):
    """The run's state; `seen` is the `at` of each ticket's report that was there before the run."""
    return {
        "epic": epic, "session": session, "max_parallel": max_parallel, "risk_off": risk_off,
        "risk_missing": risk_missing,
        "tickets": {t["ticket"]: {
            "number": replies._number(t["ticket"]), "risk": t["risk"], "agent": t["agent"],
            "model": t["model"], "state": "waiting", "phase": "resume" if t["resume"] else "start",
            "resumes": 0, "reviewed": False, "last_report_at": seen.get(t["ticket"], 0),
            "dispatched_at": None, "last_review_at": 0, "answer": None, "sent": None, "claim_lost": False, "result": None,
            "pr": None, "stop": None, "to_file": []} for t in plan},
    }


# --- what to do next: pure ---------------------------------------------------

def review_message(path):
    return ("Read %s; fix every must-fix finding, verify again, and finish. List every finding "
            "you did not fix in the pull request summary. Then end with implement.py report." % path)


def prompt_for(session, name, phase, ticket, reviews):
    """The dispatch prompt. A fresh agent has no conductor message to read, so for the phases that
    carry one (review-fix, amend-approved) the prompt holds what the `send` message would hold."""
    prompt = ("Work ticket %s. Use --session %s--%s. Phase: %s. Follow your instructions; "
              "end with implement.py report." % (name, session, name, phase))
    if phase == "review-fix" and name in reviews:
        prompt += " " + review_message(reviews[name]["path"])
    elif phase == "amend-approved" and ticket["stop"]:
        prompt += (" The user approved this amend: %s Make it as the amend step says, then carry "
                   "on from where you stopped." % ticket["stop"])
    return prompt


def dispatch(session, name, ticket, phase, now, reviews):
    ticket["state"], ticket["phase"] = "running", phase
    ticket["dispatched_at"], ticket["sent"], ticket["claim_lost"] = now, None, False
    return {"do": "dispatch", "ticket": name, "agent": ticket["agent"], "model": ticket["model"],
            "prompt": prompt_for(session, name, phase, ticket, reviews)}


def claimed_agent(claims, session, name):
    """The newest subagent that claimed this ticket's run, or None."""
    wanted = "%s--%s" % (session, name)
    found = [agent for agent, value in claims.items() if replies.claim_folder_name(value) == wanted]
    return found[-1] if found else None


def stopped(ticket, why):
    ticket["state"], ticket["result"], ticket["stop"] = "stopped", "STOPPED", why


def consume(name, ticket, report, actions, now, reviews):
    """Act on a report that has not been acted on."""
    ticket["last_report_at"], ticket["sent"] = report["at"], None
    ticket["pr"] = report.get("pr") or ticket["pr"]
    for line in report.get("to_file") or []:
        if line not in ticket["to_file"]:
            ticket["to_file"].append(line)
    result = report["result"]
    if result == "DONE":
        ticket["state"], ticket["result"] = "done", "DONE"
    elif result == "REVIEW":
        if ticket["agent"] != HIGH:
            stopped(ticket, "The implementer asked for a review, but this ticket is not High risk.")
        elif ticket["reviewed"]:
            stopped(ticket, "The implementer asked for a second review; there is one fix round.")
        else:
            local = report["local"]
            ticket["state"], ticket["reviewed"], ticket["dispatched_at"] = "reviewing", True, now
            actions.append({"do": "review", "ticket": name, "prompt": (
                "Review ticket %s. Worktree: %s. Start commit: %s. State file: %s. "
                "Follow your instructions." % (name, local["worktree"], local["base"],
                                               local["state_file"]))})
    elif result == "STOP":
        ticket["state"], ticket["stop"] = "asked", report["stop"]
        actions.append({"do": "ask", "ticket": name, "stop": report["stop"]})
    elif result == "RESUME":
        ticket["resumes"] += 1
        if ticket["resumes"] <= RESUMES:
            # after the review, a fresh agent must be given the review again, not start over
            ticket["state"] = "waiting"
            ticket["phase"] = "review-fix" if ticket["reviewed"] and name in reviews else "resume"
        else:
            stopped(ticket, "Resumed %d times, and it still has not finished." % RESUMES)
    else:  # REFUSED: the message is kept for the summary
        stopped(ticket, report.get("stop") or "The implementer refused.")


def send_or_dispatch(session, name, ticket, claims, message, phase, actions, now, reviews):
    """Tell the ticket's own subagent; if no subagent claimed the ticket (or a send to it failed),
    start a fresh one."""
    agent_id = None if ticket["claim_lost"] else claimed_agent(claims, session, name)
    if agent_id:
        ticket["state"], ticket["sent"], ticket["dispatched_at"] = "running", phase, now
        actions.append({"do": "send", "ticket": name, "agent_id": agent_id, "message": message})
    else:
        actions.append(dispatch(session, name, ticket, phase, now, reviews))


def next_actions(state, reports, reviews, claims, session, now=None):
    """(actions, new state). `reports` is {ticket: report file, plus "local": {worktree, base,
    state_file} from the ticket's state}; `reviews` is {ticket: {"path", "at"}}; `claims` is the
    claims file. Every dispatch, send and review is stamped `now` (default: the clock), so a review
    file older than it is never taken for the answer. Nothing is read or written here."""
    now = time.time_ns() if now is None else now
    state = copy.deepcopy(state)
    tickets = state["tickets"]
    names = sorted(tickets, key=lambda name: tickets[name]["number"])
    actions = []
    for name in names:
        ticket = tickets[name]
        report = reports.get(name)
        if ticket["state"] not in FINISHED and report and report["at"] > ticket["last_report_at"]:
            consume(name, ticket, report, actions, now, reviews)

        review = reviews.get(name)
        if ticket["state"] == "reviewing" and review \
                and review["at"] > max(ticket["dispatched_at"] or 0, ticket["last_review_at"]):
            ticket["last_review_at"] = review["at"]
            send_or_dispatch(session, name, ticket, claims, review_message(review["path"]),
                             "review-fix", actions, now, reviews)

        if ticket["state"] == "asked" and ticket["answer"]:
            answer, ticket["answer"] = ticket["answer"], None
            if answer == "amend":
                send_or_dispatch(session, name, ticket, claims, (
                    "The user approved the amend you proposed. Make it as the amend step says, "
                    "then carry on from where you stopped and end with implement.py report."),
                    "amend-approved", actions, now, reviews)
            else:
                stopped(ticket, "%s (answered: %s)" % (ticket["stop"], answer))

    running = sum(t["state"] == "running" for t in tickets.values())
    for name in names:
        if tickets[name]["state"] == "waiting" and running < state["max_parallel"]:
            actions.append(dispatch(session, name, tickets[name], tickets[name]["phase"], now,
                                    reviews))
            running += 1

    if not actions:
        busy = any(t["state"] not in FINISHED for t in tickets.values())
        if busy:
            # `asked` is an open question for the user, not a stuck ticket: the skill keeps it in
            # front of the user. Only `running` tickets with no live background agent are stuck.
            actions.append({"do": "wait", "running": [n for n in names if tickets[n]["state"] in ("running", "reviewing")],
                            "asked": [n for n in names if tickets[n]["state"] == "asked"]})
        else:
            actions.append({"do": "done"})
    return actions, state


# --- the Notion run: begin and plan ------------------------------------------

def begin(args):
    os.chdir(main_checkout())  # the config of the main checkout, also from inside a worktree
    config = load_config()
    number = epic_number(args.epic)
    replies.begin(args.data, args.session, config, "run", {"epic": number})
    view = 'Query the %s view (mode "view", page_size 100, with no property filter, so every property comes back): %s'
    return {"epic": "EPIC-%d" % number, "read": [
        view % ("tickets", config["notion"]["ticketsView"]),
        view % ("epics", config["notion"]["epicsView"]),
        "Then fetch the page of EPIC-%d: its URL is in the epics view's result." % number]}


def report_at(data, number):
    return (load_report(data, number) or {}).get("at", 0)


def load_report(data, number):
    path = state_path(data, number).with_name("TKT-%d.report.json" % number)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def plan(args):
    saved = replies.Replies(args.data, args.session, "run")
    number = saved.details["epic"]
    if epic_number(args.epic) != number:
        raise Stop("The run open in this session is for EPIC-%d, not %s. Run `run.py begin %s` "
                   "first." % (number, args.epic, args.epic))
    views, wanted = {}, []
    for which in ("tickets", "epics"):
        try:
            views[which] = saved.view(which, 0)
        except Need as need:
            wanted += need.reads
    if wanted:
        raise Need(wanted)
    epic = next((r for r in views["epics"] if replies._number(r.get("Epic ID")) == number), None)
    if epic is None:
        raise Stop("EPIC-%d is not in the epics view; the view may be filtering it out." % number)
    if epic.get("Status") in ("Done", "Dropped"):
        raise Stop("EPIC-%d is %s. Nothing was planned." % (number, epic["Status"]))
    found = saved.page("epics", epic["url"])
    if found is None:
        raise Need(["Fetch the epic page: %s" % epic["url"]])
    epic_id = page_id(epic["url"])
    listed = {page_id(url) for url in relation(found[0].get("Tickets"))}

    config = saved.config
    risk_on = bool(config.get("risk"))
    here = (origin_repo(main_checkout()) or "").lower()
    chosen, missing = [], []
    for row in sorted(views["tickets"], key=lambda r: replies._number(r.get("Ticket ID")) or 0):
        name = "TKT-%s" % replies._number(row.get("Ticket ID"))
        belongs = epic_id in map(page_id, relation(row.get("Epic"))) or page_id(row["url"]) in listed
        if not belongs or row.get("Type") != "Task" or single(row.get("Owner")) != "Agent" \
                or str(row.get("Repo") or "").lower() != here:
            continue
        number_ = replies._number(row.get("Ticket ID"))
        resume = row.get("Status") == "In progress" and load_state(args.data, number_) is not None
        if row.get("Status") != "Ready" and not resume:
            continue
        risk = single(row.get("Risk")) if risk_on else ""
        if risk_on and risk not in RISKS:
            missing.append(name)
        high = risk == "High"
        chosen.append({"ticket": name, "risk": "High" if high else "Normal",
                       "agent": HIGH if high else NORMAL, "model": "opus" if high else "sonnet",
                       "resume": resume})

    max_parallel = config.get("maxParallel", 3)
    state = new_state(number, args.session, chosen, max_parallel, not risk_on, missing,
                      {t["ticket"]: report_at(args.data, replies._number(t["ticket"]))
                       for t in chosen})
    save_run(args.data, state)
    replies.end(args.data, args.session)
    planned = {"epic": "EPIC-%d" % number, "tickets": chosen, "risk_off": not risk_on,
               "risk_missing": missing, "max_parallel": max_parallel}
    if not risk_on:
        planned["risk_note"] = RISK_OFF
    return planned


# --- the loop: next, dispatched, answer, summary -----------------------------

def ticket_name(text):
    return "TKT-%d" % ticket_number(text)


def known(state, text):
    name = ticket_name(text)
    if name not in state["tickets"]:
        raise Stop("%s is not in the run of EPIC-%d." % (name, state["epic"]))
    return name, state["tickets"][name]


def next_step(args):
    state = load_run(args.data, epic_number(args.epic))
    if args.session and args.session != state["session"]:
        # the claims that tie a subagent to its ticket are saved under the session that planned
        raise Stop("This run was planned in another session. Run /sdlc:run EPIC-%d again."
                   % state["epic"])
    reports, reviews = {}, {}
    for name, ticket in state["tickets"].items():
        report = load_report(args.data, ticket["number"])
        if report:
            local = load_state(args.data, ticket["number"]) or {}
            report["local"] = {"worktree": local.get("worktree"), "base": local.get("base"),
                               "state_file": str(state_path(args.data, ticket["number"]))}
            reports[name] = report
        review = state_path(args.data, ticket["number"]).with_name("TKT-%d.review.md"
                                                                  % ticket["number"])
        if review.is_file():
            reviews[name] = {"path": str(review), "at": review.stat().st_mtime_ns}
    claims = replies._claims(replies.claims_path(args.data, state["session"]))
    actions, state = next_actions(state, reports, reviews, claims, state["session"])
    save_run(args.data, state)
    return {"actions": actions}


def dispatched(args):
    state = load_run(args.data, epic_number(args.epic))
    name, ticket = known(state, args.ticket)
    if ticket["state"] not in ("running", "reviewing"):
        raise Stop("%s is %s, not dispatched by `run.py next`." % (name, ticket["state"]))
    ticket["dispatched_at"] = time.time_ns()
    save_run(args.data, state)
    return {"dispatched": name}


def send_failed(args):
    state = load_run(args.data, epic_number(args.epic))
    name, ticket = known(state, args.ticket)
    if not ticket["sent"]:
        raise Stop("%s has no message waiting to be sent, so none can have failed." % name)
    # the claim is no use: the next `next` starts a fresh subagent for the phase the message was for
    ticket["state"], ticket["phase"], ticket["claim_lost"] = "waiting", ticket["sent"], True
    ticket["sent"] = None
    save_run(args.data, state)
    return {"send_failed": name, "phase": ticket["phase"]}


def answer(args):
    state = load_run(args.data, epic_number(args.epic))
    name, ticket = known(state, args.ticket)
    if ticket["state"] != "asked" or ticket["answer"]:
        raise Stop("%s is not waiting for an answer." % name)
    ticket["answer"] = args.choice
    save_run(args.data, state)
    return {"answered": name, "answer": args.choice}


def summary(args):
    state = load_run(args.data, epic_number(args.epic))
    names = sorted(state["tickets"], key=lambda name: state["tickets"][name]["number"])
    shown = [{"ticket": name, "result": state["tickets"][name]["result"]
              or state["tickets"][name]["state"].upper(), "pr": state["tickets"][name]["pr"],
              "agent": state["tickets"][name]["agent"], "model": state["tickets"][name]["model"],
              "stop": state["tickets"][name]["stop"]} for name in names]
    result = {"tickets": shown, "risk_off": state["risk_off"], "risk_missing": state["risk_missing"],
              "to_file": ["%s: %s" % (name, line) for name in names
                          for line in state["tickets"][name]["to_file"]]}
    if state["risk_off"]:
        result["risk_note"] = RISK_OFF
    return result


# --- command line ------------------------------------------------------------

def arguments(argv):
    parser = argparse.ArgumentParser(prog="run.py")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("begin", "plan", "next", "dispatched", "send-failed", "answer", "summary", "end"):
        command = commands.add_parser(name)
        command.add_argument("--data", required=True)
        if name != "end":
            command.add_argument("epic")
        if name in ("dispatched", "send-failed", "answer"):
            command.add_argument("ticket")
        if name == "answer":
            command.add_argument("choice", choices=CHOICES)
        if name in ("begin", "plan", "end"):
            command.add_argument("--session", required=True)
        if name == "next":
            command.add_argument("--session")  # the conductor's own: a change of session is refused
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
            command = {"begin": begin, "plan": plan, "next": next_step, "dispatched": dispatched,
                       "send-failed": send_failed, "answer": answer,
                       "summary": summary}[args.command]
            if args.command in ("plan", "next", "dispatched", "send-failed", "answer"):
                with locked(args.data):  # each of these loads, changes and saves the run's state
                    result = command(args)
            else:
                result = command(args)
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
