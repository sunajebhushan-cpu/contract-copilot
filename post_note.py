#!/usr/bin/env python3
"""Post a single idempotent internal Jira note from a text file.

Used by the routine's AI-enrichment step: the agent writes its enriched note (the
plain-language problem / what-to-change + suggested reply) to a file, then calls this.

    python3 post_note.py <ISSUE_KEY> <NOTE_TEXT_FILE>

Behaviour comes from contract_copilot.jira_client.post_internal_note:
  - idempotent (skips if a prior "🤖 Contract Co-pilot" note already exists on the ticket),
  - honours COPILOT_DRY_RUN=1 (logs the note instead of posting),
  - auth from JIRA_EMAIL / JIRA_TOKEN env vars.
The note text SHOULD start with the "🤖 Contract Co-pilot" header so idempotency and
attribution work. Prints the outcome as JSON.
"""
from __future__ import annotations

import json
import logging
import sys

from contract_copilot import jira_client


def main() -> int:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    if len(sys.argv) != 3:
        print(json.dumps({"error": "usage: post_note.py <ISSUE_KEY> <NOTE_TEXT_FILE>"}))
        return 2
    issue_key, path = sys.argv[1], sys.argv[2]
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            note_text = fh.read()
    except OSError as e:
        print(json.dumps({"error": f"could not read note file: {e}"}))
        return 2
    try:
        result = jira_client.post_internal_note(issue_key, note_text)
    except Exception as e:  # noqa: BLE001 - report cleanly to stdout for the agent
        print(json.dumps({"error": f"{type(e).__name__}: {e}", "issue": issue_key}))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
