"""Unit tests for the Jira client: ADF conversion + idempotent internal-note write-back.

The HTTP layer is fully mocked — there are NO real network calls in this suite. We patch
``jira_client._request`` (the single chokepoint for all Jira I/O) and
``jira_client.get_comments`` (the idempotency read).
"""

from __future__ import annotations

import json

import pytest

from contract_copilot import config, jira_client

# --- ADF helper ------------------------------------------------------------- #


def _texts(adf: dict) -> list:
    """Flatten an ADF doc back to plain text via the module's own flattener."""
    return jira_client._flatten_adf(adf)


def test_adf_bold():
    adf = jira_client.text_to_adf("hello **world** there")
    para = adf["content"][0]
    strong = [n for n in para["content"] if n.get("marks")]
    assert strong and strong[0]["text"] == "world"
    assert strong[0]["marks"][0]["type"] == "strong"


def test_adf_bullets_grouped():
    adf = jira_client.text_to_adf("• one\n• two")
    lists = [n for n in adf["content"] if n["type"] == "bulletList"]
    assert len(lists) == 1
    assert len(lists[0]["content"]) == 2


def test_adf_blockquote():
    adf = jira_client.text_to_adf("> quoted line")
    assert adf["content"][0]["type"] == "blockquote"


def test_adf_full_note_roundtrips_text():
    note = "🤖 Contract Co-pilot\n**Needs review** · X\n• reason one\n> quote\n_footer_"
    flat = _texts(jira_client.text_to_adf(note))
    assert "Contract Co-pilot" in flat
    assert "reason one" in flat
    assert "Needs review" in flat


# --- idempotent write-back -------------------------------------------------- #


@pytest.fixture(autouse=True)
def _creds(monkeypatch):
    """Provide fake credentials and a clean (non-dry-run, write-disabled) env."""
    monkeypatch.setenv("JIRA_EMAIL", "test@example.com")
    monkeypatch.setenv("JIRA_TOKEN", "fake-token")
    monkeypatch.delenv("COPILOT_DRY_RUN", raising=False)
    monkeypatch.delenv("COPILOT_WRITE_JIRA", raising=False)


def _prior_comment(text: str) -> dict:
    return {
        "body": {
            "type": "doc",
            "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}],
        }
    }


def test_skips_when_prior_note_exists(monkeypatch):
    monkeypatch.setattr(
        jira_client,
        "get_comments",
        lambda key, **kw: [_prior_comment(f"{config.NOTE_HEADER} earlier")],
    )
    called = {"n": 0}

    def boom(*a, **k):  # must NOT be called when skipping
        called["n"] += 1
        raise AssertionError("_request should not be called on idempotent skip")

    monkeypatch.setattr(jira_client, "_request", boom)
    result = jira_client.post_internal_note("LEGAL-1", "🤖 Contract Co-pilot\nbody")
    assert result["status"] == "skipped"
    assert called["n"] == 0


def test_posts_when_no_prior_note(monkeypatch):
    monkeypatch.setattr(jira_client, "get_comments", lambda key, **kw: [])
    captured = {}

    def fake_request(url, *, raw=False, method="GET", body=None, extra_headers=None):
        captured.update(url=url, method=method, body=json.loads(body) if body else None)
        return {"id": "999"}

    monkeypatch.setattr(jira_client, "_request", fake_request)
    result = jira_client.post_internal_note("LEGAL-2", "🤖 Contract Co-pilot\n**hi**")
    assert result["status"] == "posted"
    assert result["id"] == "999"
    assert captured["method"] == "POST"
    assert captured["url"].endswith("/rest/api/3/issue/LEGAL-2/comment")
    # internal-only property present and body is an ADF doc
    assert captured["body"]["properties"] == [
        {"key": "sd.public.comment", "value": {"internal": True}}
    ]
    assert captured["body"]["body"]["type"] == "doc"


def test_dry_run_does_not_post(monkeypatch):
    monkeypatch.setenv("COPILOT_DRY_RUN", "1")
    monkeypatch.setattr(jira_client, "get_comments", lambda key, **kw: [])

    def boom(*a, **k):
        raise AssertionError("_request should not be called in dry-run")

    monkeypatch.setattr(jira_client, "_request", boom)
    result = jira_client.post_internal_note("LEGAL-3", "🤖 Contract Co-pilot\nbody")
    assert result["status"] == "dry_run"


def test_has_prior_note_detects_header(monkeypatch):
    monkeypatch.setattr(
        jira_client,
        "get_comments",
        lambda key, **kw: [
            _prior_comment("unrelated"),
            _prior_comment(f"{config.NOTE_HEADER} prev"),
        ],
    )
    assert jira_client.has_prior_note("LEGAL-4") is True


def test_has_prior_note_false_when_absent(monkeypatch):
    monkeypatch.setattr(
        jira_client, "get_comments", lambda key, **kw: [_prior_comment("just a human comment")]
    )
    assert jira_client.has_prior_note("LEGAL-5") is False
