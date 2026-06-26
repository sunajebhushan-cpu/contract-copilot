#!/usr/bin/env python3
"""Jira REST client for the Contract Co-pilot.

Read paths (ticket scan + attachment download) and the optional internal-note
write-back all live here. Auth is Basic, from env vars only (never hard-coded,
never logged). All requests are pinned to https.

SECURITY: Jira attachment-content URLs 302-redirect to a signed media/CDN host. The
custom redirect handler strips the ``Authorization`` header on any cross-host redirect
so the API token can never be sent to a third-party host.

PII: ``attachment_text`` returns contract text that may contain bank details. The
production routine passes that text in memory and does not persist it.
"""
from __future__ import annotations

import base64
import io
import json
import logging
import re
import time
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlparse

from . import config

log = logging.getLogger("contract_copilot.jira")

# Retried on these transient HTTP statuses.
_RETRY_STATUS = {429, 500, 502, 503, 504}


def _auth_header() -> str:
    """Return the Basic-auth header value from ``JIRA_EMAIL`` / ``JIRA_TOKEN``."""
    email, token = config.jira_credentials()
    return "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode()


class _StripAuthOnCrossHostRedirect(urllib.request.HTTPRedirectHandler):
    """Follow redirects, but drop the Authorization header when the host changes."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urlparse(newurl).netloc != urlparse(req.full_url).netloc:
            new.headers = {k: v for k, v in new.headers.items() if k.lower() != "authorization"}
        return new


_OPENER = urllib.request.build_opener(_StripAuthOnCrossHostRedirect())


def _open(req: urllib.request.Request) -> bytes:
    """Open a request with timeout + simple retry/backoff on transient failures.

    Retries on connection errors and on the transient HTTP statuses in ``_RETRY_STATUS``.
    Non-transient HTTP errors (e.g. 401/403/404) are raised immediately.
    """
    last_exc: BaseException | None = None
    for attempt in range(config.HTTP_RETRIES):
        try:
            with _OPENER.open(req, timeout=config.HTTP_TIMEOUT) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            if e.code not in _RETRY_STATUS or attempt == config.HTTP_RETRIES - 1:
                raise
            last_exc = e
            log.warning(
                "Jira %s -> HTTP %s; retrying (%d/%d)",
                req.full_url[:80],
                e.code,
                attempt + 1,
                config.HTTP_RETRIES,
            )
        except urllib.error.URLError as e:
            if attempt == config.HTTP_RETRIES - 1:
                raise
            last_exc = e
            log.warning(
                "Jira %s -> %s; retrying (%d/%d)",
                req.full_url[:80],
                e,
                attempt + 1,
                config.HTTP_RETRIES,
            )
        time.sleep(config.HTTP_BACKOFF_BASE * (2**attempt))
    # Unreachable in practice (loop either returns or raises), but keep mypy/readers happy.
    raise last_exc if last_exc else RuntimeError("request failed with no exception")


def _request(
    url: str,
    *,
    raw: bool = False,
    method: str = "GET",
    body: bytes | None = None,
    extra_headers: dict[str, str] | None = None,
) -> Any:
    """Make an authenticated, https-pinned Jira request and return JSON (or raw bytes)."""
    if not url.startswith("https://"):
        raise ValueError(f"Refusing non-https URL: {url[:60]}")
    headers = {"Authorization": _auth_header(), "Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    data = _open(req)
    if raw:
        return data
    return json.loads(data) if data else {}


# --------------------------------------------------------------------------- #
# Read paths
# --------------------------------------------------------------------------- #


def get_attachments(issue_key: str) -> list[dict]:
    """Return the attachment metadata list for an issue (empty list if none)."""
    data = _request(f"{config.jira_base()}/rest/api/3/issue/{issue_key}?fields=attachment")
    return data.get("fields", {}).get("attachment", []) or []


def pdf_to_text(raw: bytes) -> str:
    """Extract text from PDF bytes via pypdf (joins pages with newlines)."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(raw))
    return "\n".join((page.extract_text() or "") for page in reader.pages).strip()


