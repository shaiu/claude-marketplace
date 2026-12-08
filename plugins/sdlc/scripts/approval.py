#!/usr/bin/env python3
"""Record the user's typed yes to a change /sdlc:refine proposed, so the model cannot approve it.

Run as a UserPromptSubmit hook. It acts only when this session has a proposal waiting
(<data>/refine/pending/<session>.json). If the prompt the user typed says "yes" and names the
proposal's code, it writes <data>/refine/approvals/<code>.json. It keeps nothing of the prompt.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

SECOND = 10 ** 9
PROPOSAL_LASTS = 24 * 3600 * SECOND


def folder(data):
    if not data or "$" in str(data):
        raise ValueError("no plugin data folder")
    return Path(data) / "refine"


def save(path, record):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        json.dump(record, file)


def capture(payload, data):
    session = str(payload.get("session_id") or "")
    if not re.fullmatch(r"[A-Za-z0-9-]+", session):
        return
    pending = folder(data) / "pending" / ("%s.json" % session)
    if not pending.is_file():
        return
    prompt = str(payload.get("prompt") or "")
    if not re.search(r"\byes\b", prompt, re.IGNORECASE):
        return
    now = time.time_ns()
    for waiting in json.loads(pending.read_text(encoding="utf-8")).get("codes", []):
        code = str(waiting.get("code", ""))
        if (re.fullmatch(r"[A-Z]{2}-[A-Z0-9]{4}", code) and waiting.get("at", 0) > now - PROPOSAL_LASTS
                and re.search(r"(?<![A-Za-z0-9-])%s(?![A-Za-z0-9])" % re.escape(code), prompt,
                              re.IGNORECASE)):
            save(folder(data) / "approvals" / ("%s.json" % code), {"session": session, "at": now})


def main():
    # a hook must never get in the way of the prompt, whatever it was handed; it prints nothing,
    # because a UserPromptSubmit hook's output is added to the conversation
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        capture(payload, os.environ.get("CLAUDE_PLUGIN_DATA"))
    except Exception as error:
        print("sdlc: an approval was not recorded: %s" % error, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
