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


def _att(filename):
    return {"mimeType": "application/pdf", "filename": filename, "content": f"https://x/{filename}"}


def test_skip_does_not_mask_in_scope_verdict_likely_clean(monkeypatch):
    # A 2nd unrelated attachment the engine SKIPs (e.g. an ID scan) must NOT mask a real
    # in-scope contract: with at least one non-SKIP result, aggregate over the in-scope
    # results only -> the in-scope verdict wins, never SKIP.
    def fake_text(att):
        return "real contract" if att["filename"] == "sow.pdf" else "id scan"

    monkeypatch.setattr(jira_client, "attachment_text", fake_text)

    def fake_review(text):
        return {"verdict": "LIKELY_CLEAN" if text == "real contract" else "SKIP", "reasons": []}

    monkeypatch.setattr(review, "review", fake_review)
    t = review.review_ticket(_issue([_att("sow.pdf"), _att("id.pdf")]))
    assert t["verdict"] == "LIKELY_CLEAN"


def test_skip_does_not_mask_in_scope_verdict_unreadable(monkeypatch):
    # Same guard with an UNREADABLE in-scope contract: SKIP must not win the aggregate.
    def fake_text(att):
        return "contract" if att["filename"] == "sow.pdf" else "w9 form"

    monkeypatch.setattr(jira_client, "attachment_text", fake_text)

    def fake_review(text):
        return {
            "verdict": "UNREADABLE" if text == "contract" else "SKIP",
            "reasons": ["could not read"] if text == "contract" else [],
        }

    monkeypatch.setattr(review, "review", fake_review)
    t = review.review_ticket(_issue([_att("sow.pdf"), _att("w9.pdf")]))
    assert t["verdict"] == "UNREADABLE"


def test_all_skip_falls_back_to_skip(monkeypatch):
    # Only when EVERY attachment is out of scope does the ticket fall back to SKIP.
    monkeypatch.setattr(jira_client, "attachment_text", lambda att: "brand deck")
    monkeypatch.setattr(review, "review", lambda text: {"verdict": "SKIP", "reasons": []})
    t = review.review_ticket(_issue([_att("a.pdf"), _att("b.pdf")]))
    assert t["verdict"] == "SKIP"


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
