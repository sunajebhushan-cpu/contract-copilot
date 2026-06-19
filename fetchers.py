#!/usr/bin/env python3
"""
Contract fetchers — resolve a ticket's contract(s) from Jira.

Sources:
  • Jira issue PDF attachment   -> Jira REST (API token), text via pypdf
  • Google Doc / Drive file link -> handled by the routine's Drive connector (not here)
  • file posted inside a comment  -> media (TODO)

Auth comes from env vars only (never hard-coded, never logged):
  JIRA_BASE   (default https://taptapsend.atlassian.net)
  JIRA_EMAIL
  JIRA_TOKEN  (Atlassian API token — classic for testing, scoped for prod)

SECURITY: Jira attachment-content URLs 302-redirect to a signed media/CDN host. We
strip the Authorization header on any cross-host redirect so the API token can never
be sent to a third-party host. All requests are pinned to https.

PII: this module can extract contract text containing bank details. The CLI (`_main`)
writes text to data/contracts/ for building the eval corpus ONLY — that dir is
git-ignored. The production routine passes text in memory and does not persist it.
"""
from __future__ import annotations
import base64
import io
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
BASE = os.environ.get("JIRA_BASE", "https://taptapsend.atlassian.net").rstrip("/")
TIMEOUT = 45


def _auth_header() -> str:
    email, token = os.environ.get("JIRA_EMAIL"), os.environ.get("JIRA_TOKEN")
    if not email or not token:
        raise RuntimeError("Set JIRA_EMAIL and JIRA_TOKEN env vars (never commit the token).")
    return "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode()


class _StripAuthOnCrossHostRedirect(urllib.request.HTTPRedirectHandler):
    """Follow redirects, but drop the Authorization header when the host changes."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urlparse(newurl).netloc != urlparse(req.full_url).netloc:
            new.headers = {k: v for k, v in new.headers.items() if k.lower() != "authorization"}
        return new


_OPENER = urllib.request.build_opener(_StripAuthOnCrossHostRedirect())


def _request(url: str, raw: bool = False):
    if not url.startswith("https://"):
        raise ValueError(f"Refusing non-https URL: {url[:60]}")
    req = urllib.request.Request(url, headers={
        "Authorization": _auth_header(),
        "Accept": "application/json",
    })
    with _OPENER.open(req, timeout=TIMEOUT) as resp:
        data = resp.read()
    return data if raw else json.loads(data)


def get_attachments(issue_key: str) -> list[dict]:
    data = _request(f"{BASE}/rest/api/3/issue/{issue_key}?fields=attachment")
    return data.get("fields", {}).get("attachment", []) or []


def pdf_to_text(raw: bytes) -> str:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(raw))
    return "\n".join((page.extract_text() or "") for page in reader.pages).strip()


def attachment_text(att: dict) -> str | None:
    """Return extracted text for an attachment, or None if the type isn't supported
    (caller MUST treat None as 'found a contract but could not read it' -> escalate)."""
    if att.get("mimeType") != "application/pdf":
        return None
    return pdf_to_text(_request(att["content"], raw=True))


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name)[:80]


def _main(keys: list[str]) -> None:
    """DEV ONLY: extract issue PDF attachments to data/contracts/ (git-ignored)."""
    out_dir = ROOT / "data/contracts"
    out_dir.mkdir(parents=True, exist_ok=True)
    for key in keys:
        try:
            atts = get_attachments(key)
        except (urllib.error.HTTPError, urllib.error.URLError) as e:
            print(f"{key}: fetch failed: {e}")
            continue
        pdfs = [a for a in atts if a.get("mimeType") == "application/pdf"]
        if not pdfs:
            print(f"{key}: no PDF attachments ({len(atts)} attachment(s))")
            continue
        for i, att in enumerate(pdfs, 1):
            fname = att.get("filename", "<unknown>")
            try:
                text = attachment_text(att) or ""
            except Exception as e:  # noqa: BLE001 - report and continue per-attachment
                print(f"{key} [{fname}]: extract failed: {e}")
                continue
            suffix = f"_{i}" if len(pdfs) > 1 else ""
            dest = out_dir / f"{key}{suffix}_{_safe(fname)}.txt"
            dest.write_text(text)
            print(f"{key}: saved {len(text)} chars -> {dest.name}")


if __name__ == "__main__":
    import sys
    _main(sys.argv[1:])
