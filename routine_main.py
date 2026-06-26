#!/usr/bin/env python3
"""Cloud-routine entrypoint for the A&I Contract Co-pilot daily scan.

Thin wrapper over ``contract_copilot``. Verdicts are 100% deterministic — there is no
LLM in the review path:
  1. Query Ask Legal (Jira) for A&I contract tickets created in the last 24h.
  2. Download each ticket's PDF contract and extract its text (pypdf, via the Jira client).
  3. Run the deterministic, adversarially-hardened engine.
  4. Print a Slack-ready digest between markers (posted verbatim by the routine's agent).
  5. Optionally (``COPILOT_WRITE_JIRA=1``) post an idempotent internal note per ticket.

The Slack message MUST stay on stdout between the EXACT ``<<<SLACK_MESSAGE>>>`` /
``<<<END_SLACK_MESSAGE>>>`` markers — the cloud routine parses these. All diagnostics
go through ``logging`` to stderr, never between the markers. On a fatal error a single
``⚠️ Contract Co-pilot scan failed: <reason>`` line is emitted between the markers so the
routine relays it instead of dying silently.

Auth / network (set on the routine's ENVIRONMENT — never committed):
  JIRA_EMAIL, JIRA_TOKEN     Atlassian API token (read; write needs comment perm)
  JIRA_BASE                  optional; defaults to https://taptapsend.atlassian.net
  COPILOT_WRITE_JIRA=1       enable per-ticket internal-note write-back (default OFF)
  COPILOT_DRY_RUN=1          log the note instead of posting it
Requires outbound access to the Jira host + its attachment CDN (Custom egress).
"""
from __future__ import annotations

import logging
import sys

from contract_copilot import review as review_mod
from contract_copilot import slackfmt

log = logging.getLogger("contract_copilot.routine")

SLACK_START = "<<<SLACK_MESSAGE>>>"
SLACK_END = "<<<END_SLACK_MESSAGE>>>"


def _emit_slack(message: str) -> None:
    """Print a message between the exact markers the cloud routine parses (stdout only)."""
    print(SLACK_START)
    print(message)
    print(SLACK_END)


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,  # diagnostics on stderr — never between the Slack markers
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        tickets = review_mod.run_scan()
    except Exception as e:  # noqa: BLE001 - never die silently; relay a short alert to Slack
        log.exception("scan failed")
        _emit_slack(slackfmt.failure_alert(f"{type(e).__name__}: {e}"))
        return 1

    _emit_slack(slackfmt.slack_message(tickets))
    summary = ", ".join(f"{t['key']}={t['verdict']}" for t in tickets) or "none"
    log.info("%d A&I ticket(s) in last 24h: %s", len(tickets), summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
