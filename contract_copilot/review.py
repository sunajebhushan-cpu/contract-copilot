#!/usr/bin/env python3
"""Scan orchestration for the Contract Co-pilot daily routine.

Ties the deterministic engine to the Jira client and the output formatters:
fetch in-scope tickets, review each ticket's PDFs, and (optionally) post the
per-ticket internal note. The Slack digest is produced by ``slackfmt`` and
emitted by the ``routine_main`` entrypoint, not here, so the marker output stays
on stdout untouched by logging.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from . import config, jira_client, slackfmt
from .engine import review

log = logging.getLogger("contract_copilot.review")

# Most-severe-wins when a ticket has several PDFs.
SEVERITY = {"FLAG": 4, "REVIEW": 3, "SKIP": 2, "UNREADABLE": 1, "LIKELY_CLEAN": 0}

TicketReview = dict[str, object]


def _age(created: str) -> str:
    """Format a Jira ``created`` timestamp as a short relative age ("3h ago")."""
    try:
        t = datetime.fromisoformat(created.replace("Z", "+00:00")).astimezone(timezone.utc)
        secs = (datetime.now(timezone.utc) - t).total_seconds()
        return f"{int(secs // 3600)}h ago" if secs >= 3600 else f"{int(secs // 60)}m ago"
    except (ValueError, AttributeError):
        return (created or "")[:10]


def review_ticket(issue: dict) -> TicketReview:
    """Review one Jira issue: download its PDF(s), run the engine, pick the worst verdict.

    Gracefully handles tickets with no PDF (the contract may be a link) and PDFs that
    cannot be read (per-attachment errors are caught so one bad file can't sink the run).
    """
    f = issue.get("fields", {})
    pdfs = [a for a in (f.get("attachment") or []) if a.get("mimeType") == "application/pdf"]
    if not pdfs:
        verdict: str = "UNREADABLE"
        reasons: list[str] = ["No PDF attachment found — contract may be a link; open the ticket."]
    else:
        results = []
        for att in pdfs:
            try:
                r = review(jira_client.attachment_text(att) or "")
            except Exception as e:  # noqa: BLE001 - report per-attachment, keep going
                log.warning(
                    "%s: could not read %s: %s", issue.get("key", "?"), att.get("filename", "?"), e
                )
                r = {
                    "verdict": "UNREADABLE",
                    "reasons": [f"Could not read {att.get('filename', '?')}: {e}"],
                }
            results.append(r)
        # A SKIP just means "this attachment isn't an in-scope SoW" (an ID scan, W-9, brand
        # deck, ...). If ANY attachment is in scope, aggregate only over the in-scope results
        # so an unrelated SKIPped file can't mask the real contract's verdict. Fall back to
        # SKIP only when EVERY attachment is out of scope.
        in_scope = [r for r in results if r["verdict"] != "SKIP"]
        candidates = in_scope or results
        best = None
        for r in candidates:
            # Strictly-greater tie-break keeps the FIRST attachment's reasons on equal severity.
            if best is None or SEVERITY.get(r["verdict"], 0) > SEVERITY.get(best["verdict"], 0):
                best = r
        verdict, reasons = best["verdict"], best.get("reasons", [])  # type: ignore[assignment]
    return {
        "key": issue["key"],
        "url": f"{config.BROWSE_BASE}/browse/{issue['key']}",
        "type": (f.get("customfield_10136") or {}).get("value", "A&I Contract"),
        "status": (f.get("status") or {}).get("name", "?"),
        "reporter": (f.get("reporter") or {}).get("displayName", "?"),
        "assignee": (f.get("assignee") or {}).get("displayName") or "Unassigned",
        "age": _age(f.get("created", "")),
        "files": [a.get("filename", "?") for a in pdfs] or ["(no PDF attachment)"],
        "verdict": verdict,
        "reasons": reasons,
    }


def scan() -> list[TicketReview]:
    """Fetch and review all in-scope tickets. Pure read — posts nothing.

    This is the structured data the routine's AI-enrichment step consumes via
    ``routine_main.py --json``; the agent enriches each verdict + reasons into an
    actionable note and does the posting itself.
    """
    return [review_ticket(i) for i in jira_client.search_tickets()]


def run_scan() -> list[TicketReview]:
    """Run the full daily scan and return the per-ticket reviews.

    If ``COPILOT_WRITE_JIRA=1``, also posts an idempotent internal note per ticket. A
    write-back failure on one ticket is logged but never aborts the scan or the digest.
    """
    tickets = scan()

    if config.write_jira_enabled():
        for t in tickets:
            _write_back(t)

    return tickets


def _write_back(ticket: TicketReview) -> None:
    """Post the per-ticket internal note, logging (not raising) on any failure."""
    key = ticket["key"]  # type: ignore[index]
    try:
        result = jira_client.post_internal_note(str(key), slackfmt.jira_note(ticket))
        log.info("%s: write-back %s", key, result.get("status"))
    except Exception as e:  # noqa: BLE001 - one ticket's write-back must not sink the scan
        log.warning("%s: internal-note write-back failed: %s", key, e)
