"""Unit tests for scan orchestration: review_ticket, run_scan, write-back wiring.

Fully mocked — no real network. We patch the Jira client functions used by the
orchestration layer.
"""

from __future__ import annotations

from pathlib import Path

from contract_copilot import jira_client, review, slackfmt

ROOT = Path(__file__).resolve().parents[1]
INFLUENCER = (ROOT / "data/templates/influencer_agency.txt").read_text()


def _issue(attachments):
    return {
        "key": "LEGAL-100",
        "fields": {
            "customfield_10136": {"value": "Influencer Contract"},
            "status": {"name": "Open"},
            "reporter": {"displayName": "Jane"},
            "assignee": None,
            "created": "2026-06-26T08:00:00.000+0000",
            "attachment": attachments,
        },
    }


def test_review_ticket_no_pdf_unreadable():
    t = review.review_ticket(_issue([]))
    assert t["verdict"] == "UNREADABLE"
    assert "No PDF attachment" in t["reasons"][0]


def test_review_ticket_runs_engine(monkeypatch):
    monkeypatch.setattr(jira_client, "attachment_text", lambda att: INFLUENCER)
    att = [{"mimeType": "application/pdf", "filename": "sow.pdf", "content": "https://x/y"}]
    t = review.review_ticket(_issue(att))
    assert t["verdict"] in ("REVIEW", "FLAG", "LIKELY_CLEAN")
    assert t["files"] == ["sow.pdf"]


def test_review_ticket_unreadable_pdf_graceful(monkeypatch):
    def boom(att):
        raise RuntimeError("corrupt pdf")

    monkeypatch.setattr(jira_client, "attachment_text", boom)
    att = [{"mimeType": "application/pdf", "filename": "bad.pdf", "content": "https://x/y"}]
    t = review.review_ticket(_issue(att))
    assert t["verdict"] == "UNREADABLE"


def test_run_scan_no_writeback_by_default(monkeypatch):
    monkeypatch.delenv("COPILOT_WRITE_JIRA", raising=False)
    monkeypatch.setattr(jira_client, "search_tickets", lambda **kw: [_issue([])])
    called = {"n": 0}
    monkeypatch.setattr(
        jira_client, "post_internal_note", lambda *a, **k: called.__setitem__("n", called["n"] + 1)
    )
    tickets = review.run_scan()
    assert len(tickets) == 1
    assert called["n"] == 0  # write-back OFF by default


def test_run_scan_writeback_when_enabled(monkeypatch):
    monkeypatch.setenv("COPILOT_WRITE_JIRA", "1")
    monkeypatch.setattr(jira_client, "search_tickets", lambda **kw: [_issue([])])
    posted = []
    monkeypatch.setattr(
        jira_client,
        "post_internal_note",
        lambda key, note: posted.append((key, note)) or {"status": "posted"},
    )
    review.run_scan()
    assert len(posted) == 1
    assert posted[0][0] == "LEGAL-100"
    assert posted[0][1].startswith(slackfmt.config.NOTE_HEADER)


def test_run_scan_writeback_failure_does_not_abort(monkeypatch):
    monkeypatch.setenv("COPILOT_WRITE_JIRA", "1")
    monkeypatch.setattr(jira_client, "search_tickets", lambda **kw: [_issue([])])

    def boom(key, note):
        raise RuntimeError("jira down")

    monkeypatch.setattr(jira_client, "post_internal_note", boom)
    # Should not raise — failure is logged, scan still returns tickets.
    tickets = review.run_scan()
    assert len(tickets) == 1


def test_failure_alert_format():
    assert slackfmt.failure_alert("boom") == "⚠️ Contract Co-pilot scan failed: boom"
