#!/usr/bin/env python3
"""Environment-driven configuration for the Contract Co-pilot.

All operational knobs come from environment variables so secrets never touch code.
Read at call time (not import time) where feasible, so tests and the routine can set
them per-process.

Env vars:
  JIRA_BASE          Jira base URL (default https://taptapsend.atlassian.net)
  JIRA_EMAIL         Atlassian account email (Basic-auth user)
  JIRA_TOKEN         Atlassian API token (Basic-auth password) — never logged
  COPILOT_WRITE_JIRA "1" to enable posting the per-ticket internal note (default OFF)
  COPILOT_DRY_RUN    "1" to log the note that WOULD be posted instead of posting it
"""
from __future__ import annotations

import os

# Slack channel the routine's agent posts into (for reference; the agent posts, not us).
CHANNEL = "C0BBRSSD56J"

# Ticket links always point at the human-facing host, independent of JIRA_BASE.
BROWSE_BASE = "https://taptapsend.atlassian.net"

# JQL for the daily scan: A&I contract tickets in Ask Legal created in the last 24h.
SCAN_JQL = (
    'project = LEGAL AND cf[10136] in ("Ambassador Contract",'
    '"Influencer Contract","Agency Contract") AND created >= -24h '
    "ORDER BY created DESC"
)
SCAN_FIELDS = [
    "summary",
    "status",
    "assignee",
    "reporter",
    "created",
    "customfield_10136",
    "attachment",
]

# A&I ticket custom field and its in-scope values (kept for reference / future use).
AI_CONTRACT_FIELD = "customfield_10136"

# Leading header line that marks a Co-pilot-authored internal note (idempotency key).
NOTE_HEADER = "🤖 Contract Co-pilot"

# HTTP behaviour for the Jira client.
HTTP_TIMEOUT = 45  # seconds per request
HTTP_RETRIES = 3  # total attempts on transient failures
HTTP_BACKOFF_BASE = 1.0  # seconds; backoff is base * 2**attempt


def jira_base() -> str:
    """Return the configured Jira base URL (no trailing slash)."""
    return os.environ.get("JIRA_BASE", "https://taptapsend.atlassian.net").rstrip("/")


def jira_credentials() -> tuple[str, str]:
    """Return ``(email, token)`` from the environment, or raise if either is missing."""
    email, token = os.environ.get("JIRA_EMAIL"), os.environ.get("JIRA_TOKEN")
    if not email or not token:
        raise RuntimeError("Set JIRA_EMAIL and JIRA_TOKEN env vars (never commit the token).")
    return email, token


def write_jira_enabled() -> bool:
    """True if the routine should post the per-ticket internal note to Jira."""
    return os.environ.get("COPILOT_WRITE_JIRA") == "1"


def dry_run_enabled() -> bool:
    """True if write-back should log the note instead of actually posting it."""
    return os.environ.get("COPILOT_DRY_RUN") == "1"
