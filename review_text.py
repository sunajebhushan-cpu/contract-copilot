#!/usr/bin/env python3
"""Run the deterministic engine on a contract text file and print the verdict as JSON.

Thin wrapper over ``contract_copilot.engine``. Used by the cloud routine for the
"Drive-link" path: the agent reads a Google Doc / PDF link via the Google Drive
connector (which extracts the text for us), writes that text to a file, and runs this
to get a deterministic verdict — so the engine, not the LLM, decides. No Jira token or
custom egress needed for this path.

    python3 review_text.py <contract_text_file>
    -> {"verdict": "...", "template_type": "...", "reasons": [...], ...}
"""
from __future__ import annotations

import json
import sys

from contract_copilot.engine import review


def main() -> int:
    if len(sys.argv) != 2:
        print(json.dumps({"error": "usage: review_text.py <file>"}))
        return 2
    try:
        with open(sys.argv[1], encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError as e:
        print(json.dumps({"error": f"could not read file: {e}"}))
        return 2
    print(json.dumps(review(text), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
