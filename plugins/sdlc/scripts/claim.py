#!/usr/bin/env python3
"""Record which ticket run a subagent works on, so its Notion replies are saved there.

Run as a PreToolUse hook on Bash. A subagent's hook payload carries the parent's session_id, so the
replies hook cannot tell two implementers apart by session. When a subagent (the payload has an
agent_id) runs implement.py with --session <session_id>--TKT-n, this records agent_id -> that run's
folder name in <data>/claims/<session_id>.json. replies.py then saves that agent's replies there.
"""

from __future__ import annotations

import json
import os
import re
import sys

import replies


def claim(payload, data):
    """The run folder name claimed for the payload's agent, or None if the call claims nothing."""
    agent, session = payload.get("agent_id"), payload.get("session_id")
    if not agent or not isinstance(session, str):
        return None
    command = str((payload.get("tool_input") or {}).get("command", ""))
    # across lines too (a command continued with a backslash), and with --session=<name> as well
    found = re.search(r"implement\.py\S*\s+.*--session(?:\s+|=)[\"']?(%s--TKT-\d+)\b"
                      % re.escape(session), command, re.DOTALL)
    if not found:
        return None
    replies.save_claim(data, session, agent, found.group(1))
    return found.group(1)


def main():
    # a hook must never get in the way of the tool call, whatever it was handed
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        claim(payload, os.environ.get("CLAUDE_PLUGIN_DATA"))
    except Exception as error:  # the agent's replies are then not saved, and its script asks again
        print("sdlc: a ticket run was not claimed: %s" % error, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
