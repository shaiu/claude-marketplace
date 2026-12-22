#!/usr/bin/env python3
"""Keep what Notion returned during a run, so no ticket data passes through the model.

Run as a PostToolUse hook, it saves the replies about the configured databases, and only while a
run of /sdlc:sync, /sdlc:ticket, /sdlc:implement, /sdlc:refine or /sdlc:review is open for the session. Their scripts read them back.
A subagent's replies go to the ticket run it claimed (claim.py), never to the session's own run.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

DEFAULT_CEILING = 150000  # context tokens, when the config sets no "contextCeiling"
SECOND = 10 ** 9
RUN_LASTS = 30 * 60 * SECOND  # after this the hook stops saving, even if nobody ended the run
READ_LASTS = 15 * 60 * SECOND  # an older read is asked for again
SAVED_TO = re.compile(r"saved to (/[^\n]*?/tool-results/[^\n/]+?\.(?:txt|json))")
NEEDED = {
    "epics": ("Epic", "Epic ID", "Status", "Tickets"),
    "tickets": ("Ticket", "Ticket ID", "Status", "Type", "Key", "Repo", "Branch", "PR",
                "Hold until", "Depends on", "Epic"),
}
MARKER = "/sdlc:sync"


class Stop(Exception):
    """Something is wrong enough that nothing should be written."""


class Need(Exception):
    """Reads that have not happened yet, in words."""

    def __init__(self, reads):
        super().__init__(reads)
        self.reads = reads


def page_id(url):
    compact = str(url).split("?")[0].rstrip("/").replace("-", "").lower()
    found = re.search(r"[0-9a-f]{32}$", compact)
    if not found:
        raise Stop("Not a Notion page URL: %r" % url)
    return found.group(0)


def relation(value):
    """Page URLs from a relation: a list, that list encoded in a string, or either nested."""
    if not value:
        return []
    if isinstance(value, str):
        if not value.lstrip().startswith("["):
            return [value]
        try:
            value = json.loads(value)
        except ValueError:
            raise Stop("Not a list of page URLs: %r" % value)
    return [url for item in value for url in relation(item)]


def view_id(url):
    found = re.search(r"[?&]v=([0-9A-Za-z-]+)", str(url))
    return found.group(1).replace("-", "").lower() if found else None


def source_id(url):
    return str(url).replace("-", "").lower()


def bare(source):
    """A data source's id however it is written: with or without collection:// and dashes."""
    return source_id(str(source or "").replace("collection://", ""))


# --- the run's folder --------------------------------------------------------

def run_folder(data, session):
    if not data or "$" in str(data) or not re.fullmatch(r"[A-Za-z0-9-]+", session or ""):
        raise Stop("--data and --session must be the plugin's data folder and this session's id.")
    return Path(data) / "runs" / session


def begin(data, session, config, command="sync", details=None):
    runs = run_folder(data, session).parent
    now = time.time_ns()
    # only this exact run starts over; a ticket run (<session>--TKT-n) is left alone unless a day old
    for old in runs.glob("*"):
        if old.name == session or _started(old) < now - 24 * 3600 * SECOND:
            shutil.rmtree(old, ignore_errors=True)
    for old in (Path(data) / "claims").glob("*.json*"):
        try:
            if old.stat().st_mtime_ns < now - 24 * 3600 * SECOND:
                old.unlink()
        except OSError:
            pass
    folder = runs / session
    folder.mkdir(parents=True, mode=0o700)
    _save(folder / "run.json", {"started": now, "config": config, "command": command,
                                "details": details or {}})


def end(data, session):
    shutil.rmtree(run_folder(data, session), ignore_errors=True)


def _started(folder):
    try:
        return json.loads((folder / "run.json").read_text(encoding="utf-8"))["started"]
    except (OSError, ValueError, KeyError):
        return 0


# --- which subagent works on which ticket run -------------------------------

def claims_path(data, session):
    """<data>/claims/<session>.json: {agent_id: {"folder": "<session>--TKT-n", "ceiling": N}},
    written by the claim hook. The claim outlives the run folder, which `implement.py end` deletes,
    so the ceiling is kept here. An older file holds the folder name alone as the value."""
    run_folder(data, session)
    return Path(data) / "claims" / ("%s.json" % session)


def _claims(path):
    try:
        claims = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return claims if isinstance(claims, dict) else {}