def attachment_text(att: dict) -> str | None:
    """Return extracted text for an attachment, or ``None`` if the type isn't supported.

    Callers MUST treat ``None`` as "found a contract but could not read it" -> escalate.
    """
    if att.get("mimeType") != "application/pdf":
        return None
    return pdf_to_text(_request(att["content"], raw=True))


def search_tickets(
    jql: str = config.SCAN_JQL, fields: list[str] | None = None, page_size: int = 50
) -> list[dict]:
    """Search Jira for ALL issues matching ``jql``, paging until the results are exhausted.

    The ``/search/jql`` endpoint is cursor-paginated (``nextPageToken`` / ``isLast``); a
    single 50-issue page would silently drop in-scope tickets on a busy day, so we follow
    the cursor until Jira reports the last page (or returns no token / no issues).
    """
    url = f"{config.jira_base()}/rest/api/3/search/jql"
    issues: list[dict] = []
    next_token: str | None = None
    while True:
        body: dict[str, Any] = {
            "jql": jql,
            "fields": fields or config.SCAN_FIELDS,
            "maxResults": page_size,
        }
        if next_token:
            body["nextPageToken"] = next_token
        data = _request(url, method="POST", body=json.dumps(body).encode())
        page = data.get("issues", []) or []
        issues.extend(page)
        next_token = data.get("nextPageToken")
        if data.get("isLast") or not next_token or not page:
            break
    return issues


def get_comments(issue_key: str, page_size: int = 100) -> list[dict]:
    """Return ALL of an issue's comments, paging via ``startAt`` / ``total`` until exhausted.

    Jira returns comments oldest-first and caps a page at ``maxResults``; relying on the
    first page alone (and an undocumented ``orderBy``) means a Co-pilot note buried below
    100 comments on a chatty ticket would go undetected and the note would be re-posted.
    Paging the whole comment list keeps the write-back idempotent regardless of chattiness.
    """
    base = f"{config.jira_base()}/rest/api/3/issue/{issue_key}/comment"
    comments: list[dict] = []
    start_at = 0
    while True:
        data = _request(f"{base}?startAt={start_at}&maxResults={page_size}")
        page = data.get("comments", []) or []
        comments.extend(page)
        total = data.get("total")
        start_at += len(page)
        if not page or (isinstance(total, int) and start_at >= total):
            break
    return comments


# --------------------------------------------------------------------------- #
# ADF helper — convert the plain digest text to Atlassian Document Format
# --------------------------------------------------------------------------- #

_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")


def _adf_inline(text: str) -> list[dict]:
    """Convert a single line's inline markup (``**bold**``) into ADF text nodes."""
    nodes: list[dict] = []
    pos = 0
    for m in _BOLD_RE.finditer(text):
        if m.start() > pos:
            nodes.append({"type": "text", "text": text[pos : m.start()]})
        nodes.append({"type": "text", "text": m.group(1), "marks": [{"type": "strong"}]})
        pos = m.end()
    if pos < len(text):
        nodes.append({"type": "text", "text": text[pos:]})
    if not nodes:
        nodes.append({"type": "text", "text": text or " "})
    return nodes


