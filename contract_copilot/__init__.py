#!/usr/bin/env python3
"""A&I Contract Co-pilot — deterministic contract-review engine + daily Jira/Slack routine.

Public surface:
* ``engine.review(text)`` — the deterministic review (verdict + findings).
* ``review.run_scan()`` — the daily scan (Jira -> engine -> tickets [+ optional write-back]).
* ``slackfmt.slack_message`` / ``slackfmt.failure_alert`` — digest formatting.
* ``jira_client`` — Jira REST (read paths + idempotent internal-note write-back).

Verdicts come from deterministic code, never an LLM.
"""
from __future__ import annotations

# NB: do not bind a top-level name ``review`` here — it would shadow the ``review``
# submodule (``contract_copilot.review``). Import the engine entry point explicitly:
#     from contract_copilot.engine import review

__version__ = "1.0.0"
