#!/usr/bin/env python3
"""Backwards-compatible shim for the Jira fetchers.

The Jira client now lives in :mod:`contract_copilot.jira_client`. This top-level module
preserves the historical import path and the dev-only
``python3 fetchers.py LEGAL-1234 ...`` CLI documented in CLAUDE.md, which extracts an
issue's PDF attachments to ``data/contracts/`` (git-ignored — PII) for building the
local eval corpus.
"""
from __future__ import annotations

import re
import sys
import urllib.error
from pathlib import Path

from contract_copilot import config
from contract_copilot.jira_client import (  # noqa: F401 - re-exported for backwards compatibility
    _auth_header,
    attachment_text,
    get_attachments,
    pdf_to_text,
)

ROOT = Path(__file__).resolve().parent
# Historical alias: some callers referenced ``fetchers.BASE``.
BASE = config.jira_base()


def _safe(name: str) -> str:
    """Sanitise a filename for safe use under data/contracts/."""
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
    _main(sys.argv[1:])