def text_to_adf(text: str) -> dict:
    """Convert a plain digest string to an ADF document.

    Supports the markup the digest uses: ``**bold**`` inline, ``•`` bullet lines
    (grouped into a bulletList), and ``>`` blockquote lines (grouped into a blockquote).
    Everything else becomes a paragraph. Blank lines are skipped.
    """
    content: list[dict] = []
    pending_bullets: list[dict] = []
    pending_quote: list[dict] = []

    def flush_bullets() -> None:
        if pending_bullets:
            content.append({"type": "bulletList", "content": list(pending_bullets)})
            pending_bullets.clear()

    def flush_quote() -> None:
        if pending_quote:
            content.append({"type": "blockquote", "content": list(pending_quote)})
            pending_quote.clear()

    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        if not stripped:
            flush_bullets()
            flush_quote()
            continue
        if stripped.startswith("•"):
            flush_quote()
            item_text = stripped[1:].strip()
            pending_bullets.append(
                {
                    "type": "listItem",
                    "content": [{"type": "paragraph", "content": _adf_inline(item_text)}],
                }
            )
        elif stripped.startswith(">"):
            flush_bullets()
            quote_text = stripped[1:].strip()
            pending_quote.append({"type": "paragraph", "content": _adf_inline(quote_text)})
        else:
            flush_bullets()
            flush_quote()
            content.append({"type": "paragraph", "content": _adf_inline(stripped)})

    flush_bullets()
    flush_quote()
    if not content:
        content.append({"type": "paragraph", "content": [{"type": "text", "text": " "}]})
    return {"type": "doc", "version": 1, "content": content}


# --------------------------------------------------------------------------- #
# Write-back — idempotent internal note
# --------------------------------------------------------------------------- #


def _comment_text(comment: dict) -> str:
    """Best-effort flatten of a comment body (ADF or rendered string) to plain text."""
    body = comment.get("body")
    if isinstance(body, str):
        return body
    if isinstance(body, dict):
        return _flatten_adf(body)
    rendered = comment.get("renderedBody")
    return rendered if isinstance(rendered, str) else ""


def _flatten_adf(node: object) -> str:
    """Recursively collect ``text`` nodes from an ADF document into a plain string."""
    out: list[str] = []
    if isinstance(node, dict):
        if node.get("type") == "text" and isinstance(node.get("text"), str):
            out.append(node["text"])
        for child in node.get("content", []) or []:
            out.append(_flatten_adf(child))
    elif isinstance(node, list):
        for child in node:
            out.append(_flatten_adf(child))
    return " ".join(p for p in out if p)


def has_prior_note(issue_key: str) -> bool:
    """True if a Co-pilot-authored internal note already exists on the issue.

    Detected by a leading header line starting with the configured ``NOTE_HEADER``
    (``🤖 Contract Co-pilot``) — we do not rely on the comment author identity.
    """
    for comment in get_comments(issue_key):
        text = _comment_text(comment).lstrip()
        if text.startswith(config.NOTE_HEADER):
            return True
    return False


def post_internal_note(issue_key: str, note_text: str) -> dict[str, Any]:
    """Idempotently post an internal (agent-only) note to a Jira Service Management issue.

    The note body is converted to ADF and posted with the
    ``sd.public.comment = {"internal": true}`` property so it is internal-only.

    Idempotency: if a prior Co-pilot note already exists (see ``has_prior_note``), this
    skips posting. Dry-run (``COPILOT_DRY_RUN=1``) logs the note instead of posting.

    Returns a dict describing the outcome: ``{"status": "posted"|"skipped"|"dry_run", ...}``.
    """
    if has_prior_note(issue_key):
        log.info("%s: prior Co-pilot note found — skipping (idempotent)", issue_key)
        return {"status": "skipped", "reason": "prior_note_exists", "issue": issue_key}

    payload = {
        "body": text_to_adf(note_text),
        "properties": [{"key": "sd.public.comment", "value": {"internal": True}}],
    }

    if config.dry_run_enabled():
        log.info("%s: DRY RUN — would post internal note:\n%s", issue_key, note_text)
        return {"status": "dry_run", "issue": issue_key}

    url = f"{config.jira_base()}/rest/api/3/issue/{issue_key}/comment"
    result = _request(url, method="POST", body=json.dumps(payload).encode())
    log.info("%s: posted internal note (comment id %s)", issue_key, result.get("id", "?"))
    return {"status": "posted", "issue": issue_key, "id": result.get("id")}