def claim_folder_name(value):
    """The run folder name in a claims file's value, in either shape, or None."""
    name = value.get("folder") if isinstance(value, dict) else value
    return name if isinstance(name, str) else None


def claim_ceiling(value):
    """The context ceiling in a claims file's value, or None (an older claim has none)."""
    ceiling = value.get("ceiling") if isinstance(value, dict) else None
    return ceiling if isinstance(ceiling, int) and not isinstance(ceiling, bool) else None


@contextlib.contextmanager
def exclusive(folder):
    """Hold an exclusive lock on the folder (made, 0o700, if missing) while the block runs, so
    parallel processes take turns."""
    import fcntl  # not needed by every importer

    Path(folder).mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = os.open(str(folder), os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield
    finally:
        os.close(lock)


def save_claim(data, session, agent_id, folder_name, ceiling=None):
    """Record that the agent works on the run. Without a `ceiling` (the config could not be read)
    the agent keeps the one it had for this run, or gets the default."""
    run_folder(data, folder_name)
    path = claims_path(data, session)
    # hooks of parallel subagents run at once: without the lock one claim could undo another
    with exclusive(path.parent):
        claims = _claims(path)
        before = claims.get(str(agent_id))
        if ceiling is None and claim_folder_name(before) == folder_name:
            ceiling = claim_ceiling(before)
        claims[str(agent_id)] = {"folder": folder_name,
                                 "ceiling": DEFAULT_CEILING if ceiling is None else ceiling}
        temp = path.with_name("%s.%d.tmp" % (path.name, os.getpid()))
        _save(temp, claims)
        os.replace(str(temp), str(path))


def claimed_folder(data, session, agent_id):
    """The run folder the agent claimed, or None. Only a ticket run of this same session counts."""
    name = claim_folder_name(_claims(claims_path(data, session)).get(str(agent_id)))
    if not isinstance(name, str) or not re.fullmatch(re.escape(session) + r"--TKT-\d+", name):
        return None
    return run_folder(data, name)


def claimed_ceiling(data, session, agent_id):
    """The context ceiling recorded with the agent's claim, or None."""
    return claim_ceiling(_claims(claims_path(data, session)).get(str(agent_id)))


def _save(path, record):
    descriptor = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        json.dump(record, file, ensure_ascii=False)


# --- the hook ----------------------------------------------------------------

def capture(payload, data):
    session, agent = payload.get("session_id"), payload.get("agent_id")
    if agent:
        # a subagent shares the session's id: its replies belong only to the ticket run it claimed
        folder = claimed_folder(data, session, agent)
        if folder is None:
            return
    else:
        folder = run_folder(data, session)
    if _started(folder) < time.time_ns() - RUN_LASTS:
        return
    config = json.loads((folder / "run.json").read_text(encoding="utf-8"))["config"]
    record = _record(payload, config["notion"])
    if record:
        record["at"] = time.time_ns()
        _save(folder / ("%d.json" % record["at"]), record)


def _record(payload, notion):
    tool = str(payload.get("tool_name", ""))
    tool_input = payload.get("tool_input") or {}
    if re.search(r"update[-_]page$", tool):
        return {"kind": "write", "page": page_id(tool_input.get("page_id"))}

    if re.search(r"create[-_]pages$", tool):
        parent = tool_input.get("parent") or {}
        into = bare(parent.get("data_source_id")) if isinstance(parent, dict) else None
        which = {bare(notion["tickets"]): "tickets", bare(notion["epics"]): "epics"}.get(into)
        if which is None:
            return None
        reply = _reply(payload) or {}
        created = [str(p.get("url") or p.get("id")).split("?")[0]
                   for p in reply.get("pages") or [] if isinstance(p, dict)]
        # a create that returned no page (failed, or left to run in the background) still counts:
        # filing again could make a second ticket
        return {"kind": "create", "which": which, "pages": created, "reply": reply}

    if re.search(r"query[-_]data[-_]sources$", tool):
        asked = tool_input.get("data", tool_input)
        if asked.get("mode") != "view" or asked.get("archive_status", "active") != "active":
            return None
        for which in ("epics", "tickets"):
            if view_id(asked.get("view_url")) == view_id(notion[which + "View"]):
                reply = _reply(payload)
                if not isinstance((reply or {}).get("results"), list):
                    return None
                return {"kind": "view", "which": which, "cursor": asked.get("start_cursor"),
                        "properties": asked.get("filter_properties"), "reply": reply}
        return None

    if re.search(r"fetch$", tool):
        reply = _reply(payload)
        text = str((reply or {}).get("text", ""))
        parent = re.search(r'<parent-data-source url="([^"]+)"', text)
        for which in ("epics", "tickets"):
            if parent and source_id(parent.group(1)) == source_id(notion[which]):
                return {"kind": "page", "which": which, "page": page_id(reply["url"]),
                        "reply": reply}
    return None


def _reply(payload):
    """The tool's reply as JSON, from the file Claude Code saved it to if it was too big."""
    response = payload.get("tool_response")
    if isinstance(response, list):
        response = "".join(block.get("text", "") for block in response if isinstance(block, dict))
    try:
        parsed = json.loads(response)
    except (TypeError, ValueError):
        named = SAVED_TO.search(str(response))
        if not named:
            return None
        saved = Path(named.group(1)).resolve()
        # only this project's own folder of saved results, never a path a reply invents
        if Path(payload["transcript_path"]).resolve().parent not in saved.parents:
            return None
        parsed = json.loads(saved.read_text(encoding="utf-8"))
    return parsed if isinstance(parsed, dict) else None


# --- reading them back -------------------------------------------------------

SCRIPTS = {"sync": "sync_plan.py", "ticket": "ticket.py", "implement": "implement.py",
           "refine": "refine.py", "plan": "plan.py", "run": "run.py", "review": "review.py"}


class Replies:
    """The reads of the open run. Some reads count only if made after the last write."""

    def __init__(self, data, session, command="sync"):
        folder = run_folder(data, session)
        begin = "Run `%s begin` first, then read Notion." % SCRIPTS[command]
        if not (folder / "run.json").is_file():
            raise Stop("No %s run is open. %s" % (command, begin))
        run = json.loads((folder / "run.json").read_text(encoding="utf-8"))
        if run.get("command", "sync") != command:
            raise Stop("The run open in this session is a %s run, not a %s run. %s"
                       % (run.get("command", "sync"), command, begin))
        if _started(folder) < time.time_ns() - RUN_LASTS:
            raise Stop("This %s run is too old to save any more reads. %s" % (command, begin))
        self.folder = folder
        self.config = run["config"]
        self.details = run.get("details") or {}
        self.records = sorted(
            (json.loads(path.read_text(encoding="utf-8")) for path in folder.glob("[0-9]*.json")),
            key=lambda record: record["at"])
        self.creates = [r for r in self.records if r["kind"] == "create"]
        self.writes = [r for r in self.records if r["kind"] in ("write", "create")]
        self.after_write = self.writes[-1]["at"] if self.writes else 0

    def _recent(self, kind, which, after):
        oldest = max(after, time.time_ns() - READ_LASTS)
        return [r for r in self.records
                if r["kind"] == kind and r["which"] == which and r["at"] > oldest]

    def view(self, which, after):
        """Every row of a view, following its pages from the latest first one."""
        url = self.config["notion"][which + "View"]
        ask = "Query the %s view (mode \"view\", page_size 100): %s" % (which, url)
        pages = self._recent("view", which, after)
        firsts = [r for r in pages if not r["cursor"]]
        if not firsts:
            raise Need([ask])
        page, rows = firsts[-1], []
        start = page["at"]
        while True:
            asked = page["properties"]
            if asked not in (None, "all"):
                left_out = [n for n in NEEDED[which]
                            if not isinstance(asked, list) or n not in asked]
                if left_out:
                    raise Need(["%s, with filter_properties including: %s"
                                % (ask, ", ".join(left_out))])
            rows += page["reply"]["results"]
            if not page["reply"].get("has_more"):
                return list({row["url"]: row for row in rows}.values())
            cursor = page["reply"].get("next_cursor")
            following = [r for r in pages if r["cursor"] == cursor and r["at"] > start]
            if not following:
                raise Need(["%s, with start_cursor %s" % (ask, cursor)])
            page = following[-1]

    def fetched_epics(self):
        """Epic pages fetched in this run, as rows, for when the epics view cannot be queried."""
        rows = []
        for record in self._recent("page", "epics", 0):
            found = re.search(r"<properties>\n(.*?)\n</properties>", record["reply"]["text"], re.DOTALL)
            if found:
                properties = json.loads(found.group(1))
                rows.append(dict(properties, url=record["reply"]["url"].split("?")[0]))
        return rows

    def save(self, name, record):
        """Something the script itself keeps for the rest of the run."""
        _save(self.folder / ("%s.json" % name), record)

    def load(self, name):
        path = self.folder / ("%s.json" % name)
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None

    def page(self, which, url, since=None):
        """A fetched page as (properties, content lines), or None if not fetched since the write
        (or since `since`, for a page this run does not write)."""
        wanted = page_id(url)
        after = self.after_write if since is None else since
        found = [r for r in self._recent("page", which, after) if r["page"] == wanted]
        if not found:
            return None
        reply = found[-1]["reply"]
        if reply.get("truncated") or reply.get("unknown_block_ids") or reply.get("unknown_block_count"):
            raise Stop("The page %s came back truncated or with blocks Notion could not show, so a "
                       "line already on it could be written twice." % url)
        text = reply["text"]
        properties = re.search(r"<properties>\n(.*?)\n</properties>", text, re.DOTALL)
        content = re.search(r"\n<content>\n(.*)\n</content>\n</page>", text, re.DOTALL)
        if not properties or not (content or "<blank-page>" in text):
            raise Stop("Could not find the properties and content of %s in Notion's reply." % url)
        row = dict(json.loads(properties.group(1)), url=url)
        return row, content.group(1).splitlines() if content else []


def _number(value):
    found = re.search(r"\d+$", str(value))
    return int(found.group(0)) if found else None


def open_epics(replies):
    return [{"epic": _number(row.get("Epic ID")), "url": row["url"]}
            for row in replies.view("epics", 0)
            if row.get("Status") not in ("Done", "Dropped") and relation(row.get("Tickets"))]


def assemble(replies, number, without_views=False):
    """One epic's snapshot, built only from saved replies."""
    wanted, views = [], {}
    if without_views:
        views = {"epics": replies.fetched_epics(), "tickets": []}
        if not any(_number(r.get("Epic ID")) == number for r in views["epics"]):
            raise Need(["Fetch the page of EPIC-%d" % number])
    for which, after in () if without_views else (("epics", 0), ("tickets", replies.after_write)):
        try:
            views[which] = replies.view(which, after)
        except Need as need:
            wanted += need.reads

    epic_url = epic_page = None
    if "epics" in views:
        row = next((r for r in views["epics"] if _number(r.get("Epic ID")) == number), None)
        if row is None:
            raise Stop("EPIC-%d is not in the epics view; the view may be filtering it out."
                       % number)
        epic_url = row["url"]
        epic_page = replies.page("epics", epic_url)
        if epic_page is None:
            wanted.append("Fetch the epic page: %s" % epic_url)
    if wanted:
        raise Need(wanted)
    rows = views["tickets"]
    epic_id = page_id(epic_url)
    properties, content = epic_page

    by_id = {page_id(r["url"]): r for r in rows}
    mine = {i: r for i, r in by_id.items()
            if epic_id in map(page_id, relation(r.get("Epic")))}
    others, missing = {}, {}

    def find(url):
        """A row the epic needs: from the view, or from its own page if the view hides it."""
        wanted_id = page_id(url)
        if wanted_id in mine or wanted_id in others or wanted_id in missing:
            return
        found = by_id.get(wanted_id)
        if found is None:
            fetched = replies.page("tickets", url)
            if fetched is None:
                missing[wanted_id] = "Fetch the ticket page: %s" % url
                return
            found = fetched[0]
        belongs = epic_id in map(page_id, relation(found.get("Epic")))
        (mine if belongs else others)[wanted_id] = found

    for url in relation(properties.get("Tickets")):
        find(url)
    for ticket in list(mine.values()):
        for url in relation(ticket.get("Depends on")):
            find(url)
    if missing:
        raise Need(sorted(missing.values()))

    return {
        "epic": {"number": number, "url": epic_url},
        "tickets": list(mine.values()),
        "dependencies": list(others.values()),
        "log": [line for line in content
                if MARKER in line.replace("\\", "") or "/pull/" in line],
    }


def main():
    # a hook must never get in the way of the tool call, whatever it was handed
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        capture(payload, os.environ.get("CLAUDE_PLUGIN_DATA"))
    except Exception as error:  # the script then reports the read as missing
        print("sdlc: a Notion reply was not saved: %s" % error, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
