#!/usr/bin/env python3
"""Cloud-routine entrypoint for the A&I Contract Co-pilot daily scan.

Thin wrapper over ``contract_copilot``. Verdicts are 100% deterministic — there is no
LLM in the review path:
  1. Query Ask Legal (Jira) for A&I contract tickets created in the last 24h.
  2. Download each ticket's PDF contract and extract its text (pypdf, via the Jira client).
  3. Run the deterministic, adversarially-hardened engine.
  4. Print a Slack-ready digest between markers (posted verbatim by the routine's agent).
  5. Optionally (``COPILOT_WRITE_JIRA=1``) post an idempotent internal note per ticket.

Two output modes:
  (default)  Print the deterministic Slack digest between the EXACT
             ``<<<SLACK_MESSAGE>>>`` / ``<<<END_SLACK_MESSAGE>>>`` markers.
  --json     Emit the per-ticket review data (verdict + reasons + meta) as JSON between
             ``<<<COPILOT_DATA>>>`` / ``<<<END_DATA>>>`` markers and post NOTHING. The
             routine's AI step consumes this, writes an actionable note + suggested reply,
             and posts to Slack / Jira itself.

All diagnostics go through ``logging`` to stderr, never between the markers. On a fatal
error a single ``⚠️ Contract Co-pilot scan failed: <reason>`` line is emitted between the
markers so the routine relays it instead of dying silently.

Auth / network (set on the routine's ENVIRONMENT — never committed):
  JIRA_EMAIL, JIRA_TOKEN     Atlassian API token (read; write needs comment perm)
  JIRA_BASE                  optional; defaults to https://taptapsend.atlassian.net
  COPILOT_WRITE_JIRA=1       enable per-ticket internal-note write-back (default OFF)
  COPILOT_DRY_RUN=1          log the note instead of posting it
Requires outbound access to the Jira host + its attachment CDN (Custom egress).
"""
from __future__ import annotations

import argparse
import json
import logging
import sys

from contract_copilot import review as review_mod
from contract_copilot import slackfmt

log = logging.getLogger("contract_copilot.routine")

SLACK_START = "<<<SLACK_MESSAGE>>>"
SLACK_END = "<<<END_SLACK_MESSAGE>>>"

# --json mode emits structured per-ticket review data for the routine's AI-enrichment step.
DATA_START = "<<<COPILOT_DATA>>>"
DATA_END = "<<<END_DATA>>>"


def _emit(start: str, body: str, end: str) -> None:
    """Print a body between the exact markers the cloud routine parses (stdout only)."""
    print(start)
    print(body)
    print(end)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="A&I Contract Co-pilot daily scan")
    parser.add_argument(
        "--json",
        action="store_true",
        help=(
            "emit per-ticket review data as JSON between <<<COPILOT_DATA>>> markers "
            "(no Slack digest, no Jira posting) — used by the routine's AI-enrichment step"
        ),
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,  # diagnostics on stderr — never between the output markers
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    if args.json:
        try:
            tickets = review_mod.scan()  # pure read; the AI step enriches + posts
        except Exception as e:  # noqa: BLE001 - report the error inside the data markers
            log.exception("scan failed")
            _emit(DATA_START, json.dumps({"error": f"{type(e).__name__}: {e}"}), DATA_END)
            return 1
        _emit(DATA_START, json.dumps(tickets, ensure_ascii=False), DATA_END)
        return 0

    try:
        tickets = review_mod.run_scan()
    except Exception as e:  # noqa: BLE001 - never die silently; relay a short alert to Slack
        log.exception("scan failed")
        _emit(SLACK_START, slackfmt.failure_alert(f"{type(e).__name__}: {e}"), SLACK_END)
        return 1

    _emit(SLACK_START, slackfmt.slack_message(tickets), SLACK_END)
    summary = ", ".join(f"{t['key']}={t['verdict']}" for t in tickets) or "none"
    log.info("%d A&I ticket(s) in last 24h: %s", len(tickets), summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
