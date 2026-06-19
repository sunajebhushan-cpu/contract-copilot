#!/usr/bin/env python3
"""
Cloud-routine entrypoint for the A&I Contract Co-pilot daily scan.

Verdicts are 100% deterministic — there is no LLM in the review path:
  1. Query Ask Legal (Jira) for A&I contract tickets created in the last 24h.
  2. Download each ticket's PDF contract and extract its text (pypdf, via fetchers).
  3. Run engine.review() — the deterministic, adversarially-hardened review.
  4. Print a Slack-ready digest between markers.

This script does NOT post to Slack and NEVER writes to Jira. The routine's agent
posts the printed message (the text between the markers) verbatim via the Slack
connector — its only job is to relay, so it cannot hallucinate a verdict.

Auth / network (set on the routine's ENVIRONMENT — never committed):
  JIRA_EMAIL, JIRA_TOKEN   Atlassian API token (read access is enough)
  JIRA_BASE                optional; defaults to https://taptapsend.atlassian.net
Requires outbound access to the Jira host + its attachment CDN (Custom egress).
"""
from __future__ import annotations

import json
import sys
import urllib.request
from datetime import datetime, timezone

import fetchers
from engine import review

CHANNEL = "C0BBRSSD56J"            # for reference; the agent posts here
BROWSE = "https://taptapsend.atlassian.net"   # ticket links (independent of JIRA_BASE)
JQL = ('project = LEGAL AND cf[10136] in ("Ambassador Contract",'
       '"Influencer Contract","Agency Contract") AND created >= -24h '
       'ORDER BY created DESC')
FIELDS = ["summary", "status", "assignee", "reporter", "created",
          "customfield_10136", "attachment"]

# engine verdict -> (slack emoji, headline)
LABEL = {
    "FLAG":         (":warning:", "Needs changes"),
    "REVIEW":       (":mag:", "Needs your review"),
    "LIKELY_CLEAN": (":white_check_mark:", "Passed all automated checks — please confirm"),
    "UNREADABLE":   (":grey_question:", "Couldn't read the contract — needs manual review"),
    "SKIP":         (":grey_question:", "Couldn't classify the document — needs manual review"),
}
# most-severe-wins when a ticket has several PDFs
SEVERITY = {"FLAG": 4, "REVIEW": 3, "SKIP": 2, "UNREADABLE": 1, "LIKELY_CLEAN": 0}


def search_tickets() -> list[dict]:
    body = json.dumps({"jql": JQL, "fields": FIELDS, "maxResults": 50}).encode()
    req = urllib.request.Request(
        f"{fetchers.BASE}/rest/api/3/search/jql", data=body, method="POST",
        headers={"Authorization": fetchers._auth_header(),
                 "Accept": "application/json", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=45) as r:
        return json.loads(r.read()).get("issues", [])


def _age(created: str) -> str:
    try:
        t = datetime.fromisoformat(created.replace("Z", "+00:00")).astimezone(timezone.utc)
        secs = (datetime.now(timezone.utc) - t).total_seconds()
        return f"{int(secs // 3600)}h ago" if secs >= 3600 else f"{int(secs // 60)}m ago"
    except Exception:
        return (created or "")[:10]


def review_ticket(issue: dict) -> dict:
    f = issue.get("fields", {})
    pdfs = [a for a in (f.get("attachment") or []) if a.get("mimeType") == "application/pdf"]
    if not pdfs:
        verdict, reasons = "UNREADABLE", ["No PDF attachment found — contract may be a link; open the ticket."]
    else:
        best = None
        for att in pdfs:
            try:
                r = review(fetchers.attachment_text(att) or "")
            except Exception as e:  # noqa: BLE001 - report per-attachment, keep going
                r = {"verdict": "UNREADABLE", "reasons": [f"Could not read {att.get('filename', '?')}: {e}"]}
            if best is None or SEVERITY.get(r["verdict"], 0) >= SEVERITY.get(best["verdict"], 0):
                best = r
        verdict, reasons = best["verdict"], best.get("reasons", [])
    return {
        "key": issue["key"],
        "url": f"{BROWSE}/browse/{issue['key']}",
        "type": (f.get("customfield_10136") or {}).get("value", "A&I Contract"),
        "status": (f.get("status") or {}).get("name", "?"),
        "reporter": (f.get("reporter") or {}).get("displayName", "?"),
        "assignee": (f.get("assignee") or {}).get("displayName") or "Unassigned",
        "age": _age(f.get("created", "")),
        "files": [a.get("filename", "?") for a in pdfs] or ["(no PDF attachment)"],
        "verdict": verdict,
        "reasons": reasons,
    }


def slack_message(tickets: list[dict]) -> str:
    today = datetime.now(timezone.utc).strftime("%d %b %Y")
    head = f":robot_face: *A&I Contract Co-pilot — daily scan · {today}*"
    if not tickets:
        return head + "\n_No new A&I contract tickets in Ask Legal in the last 24h._"
    out = [head, f"_{len(tickets)} new A&I contract ticket(s) in the last 24h_", ""]
    for t in tickets:
        emoji, headline = LABEL.get(t["verdict"], (":mag:", t["verdict"]))
        out.append(f"{emoji} *<{t['url']}|{t['key']}>* · {t['type']} · _{t['status']}_")
        out.append(f"> *{headline}*")
        for reason in t["reasons"][:3]:
            out.append(f"> • {reason}")
        out.append(f"• *Reporter:* {t['reporter']}    • *Assignee:* {t['assignee']}    • *Filed:* {t['age']}")
        out.append(f"• *File:* {', '.join(t['files'])}")
        out.append("")
    out.append("_Verdicts are automated (deterministic engine) — open the ticket for the full contract. Reply here to tweak._")
    return "\n".join(out).strip()


def main() -> int:
    try:
        issues = search_tickets()
    except Exception as e:  # noqa: BLE001
        print(f"[status] Jira search FAILED: {e}", file=sys.stderr)
        print("<<<SLACK_MESSAGE>>>")
        print(":robot_face: *A&I Contract Co-pilot — daily scan*\n"
              f":warning: Couldn't reach Jira to run today's scan ({type(e).__name__}). "
              "Check the routine's token / network egress.")
        print("<<<END_SLACK_MESSAGE>>>")
        return 1
    tickets = [review_ticket(i) for i in issues]
    print("<<<SLACK_MESSAGE>>>")
    print(slack_message(tickets))
    print("<<<END_SLACK_MESSAGE>>>")
    summary = ", ".join(f"{t['key']}={t['verdict']}" for t in tickets) or "none"
    print(f"[status] {len(tickets)} A&I ticket(s) in last 24h: {summary}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
