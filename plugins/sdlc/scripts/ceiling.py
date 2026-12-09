#!/usr/bin/env python3
"""Tell an implementer subagent to wrap up once its context reaches the ceiling.

Run as a PostToolUse hook on every tool. For a subagent of type sdlc:sdlc-implementer*, this reads the
size of its last model call from its transcript. At or above the ceiling (config "contextCeiling",
default 150000 tokens) it adds a note to the tool result that tells the agent to commit, end its ticket
run, report RESULT: RESUME and stop. The run can then be resumed in a fresh agent.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import replies

DEFAULT_CEILING = replies.DEFAULT_CEILING
TAIL = 256 * 1024
NOTE = ("sdlc: context ceiling reached (%d tokens). Commit your work, run implement.py end, "
        "write your report with RESULT: RESUME, and stop.")


def context_size(transcript):
    """Tokens in the context of the last model call in the transcript, or None if unknown.

    Reads only the last 256 KiB and uses the last complete line of type "assistant".
    """
    try:
        with open(str(transcript), "rb") as file:
            size = file.seek(0, os.SEEK_END)
            file.seek(max(0, size - TAIL))
            lines = file.read().split(b"\n")
            if size > TAIL:
                lines = lines[1:]  # the first line is cut off
    except OSError:
        return None
    for raw in reversed(lines):
        try:
            record = json.loads(raw.decode("utf-8"))
        except ValueError:  # includes a last line cut in half
            continue
        if not isinstance(record, dict) or record.get("type") != "assistant":
            continue
        usage = (record.get("message") or {}).get("usage")
        if not isinstance(usage, dict):
            continue
        total = 0
        for key in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
            value = usage.get(key, 0)
            total += value if isinstance(value, int) and not isinstance(value, bool) else 0
        return total
    return None


def _ceiling(folder):
    """The ceiling of an older claim, which kept none: the run's config, if the run is still open."""
    try:
        config = json.loads((folder / "run.json").read_text(encoding="utf-8")).get("config")
        value = config.get("contextCeiling", DEFAULT_CEILING)
    except (OSError, ValueError, AttributeError):
        return DEFAULT_CEILING
    return value if isinstance(value, int) and not isinstance(value, bool) else DEFAULT_CEILING


def check(payload, data):
    """The hook's output when the agent is at its ceiling, else None."""
    agent, session = payload.get("agent_id"), payload.get("session_id")
    if not agent or not isinstance(session, str) or not payload.get("transcript_path"):
        return None
    if not str(payload.get("agent_type", "")).startswith("sdlc:sdlc-implementer"):
        return None
    folder = replies.claimed_folder(data, session, agent)
    if folder is None:  # no ticket run claimed yet, so there is nothing to resume
        return None
    transcript = Path(payload["transcript_path"]).parent / session / "subagents" / ("agent-%s.jsonl" % agent)
    tokens = context_size(transcript)
    if tokens is None:
        return None
    # the claim holds the ceiling: `implement.py end` deletes the run folder long before the work ends
    limit = replies.claimed_ceiling(data, session, agent)
    if tokens < (_ceiling(folder) if limit is None else limit):
        return None
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": NOTE % tokens}}


def main():
    # a hook must never get in the way of the tool call, whatever it was handed
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        result = check(payload, os.environ.get("CLAUDE_PLUGIN_DATA"))
        if result:
            print(json.dumps(result))
    except Exception as error:
        print("sdlc: the context ceiling was not checked: %s" % error, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
