#!/usr/bin/env python3
"""Output formatting for the Contract Co-pilot.

Two surfaces, kept deliberately separate:

* ``slack_message`` — the daily digest the cloud routine prints between the
  ``<<<SLACK_MESSAGE>>>`` markers and the routine's agent posts verbatim. Its exact
  text is part of the contract with the routine, so it is preserved byte-for-byte.
* ``jira_note`` — the per-ticket internal note for the optional Jira write-back. It
  leads with the ``🤖 Contract Co-pilot`` header (the idempotency key) and uses
  ``**bold**`` so it converts cleanly to ADF.

A ``TicketReview`` is the per-ticket dict produced by ``review.review_ticket``:
``{key, url, type, status, reporter, assignee, age, files, verdict, reasons}``.
"""
from __future__ import annotations

from datetime import datetime, timezone

from . import config

TicketReview = dict[str, object]

# engine verdict -> (slack emoji, headline)
LABEL = {
    "FLAG": (":warning:", "Needs changes"),
    "REVIEW": (":mag:", "Needs your review"),
    "LIKELY_CLEAN": (":white_check_mark:", "Passed all automated checks — please confirm"),
    "UNREADABLE": (":grey_question:", "Couldn't read the contract — needs manual review"),
    "SKIP": (":grey_question:", "Couldn't classify the document — needs manual review"),
}


def slack_message(tickets: list[TicketReview]) -> str:
    """Render the daily Slack digest. Posted verbatim by the routine — do not reformat."""
    today = datetime.now(timezone.utc).strftime("%d %b %Y")
    head = f":robot_face: *A&I Contract Co-pilot — daily scan · {today}*"
    if not tickets:
        return head + "\n_No new A&I contract tickets in Ask Legal in the last 24h._"
    out = [head, f"_{len(tickets)} new A&I contract ticket(s) in the last 24h_", ""]
    for t in tickets:
        emoji, headline = LABEL.get(t["verdict"], (":mag:", t["verdict"]))  # type: ignore[arg-type]
        out.append(f"{emoji} *<{t['url']}|{t['key']}>* · {t['type']} · _{t['status']}_")
        out.append(f"> *{headline}*")
        for reason in t["reasons"][:3]:  # type: ignore[index]
            out.append(f"> • {reason}")
        out.append(
            f"• *Reporter:* {t['reporter']}    • *Assignee:* {t['assignee']}    "
            f"• *Filed:* {t['age']}"
        )
        out.append(f"• *File:* {', '.join(t['files'])}")  # type: ignore[arg-type]
        out.append("")
    out.append(
        "_Verdicts are automated (deterministic engine) — open the ticket for the full "
        "contract. Reply here to tweak._"
    )
    return "\n".join(out).strip()


def failure_alert(reason: str) -> str:
    """Single short failure line emitted between the Slack markers on a fatal error."""
    return f"⚠️ Contract Co-pilot scan failed: {reason}"


# verdict -> human headline for the Jira internal note
_NOTE_HEADLINE = {
    "FLAG": "Needs changes",
    "REVIEW": "Needs your review",
    "LIKELY_CLEAN": "Passed all automated checks — please confirm",
    "UNREADABLE": "Couldn't read the contract — needs manual review",
    "SKIP": "Couldn't classify the document — needs manual review",
}


def jira_note(ticket: TicketReview) -> str:
    """Render the per-ticket internal note for Jira write-back.

    Leads with the ``config.NOTE_HEADER`` line (the idempotency key) and uses
    ``**bold**`` so ``jira_client.text_to_adf`` converts it correctly.
    """
    verdict = ticket["verdict"]  # type: ignore[index]
    headline = _NOTE_HEADLINE.get(verdict, str(verdict))  # type: ignore[arg-type]
    lines = [
        config.NOTE_HEADER,
        f"**{headline}** · {ticket['type']}",
    ]
    reasons = ticket.get("reasons") or []  # type: ignore[union-attr]
    for reason in reasons[:5]:  # type: ignore[index]
        lines.append(f"• {reason}")
    files = ticket.get("files") or []  # type: ignore[union-attr]
    if files:
        lines.append(f"**File(s):** {', '.join(files)}")  # type: ignore[arg-type]
    lines.append(
        "_Automated pre-check — not legal approval. Open the ticket for the full contract._"
    )
    return "\n".join(lines)
